"""High-risk scouts: as many small paper trades as possible, to collect data. Never places orders.

Every entry idea trades every coin on 5-minute candles with high leverage and several exits. Each closed
trade is saved in one short row with the conditions at entry (volatility, trend, hour, sentiment, news),
so that later analysis can ask when an idea works. These trades are expected to lose money to fees.

Short row keys: s strategy, x exit rule, c coin, d side (1 long, -1 short), t entry time, m minutes held,
e entry price, r exit reason, p PnL % of the position after costs, g PnL % of margin, u PnL in dollars,
f conditions at entry, w and k see learner.py.
"""
import json
import math
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import futures_lab
import run_fast_paper_lab as lab
from strategies import closes, ema, rsi

MARKET = "scout"
STEP = 300
LOOKBACK = 300  # candles of history each signal may use


# ---------- entry ideas: value at the last closed candle is +1 long, -1 short, 0 nothing ----------
def average(x: List[float]) -> float:
    return sum(x) / len(x)


def spread_of(x: List[float]) -> float:
    m = average(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / len(x)) or 1e-9


def signals(h: List[Dict[str, Any]], btc: List[Dict[str, Any]], mood: Dict[str, Any], coin: str) -> Tuple[Dict[str, int], Dict[str, Any]]:
    """All ideas for one coin, from candles that have closed, plus the conditions to remember."""
    c = closes(h)
    o, hi, lo = float(h[-1]["open"]), float(h[-1]["high"]), float(h[-1]["low"])
    ranges = [max(float(b["high"]), c[i]) - min(float(b["low"]), c[i]) for i, b in enumerate(h[1:])]
    atr = average(ranges[-24:]) or 1e-9
    before = average(ranges[-25:-1]) or 1e-9
    top, low = max(float(b["high"]) for b in h[-21:-1]), min(float(b["low"]) for b in h[-21:-1])
    fast, slow = ema(c, 9), ema(c, 21)
    r14, r2 = rsi(c[-120:], 14), rsi(c[-60:], 2)
    slope = 1 if ema(c, 48)[-1] > ema(c, 192)[-1] else -1
    mid, dev = average(c[-20:]), spread_of(c[-20:])
    prev_mid, prev_dev = average(c[-21:-1]), spread_of(c[-21:-1])
    z, z_before = (c[-1] - mid) / dev, (c[-2] - prev_mid) / prev_dev
    body, span = c[-1] - o, max(hi - lo, 1e-12)
    volume = float(h[-1].get("volume") or 0)
    usual = average([float(b.get("volume") or 0) for b in h[-61:-1]]) or 1e-9
    b = closes(btc)
    lead = b[-1] / b[-2] - 1
    normal = spread_of([y / x - 1 for x, y in zip(b[-289:-1], b[-288:])])

    out = {"breakout": 1 if c[-1] > top else -1 if c[-1] < low else 0}
    out["breakout_fade"] = -out["breakout"]
    gap, gap_before = fast[-1] - slow[-1], fast[-2] - slow[-2]
    out["ema_cross"] = 1 if gap_before <= 0 < gap else -1 if gap_before >= 0 > gap else 0
    out["rsi_reversal"] = 1 if r14[-2] < 30 <= r14[-1] else -1 if r14[-2] > 70 >= r14[-1] else 0
    out["dip_trend"] = 1 if slope > 0 and r2[-1] < 5 <= r2[-2] else -1 if slope < 0 and r2[-1] > 95 >= r2[-2] else 0
    out["band_fade"] = 1 if z < -2.5 <= z_before else -1 if z > 2.5 >= z_before else 0
    out["big_candle"] = (1 if body > 0 else -1) if abs(body) > 2.5 * before else 0
    out["volume_burst"] = (1 if body > 0 else -1) if volume > 4 * usual and abs(body) > atr else 0
    under, over = min(o, c[-1]) - lo, hi - max(o, c[-1])
    out["wick"] = 1 if lo < low and under / span > 0.6 else -1 if hi > top and over / span > 0.6 else 0
    hour = (int(h[-1]["time"]) + STEP) % 3600 == 0
    out["momentum"] = (1 if c[-1] > c[-13] else -1) if hour and abs(c[-1] - c[-13]) > 2 * atr else 0
    out["btc_lead"] = 0 if coin == "BTCUSD" or abs(lead) < 2.5 * normal else (1 if lead > 0 else -1)
    news = mood.get("news", {}).get(coin, mood.get("news", {}).get("ALL"))
    out["news"] = (1 if news > 0 else -1) if hour and news is not None and abs(news) >= mood["news_min"] else 0
    dice = random.Random(f"{coin}:{h[-1]['time']}")
    out["random"] = dice.choice((-1, 1)) if dice.random() < 1 / 12 else 0
    seen = {
        "atr": round(atr / c[-1] * 100, 3), "atrx": round(atr / (average(ranges[-288:]) or 1e-9), 2), "vol": round(volume / usual, 2), "trend": slope,
        "rsi": round(r14[-1]), "z": round(z, 1), "h1": round((c[-1] / c[-13] - 1) * 100, 2), "d1": round((c[-1] / c[-289] - 1) * 100, 2),
        "btc1": round((b[-1] / b[-13] - 1) * 100, 2), "hour": (int(h[-1]["time"]) + STEP) // 3600 % 24, "fear": mood.get("fear"), "news": None if news is None else round(news, 2),
    }
    return out, seen


# ---------- one coin ----------
def new_trade(cfg: Dict[str, Any], coin: str, name: str, key: str, side: int, spot: float, half: float, at: float, seen: Dict[str, Any]) -> Dict[str, Any]:
    info, rule = cfg["symbols"][coin], cfg["exit_rules"][key]
    entry = spot * (1 + side * half)
    room = 1 / info["leverage"] - info["maintenance_pct"] / 100
    return {"s": name, "x": key, "c": coin, "d": side, "t": int(at), "e": float(f"{entry:.7g}"), "tp": rule["tp_pct"], "sl": rule["sl_pct"],
            "l": info["leverage"], "q": float(f"{entry * (1 - side * room):.7g}"), "f": seen}


def close_trade(cfg: Dict[str, Any], trade: Dict[str, Any], candle: Dict[str, Any], half: float, fee: float, funding: Dict[int, float]) -> Optional[Dict[str, Any]]:
    """The finished row if this candle ends the trade, else None. Uses the same fill rules as the futures lab."""
    at = candle["time"] + STEP
    pos = {"side": "LONG" if trade["d"] > 0 else "SHORT", "entry_price": trade["e"], "tp_pct": trade["tp"], "sl_pct": trade["sl"],
           "max_hold_bars": cfg["max_hold_bars"], "liq_price": trade["q"], "leverage": trade["l"], "entry_ts_utc": lab.iso(trade["t"])}
    reason, price = futures_lab.find_exit(pos, candle, round((at - trade["t"]) / STEP))
    if reason is None:
        return None
    pnl = futures_lab.settle(pos, reason, price, half, fee, funding, at)["pnl_pct"]
    margin = pnl * trade["l"]
    return {"ts_utc": lab.iso(at), "market": MARKET, "status": "DONE", **{k: trade[k] for k in ("s", "x", "c", "d", "t", "e", "w", "k") if k in trade}, "m": (at - trade["t"]) // 60,
            "r": reason, "p": round(pnl, 3), "g": round(margin, 1), "u": round(margin / 100 * cfg["margin_usd"], 2), "f": trade["f"]}


def replay(cfg: Dict[str, Any], fee: float, coin: str, bars: List[Dict[str, Any]], btc_at: Dict[int, int], btc: List[Dict[str, Any]], first: int, trades: List[Dict[str, Any]],
           half: float, funding: Dict[int, float], mood: Any, opening: bool = True) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Handle candles that start at or after `first`. Returns (open trades, finished rows)."""
    done: List[Dict[str, Any]] = []
    for i, candle in enumerate(bars):
        if candle["time"] < first:
            continue
        kept = []
        for trade in trades:
            if i and bars[i - 1]["time"] < trade["t"] <= candle["time"]:
                # What waiting for the first price after the signal would have cost, in percent
                trade["w"] = round(trade["d"] * (float(candle["open"]) / float(bars[i - 1]["close"]) - 1) * 100, 3)
            row = close_trade(cfg, trade, candle, half, fee, funding) if trade["t"] <= candle["time"] else None
            done.append(row) if row else kept.append(trade)
        trades = kept
        j = btc_at.get(candle["time"])
        if not opening or i < LOOKBACK or j is None or j < LOOKBACK:
            continue
        found, seen = signals(bars[i - LOOKBACK : i + 1], btc[j - LOOKBACK : j + 1], mood(candle["time"] + STEP), coin)
        held: Dict[Tuple[str, str], int] = {}
        for t in trades:
            held[(t["s"], t["x"])] = held.get((t["s"], t["x"]), 0) + 1
        for name in cfg["strategies"]:
            if found[name]:
                for key in cfg["exit_rules"]:
                    if held.get((name, key), 0) < cfg["max_open"]:
                        trades.append(new_trade(cfg, coin, name, key, found[name], float(candle["close"]), half, candle["time"] + STEP, seen))
    return trades, done


# ---------- live paper run ----------
def run(cfg_all: Dict[str, Any], positions: List[Dict[str, Any]], mood: Any, folder: Path, now: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """Replay every coin since the last run. Returns ([state], finished rows, log line)."""
    cfg = cfg_all["scout"]
    saved = next((p for p in positions if p.get("market") == MARKET), None)
    last = int((now - 20) // STEP * STEP) - STEP  # start of the newest closed candle
    first = max(saved["next_bar"], last - lab.MAX_CATCH_UP_SECONDS) if saved else last
    if first > last:
        return ([saved] if saved else []), [], ""
    trades = json.loads(saved["open"]) if saved else []
    coins = list(cfg["symbols"])
    # After a long gap, only the last hours may open new trades; older candles only close them
    fresh = first if last - first <= cfg["max_entry_lag_seconds"] else last - cfg["max_entry_lag_seconds"]
    opening = sum(f.stat().st_size for f in folder.glob("*.jsonl")) < cfg["max_folder_mb"] * 1e6
    quotes = {t["symbol"]: t.get("quotes") or {} for t in lab.api_get("/tickers", {"contract_types": "perpetual_futures"})}

    def fetch(coin: str) -> Tuple[List[Dict[str, Any]], Dict[int, float], float]:
        mine = [t["t"] for t in trades if t["c"] == coin]
        bars = [b for b in lab.fetch_candles(coin, "5m", first - (LOOKBACK + 2) * STEP, now) if b["time"] <= last]
        rates = futures_lab.fetch_funding(coin, min(mine + [first]) - futures_lab.FUNDING_SECONDS, now)
        bid, ask = float(quotes[coin]["best_bid"]), float(quotes[coin]["best_ask"])
        return bars, rates, (ask - bid) / ask / 2

    with ThreadPoolExecutor(6) as pool:
        loaded = dict(zip(coins, pool.map(fetch, coins)))
    btc = loaded["BTCUSD"][0]
    btc_at = {b["time"]: i for i, b in enumerate(btc)}
    still: List[Dict[str, Any]] = []
    done: List[Dict[str, Any]] = []
    for coin in coins:
        bars, rates, half = loaded[coin]
        mine = [t for t in trades if t["c"] == coin]
        fee = futures_lab.fee_rate(cfg_all)
        if fresh > first:
            mine, rows = replay(cfg, fee, coin, [b for b in bars if b["time"] < fresh], btc_at, btc, first, mine, half, rates, mood, False)
            done += rows
        mine, rows = replay(cfg, fee, coin, bars, btc_at, btc, fresh, mine, half, rates, mood, opening)
        still += mine
        done += rows
    # Totals live in the state, so the dashboard need not load every trade
    totals = (saved or {}).get("totals", {})
    for row in done:
        sum_ = totals.setdefault(row["s"], {}).setdefault(row["x"], {"n": 0, "won": 0, "margin_pct": 0.0, "usd": 0.0, "liq": 0})
        sum_["n"] += 1
        sum_["won"] += row["p"] > 0
        sum_["liq"] += row["r"] == "LIQ"
        sum_["margin_pct"] = round(sum_["margin_pct"] + row["g"], 1)
        sum_["usd"] = round(sum_["usd"] + row["u"], 2)
    done.sort(key=lambda r: r["ts_utc"])
    recent = ([{k: v for k, v in r.items() if k != "f"} for r in reversed(done)] + (json.loads(saved["recent"]) if saved else []))[:50]
    state = {"market": MARKET, "next_bar": last + STEP, "at_utc": lab.iso(last + STEP), "started_utc": (saved or {}).get("started_utc") or lab.iso(last + STEP),
             "paused": not opening, "totals": totals, "recent": json.dumps(recent, separators=(",", ":")), "open_count": len(still), "open": json.dumps(still, separators=(",", ":"))}
    line = f"SCOUTS | opened={len(still) + len(done) - len(trades)} | closed={len(done)} | open={len(still)}"
    return [state], done, line


def save(rows: List[Dict[str, Any]], folder: Path) -> None:
    """Add finished trades to one file per day."""
    folder.mkdir(exist_ok=True)
    for row in rows:
        with (folder / f"{row['ts_utc'][:10]}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, separators=(",", ":")) + "\n")


# ---------- backtest ----------
def main() -> None:
    """Replay the last days of every coin, to see how many trades to expect and how they do."""
    import argparse
    import time

    parser = argparse.ArgumentParser(description="Backtest the scouts")
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    cfg_all = lab.load_json(Path("paper_lab_config.json"), {})
    cfg = cfg_all["scout"]
    end = int(time.time() // STEP * STEP)
    start = end - args.days * 86400
    with ThreadPoolExecutor(6) as pool:
        bars = dict(zip(cfg["symbols"], pool.map(lambda c: futures_lab.load_history(c, "5m", start - (LOOKBACK + 2) * STEP, end, STEP), cfg["symbols"])))
        rates = dict(zip(cfg["symbols"], pool.map(lambda c: futures_lab.fetch_funding(c, start - 8 * 3600, end), cfg["symbols"])))
    btc_at = {b["time"]: i for i, b in enumerate(bars["BTCUSD"])}
    rows: List[Dict[str, Any]] = []
    for coin in cfg["symbols"]:
        half = cfg["symbols"][coin]["spread_pct"] / 200
        rows += replay(cfg, futures_lab.fee_rate(cfg_all), coin, bars[coin], btc_at, bars["BTCUSD"], start, [], half, rates[coin], lambda t: {"news_min": cfg["news_min"]})[1]
    result: Dict[str, Any] = {"days": args.days, "to_utc": lab.iso(end), "trades_per_day": round(len(rows) / args.days), "strategies": {}}
    for name in cfg["strategies"]:
        result["strategies"][name] = {}
        for key in cfg["exit_rules"]:
            mine = [r for r in rows if r["s"] == name and r["x"] == key]
            if mine:
                result["strategies"][name][key] = {"trades": len(mine), "win_rate": round(sum(r["p"] > 0 for r in mine) / len(mine) * 100, 1),
                                                   "avg_margin_pct": round(average([r["g"] for r in mine]), 2), "liquidated": sum(r["r"] == "LIQ" for r in mine)}
    lab.save_json(Path("scout_backtest_results.json"), result)
    print("trades per day", result["trades_per_day"], "| bytes per row", round(average([len(json.dumps(r)) for r in rows])), "| dollars", round(sum(r["u"] for r in rows)))
    for name, rules in result["strategies"].items():
        print(f"{name:14}", *(f"{k}: n={v['trades']} win {v['win_rate']}% avg {v['avg_margin_pct']}% liq {v['liquidated']} |" for k, v in rules.items()))


if __name__ == "__main__":
    main()
