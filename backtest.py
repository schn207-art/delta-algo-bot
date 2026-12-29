"""Backtest every strategy on Delta's option price history and write backtest_results.json.

Uses the same code as the live paper lab. Differences from live: the option is the strike nearest
to Bitcoin's price (not the tightest spread), and every trade pays the assumed --spread.
Exchange fees are not included.
"""
import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import run_fast_paper_lab as lab

CHUNK = 6 * 3600


class Prices:
    """1-minute mark prices, fetched and cached in 6-hour chunks."""

    def __init__(self) -> None:
        self.cache: Dict[Tuple[str, int], Dict[int, float]] = {}

    def load(self, key: Tuple[str, int]) -> None:
        if key not in self.cache:
            symbol, chunk = key
            rows = lab.fetch_candles(f"MARK:{symbol}", "1m", chunk * CHUNK - 60, (chunk + 1) * CHUNK)
            self.cache[key] = {int(c["time"]) + 60: float(c["close"]) for c in rows}

    def at(self, symbol: str, ts: float) -> Optional[float]:
        for age in range(4):
            t = int(ts) - 60 * age
            key = (symbol, t // CHUNK)
            self.load(key)
            price = self.cache[key].get(t)
            if price:
                return price
        return None


def expiry_code(at: float) -> str:
    """First daily expiry (12:00 UTC) at least one day away."""
    now = datetime.fromtimestamp(at, tz=timezone.utc)
    day = now.replace(hour=12, minute=0, second=0, microsecond=0)
    while (day - now).total_seconds() < 86400:
        day += timedelta(days=1)
    return day.strftime("%d%m%y")


def symbol_for(direction: str, spot: float, at: float, step: int) -> str:
    return f"{'C' if direction == 'UP' else 'P'}-BTC-{round(spot / step) * step}-{expiry_code(at)}"


def summarize(pnls: List[float]) -> Dict[str, Any]:
    n = len(pnls)
    if n < 2:
        return {"trades": n}
    mean = sum(pnls) / n
    margin = 1.96 * math.sqrt(sum((p - mean) ** 2 for p in pnls) / (n - 1) / n)
    return {"trades": n, "win_rate": round(sum(p > 0 for p in pnls) / n * 100, 1), "avg_pnl": round(mean, 4),
            "low": round(mean - margin, 4), "high": round(mean + margin, 4)}


def summarize_rules(closed: List[Dict[str, Any]], rules: Any, strategies: Any, middle: float) -> Dict[str, Any]:
    """Results per exit rule and strategy. "all" pools every real strategy, leaving out the random baseline."""
    groups = {name: [name] for name in strategies}
    groups["all"] = [name for name in strategies if name != "random"]
    result: Dict[str, Any] = {}
    for rule in rules:
        result[rule] = {}
        for group, names in groups.items():
            mine = [r for r in closed if r["exit_rule"] == rule and r["strategy"] in names]
            stats = summarize([r["pnl_pct"] for r in mine])
            stats["first_half_avg"] = summarize([r["pnl_pct"] for r in mine if lab.parse_iso(r["ts_utc"]) < middle]).get("avg_pnl")
            stats["second_half_avg"] = summarize([r["pnl_pct"] for r in mine if lab.parse_iso(r["ts_utc"]) >= middle]).get("avg_pnl")
            stats["exits"] = {k: sum(r["exit_reason"] == k for r in mine) for k in ("TP", "SL", "TRAIL", "LIQ", "TIME_STOP")}
            result[rule][group] = stats
            print(rule, group, stats, flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest the paper lab strategies")
    parser.add_argument("--config", default="paper_lab_config.json")
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--spread", type=float, default=1.0, help="Assumed bid-ask spread in percent")
    parser.add_argument("--out", default="backtest_results.json")
    args = parser.parse_args()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    tf, step = cfg["timeframe"], lab.FRAME_SECONDS[cfg["timeframe"]]

    max_hold = max(int(rule["max_hold_bars"]) for rule in cfg["exit_rules"].values()) * step
    end = time.time() - max_hold - step
    start = end - args.days * 86400
    candles: Dict[int, Dict[str, Any]] = {}
    t = start - 101 * step
    while t < end:
        for c in lab.fetch_candles("BTCUSD", tf, t, min(end, t + 1900 * step)):
            candles[c["time"]] = c
        t += 1900 * step
    bars = [candles[k] for k in sorted(candles) if k + step <= end]
    todo = [i for i, c in enumerate(bars) if c["time"] >= start]

    # Find the options every signal could need, then download them in parallel
    prices, need = Prices(), set()
    for i in todo:
        history, at = bars[max(0, i - 100) : i + 1], bars[i]["time"] + step
        info: Dict[str, Any] = lab.compute_atr_metrics(history, period=lab.ATR_PERIOD)
        info["trend"], info["sma"] = lab.compute_trend(history, int(cfg["trend"]["sma_period"]))
        for name in cfg["strategies"]:
            direction, _ = lab.STRATEGIES[name](history, info, cfg)
            if direction:
                symbol = symbol_for(direction, float(bars[i]["close"]), at, 200)
                need.update({(symbol, at // CHUNK), (symbol, (at + max_hold) // CHUNK)})
    print(f"{len(todo)} candles, downloading {len(need)} option price files", flush=True)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(prices.load, sorted(need)))

    def pick(direction: str, spot: float, at: float) -> Dict[str, Any]:
        for strike_step in (200, 500, 1000):
            symbol = symbol_for(direction, spot, at, strike_step)
            if prices.at(symbol, at):
                return {"symbol": symbol, "spread_pct": args.spread}
        return {"symbol": None, "spread_pct": None}

    _, rows = lab.process_bars(cfg, bars, todo, [], pick, prices.at)
    closed = [r for r in rows if r["status"] == "CLOSED"]
    middle = (start + end) / 2
    result: Dict[str, Any] = {"generated_utc": lab.utc_now_iso(), "from_utc": lab.iso(start), "to_utc": lab.iso(end),
                              "timeframe": tf, "days": args.days, "spread_pct": args.spread,
                              "exit_rules": summarize_rules(closed, cfg["exit_rules"], cfg["strategies"], middle)}
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
