"""Paper trades on the BTCUSD perpetual future, long and short. Never places orders.

Uses the same entry signals as the option lab. PnL is a percentage of the position's full value
(no leverage) after exchange fees with GST, the quoted spread and funding. Target and stop are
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


def find_exit(pos: Dict[str, Any], candle: Dict[str, Any], bars_held: int) -> Tuple[Optional[str], float]:
    """Return (reason, price before spread) for one candle; reason is None while the trade stays open."""
    side, entry = (1 if pos["side"] == "LONG" else -1), float(pos["entry_price"])
    target = entry * (1 + side * float(pos["tp_pct"]) / 100.0)
    stop = entry * (1 + side * float(pos["sl_pct"]) / 100.0)
    opened, high, low, close = (float(candle[k]) for k in ("open", "high", "low", "close"))
    if (low <= stop) if side > 0 else (high >= stop):
        return "SL", (min(opened, stop) if side > 0 else max(opened, stop))
    if (high >= target) if side > 0 else (low <= target):
        return "TP", target
    return ("TIME_STOP" if bars_held >= int(pos["max_hold_bars"]) else None), close


def process_bars(
    cfg: Dict[str, Any],
    candles: List[Dict[str, Any]],
    todo: List[int],
    positions: List[Dict[str, Any]],
    spread_pct: float,
    funding: Dict[int, float],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Dict[str, str]]]:
    """Replay the candles at indexes `todo`. Returns (positions, OPEN and CLOSED rows, decisions by candle)."""
    tf, fut = cfg["timeframe"], cfg["futures"]
    bar_seconds, half = lab.FRAME_SECONDS[tf], spread_pct / 200.0
    fee = float(fut["taker_fee_pct"]) * (1 + float(fut["gst_pct"]) / 100.0)
    rows: List[Dict[str, Any]] = []
    decisions: Dict[str, Dict[str, str]] = {}
    for i in todo:
        at, spot = float(candles[i]["time"] + bar_seconds), float(candles[i]["close"])
        still_open: List[Dict[str, Any]] = []
        for pos in positions:
            entered, entry = lab.parse_iso(pos["entry_ts_utc"]), float(pos["entry_price"])
            side = 1 if pos["side"] == "LONG" else -1
            held = round((at - entered) / bar_seconds)
            reason, price = find_exit(pos, candles[i], held)
            exit_price = price * (1 - side * half)
            fees = fee * (1 + exit_price / entry)
            paid = funding_paid(funding, side, entered, at)
            pnl = side * (exit_price / entry - 1) * 100.0 - fees - paid
            if reason is None:
                still_open.append({**pos, "bars_held": held, "last_mark": price, "last_pnl_pct": round(pnl, 4)})
                continue
            rows.append({
                "ts_utc": lab.iso(at), "track": cfg["track"], "market": "futures", "timeframe": tf,
                **{k: pos[k] for k in ("bar_key", "trade_id", "strategy", "exit_rule", "symbol", "side", "entry_ts_utc")},
                "entry_price": entry, "exit_price": round(exit_price, 2), "pnl_pct": round(pnl, 4),
                "fees_pct": round(fees, 4), "funding_pct": round(paid, 4), "bars_held": held,
                **{k: pos[k] for k in ("tp_pct", "sl_pct", "max_hold_bars")},
                "status": "CLOSED", "exit_reason": reason, "live_orders_enabled": False,
            })
        positions = still_open

        history = candles[max(0, i - 100) : i + 1]
        info: Dict[str, Any] = lab.compute_atr_metrics(history, period=lab.ATR_PERIOD)
        info["trend"], info["sma"] = lab.compute_trend(history, int(cfg["trend"]["sma_period"]))
        bar_utc = info["bar_utc"] or lab.iso(candles[i]["time"])
        bar_key = f"{tf}:{bar_utc}"
        said = decisions[bar_key] = {}
        for name in cfg["strategies"]:
            direction, why = lab.STRATEGIES[name](history, info, cfg)
            if direction is None:
                said[name] = why or "NO_SETUP"
                continue
            busy = {p["exit_rule"] for p in positions if p["strategy"] == name}
            free = [k for k in fut["exit_rules"] if k not in busy]
            if not free:
                said[name] = "POSITION_OPEN"
                continue
            side_name = "LONG" if direction == "UP" else "SHORT"
            said[name] = side_name
            for key in free:
                rule = fut["exit_rules"][key]
                trade = {
                    "trade_id": lab.make_trade_id(name, key, bar_key, "FUT:" + fut["symbol"]),
                    "market": "futures", "strategy": name, "exit_rule": key, "symbol": fut["symbol"], "side": side_name,
                    "entry_price": round(spot * (1 + (half if side_name == "LONG" else -half)), 2),
                    "tp_pct": rule["tp_pct"], "sl_pct": rule["sl_pct"], "max_hold_bars": int(rule["max_hold_bars"]),
                }
                positions.append({**trade, "bar_utc": bar_utc, "bar_key": bar_key, "entry_ts_utc": lab.iso(at), "bars_held": 0})
                rows.append({"ts_utc": lab.iso(at), "track": cfg["track"], "timeframe": tf, "bar_utc": bar_utc, "bar_key": bar_key,
                             **trade, "status": "OPEN", "signal": "PAPER_" + side_name, "live_orders_enabled": False})
    return positions, rows, decisions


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
    candles: Dict[int, Dict[str, Any]] = {}
    t = start - 101 * step
    while t < end:
        for c in lab.fetch_candles(fut["symbol"], tf, t, min(end, t + 1900 * step)):
            candles[c["time"]] = c
        t += 1900 * step
    bars = [candles[k] for k in sorted(candles) if k + step <= end]
    todo = [i for i, c in enumerate(bars) if c["time"] >= start]
    _, rows, _ = process_bars(cfg, bars, todo, [], args.spread, fetch_funding(fut["symbol"], start - 8 * 3600, end))
    result = {"generated_utc": lab.utc_now_iso(), "from_utc": lab.iso(start), "to_utc": lab.iso(end), "timeframe": tf,
              "days": args.days, "spread_pct": args.spread, "taker_fee_pct": fut["taker_fee_pct"], "gst_pct": fut["gst_pct"],
              "exit_rules": summarize_rules([r for r in rows if r["status"] == "CLOSED"], fut["exit_rules"], cfg["strategies"], (start + end) / 2)}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
