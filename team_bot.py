"""Bot team: specialist bots that each trade 16 coins on their own idea, and a Master bot above them.

Every four hours each specialist sets a paper position per coin between -1 (short) and +1 (long).
The Master combines them. It starts by trusting all specialists equally, then slowly moves its trust
with their after-cost results, and mutes a bot only on clear evidence that it loses. Positions are
sized so that calm coins get more dollars than wild ones. Costs and funding are charged.

`python3 team_bot.py` backtests everything into team_backtest_results.json. The live runner starts
from the record saved there, so the Master already knows how each bot has done.
Paper trading only: nothing here can place an order.
"""
import json
import math
import random
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import news
import run_fast_paper_lab as lab

MARKET = "team"
STEP = 4 * 3600
DAY = 6  # steps in a day
WARMUP_STEPS = 140 * DAY  # history the live run loads before the first step it handles
MAX_CATCH_UP_STEPS = 30 * DAY
RESULTS = Path("team_backtest_results.json")
FIRST_STEP = 1711929600  # 2024-04-01, when most of these coins were listed on Delta India
TEST_FROM = 1767225600  # 2026-01-01: the bots were designed on data before this
Grid = List[List[Optional[float]]]  # [step][coin]


# ---------- data ----------
def load(symbols: List[str], first: int, last: int) -> Dict[str, Any]:
    """Close, funding and open interest for each coin at steps first, first+4h, ... last."""
    steps = list(range(first, last + 1, STEP))
    jobs = [(kind, s, t) for kind in ("", "FUNDING:", "OI:") for s in symbols for t in range(first - STEP, last, 1900 * STEP)]

    def fetch(job: Tuple[str, str, int]) -> List[Dict[str, Any]]:
        kind, symbol, start = job
        return lab.fetch_candles(kind + symbol, "4h", start, min(last, start + 1900 * STEP) - 1)

    found: Dict[Tuple[str, str], Dict[int, float]] = {}
    with ThreadPoolExecutor(6) as pool:
        for (kind, symbol, _), candles in zip(jobs, pool.map(fetch, jobs)):
            # A candle's close is known one step after its start
            found.setdefault((kind, symbol), {}).update({int(c["time"]) + STEP: float(c["close"]) for c in candles if c.get("close") is not None})
    out: Dict[str, Any] = {"steps": steps}
    for name, kind in (("price", ""), ("funding", "FUNDING:"), ("oi", "OI:")):
        columns = []
        for symbol in symbols:
            known, value, column = found[(kind, symbol)], None, []
            for t in steps:
                value = known.get(t, value)  # keep the last value over a gap
                column.append(value)
            columns.append(column)
        out[name] = [list(row) for row in zip(*columns)]
    if any(p is None for p in out["price"][-1]):
        raise ValueError("a coin has no price")
    return out


def get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DeltaAlgoBot-Lab/2.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def load_fear(days: int) -> Dict[str, int]:
    """Crypto Fear & Greed index (0 = extreme fear, 100 = extreme greed) by the day it was published."""
    rows = get_json(f"https://api.alternative.me/fng/?limit={days}")["data"]
    return {str(int(r["timestamp"]) // 86400): int(r["value"]) for r in rows}


def load_week() -> List[Dict[str, str]]:
    """This week's high-impact US events, only to show on the dashboard."""
    rows = get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json")
    return [{"name": str(r["title"])[:80], "at_utc": lab.iso(lab.parse_iso(r["date"]))} for r in rows if r.get("country") == "USD" and r.get("impact") == "High"]


# ---------- maths on one coin's series; None means not enough data ----------
def rolling(x: List[Optional[float]], n: int) -> Tuple[List[Optional[float]], List[Optional[float]]]:
    """Mean and standard deviation of the last n values, needing at least 80% of them."""
    means: List[Optional[float]] = []
    devs: List[Optional[float]] = []
    total = squares = 0.0
    count = 0
    for i, v in enumerate(x):
        if v is not None:
            total, squares, count = total + v, squares + v * v, count + 1
        if i >= n and x[i - n] is not None:
            old = x[i - n]
            total, squares, count = total - old, squares - old * old, count - 1
        if i >= n - 1 and count >= 0.8 * n:
            m = total / count
            means.append(m)
            devs.append(math.sqrt(max(squares / count - m * m, 1e-12)))
        else:
            means.append(None)
            devs.append(None)
    return means, devs


def zscore(x: List[Optional[float]], n: int) -> List[Optional[float]]:
    means, devs = rolling(x, n)
    return [None if v is None or m is None else (v - m) / max(d, 1e-9) for v, m, d in zip(x, means, devs)]


def change(x: List[Optional[float]], k: int) -> List[Optional[float]]:
    return [None if i < k or v is None or x[i - k] is None else v - x[i - k] for i, v in enumerate(x)]


def sign(v: float) -> float:
    return float((v > 0) - (v < 0))


def hour(t: int) -> int:
    return t // 3600 % 24


def once_a_day(x: List[float], steps: List[int]) -> List[float]:
    """Let a position change only at 00:00 UTC."""
    out = list(x)
    for i in range(1, len(out)):
        if hour(steps[i]) != 0:
            out[i] = out[i - 1]
    return out


# ---------- the specialists: each returns [step][coin] between -1 and +1 ----------
def event_times(cfg: Dict[str, Any], bot: str) -> List[int]:
    return [int(lab.parse_iso(e["at_utc"])) for e in cfg["events"] if e["bot"] == bot]


def specialists(cfg: Dict[str, Any], data: Dict[str, Any]) -> Tuple[Dict[str, List[List[float]]], List[List[float]]]:
    """Every bot's position at every step, and the size (fraction of capital) a full position gets."""
    steps, count = data["steps"], len(data["price"][0])
    price = [list(c) for c in zip(*data["price"])]
    funding = [list(c) for c in zip(*data["funding"])]
    oi = [list(c) for c in zip(*data["oi"])]
    size = len(steps)
    logs = [[None if p is None else math.log(p) for p in col] for col in price]
    moves = [change(col, 1) for col in logs]
    vols = [[None if d is None else d * math.sqrt(DAY * 365) for d in rolling(col, 30 * DAY)[1]] for col in moves]

    def momentum(c: int, days: int) -> List[Optional[float]]:
        """Move over the last `days`, in units of the coin's normal move over that time."""
        return [None if m is None or v is None else m / (v * math.sqrt(days / 365)) for m, v in zip(change(logs[c], days * DAY), vols[c])]

    bots: Dict[str, List[List[float]]] = {}

    trend = []
    for c in range(count):
        parts = list(zip(*[momentum(c, d) for d in (10, 30, 60)]))
        known = [[math.tanh(v) for v in row if v is not None] for row in parts]
        trend.append(once_a_day([sum(k) / len(k) if k else 0.0 for k in known], steps))
    bots["trend"] = trend

    breakout = []
    for p in price:
        held, col = 0.0, []
        for i in range(size):
            if i >= 20 * DAY and p[i - 20 * DAY] is not None:
                long, short = p[i - 20 * DAY : i], p[i - 10 * DAY : i]
                if (held > 0 and p[i] < min(short)) or (held < 0 and p[i] > max(short)):
                    held = 0.0
                if p[i] > max(long):
                    held = 1.0
                elif p[i] < min(long):
                    held = -1.0
            col.append(held)
        breakout.append(col)
    bots["breakout"] = breakout

    month = [momentum(c, 30) for c in range(count)]
    strength = [[0.0] * size for _ in range(count)]
    for i in range(size):
        ranked = sorted((month[c][i], c) for c in range(count) if month[c][i] is not None)
        if len(ranked) >= 8:
            for place, (_, c) in enumerate(ranked):
                strength[c][i] = 2 * place / (len(ranked) - 1) - 1
    bots["strength"] = [once_a_day(col, steps) for col in strength]

    crowd = []
    for col in funding:
        z = zscore(rolling(col, 3 * DAY)[0], 60 * DAY)
        crowd.append(once_a_day([-math.tanh(v) if v is not None and abs(v) > 1 else 0.0 for v in z], steps))
    bots["crowd"] = crowd

    money = []
    for c in range(count):
        value = [None if o is None or p is None or o <= 0 else math.log(o * p) for o, p in zip(oi[c], price[c])]
        money.append(once_a_day([sign(m) if v is not None and m is not None and v > 0.1 else 0.0 for v, m in zip(change(value, 3 * DAY), change(logs[c], 3 * DAY))], steps))
    bots["money"] = money

    bots["reversal"] = [[-math.tanh(v) if v is not None and abs(v) > 2 else 0.0 for v in zscore(col, 30 * DAY)] for col in moves]

    btc = [sign(v) if v is not None and abs(v) > 1 else 0.0 for v in momentum(0, 1)]
    bots["btc_lead"] = [[0.0] * size] + [list(btc) for _ in range(count - 1)]

    # Long for the day before each scheduled event, then a day in the direction of the first reaction
    for name in ("event", "cpi"):
        event = [[0.0] * size for _ in range(count)]
        for at in event_times(cfg, name):
            before = [i for i, t in enumerate(steps) if at - 24 * 3600 <= t < at]
            after = [i for i, t in enumerate(steps) if at + 3600 <= t < at + 25 * 3600]
            for c in range(count):
                for i in before:
                    event[c][i] = 1.0
                if after and after[0] > 0 and price[c][after[0] - 1] is not None:
                    reaction = sign(price[c][after[0]] - price[c][after[0] - 1])
                    for i in after:
                        event[c][i] = reaction
        bots[name] = event

    # Buy extreme fear, short extreme greed. Uses the value published a day earlier, so it is surely known
    fear = data.get("fear", {})
    index = [fear.get(str(t // 86400 - 1), 50) for t in steps]
    bots["fear"] = [[1.0 if v <= 25 else -1.0 if v >= 75 else 0.0 for v in index] for _ in range(count)]

    # Follow the headlines, per coin where it has its own, otherwise the market's. There is no past data for this
    headlines = data.get("news") or []
    crypto = []
    for t in steps:
        known = news.scores(headlines, t) if headlines else {}
        marks = [known.get(s, known.get("ALL", 0.0)) for s in cfg["symbols"]]
        crypto.append([max(-1.0, min(1.0, 2 * m)) if abs(m) >= 0.15 else 0.0 for m in marks])
    bots["news"] = [list(col) for col in zip(*crypto)]

    # Baseline: a coin flip per coin and day, the same whenever it is recomputed
    bots["random"] = [once_a_day([random.Random(t // 86400 * 100 + c).choice((-1.0, 1.0)) for t in steps], steps) for c in range(count)]

    sizes = []
    boost = 0.7 * math.sqrt(count)  # 16 coins move partly together, so together they need less each
    for i in range(size):
        live = max(1, sum(vols[c][i] is not None for c in range(count)))
        sizes.append([0.0 if vols[c][i] is None else cfg["target_vol"] / max(vols[c][i], 0.2) / live * boost for c in range(count)])
    for i in range(1, size):
        if hour(steps[i]) != 0:
            sizes[i] = sizes[i - 1]
    return {k: [list(row) for row in zip(*v)] for k, v in bots.items()}, sizes


# ---------- the Master ----------
def trust(record: Dict[str, Any], bots: List[str]) -> Dict[str, float]:
    """1.0 is an equal share. Slow on purpose: chasing recent winners lost money in the backtest."""
    out = {}
    years = record["count"] / DAY / 365
    for k in bots:
        mean = record["sum"][k] / record["count"]
        dev = math.sqrt(max(record["squares"][k] / record["count"] - mean * mean, 1e-12))
        sharpe = mean / dev * math.sqrt(DAY * 365)
        if sharpe * math.sqrt(years) <= -1:
            out[k] = 0.0  # muted: it loses, and by more than luck usually explains
        else:
            out[k] = min(2.0, max(0.25, 1 + sharpe * years / (years + 1)))
    return out


def new_state(names: List[str]) -> Dict[str, Any]:
    keys = names + ["master"]
    return {
        "market": MARKET, "at_utc": None, "trust": {k: 1.0 for k in names if k != "random"},
        "record": {"count": 0, "sum": {k: 0.0 for k in names}, "squares": {k: 0.0 for k in names}},
        "views": {}, "weights": {}, "due_cost": {k: 0.0 for k in keys}, "pnl_usd": {k: 0.0 for k in keys},
        "trades": {k: {"closed": 0, "won": 0, "open": {}} for k in keys},
    }


def count_trades(book: Dict[str, Any], symbols: List[str], old: List[float], new: List[float], moved: List[float], fee: float, cap: float) -> None:
    """A trade is one coin's position from opening until it is closed or turned around. "open" holds each open trade's PnL so far."""
    side = lambda w: (w > 0) - (w < 0)
    for c, s in enumerate(symbols):
        stays = side(old[c]) == side(new[c])
        if old[c]:
            pnl = book["open"].get(s, 0.0) + (moved[c] - fee * abs(new[c] - old[c] if stays else old[c])) * cap
            if stays:
                book["open"][s] = pnl
            else:
                book["open"].pop(s, None)
                book["closed"] += 1
                book["won"] += pnl > 0
        if new[c] and not stays:
            book["open"][s] = -fee * abs(new[c]) * cap


def advance(cfg: Dict[str, Any], state: Dict[str, Any], data: Dict[str, Any], bots: Dict[str, Any], sizes: Any, i: int, learn: bool = True) -> Dict[str, float]:
    """Move the state to step i: book what the old positions made, update trust, set new positions."""
    names, count = list(bots), len(sizes[i])
    now, before = data["price"][i], data["price"][i - 1] if i else data["price"][i]
    pays = i > 0 and hour(data["steps"][i]) % 8 == 0
    made: Dict[str, float] = {}
    moved = {k: [0.0] * count for k in names + ["master"]}  # what each coin made
    for k in names + ["master"]:
        held = state["weights"].get(k)
        gain = -state["due_cost"][k]
        if held:
            for c in range(count):
                if held[c] and before[c] is not None:
                    moved[k][c] = held[c] * (now[c] / before[c] - 1)
                    if pays:
                        moved[k][c] -= held[c] * (data["funding"][i][c] or 0.0) / 100
                    gain += moved[k][c]
        made[k] = gain
        state["pnl_usd"][k] += gain * cfg["capital_usd"]
    if learn:
        record = state["record"]
        record["count"] += 1
        for k in names:
            record["sum"][k] += made[k]
            record["squares"][k] += made[k] ** 2
        if hour(data["steps"][i]) == 0 and record["count"] > 30 * DAY:
            state["trust"] = trust(record, list(state["trust"]))

    views = {k: bots[k][i] for k in names}
    team = list(state["trust"])
    wish = [sum(state["trust"][k] * views[k][c] for k in team) / len(team) for c in range(count)]
    old = state["views"].get("master") or [0.0] * count
    # Skip small changes, which would only cost fees
    views["master"] = [w if abs(w - o) > cfg["min_change"] else o for w, o in zip(wish, old)]
    fee = (cfg["taker_fee_pct"] * (1 + cfg["gst_pct"] / 100) + cfg["slippage_pct"]) / 100
    for k, view in views.items():
        weights = [v * s for v, s in zip(view, sizes[i])]
        previous = state["weights"].get(k) or [0.0] * count
        state["due_cost"][k] = fee * sum(abs(a - b) for a, b in zip(weights, previous))
        count_trades(state["trades"][k], cfg["symbols"], previous, weights, moved[k], fee, cfg["capital_usd"])
        state["weights"][k] = weights
    state["views"] = views
    state["at_utc"] = lab.iso(data["steps"][i])
    return made


# ---------- live paper run ----------
def tidy(values: List[float]) -> List[float]:
    return [round(v, 5) for v in values]


def run(cfg_all: Dict[str, Any], positions: List[Dict[str, Any]], now: float, headlines: Any = ()) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Handle every four-hour step since the last run. Returns ([state], new rows)."""
    cfg = cfg_all["team"]
    saved = next((p for p in positions if p.get("market") == MARKET), None)
    if saved and set(saved["record"]["sum"]) != set(cfg["bots"]):
        saved = None  # a bot was added or removed: start again from the new backtest record
    # The candle data needs a moment after the close
    last = int((now - 60) // STEP * STEP)
    if saved and lab.parse_iso(saved["at_utc"]) >= last:
        return [saved], []
    if saved:
        state = json.loads(json.dumps(saved))
        state.setdefault("trades", new_state(list(cfg["bots"]))["trades"])
        first = max(int(lab.parse_iso(saved["at_utc"])) + STEP, last - MAX_CATCH_UP_STEPS * STEP)
    else:
        state = new_state(list(cfg["bots"]))
        seed = lab.load_json(RESULTS, {})
        state["record"], state["trust"] = seed["record"], seed["trust"]
        state["started_utc"] = lab.iso(last)
        first = last
    data = load(cfg["symbols"], first - WARMUP_STEPS * STEP, last)
    # These two sites are extras: without them the last known values are used
    data["fear"] = dict(state.get("fear") or {})
    data["news"] = list(headlines)
    try:
        data["fear"].update(load_fear(40))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Fear & Greed index not loaded: {type(exc).__name__}")
    try:
        state["week"] = load_week()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Event calendar not loaded: {type(exc).__name__}")
    state["fear"] = dict(sorted(data["fear"].items())[-40:])
    bots, sizes = specialists(cfg, data)
    rows = []
    for i in range(WARMUP_STEPS, len(data["steps"])):
        advance(cfg, state, data, bots, sizes, i, learn=saved is not None)
        rows.append({
            "ts_utc": state["at_utc"], "track": cfg_all["track"], "market": MARKET, "timeframe": "4h", "status": "TEAM",
            "pnl_usd": {k: round(v, 2) for k, v in state["pnl_usd"].items()},
            "trust": {k: round(v, 3) for k, v in state["trust"].items()},
            "holdings": {s: round(w, 4) for s, w in zip(cfg["symbols"], state["weights"]["master"]) if abs(w) >= 0.00005},
            "live_orders_enabled": False,
        })
    state["prices"] = dict(zip(cfg["symbols"], data["price"][-1]))
    state["views"] = {k: tidy(v) for k, v in state["views"].items()}
    state["weights"] = {k: tidy(v) for k, v in state["weights"].items()}
    for book in state["trades"].values():
        book["open"] = {s: round(v, 4) for s, v in book["open"].items()}
    return [state], rows


# ---------- backtest ----------
def score(per_day: List[float]) -> Dict[str, float]:
    mean = sum(per_day) / len(per_day)
    dev = math.sqrt(sum((x - mean) ** 2 for x in per_day) / len(per_day)) or 1e-12
    total = peak = drop = 0.0
    for x in per_day:
        total += x
        peak = max(peak, total)
        drop = max(drop, peak - total)
    yearly, margin = mean * 365 * 100, 1.96 * dev / math.sqrt(len(per_day)) * 365 * 100
    return {"days": len(per_day), "per_year_pct": round(yearly, 1), "low": round(yearly - margin, 1), "high": round(yearly + margin, 1),
            "sharpe": round(mean / dev * math.sqrt(365), 2), "worst_drop_pct": round(drop * 100, 1)}


def replay(cfg: Dict[str, Any], data: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, float]]]:
    bots, sizes = specialists(cfg, data)
    state = new_state(list(cfg["bots"]))
    return state, [advance(cfg, state, data, bots, sizes, i) for i in range(len(data["steps"]))]


def main() -> None:
    cfg = lab.load_json(Path("paper_lab_config.json"), {})["team"]
    data = load(cfg["symbols"], FIRST_STEP, int((time.time() - 60) // STEP * STEP))
    data["fear"] = load_fear(0)
    state, made = replay(cfg, data)
    begin = FIRST_STEP + 60 * 86400
    results: Dict[str, Any] = {"from_utc": lab.iso(begin), "test_from_utc": lab.iso(TEST_FROM), "to_utc": state["at_utc"], "bots": {}}
    for k in list(cfg["bots"]) + ["master"]:
        days: Dict[int, float] = {}
        for t, m in zip(data["steps"], made):
            if t >= begin:
                # What was made over the step ending at t belongs to the day the step started in
                days[(t - STEP) // 86400 * 86400] = days.get((t - STEP) // 86400 * 86400, 0.0) + m[k]
        results["bots"][k] = {
            "design": score([v for d, v in days.items() if d < TEST_FROM]),
            "unseen": score([v for d, v in days.items() if d >= TEST_FROM]),
        }
        if k == "master":
            total, curve = 0.0, []
            for n, (d, v) in enumerate(sorted(days.items())):
                total += v
                if n % 7 == 0:
                    curve.append([d, round(total * 100, 2)])
            results["master_curve_pct"] = curve
    results["record"], results["trust"] = state["record"], {k: round(v, 4) for k, v in state["trust"].items()}
    lab.save_json(RESULTS, results)
    for k, r in results["bots"].items():
        print(f"{k:10} trust {results['trust'].get(k, '-')!s:7} design {r['design']}  unseen {r['unseen']}")


if __name__ == "__main__":
    main()
