"""1-hour trend strategy on BTCUSD futures. Paper trades only; never places orders.

Entry: the 24-hour EMA crosses the 96-hour EMA (up: long, down: short). There is no target. The stop
starts 4 ATR from entry and trails 8 ATR behind the best price, so winners can run for days.
A random strategy with the same exits is the baseline. One position per strategy.

Run this file directly to backtest: python hourly_trend.py
"""
import argparse
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import futures_lab
import run_fast_paper_lab as lab
from strategies import ema

MARKET, TIMEFRAME, HOUR = "hourly", "1h", 3600
HISTORY = 600  # candles behind each decision, enough for the slow EMA to settle
MAX_CATCH_UP = 30 * 24 * HOUR


def ema_trend(candles: List[Dict[str, Any]]) -> Optional[str]:
    closes = [float(c["close"]) for c in candles]
    if len(closes) < 200:
        return None
    fast, slow = ema(closes, 24), ema(closes, 96)
    if fast[-2] <= slow[-2] and fast[-1] > slow[-1]:
        return "LONG"
    if fast[-2] >= slow[-2] and fast[-1] < slow[-1]:
        return "SHORT"
    return None


def random_hour(candles: List[Dict[str, Any]]) -> Optional[str]:
    n = int(hashlib.sha1(f"hourly:{candles[-1]['time']}".encode()).hexdigest(), 16)
    return None if n % 40 else ("LONG" if (n // 40) % 2 else "SHORT")


STRATEGIES = {"ema_trend": ema_trend, "random": random_hour}


def average_range(candles: List[Dict[str, Any]], period: int = 24) -> Optional[float]:
    if len(candles) < period + 1:
        return None
    pairs = list(zip(candles[-period - 1 :], candles[-period:]))
    return sum(
        max(float(c["high"]) - float(c["low"]), abs(float(c["high"]) - float(p["close"])), abs(float(c["low"]) - float(p["close"])))
        for p, c in pairs
    ) / period


def process_hours(
    cfg: Dict[str, Any],
    candles: List[Dict[str, Any]],
    todo: List[int],
    positions: List[Dict[str, Any]],
    spread_pct: float,
    funding: Dict[int, float],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Replay the 1-hour candles at indexes `todo`, oldest first. Returns (positions, new rows)."""
    fut, half = cfg["futures"], spread_pct / 200.0
    fee = float(fut["taker_fee_pct"]) * (1 + float(fut["gst_pct"]) / 100.0)
    rows: List[Dict[str, Any]] = []
    for i in todo:
        candle = candles[i]
        opened, high, low, close = (float(candle[k]) for k in ("open", "high", "low", "close"))
        at = float(candle["time"] + HOUR)
        base = {"ts_utc": lab.iso(at), "track": cfg["track"], "market": MARKET, "timeframe": TIMEFRAME, "live_orders_enabled": False}
        still_open: List[Dict[str, Any]] = []
        for old in positions:
            pos = dict(old)
            side, entry, stop = (1 if pos["side"] == "LONG" else -1), float(pos["entry_price"]), float(pos["stop_price"])
            entered = lab.parse_iso(pos["entry_ts_utc"])
            held = round((at - entered) / HOUR)
            reason, price = None, close
            if (low <= stop) if side > 0 else (high >= stop):
                # A candle that opens beyond the stop fills at its open
                reason = "TRAIL" if pos["trailed"] else "SL"
                price = min(opened, stop) if side > 0 else max(opened, stop)
            elif held >= int(pos["max_hold_bars"]):
                reason = "TIME_STOP"
            exit_price = price * (1 - side * half)
            fees = fee * (1 + exit_price / entry)
            paid = futures_lab.funding_paid(funding, side, entered, at)
            pnl = side * (exit_price / entry - 1) * 100.0 - fees - paid
            if reason:
                rows.append({
                    **base, **{k: pos[k] for k in ("bar_key", "trade_id", "strategy", "exit_rule", "symbol", "side", "entry_ts_utc")},
                    "entry_price": entry, "exit_price": round(exit_price, 2), "pnl_pct": round(pnl, 4),
                    "fees_pct": round(fees, 4), "funding_pct": round(paid, 4), "bars_held": held,
                    **{k: pos[k] for k in ("tp_pct", "sl_pct", "max_hold_bars", "stop_price")},
                    "status": "CLOSED", "exit_reason": reason,
                })
                continue
            # The stop only moves after the candle has closed, and only towards profit
            best = max(float(pos["best_price"]), high) if side > 0 else min(float(pos["best_price"]), low)
            trail = best - side * float(pos["trail_distance"])
            if side * (trail - stop) > 0:
                pos["stop_price"], pos["trailed"] = round(trail, 2), True
            still_open.append({**pos, "best_price": best, "bars_held": held, "last_mark": close, "last_pnl_pct": round(pnl, 4)})
        positions = still_open

        history = candles[max(0, i - HISTORY + 1) : i + 1]
        atr = average_range(history)
        bar_utc = lab.iso(candle["time"])
        bar_key = f"{TIMEFRAME}:{bar_utc}"
        decisions: Dict[str, str] = {}
        new: List[Dict[str, Any]] = []
        for name in cfg["hourly"]["strategies"]:
            side_name = STRATEGIES[name](history) if atr else None
            if side_name is None:
                decisions[name] = "NO_SETUP" if atr else "NO_ATR_DATA"
            elif any(p["strategy"] == name for p in positions):
                decisions[name] = "POSITION_OPEN"
            else:
                decisions[name] = side_name
                side = 1 if side_name == "LONG" else -1
                for key, rule in cfg["hourly"]["exit_rules"].items():
                    risk = float(rule["stop_atr"]) * atr
                    trade = {
                        "trade_id": lab.make_trade_id(name, key, bar_key, "FUT:" + fut["symbol"]), "strategy": name,
                        "exit_rule": key, "symbol": fut["symbol"], "side": side_name, "entry_price": round(close * (1 + side * half), 2),
                        "tp_pct": None, "sl_pct": round(-risk / close * 100.0, 4), "max_hold_bars": int(rule["max_hold_bars"]),
                        "stop_price": round(close - side * risk, 2), "bar_utc": bar_utc, "bar_key": bar_key,
                    }
                    positions.append({**trade, "market": MARKET, "entry_ts_utc": lab.iso(at), "bars_held": 0, "trailed": False,
                                      "best_price": close, "trail_distance": round(float(rule["trail_atr"]) * atr, 4)})
                    new.append({**base, **trade, "status": "OPEN", "signal": "PAPER_" + side_name})
        closes = [float(c["close"]) for c in history]
        rows.append({
            **base, "bar_utc": bar_utc, "bar_key": bar_key, "status": "IDLE", "spot": close,
            "atr_pct": round(atr / close * 100.0, 4) if atr else None,
            "trend": "UP" if ema(closes, 24)[-1] > ema(closes, 96)[-1] else "DOWN",
            "decisions": decisions, "open_positions": len(positions),
        })
        rows.extend(new)
    return positions, rows


def run(cfg: Dict[str, Any], signals_path: Path, positions: List[Dict[str, Any]], spread_pct: float, now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Process every hour that closed since the last run (on the first run, only the newest)."""
    symbol, oldest = cfg["futures"]["symbol"], now - MAX_CATCH_UP
    last = lab.last_processed_bar(signals_path, TIMEFRAME)
    begin = min(now, max(oldest, last) if last is not None else now) - (HISTORY + 2) * HOUR
    bars = [c for c in lab.fetch_candles(symbol, TIMEFRAME, begin, now) if c["time"] + HOUR <= now]
    todo = [len(bars) - 1] if last is None and bars else [i for i, c in enumerate(bars) if last is not None and c["time"] > last and c["time"] >= oldest]
    if not todo:
        return positions, []
    since = min([lab.parse_iso(p["entry_ts_utc"]) for p in positions] + [bars[todo[0]]["time"]])
    return process_hours(cfg, bars, todo, positions, spread_pct, futures_lab.fetch_funding(symbol, since - 8 * HOUR, now))


def main() -> None:
    from backtest import summarize_rules

    parser = argparse.ArgumentParser(description="Backtest the 1-hour trend strategy")
    parser.add_argument("--config", default="paper_lab_config.json")
    parser.add_argument("--start", default="2024-03-01", help="Delta's price history is mostly empty before this date")
    parser.add_argument("--spread", type=float, default=0.004, help="Assumed spread and slippage in percent")
    parser.add_argument("--out", default="hourly_backtest_results.json")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    symbol, end = cfg["futures"]["symbol"], time.time() - HOUR
    start = lab.parse_iso(args.start + "T00:00:00+00:00")
    candles: Dict[int, Dict[str, Any]] = {}
    t = start - HISTORY * HOUR
    while t < end:
        for c in lab.fetch_candles(symbol, TIMEFRAME, t, min(end, t + 1900 * HOUR)):
            candles[c["time"]] = c
        t += 1900 * HOUR
    bars = [candles[k] for k in sorted(candles) if k + HOUR <= end]
    todo = [i for i, c in enumerate(bars) if c["time"] >= start]
    _, rows = process_hours(cfg, bars, todo, [], args.spread, futures_lab.fetch_funding(symbol, start - 8 * HOUR, end))
    result = {"generated_utc": lab.utc_now_iso(), "from_utc": lab.iso(start), "to_utc": lab.iso(end), "timeframe": TIMEFRAME,
              "days": round((end - start) / 86400), "spread_pct": args.spread, "taker_fee_pct": cfg["futures"]["taker_fee_pct"], "gst_pct": cfg["futures"]["gst_pct"],
              "exit_rules": summarize_rules([r for r in rows if r["status"] == "CLOSED"], cfg["hourly"]["exit_rules"], cfg["hourly"]["strategies"], (start + end) / 2)}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
