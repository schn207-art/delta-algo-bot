"""28-day momentum bot: once a week, long the coins that rose over 28 days and short the ones that fell.

Every Monday at 00:00 UTC (05:30 IST) it looks at 16 coins. Coins that swing more get a smaller position, and all
positions together never exceed the account at that moment, so there is no extra leverage. In between, a coin is
closed only if the price moves `stop_pct` against it, counted from the last weekly change. It then waits for the
next Monday. The stop is for emergencies: in tests, tighter stops earned less.

Chosen on 1 Jan 2027 from seven ideas whose rules were fixed before testing. It just missed the pass mark, so it
is not proven.

`python3 momentum_bot.py` backtests into momentum_backtest_results.json.
Paper trading only: nothing here can place an order.
"""
import json
import math
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import futures_lab
import pro_bot
import run_fast_paper_lab as lab

MARKET = "momentum"
HOUR = 3600
DAY = 86400
WARMUP = 31 * 24  # hours of history a weekly decision needs
MAX_CATCH_UP = 10 * 24  # hours
RESULTS = Path("momentum_backtest_results.json")
FIRST = 1711929600  # 2024-04-01


# ---------- decisions ----------
def is_weekly_change(at: int) -> bool:
    """Monday 00:00 UTC."""
    return at % DAY == 0 and (at // DAY + 3) % 7 == 0


def targets(cfg: Dict[str, Any], data: Dict[str, Any], i: int, sides: Any = None) -> Dict[str, Dict[str, float]]:
    """{coin: side, share of the account, 28-day change, volatility}, from closes up to candle i."""
    out = {}
    coins = data["coins"]
    for s, c in coins.items():
        need = max(cfg["lookback_days"], cfg["vol_days"]) * 24
        if i < need or c["close"][i - need] is None:
            continue
        closes = [float(c["close"][i - 24 * k]) for k in range(cfg["vol_days"], -1, -1)]
        moves = [math.log(b / a) for a, b in zip(closes, closes[1:])]
        vol = math.sqrt(math.fsum(m * m for m in moves) / len(moves) * 365)
        change = closes[-1] / float(c["close"][i - 24 * cfg["lookback_days"]]) - 1
        side = sides(s) if sides else (change > 0) - (change < 0)
        out[s] = {"d": side, "share": min(cfg["target_vol"] / max(vol, 0.05), 1.0) / len(coins), "change": change * 100, "vol": vol * 100}
    return out


# ---------- one hour ----------
def new_state(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {"worth": cfg["capital_usd"], "open": [], "stopped": []}


def trade(cfg: Dict[str, Any], state: Dict[str, Any], t: Dict[str, Any], change: float, price: float) -> None:
    """Buy (+) or sell (-) `change` coins at `price`, already including the spread, and book the fee."""
    fee = abs(change) * price * cfg["fee_pct"] / 100
    t["q"] += change
    t["costs"] += fee
    t["made"] -= fee
    state["worth"] -= fee


def mark(state: Dict[str, Any], t: Dict[str, Any], price: float) -> None:
    gain = t["q"] * (price - t["p"])
    t["p"] = price
    t["made"] += gain
    state["worth"] += gain


def finish(cfg: Dict[str, Any], state: Dict[str, Any], t: Dict[str, Any], price: float, reason: str, at: int) -> Dict[str, Any]:
    out = price * (1 - t["d"] * cfg["spread_pct"][t["s"]] / 200)
    mark(state, t, out)
    trade(cfg, state, t, -t["q"], out)
    return {**t, "exit": out, "at": at, "r": reason}


def step(cfg: Dict[str, Any], data: Dict[str, Any], state: Dict[str, Any], i: int, sides: Any = None) -> Tuple[List[Dict[str, Any]], int]:
    """Handle candle i. Returns (closed trades, number opened)."""
    end, coins = data["hours"][i] + HOUR, data["coins"]
    done, kept, opened = [], [], 0
    for t in state["open"]:
        c, d = coins[t["s"]], t["d"]
        o, h, l, p = (c[k][i] for k in ("open", "high", "low", "close"))
        if d * ((l if d > 0 else h) - t["sl"]) <= 0:
            price = min(o, t["sl"]) if d > 0 else max(o, t["sl"])
            done.append(finish(cfg, state, t, price * (1 - d * cfg["stop_slip_pct"] / 100), "SL", end))
            state["stopped"].append(t["s"])
            continue
        mark(state, t, p)
        if end % futures_lab.FUNDING_SECONDS == 0:
            paid = t["q"] * p * (c["funding"][i] or 0) / 100
            t["fund"] += paid
            t["made"] -= paid
            state["worth"] -= paid
        kept.append(t)
    state["open"] = kept
    if not is_weekly_change(end):
        return done, opened
    # Weekly change: close what turned around, then bring every coin to its new size
    worth, state["stopped"] = state["worth"], []
    want = targets(cfg, data, i, sides)
    kept = []
    for t in state["open"]:
        if t["s"] in want and want[t["s"]]["d"] != t["d"]:
            done.append(finish(cfg, state, t, coins[t["s"]]["close"][i], "TURNED", end))
        else:
            kept.append(t)
    state["open"] = kept
    held = {t["s"]: t for t in kept}
    for s, w in want.items():
        if not w["d"]:
            continue
        price, t = coins[s]["close"][i], held.get(s)
        goal = w["d"] * w["share"] * worth / price
        if not t:
            t = {"s": s, "d": w["d"], "t": end, "e": price * (1 + w["d"] * cfg["spread_pct"][s] / 200), "q": 0.0, "p": price, "made": 0.0, "costs": 0.0, "fund": 0.0}
            state["open"].append(t)
            opened += 1
        change = goal - t["q"]
        paid = price * (1 + (1 if change > 0 else -1) * cfg["spread_pct"][s] / 200)
        if t["q"] and change * t["d"] > 0:
            t["e"] = (t["e"] * abs(t["q"]) + paid * abs(change)) / abs(goal)  # average entry after adding
        slip = abs(change) * abs(paid - price)
        t["made"] -= slip
        state["worth"] -= slip
        trade(cfg, state, t, change, paid)
        t["sl"] = price * (1 - t["d"] * cfg["stop_pct"] / 100)
        t["change"], t["vol"], t["usd"] = round(w["change"], 2), round(w["vol"], 1), abs(goal) * price
    return done, opened


def settings(cfg_all: Dict[str, Any], **change: Any) -> Dict[str, Any]:
    cfg = {**cfg_all["momentum"], **change}
    cfg["fee_pct"] = futures_lab.fee_rate(cfg_all)
    cfg["spread_pct"] = {s: c["spread_pct"] for s, c in cfg_all["scout"]["symbols"].items()}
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
    state = json.loads(json.dumps(saved)) if saved else {"market": MARKET, "started_utc": lab.iso(last + HOUR), "wins": 0, "trades": 0, "curve": [], **new_state(cfg)}
    data = pro_bot.load(list(cfg_all["scout"]["symbols"]), first - WARMUP * HOUR, last)
    rows, count = [], 0
    for i in range(WARMUP, len(data["hours"])):
        done, opened = step(cfg, data, state, i)
        count += opened
        at = data["hours"][i] + HOUR
        for t in done:
            state["trades"] += 1
            state["wins"] += t["made"] > 0
            rows.append({"ts_utc": lab.iso(at), "track": cfg_all["track"], "market": MARKET, "timeframe": "1w", "status": "DONE", "symbol": t["s"], "side": "LONG" if t["d"] > 0 else "SHORT",
                         "entry_ts_utc": lab.iso(t["t"]), "entry_price": float(f"{t['e']:.7g}"), "exit_price": float(f"{t['exit']:.7g}"), "exit_reason": t["r"], "size_usd": round(t["usd"], 2),
                         "pnl_usd": round(t["made"], 2), "costs_usd": round(t["costs"], 2), "funding_usd": round(t["fund"], 2), "live_orders_enabled": False})
        if at % DAY == 0 or not state["curve"]:
            state["curve"].append([at, round(state["worth"], 2)])
    state["curve"] = state["curve"][-800:]
    state["next_hour"], state["at_utc"] = last + HOUR, lab.iso(last + HOUR)
    at = last + 2 * HOUR
    while not is_weekly_change(at):
        at += HOUR
    state["next_change"] = at
    # What it would do if the weekly change were now
    state["view"] = {s: {"d": w["d"], "change": round(w["change"], 2), "share": round(w["share"] * 100, 2)} for s, w in targets(cfg, data, len(data["hours"]) - 1).items()}
    return [state], rows, f"MOMENTUM | opened={count} | closed={len(rows)} | open={len(state['open'])} | worth=${state['worth']:.2f}"


# ---------- backtest ----------
def replay(cfg: Dict[str, Any], data: Dict[str, Any], first: int, last: int, sides: Any = None) -> Dict[str, Any]:
    """Trade hours first..last from a fresh account."""
    hours = data["hours"]
    a, b = (first - hours[0]) // HOUR, (last - hours[0]) // HOUR
    state, trades, worth = new_state(cfg), [], {}
    for i in range(a, b + 1):
        trades += step(cfg, data, state, i, sides)[0]
        worth[hours[i] // DAY] = state["worth"]
    days, before, peak, drop, returns = sorted(worth), cfg["capital_usd"], cfg["capital_usd"], 0.0, []
    for d in days:
        returns.append(worth[d] / before - 1)
        before, peak = worth[d], max(peak, worth[d])
        drop = max(drop, 1 - worth[d] / peak)
    mean = sum(returns) / len(returns)
    dev = math.sqrt(sum((x - mean) ** 2 for x in returns) / len(returns)) or 1e-12
    margin = 1.96 * dev / math.sqrt(len(returns)) * 365
    n = len(trades)
    return {"days": len(days), "trades": n, "win_rate": round(sum(t["made"] > 0 for t in trades) / n * 100, 1) if n else None, "stops": sum(t["r"] == "SL" for t in trades), "per_year_pct": round(mean * 36500, 1),
            "low": round((mean * 365 - margin) * 100, 1), "high": round((mean * 365 + margin) * 100, 1), "sharpe": round(mean / dev * math.sqrt(365), 2), "total_pct": round((before / cfg["capital_usd"] - 1) * 100, 1),
            "worst_drop_pct": round(drop * 100, 1), "worst_day_pct": round(min(returns) * 100, 1), "curve": [[d * DAY, round(worth[d] / cfg["capital_usd"] * 100 - 100, 2)] for d in days[::7]]}


def main() -> None:
    cfg_all = lab.load_json(Path("paper_lab_config.json"), {})
    cfg = settings(cfg_all)
    last = int((time.time() - 60) // HOUR * HOUR) - HOUR
    data = pro_bot.load(list(cfg_all["scout"]["symbols"]), FIRST, last)
    first = FIRST + (WARMUP + 24) * HOUR
    out: Dict[str, Any] = {"from_utc": lab.iso(first), "to_utc": lab.iso(last + HOUR), "delta": replay(cfg, data, first, last)}
    flips = []
    for seed in range(20):
        dice = random.Random(seed)
        flips.append(replay(cfg, data, first, last, lambda s: dice.choice((-1, 1)))["per_year_pct"])
    out["delta"]["random_per_year_pct"] = round(sum(flips) / len(flips), 1)
    old = lab.load_json(RESULTS, {})
    if "binance" in old:
        out["binance"] = old["binance"]  # the long test used other data; see its note
    lab.save_json(RESULTS, out)
    print({k: v for k, v in out["delta"].items() if k != "curve"})


if __name__ == "__main__":
    main()
