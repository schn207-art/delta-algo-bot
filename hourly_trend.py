"""1-hour trend strategy on BTCUSD and ETHUSD futures. Paper trades only; never places orders.

Entry: the 24-hour EMA crosses the 96-hour EMA (up: long, down: short). There is no target. The stop
starts 4 ATR from entry and trails 8 ATR behind the best price, so winners can run for days.
A random strategy with the same exits is the baseline. Each exit rule sets its own leverage;
at high leverage a trade is liquidated before it reaches the stop.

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
FIRST_DAY = {"BTCUSD": "2024-03-01", "ETHUSD": "2024-07-01"}  # backtest start; earlier history is mostly empty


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
    symbol: str,
    candles: List[Dict[str, Any]],
    todo: List[int],
    positions: List[Dict[str, Any]],
    spread_pct: float,
    funding: Dict[int, float],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Replay one symbol's 1-hour candles at indexes `todo`, oldest first. Returns (positions, new rows)."""
    half, fee = spread_pct / 200.0, futures_lab.fee_rate(cfg)
    rows: List[Dict[str, Any]] = []
    for i in todo:
        candle = candles[i]
        high, low, close = (float(candle[k]) for k in ("high", "low", "close"))
        at = float(candle["time"] + HOUR)
        base = {"ts_utc": lab.iso(at), "track": cfg["track"], "market": MARKET, "timeframe": TIMEFRAME, "live_orders_enabled": False}
        still_open: List[Dict[str, Any]] = []
        for old in positions:
            pos = dict(old)
            side, stop = (1 if pos["side"] == "LONG" else -1), float(pos["stop_price"])
            held = round((at - lab.parse_iso(pos["entry_ts_utc"])) / HOUR)
            reason, price = futures_lab.check_stop(pos, candle, stop)
            if reason == "SL" and pos["trailed"]:
                reason = "TRAIL"
            if reason is None and held >= int(pos["max_hold_bars"]):
                reason = "TIME_STOP"
            result = futures_lab.settle(pos, reason, price, half, fee, funding, at)
            if reason:
                rows.append({**base, **{k: pos[k] for k in futures_lab.KEPT if k in pos}, **result, "bars_held": held, "status": "CLOSED", "exit_reason": reason})
                continue
            # The stop only moves after the candle has closed, and only towards profit
            best = max(float(pos["best_price"]), high) if side > 0 else min(float(pos["best_price"]), low)
            trail = best - side * float(pos["trail_distance"])
            if side * (trail - stop) > 0:
                pos["stop_price"], pos["trailed"] = round(trail, 2), True
            still_open.append({**pos, "best_price": best, "bars_held": held, "last_mark": close, "last_pnl_pct": result["pnl_pct"]})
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
                continue
            busy = {p["exit_rule"] for p in positions if p["strategy"] == name}
            free = {k: rule for k, rule in cfg["hourly"]["exit_rules"].items() if k not in busy}
            if not free:
                decisions[name] = "POSITION_OPEN"
            else:
                decisions[name] = side_name
                side = 1 if side_name == "LONG" else -1
                entry = round(close * (1 + side * half), 2)
                for key, rule in free.items():
                    risk = float(rule["stop_atr"]) * atr
                    trade = {
                        "trade_id": lab.make_trade_id(name, key, bar_key, "FUT:" + symbol), "strategy": name,
                        "exit_rule": key, "symbol": symbol, "side": side_name, "entry_price": entry,
                        "tp_pct": None, "sl_pct": round(-risk / close * 100.0, 4), "max_hold_bars": int(rule["max_hold_bars"]),
                        "stop_price": round(close - side * risk, 2), **futures_lab.sizing(cfg, symbol, side, entry, rule["leverage"]), "bar_utc": bar_utc, "bar_key": bar_key,
                    }
                    positions.append({**trade, "market": MARKET, "entry_ts_utc": lab.iso(at), "bars_held": 0, "trailed": False,
                                      "best_price": close, "trail_distance": round(float(rule["trail_atr"]) * atr, 4)})
                    new.append({**base, **trade, "status": "OPEN", "signal": "PAPER_" + side_name})
        closes = [float(c["close"]) for c in history]
        rows.append({
            **base, "symbol": symbol, "bar_utc": bar_utc, "bar_key": bar_key, "status": "IDLE", "spot": close,
            "atr_pct": round(atr / close * 100.0, 4) if atr else None,
            "trend": "UP" if ema(closes, 24)[-1] > ema(closes, 96)[-1] else "DOWN",
            "decisions": decisions, "open_positions": len(positions),
        })
        rows.extend(new)
    return positions, rows


def run(cfg: Dict[str, Any], symbol: str, signals_path: Path, positions: List[Dict[str, Any]], spread_pct: float, now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Process every hour that closed since the last run (on the first run, only the newest)."""
    oldest = now - MAX_CATCH_UP
    last = lab.last_processed_bar(signals_path, TIMEFRAME, symbol)
    begin = min(now, max(oldest, last) if last is not None else now) - (HISTORY + 2) * HOUR
    bars = [c for c in lab.fetch_candles(symbol, TIMEFRAME, begin, now) if c["time"] + HOUR <= now]
    todo = [len(bars) - 1] if last is None and bars else [i for i, c in enumerate(bars) if last is not None and c["time"] > last and c["time"] >= oldest]
    if not todo:
        return positions, []
    since = min([lab.parse_iso(p["entry_ts_utc"]) for p in positions] + [bars[todo[0]]["time"]])
    return process_hours(cfg, symbol, bars, todo, positions, spread_pct, futures_lab.fetch_funding(symbol, since - 8 * HOUR, now))


def main() -> None:
    from backtest import summarize_rules

    parser = argparse.ArgumentParser(description="Backtest the 1-hour trend strategy")
    parser.add_argument("--config", default="paper_lab_config.json")
    parser.add_argument("--spread", type=float, default=0.004, help="Assumed spread and slippage in percent")
    parser.add_argument("--out", default="hourly_backtest_results.json")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    fut, end = cfg["futures"], time.time() - HOUR
    result: Dict[str, Any] = {"generated_utc": lab.utc_now_iso(), "timeframe": TIMEFRAME, "spread_pct": args.spread,
                              "taker_fee_pct": fut["taker_fee_pct"], "gst_pct": fut["gst_pct"], "contracts": fut["contracts"], "symbols": {}}
    for symbol in fut["symbols"]:
        print(symbol)
        start = lab.parse_iso(FIRST_DAY[symbol] + "T00:00:00+00:00")
        bars = futures_lab.load_history(symbol, TIMEFRAME, start - HISTORY * HOUR, end, HOUR)
        todo = [i for i, c in enumerate(bars) if c["time"] >= start]
        _, rows = process_hours(cfg, symbol, bars, todo, [], args.spread, futures_lab.fetch_funding(symbol, start - 8 * HOUR, end))
        closed = [r for r in rows if r["status"] == "CLOSED"]
        result["symbols"][symbol] = {"from_utc": lab.iso(start), "to_utc": lab.iso(end), "days": round((end - start) / 86400),
                                     "exit_rules": summarize_rules(closed, cfg["hourly"]["exit_rules"], cfg["hourly"]["strategies"], (start + end) / 2)}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
