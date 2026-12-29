"""Pro trader bot: takes a trade only when several independent reasons agree, and manages risk first.

Checked at every hourly close on 16 coins. A long needs all of these (a short is the mirror image):
  1. Trend: the coin is in an up trend, and Bitcoin is not in a down trend.
  2. Level: price breaks yesterday's high, or tests yesterday's high/low or the 7-day average price and holds.
  3. Participation: volume well above normal, and/or open interest growing (`confirm` in the config).
  4. Nothing against it: funding is not extreme, no big US event is about to be published, and the stop
     is far enough away for the trade to be worth its costs.
The stop follows the coin's own volatility. Every trade risks the same share of the account.
At -10% on the day no new trades open; at -15% everything is closed. Days run from 00:00 UTC (05:30 IST).

`python3 pro_bot.py` backtests into pro_backtest_results.json.
Paper trading only: nothing here can place an order.
"""
import json
import math
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import futures_lab
import run_fast_paper_lab as lab

MARKET = "pro"
HOUR = 3600
WARMUP = 240  # hours of history before the first hour that is handled
MAX_CATCH_UP = 10 * 24  # hours
RESULTS = Path("pro_backtest_results.json")
FIRST = 1711929600  # 2024-04-01
TEST_FROM = 1767225600  # 2026-01-01: the rules were chosen on data before this
Coin = Dict[str, List[Optional[float]]]


# ---------- data ----------
def load(symbols: List[str], first: int, last: int) -> Dict[str, Any]:
    """Hourly candles, open interest and funding on one time grid. hours[i] is the start of candle i; the last one starts at `last`."""
    hours = list(range(first, last + 1, HOUR))
    jobs = [(kind, s, t) for kind in ("", "OI:", "FUNDING:") for s in symbols for t in range(first, last + 1, 1900 * HOUR)]

    def fetch(job: Tuple[str, str, int]) -> List[Dict[str, Any]]:
        kind, symbol, start = job
        for wait in (1, 4, None):
            try:
                return lab.fetch_candles(kind + symbol, "1h", start, min(last, start + 1899 * HOUR))
            except OSError:
                if wait is None:
                    raise
                time.sleep(wait)
        return []

    found: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]] = {}
    with ThreadPoolExecutor(6) as pool:
        for (kind, symbol, _), candles in zip(jobs, pool.map(fetch, jobs)):
            found.setdefault((kind, symbol), {}).update({int(c["time"]): c for c in candles if c.get("close") is not None})
    coins: Dict[str, Coin] = {}
    for s in symbols:
        coin: Coin = {k: [] for k in ("open", "high", "low", "close", "volume", "oi", "funding")}
        close = oi = rate = None
        for t in hours:
            c = found[("", s)].get(t)
            if c:
                close = float(c["close"])
                bar = [float(c["open"]), float(c["high"]), float(c["low"]), close, float(c.get("volume") or 0)]
            else:
                bar = [close, close, close, close, 0.0]  # an hour without trades
            oi = float(found[("OI:", s)][t]["close"]) if t in found[("OI:", s)] else oi
            rate = float(found[("FUNDING:", s)][t]["close"]) if t in found[("FUNDING:", s)] else rate
            for k, v in zip(coin, bar + [oi, rate]):
                coin[k].append(v)
        coins[s] = coin
    if any(c["close"][-1] is None for c in coins.values()):
        raise ValueError("a coin has no price")
    return {"hours": hours, "coins": coins}


def average(x: List[float], n: int) -> List[Optional[float]]:
    """Mean of the last n values. Each window is summed on its own, so live and backtest numbers are identical."""
    return [None if i < n - 1 else math.fsum(x[i - n + 1 : i + 1]) / n for i in range(len(x))]


def features(data: Dict[str, Any]) -> Dict[str, Dict[str, List[Any]]]:
    """What the bot sees on each coin at every hourly close."""
    hours, out = data["hours"], {}
    for s, c in data["coins"].items():
        begin = next((i for i, v in enumerate(c["close"]) if v is not None), len(hours))
        n = len(hours) - begin
        o, h, l, p, v = ([float(x) for x in c[k][begin:]] for k in ("open", "high", "low", "close", "volume"))
        ranges = [h[0] - l[0]] + [max(h[i], p[i - 1]) - min(l[i], p[i - 1]) for i in range(1, n)] if n else []
        fast, slow, atr, usual = average(p, 50), average(p, 200), average(ranges, 48), average(v, 168)
        value = average([(h[i] + l[i] + p[i]) / 3 * v[i] for i in range(n)], 168)
        # Yesterday's high and low, known from 00:00 UTC on
        days: Dict[int, List[float]] = {}
        for i in range(n):
            d = days.setdefault(hours[begin + i] // 86400, [h[i], l[i], 0])
            d[0], d[1], d[2] = max(d[0], h[i]), min(d[1], l[i]), d[2] + 1
        rows: Dict[str, List[Any]] = {k: [None] * len(hours) for k in ("trend", "break", "hold", "volx", "oi24", "atr")}
        for i in range(WARMUP - 1, n):
            j = begin + i
            up = p[i] > slow[i] and fast[i] > slow[i]
            down = p[i] < slow[i] and fast[i] < slow[i]
            rows["trend"][j] = 1 if up else -1 if down else 0
            rows["atr"][j] = atr[i] / p[i] * 100
            rows["volx"][j] = v[i] / usual[i - 1] if usual[i - 1] else 0.0
            was, now = c["oi"][j - 24], c["oi"][j]
            rows["oi24"][j] = (now / was - 1) * 100 if was and now else None
            day = days.get(hours[j] // 86400 - 1)
            if not day or day[2] < 20:
                continue
            rows["break"][j] = 1 if p[i] > day[0] >= p[i - 1] else -1 if p[i] < day[1] <= p[i - 1] else 0
            levels = [day[0], day[1]] + ([value[i - 1] / usual[i - 1]] if usual[i - 1] else [])
            rows["hold"][j] = (1 if p[i] > o[i] and any(l[i] <= x < p[i] and p[i - 1] > x for x in levels) else
                               -1 if p[i] < o[i] and any(h[i] >= x > p[i] and p[i - 1] < x for x in levels) else 0)
        out[s] = rows
    return out


# ---------- decisions ----------
def signal(cfg: Dict[str, Any], see: Dict[str, Dict[str, List[Any]]], data: Dict[str, Any], s: str, i: int) -> Tuple[int, Optional[str], str]:
    """(+1 long, -1 short or 0, setup, why not). Every reason must agree."""
    f = see[s]
    side, setup = 0, None
    for name in cfg["setups"]:
        if not side and f[name][i]:
            side, setup = f[name][i], name
    if not side:
        return 0, None, "NO_LEVEL"
    if f["trend"][i] != side or see["BTCUSD"]["trend"][i] == -side:
        return 0, setup, "TREND"
    loud, growing = f["volx"][i] >= cfg["volume_min"], (f["oi24"][i] or 0) >= cfg["oi_min_pct"]
    if not {"none": True, "volume": loud, "oi": growing, "either": loud or growing, "both": loud and growing}[cfg["confirm"]]:
        return 0, setup, "NO_CONFIRM"
    if side * (data["coins"][s]["funding"][i] or 0) > cfg["funding_max_pct"]:
        return 0, setup, "CROWDED"
    if not cfg["stop_min_pct"] <= f["atr"][i] * cfg["stop_atr"] <= cfg["stop_max_pct"]:
        return 0, setup, "STOP_SIZE"
    return side, setup, ""


def new_state(cfg: Dict[str, Any], at: int) -> Dict[str, Any]:
    return {"equity": cfg["capital_usd"], "open": [], "day": at // 86400, "day_start": cfg["capital_usd"], "halt": ""}


def gain(t: Dict[str, Any], price: float) -> float:
    return t["d"] * (price / t["e"] - 1) * t["usd"]


def finish(cfg: Dict[str, Any], state: Dict[str, Any], t: Dict[str, Any], price: float, reason: str, at: int) -> Dict[str, Any]:
    """Close a trade at `price` and book it."""
    out = price * (1 - t["d"] * cfg["spread_pct"][t["s"]] / 200)
    fee = cfg["fee_pct"] / 100 * t["usd"] * out / t["e"]
    made = gain(t, out) - fee
    state["equity"] += made
    total = made - t["fee"] - t["fund"]
    return {**{k: t[k] for k in ("s", "d", "e", "t", "setup", "usd", "risk", "sl0", "f")}, "exit": out, "at": at, "r": reason, "pnl_usd": total, "r_multiple": total / t["risk"], "costs_usd": fee + t["fee"], "funding_usd": t["fund"]}


def step(cfg: Dict[str, Any], data: Dict[str, Any], see: Dict[str, Any], state: Dict[str, Any], i: int, picks: Any = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    """Handle candle i. Returns (closed trades, opened trades, why each signal was skipped)."""
    start = data["hours"][i]
    end, coins = start + HOUR, data["coins"]
    if start // 86400 != state["day"]:
        # The day's limits count from the account value at the day's start, open trades included
        state["day"], state["halt"] = start // 86400, ""
        state["day_start"] = state["equity"] + sum(gain(t, coins[t["s"]]["close"][i - 1]) for t in state["open"])
    done, kept = [], []
    for t in state["open"]:
        c, d = coins[t["s"]], t["d"]
        o, h, l, p = (c[k][i] for k in ("open", "high", "low", "close"))
        worst, best = (l, h) if d > 0 else (h, l)
        goal = t.get("tp")
        # If both stop and target were touched in one hour, assume the stop came first
        if d * (worst - t["sl"]) <= 0:
            price = min(o, t["sl"]) if d > 0 else max(o, t["sl"])
            done.append(finish(cfg, state, t, price, "TRAIL" if t["sl"] != t["sl0"] else "SL", end))
            continue
        if goal and d * (best - goal) >= 0:
            done.append(finish(cfg, state, t, goal, "TP", end))
            continue
        if end % futures_lab.FUNDING_SECONDS == 0:
            paid = d * (c["funding"][i] or 0) / 100 * t["usd"] * p / t["e"]
            t["fund"] += paid
            state["equity"] -= paid
        if end - t["t"] >= cfg["max_hold_hours"] * HOUR:
            done.append(finish(cfg, state, t, p, "TIME_STOP", end))
            continue
        if cfg["exit"] == "trail":
            gap = abs(t["e"] - t["sl0"])
            if d * (p - t["e"]) >= gap:
                t["sl"] = max(t["sl"], p - gap) if d > 0 else min(t["sl"], p + gap)
        kept.append(t)
    state["open"] = kept

    def worth() -> float:
        return state["equity"] + sum(gain(t, coins[t["s"]]["close"][i]) for t in state["open"])

    now = worth()
    if now <= state["day_start"] * (1 - cfg["day_close_pct"] / 100) and state["halt"] != "closed":
        done += [finish(cfg, state, t, coins[t["s"]]["close"][i], "DAY_LIMIT", end) for t in state["open"]]
        state["open"], state["halt"] = [], "closed"
    elif now <= state["day_start"] * (1 - cfg["day_stop_pct"] / 100) and not state["halt"]:
        state["halt"] = "no new trades"
    opened: List[Dict[str, Any]] = []
    skipped: Dict[str, str] = {}
    found = []
    quiet = any(0 <= e - end <= cfg["event_hours"] * HOUR for e in cfg["event_times"])
    for s in (picks or {}).get(i, []) if picks is not None else coins:
        side, setup, why = (s[1], "random", "") if picks is not None else signal(cfg, see, data, s, i)
        s = s[0] if picks is not None else s
        if see[s]["atr"][i] is None:
            continue
        if side:
            found.append((-(see[s]["volx"][i] or 0), s, side, setup))
        elif why != "NO_LEVEL":
            skipped[s] = why
    # The busiest coins first, as slots are limited
    for _, s, side, setup in sorted(found):
        if state["halt"]:
            skipped[s] = "DAY_LIMIT"
        elif quiet:
            skipped[s] = "EVENT"
        elif any(t["s"] == s for t in state["open"]):
            skipped[s] = "POSITION_OPEN"
        elif len(state["open"]) >= cfg["max_open"] or sum(t["d"] == side for t in state["open"]) >= cfg["max_same_side"]:
            skipped[s] = "FULL"
        else:
            price, now = coins[s]["close"][i], worth()
            entry = price * (1 + side * cfg["spread_pct"][s] / 200)
            distance = min(max(see[s]["atr"][i] * cfg["stop_atr"], cfg["stop_min_pct"]), cfg["stop_max_pct"]) / 100
            risk = cfg["risk_pct"] / 100 * now
            # If every stop were hit now, the day must still end above its limit
            at_risk = sum(max(0.0, -gain(t, t["sl"]) + gain(t, coins[t["s"]]["close"][i])) for t in state["open"])
            if now - at_risk - risk * 1.1 < state["day_start"] * (1 - cfg["day_close_pct"] / 100):
                skipped[s] = "RISK_ROOM"
                continue
            size = risk / distance
            stop = entry * (1 - side * distance)
            t = {"s": s, "d": side, "e": entry, "t": end, "setup": setup, "usd": size, "risk": risk, "sl0": stop, "sl": stop, "fee": cfg["fee_pct"] / 100 * size, "fund": 0.0,
                 "f": {"atr": round(see[s]["atr"][i], 3), "volx": round(see[s]["volx"][i], 2), "oi24": None if see[s]["oi24"][i] is None else round(see[s]["oi24"][i], 2), "funding": coins[s]["funding"][i], "btc": see["BTCUSD"]["trend"][i]}}
            if cfg["exit"] != "trail":
                t["tp"] = entry * (1 + side * distance * float(cfg["exit"]))
            state["equity"] -= t["fee"]
            state["open"].append(t)
            opened.append(t)
    state["worth"] = worth()
    return done, opened, skipped


def settings(cfg_all: Dict[str, Any], **change: Any) -> Dict[str, Any]:
    cfg = {**cfg_all["pro"], **change}
    cfg["fee_pct"] = futures_lab.fee_rate(cfg_all)
    cfg["spread_pct"] = {s: c["spread_pct"] for s, c in cfg_all["scout"]["symbols"].items()}
    cfg["event_times"] = [int(lab.parse_iso(e["at_utc"])) for e in cfg_all["team"]["events"]]
    return cfg


# ---------- live paper run ----------
def run(cfg_all: Dict[str, Any], positions: List[Dict[str, Any]], now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """Handle every hour since the last run. Returns ([state], rows for closed trades, log line)."""
    cfg = settings(cfg_all)
    saved = next((p for p in positions if p.get("market") == MARKET), None)
    last = int((now - 60) // HOUR * HOUR) - HOUR  # start of the newest closed candle
    first = max(saved["next_hour"], last - MAX_CATCH_UP * HOUR) if saved else last
    if first > last:
        return [saved], [], ""
    state = json.loads(json.dumps(saved)) if saved else {"market": MARKET, "started_utc": lab.iso(last + HOUR), "checks": [], "wins": 0, "trades": 0, "curve": [], **new_state(cfg, last)}
    data = load(list(cfg_all["scout"]["symbols"]), first - (WARMUP + 24) * HOUR, last)
    see = features(data)
    rows, count = [], 0
    for i in range(WARMUP + 24, len(data["hours"])):
        done, opened, skipped = step(cfg, data, see, state, i)
        count += len(opened)
        at = data["hours"][i] + HOUR
        for t in done:
            state["trades"] += 1
            state["wins"] += t["pnl_usd"] > 0
            rows.append({"ts_utc": lab.iso(at), "track": cfg_all["track"], "market": MARKET, "timeframe": "1h", "status": "DONE", "symbol": t["s"], "side": "LONG" if t["d"] > 0 else "SHORT", "setup": t["setup"],
                         "entry_ts_utc": lab.iso(t["t"]), "entry_price": float(f"{t['e']:.7g}"), "exit_price": float(f"{t['exit']:.7g}"), "stop_price": float(f"{t['sl0']:.7g}"), "exit_reason": t["r"], "size_usd": round(t["usd"], 2), "risk_usd": round(t["risk"], 2),
                         "pnl_usd": round(t["pnl_usd"], 2), "r_multiple": round(t["r_multiple"], 2), "costs_usd": round(t["costs_usd"], 2), "funding_usd": round(t["funding_usd"], 2), "entry_context": t["f"], "live_orders_enabled": False})
        state["checks"] = [{"at": at, "s": s, "why": why} for s, why in skipped.items()] + [{"at": at, "s": t["s"], "why": "LONG" if t["d"] > 0 else "SHORT"} for t in opened] + state["checks"]
        if at % 86400 == 0 or not state["curve"]:
            state["curve"].append([at, round(state["worth"], 2)])
    state["checks"], state["curve"] = state["checks"][:40], state["curve"][-400:]
    state["next_hour"], state["at_utc"] = last + HOUR, lab.iso(last + HOUR)
    state["trends"] = {s: see[s]["trend"][-1] for s in see}
    return [state], rows, f"PRO | opened={count} | closed={len(rows)} | open={len(state['open'])} | worth=${state['worth']:.2f}"


# ---------- backtest ----------
def replay(cfg: Dict[str, Any], data: Dict[str, Any], see: Dict[str, Any], first: int, last: int, picks: Any = None) -> Dict[str, Any]:
    """Trade hours first..last from a fresh account."""
    hours = data["hours"]
    a, b = (first - hours[0]) // HOUR, (last - hours[0]) // HOUR
    state, trades, worth, start = new_state(cfg, hours[a]), [], {}, cfg["capital_usd"]
    for i in range(a, b + 1):
        done, _, _ = step(cfg, data, see, state, i, picks)
        trades += done
        worth[hours[i] // 86400] = state["worth"]
    days, before, peak, drop, returns = sorted(worth), start, start, 0.0, []
    for d in days:
        returns.append(worth[d] / before - 1)
        before, peak = worth[d], max(peak, worth[d])
        drop = max(drop, 1 - worth[d] / peak)
    mean = sum(returns) / len(returns)
    dev = math.sqrt(sum((x - mean) ** 2 for x in returns) / len(returns)) or 1e-12
    margin = 1.96 * dev / math.sqrt(len(returns))
    n = len(trades)
    return {"trades": n, "win_rate": round(sum(t["pnl_usd"] > 0 for t in trades) / n * 100, 1) if n else None, "avg_r": round(sum(t["r_multiple"] for t in trades) / n, 3) if n else None,
            "per_day_pct": round(mean * 100, 3), "low": round((mean - margin) * 100, 3), "high": round((mean + margin) * 100, 3), "sharpe": round(mean / dev * math.sqrt(365), 2),
            "total_pct": round((before / start - 1) * 100, 1), "worst_drop_pct": round(drop * 100, 1), "worst_day_pct": round(min(returns) * 100, 1),
            "days": len(days), "list": trades, "curve": [[d * 86400, round(worth[d] / start * 100 - 100, 2)] for d in days[::7]]}


def coin_flips(cfg: Dict[str, Any], see: Dict[str, Any], data: Dict[str, Any], first: int, last: int, per_day: float, seed: int) -> Dict[int, List[Tuple[str, int]]]:
    """Random entries at a given rate, to show what the exits and costs do on their own."""
    dice, names = random.Random(seed), list(see)
    a, b = (first - data["hours"][0]) // HOUR, (last - data["hours"][0]) // HOUR
    return {i: [(dice.choice(names), dice.choice([-1, 1]))] for i in range(a, b + 1) if dice.random() < per_day / 24}


def main() -> None:
    cfg_all = lab.load_json(Path("paper_lab_config.json"), {})
    last = int((time.time() - 60) // HOUR * HOUR) - HOUR
    data = load(list(cfg_all["scout"]["symbols"]), FIRST, last)
    see, cfg = features(data), settings(cfg_all)
    out: Dict[str, Any] = {"from_utc": lab.iso(FIRST + 30 * 86400), "test_from_utc": lab.iso(TEST_FROM), "to_utc": lab.iso(last + HOUR)}
    for name, a, b in (("design", FIRST + 30 * 86400, TEST_FROM - HOUR), ("unseen", TEST_FROM, last)):
        got = replay(cfg, data, see, a, b)
        reasons: Dict[str, int] = {}
        for t in got.pop("list"):
            reasons[t["r"]] = reasons.get(t["r"], 0) + 1
        flips = [replay(cfg, data, see, a, b, coin_flips(cfg, see, data, a, b, got["trades"] / got["days"], seed)) for seed in range(5)]
        out[name] = {**got, "exits": reasons, "random_avg_r": round(sum(f["avg_r"] for f in flips) / 5, 3)}
        print(name, {k: v for k, v in out[name].items() if k != "curve"})
    lab.save_json(RESULTS, out)


if __name__ == "__main__":
    main()
