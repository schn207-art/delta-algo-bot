"""Paper trades on the BTCUSD and ETHUSD perpetual futures, long and short. Never places orders.

Uses the same entry signals as the option lab. `pnl_pct` is a percentage of the position's full value
after exchange fees with GST, the quoted spread and funding; `pnl_usd` is the same in dollars and
`margin_pnl_pct` is relative to the margin put up. A trade is liquidated, losing its whole margin,
once the loss leaves only the maintenance margin. Target and stop are
Bitcoin price moves, checked against each candle's high and low. If one candle touches both, the
stop is assumed to come first; a candle that opens beyond the stop fills at its open.

Run this file directly to backtest: python futures_lab.py --days 180
"""
import argparse
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import run_fast_paper_lab as lab

FUNDING_SECONDS = 8 * 3600  # funding is paid at 00:00, 08:00 and 16:00 UTC


def is_futures(row: Dict[str, Any]) -> bool:
    return row.get("market") == "futures"


def fetch_funding(symbol: str, start: float, end: float) -> Dict[int, float]:
    """Funding rate (percent per 8 hours) known at the end of each hour."""
    rates: Dict[int, float] = {}
    t = start
    while t < end:
        stop = min(end, t + 1900 * 3600)
        for c in lab.fetch_candles(f"FUNDING:{symbol}", "1h", t, stop):
            rates[int(c["time"]) + 3600] = float(c["close"])
        t = stop
    return rates


def funding_paid(rates: Dict[int, float], side: int, entered: float, left: float) -> float:
    """Percent paid (negative if received). Longs pay shorts when the rate is positive."""
    total = 0.0
    due = (int(entered) // FUNDING_SECONDS + 1) * FUNDING_SECONDS
    while due <= left:
        total += side * next((rates[due - 3600 * h] for h in range(8) if due - 3600 * h in rates), 0.0)
        due += FUNDING_SECONDS
    return total


def load_history(symbol: str, tf: str, start: float, end: float, step: int) -> List[Dict[str, Any]]:
    """Closed candles between start and end, for backtests."""
    candles: Dict[int, Dict[str, Any]] = {}
    t = start
    while t < end:
        for c in lab.fetch_candles(symbol, tf, t, min(end, t + 1900 * step)):
            candles[c["time"]] = c
        t += 1900 * step
    return [candles[k] for k in sorted(candles) if k + step <= end]


def fee_rate(cfg: Dict[str, Any]) -> float:
    fut = cfg["futures"]
    return float(fut["taker_fee_pct"]) * (1 + float(fut["gst_pct"]) / 100.0)


def sizing(cfg: Dict[str, Any], symbol: str, side: int, entry: float, leverage: Optional[float] = None) -> Dict[str, Any]:
    """Contracts, margin and liquidation price (isolated margin) of a new trade."""
    fut = cfg["futures"]
    leverage = float(leverage or fut["leverage"])
    notional = float(fut["contracts"]) * float(fut["symbols"][symbol]["contract_value"]) * entry
    room = 1 / leverage - float(fut["maintenance_margin_pct"]) / 100.0
    return {"contracts": fut["contracts"], "leverage": leverage, "notional_usd": round(notional, 2),
            "margin_usd": round(notional / leverage, 2), "liq_price": round(entry * (1 - side * room), 2)}


def check_stop(pos: Dict[str, Any], candle: Dict[str, Any], stop: float) -> Tuple[Optional[str], float]:
    """("SL" | "LIQ" | None, price) for one candle, whichever of stop and liquidation comes first."""
    side = 1 if pos["side"] == "LONG" else -1
    opened, worst = float(candle["open"]), float(candle["low"] if side > 0 else candle["high"])
    liq = pos.get("liq_price")  # missing on trades opened before leverage was added
    if liq is not None and (side * (opened - liq) <= 0 or (side * (liq - stop) >= 0 and side * (worst - liq) <= 0)):
        return "LIQ", float(liq)
    if side * (worst - stop) <= 0:
        # A candle that opens beyond the stop fills at its open
        return "SL", (min(opened, stop) if side > 0 else max(opened, stop))
    return None, float(candle["close"])


def find_exit(pos: Dict[str, Any], candle: Dict[str, Any], bars_held: int) -> Tuple[Optional[str], float]:
    """Return (reason, price before spread) for one candle; reason is None while the trade stays open."""
    side, entry = (1 if pos["side"] == "LONG" else -1), float(pos["entry_price"])
    reason, price = check_stop(pos, candle, entry * (1 + side * float(pos["sl_pct"]) / 100.0))
    if reason:
        return reason, price
    target = entry * (1 + side * float(pos["tp_pct"]) / 100.0)
    if side * (float(candle["high"] if side > 0 else candle["low"]) - target) >= 0:
        return "TP", target
    limit = pos["max_hold_bars"]  # None: only target, stop or liquidation closes the trade
    return ("TIME_STOP" if limit is not None and bars_held >= int(limit) else None), price


def settle(pos: Dict[str, Any], reason: Optional[str], price: float, half: float, fee: float, funding: Dict[int, float], at: float) -> Dict[str, Any]:
    """Exit price, costs and PnL if the trade closes at `price` (before spread) at time `at`."""
    side, entry = (1 if pos["side"] == "LONG" else -1), float(pos["entry_price"])
    paid = funding_paid(funding, side, lab.parse_iso(pos["entry_ts_utc"]), at)
    if reason == "LIQ":
        exit_price, fees = price, fee
        pnl = -100.0 / float(pos["leverage"]) - fees - paid
    else:
        exit_price = price * (1 - side * half)
        fees = fee * (1 + exit_price / entry)
        pnl = side * (exit_price / entry - 1) * 100.0 - fees - paid
    out = {"exit_price": round(exit_price, 2), "pnl_pct": round(pnl, 4), "fees_pct": round(fees, 4), "funding_pct": round(paid, 4)}
    if pos.get("notional_usd"):
        out["pnl_usd"] = round(pnl / 100.0 * float(pos["notional_usd"]), 2)
        out["margin_pnl_pct"] = round(pnl * float(pos["leverage"]), 2)
    return out


KEPT = ("bar_key", "trade_id", "strategy", "exit_rule", "symbol", "side", "entry_ts_utc", "entry_price", "tp_pct", "sl_pct",
        "max_hold_bars", "stop_price", "contracts", "leverage", "notional_usd", "margin_usd", "liq_price")


def process_bars(
    cfg: Dict[str, Any],
    symbol: str,
    candles: List[Dict[str, Any]],
    todo: List[int],
    positions: List[Dict[str, Any]],
    spread_pct: float,
    funding: Dict[int, float],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Replay one symbol's candles at indexes `todo`. Returns (positions, OPEN and CLOSED rows, checks by candle)."""
    tf, fut = cfg["timeframe"], cfg["futures"]
    bar_seconds, half, fee = lab.FRAME_SECONDS[tf], spread_pct / 200.0, fee_rate(cfg)
    rows: List[Dict[str, Any]] = []
    checks: Dict[str, Dict[str, Any]] = {}
    for i in todo:
        at, spot = float(candles[i]["time"] + bar_seconds), float(candles[i]["close"])
        base = {"ts_utc": lab.iso(at), "track": cfg["track"], "market": "futures", "timeframe": tf, "live_orders_enabled": False}
        still_open: List[Dict[str, Any]] = []
        for pos in positions:
            held = round((at - lab.parse_iso(pos["entry_ts_utc"])) / bar_seconds)
            reason, price = find_exit(pos, candles[i], held)
            result = settle(pos, reason, price, half, fee, funding, at)
            if reason is None:
                still_open.append({**pos, "bars_held": held, "last_mark": price, "last_pnl_pct": result["pnl_pct"]})
            else:
                rows.append({**base, **{k: pos[k] for k in KEPT if k in pos}, **result, "bars_held": held, "status": "CLOSED", "exit_reason": reason})
        positions = still_open

        history = candles[max(0, i - 100) : i + 1]
        info: Dict[str, Any] = lab.compute_atr_metrics(history, period=lab.ATR_PERIOD)
        info["trend"], info["sma"] = lab.compute_trend(history, int(cfg["trend"]["sma_period"]))
        bar_utc = info["bar_utc"] or lab.iso(candles[i]["time"])
        bar_key = f"{tf}:{bar_utc}"
        said: Dict[str, str] = {}
        for name in cfg["strategies"]:
            if cfg.get("no_entries"):
                said[name] = "PAUSED"
                continue
            direction, why = lab.STRATEGIES[name](history, info, cfg)
            if direction is None:
                said[name] = why or "NO_SETUP"
                continue
            busy = {p["exit_rule"] for p in positions if p["strategy"] == name}
            free = [k for k in fut["exit_rules"] if k not in busy]
            if not free:
                said[name] = "POSITION_OPEN"
                continue
            side_name, side = ("LONG", 1) if direction == "UP" else ("SHORT", -1)
            said[name] = side_name
            entry = round(spot * (1 + side * half), 2)
            for key in free:
                rule = fut["exit_rules"][key]
                trade = {
                    "trade_id": lab.make_trade_id(name, key, bar_key, "FUT:" + symbol), "strategy": name, "exit_rule": key,
                    "symbol": symbol, "side": side_name, "entry_price": entry, "tp_pct": rule["tp_pct"], "sl_pct": rule["sl_pct"],
                    "max_hold_bars": rule["max_hold_bars"], **sizing(cfg, symbol, side, entry), "bar_utc": bar_utc, "bar_key": bar_key,
                }
                positions.append({**trade, "market": "futures", "entry_ts_utc": lab.iso(at), "bars_held": 0})
                rows.append({**base, **trade, "status": "OPEN", "signal": "PAPER_" + side_name})
        checks[bar_key] = {**base, "symbol": symbol, "bar_utc": bar_utc, "bar_key": bar_key, "status": "IDLE", "spot": spot,
                           "atr_ratio": info["atr_ratio"], "atr_pct": info["atr_pct"], "trend": info["trend"], "futures_decisions": said}
    return positions, rows, checks


def run_symbol(cfg: Dict[str, Any], symbol: str, signals_path: Path, positions: List[Dict[str, Any]], spread_pct: float, now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Process every candle of `symbol` that closed since the last run (on the first run, only the newest)."""
    tf = cfg["timeframe"]
    step, oldest = lab.FRAME_SECONDS[tf], now - lab.MAX_CATCH_UP_SECONDS
    last = lab.last_processed_bar(signals_path, tf, symbol)
    bars = [c for c in lab.fetch_candles(symbol, tf, oldest - 101 * step, now) if c["time"] + step <= now]
    if last is None:
        todo = [len(bars) - 1] if bars else []
    else:
        todo = [i for i, c in enumerate(bars) if c["time"] > last and c["time"] >= oldest]
    if not todo:
        return positions, [], {}
    since = min([lab.parse_iso(p["entry_ts_utc"]) for p in positions] + [bars[todo[0]]["time"]])
    return process_bars(cfg, symbol, bars, todo, positions, spread_pct, fetch_funding(symbol, since - FUNDING_SECONDS, now))


def main() -> None:
    from backtest import summarize_rules

    parser = argparse.ArgumentParser(description="Backtest the futures paper lab")
    parser.add_argument("--config", default="paper_lab_config.json")
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--spread", type=float, default=0.002, help="Assumed bid-ask spread in percent")
    parser.add_argument("--out", default="futures_backtest_results.json")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    fut, tf = cfg["futures"], cfg["timeframe"]
    step = lab.FRAME_SECONDS[tf]
    end = time.time() - step
    start = end - args.days * 86400
    result: Dict[str, Any] = {"generated_utc": lab.utc_now_iso(), "timeframe": tf, "spread_pct": args.spread, "taker_fee_pct": fut["taker_fee_pct"],
                              "gst_pct": fut["gst_pct"], "contracts": fut["contracts"], "leverage": fut["leverage"], "symbols": {}}
    for symbol in fut["symbols"]:
        print(symbol)
        bars = load_history(symbol, tf, start - 101 * step, end, step)
        todo = [i for i, c in enumerate(bars) if c["time"] >= start]
        _, rows, _ = process_bars(cfg, symbol, bars, todo, [], args.spread, fetch_funding(symbol, start - FUNDING_SECONDS, end))
        closed = [r for r in rows if r["status"] == "CLOSED"]
        result["symbols"][symbol] = {"from_utc": lab.iso(start), "to_utc": lab.iso(end), "days": args.days,
                                     "exit_rules": summarize_rules(closed, fut["exit_rules"], cfg["strategies"], (start + end) / 2)}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
