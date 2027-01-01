"""Fast paper lab: replays every closed candle since the last run. Never places orders.

GitHub starts this job irregularly, so each run catches up on all candles it missed.
Entries and exits are priced from Delta's 1-minute mark price history at each candle's
close, plus or minus half of the spread quoted when the job runs.
"""
import argparse
import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from strategies import DEFAULT_STRATEGY, STRATEGIES

API = "https://api.india.delta.exchange/v2"
FRAME_SECONDS = {"5m": 300, "15m": 900}
MAX_CATCH_UP_SECONDS = 24 * 3600
ATR_PERIOD = 14
DEFAULT_EXIT_RULE = "standard"  # trades recorded before there were several exit rules


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def utc_now_iso() -> str:
    return iso(time.time())


def parse_iso(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return default
    return json.loads(text)


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path: Path, row: Dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def append_log(path: Path, message: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{utc_now_iso()} | {message}\n")


def api_get(path: str, params: Dict[str, Any]) -> Any:
    """GET a public Delta endpoint, retrying twice. Raises if it keeps failing."""
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DeltaAlgoBot-Lab/2.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8")).get("result") or []
        except (OSError, json.JSONDecodeError):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    return []


def fetch_candles(symbol: str, resolution: str, start: float, end: float) -> List[Dict[str, Any]]:
    rows = api_get("/history/candles", {"resolution": resolution, "symbol": symbol, "start": int(start), "end": int(end)})
    return sorted(rows, key=lambda c: c["time"])


def fetch_option_tickers() -> List[Dict[str, Any]]:
    return api_get("/tickers", {"contract_types": "call_options,put_options", "underlying_asset_symbols": "BTC"})


def compute_trend(candles: List[Dict[str, Any]], period: int) -> Tuple[Optional[str], Optional[float]]:
    """Return ("UP" | "DOWN" | None, sma) from the last close versus its simple moving average."""
    if len(candles) < period:
        return None, None
    closes = [float(c["close"]) for c in candles[-period:]]
    sma = sum(closes) / period
    if closes[-1] == sma:
        return None, round(sma, 2)
    return ("UP" if closes[-1] > sma else "DOWN"), round(sma, 2)


def option_in_range(symbol: str, spot: float, selection: Dict[str, Any], now: datetime) -> bool:
    """True if a C-BTC-<strike>-<DDMMYY> option is near spot and inside the expiry window."""
    try:
        _, _, strike, expiry = symbol.split("-")
        # Delta India options settle at 12:00 UTC (17:30 IST)
        expires_at = datetime.strptime(expiry, "%d%m%y").replace(hour=12, tzinfo=timezone.utc)
        moneyness_pct = abs(float(strike) - spot) / spot * 100.0
    except (ValueError, ZeroDivisionError):
        return False
    days = (expires_at - now).total_seconds() / 86400.0
    return (
        moneyness_pct <= float(selection["max_moneyness_pct"])
        and float(selection["min_days_to_expiry"]) <= days <= float(selection["max_days_to_expiry"])
    )


def compute_atr_metrics(candles: List[Dict[str, Any]], period: int = 14) -> Dict[str, Optional[float]]:
    if len(candles) < period + 2:
        return {"spot": None, "atr_pct": None, "atr_ratio": None, "bar_utc": None}

    trs: List[float] = []
    for i in range(1, len(candles)):
        cur = candles[i]
        prev = candles[i - 1]
        high = float(cur["high"])
        low = float(cur["low"])
        prev_close = float(prev["close"])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

    atr_series: List[float] = []
    for i in range(period - 1, len(trs)):
        window = trs[i - period + 1 : i + 1]
        atr_series.append(sum(window) / period)

    latest_candle = candles[-1]
    close_px = float(latest_candle["close"])
    atr_now = atr_series[-1]
    atr_prev = atr_series[-2] if len(atr_series) >= 2 and atr_series[-2] > 0 else atr_now
    atr_pct = (atr_now / close_px * 100.0) if close_px > 0 else None
    atr_ratio = (atr_now / atr_prev) if atr_prev > 0 else None

    bar_ts = int(latest_candle["time"])
    bar_utc = datetime.fromtimestamp(bar_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:00+00:00")
    return {
        "spot": close_px,
        "atr_pct": round(atr_pct, 4) if atr_pct is not None else None,
        "atr_ratio": round(atr_ratio, 4) if atr_ratio is not None else None,
        "bar_utc": bar_utc,
    }


def pick_option(
    tickers: List[Dict[str, Any]], trend: Optional[str], spot: float, selection: Dict[str, Any], at: float
) -> Dict[str, Any]:
    """Tightest-spread call (trend UP) or put (trend DOWN) inside `selection` as of time `at`."""
    prefix = {"UP": "C-BTC-", "DOWN": "P-BTC-"}.get(trend or "")
    best: Optional[Dict[str, Any]] = None
    if prefix:
        when = datetime.fromtimestamp(at, tz=timezone.utc)
        for t in tickers:
            symbol = str(t.get("symbol", ""))
            quotes = t.get("quotes") or {}
            if not symbol.startswith(prefix) or not quotes.get("best_bid") or not quotes.get("best_ask"):
                continue
            bid, ask = float(quotes["best_bid"]), float(quotes["best_ask"])
            mark = float(t.get("mark_price") or (bid + ask) / 2.0)
            if bid <= 0 or ask < bid or mark < 20 or not option_in_range(symbol, spot, selection, when):
                continue
            spread_pct = round((ask - bid) / mark * 100.0, 4)
            if best is None or spread_pct < best["spread_pct"]:
                best = {"symbol": symbol, "spread_pct": spread_pct}
    return best or {"symbol": None, "spread_pct": None}


def make_price_lookup(now: float) -> Callable[[str, float], Optional[float]]:
    """Return price_at(symbol, ts): the option's mark price at ts, at most 3 minutes old."""
    cache: Dict[str, Dict[int, float]] = {}

    def price_at(symbol: str, ts: float) -> Optional[float]:
        if symbol not in cache:
            start = now - MAX_CATCH_UP_SECONDS - 3600
            # A 1-minute candle's close is known one minute after its start time
            cache[symbol] = {int(c["time"]) + 60: float(c["close"]) for c in fetch_candles(f"MARK:{symbol}", "1m", start, now)}
        for age in range(4):
            price = cache[symbol].get(int(ts) - 60 * age)
            if price:
                return price
        return None

    return price_at


def evaluate_exits(
    positions: List[Dict[str, Any]],
    at: float,
    bar_seconds: int,
    cfg: Dict[str, Any],
    price_at: Callable[[str, float], Optional[float]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Check every position at candle close `at`. Returns (still_open, closed_rows)."""
    still_open: List[Dict[str, Any]] = []
    closed: List[Dict[str, Any]] = []
    for pos in positions:
        mark = price_at(pos["symbol"], at)
        bars_held = round((at - parse_iso(pos["entry_ts_utc"])) / bar_seconds)
        pos["bars_held"] = bars_held
        if mark is None:
            still_open.append(pos)
            continue
        entry_price = float(pos["entry_price"])
        exit_price = mark * (1 - float(pos["spread_pct"]) / 200.0)
        pnl_pct = (exit_price - entry_price) / entry_price * 100.0

        exit_reason: Optional[str] = None
        if pos["tp_pct"] is not None and pnl_pct >= float(pos["tp_pct"]):
            exit_reason = "TP"
        elif pos["sl_pct"] is not None and pnl_pct <= float(pos["sl_pct"]):
            exit_reason = "SL"
        elif bars_held >= int(pos["max_hold_bars"]):
            exit_reason = "TIME_STOP"

        if exit_reason is None:
            pos["last_mark"] = mark
            pos["last_pnl_pct"] = round(pnl_pct, 4)
            still_open.append(pos)
            continue
        closed.append({
            "ts_utc": iso(at),
            "track": cfg["track"],
            "timeframe": cfg["timeframe"],
            "bar_key": pos["bar_key"],
            "trade_id": pos["trade_id"],
            "strategy": pos.get("strategy", DEFAULT_STRATEGY),
            "exit_rule": pos.get("exit_rule", DEFAULT_EXIT_RULE),
            "symbol": pos["symbol"],
            "entry_ts_utc": pos["entry_ts_utc"],
            "entry_price": entry_price,
            "exit_price": round(exit_price, 4),
            "pnl_pct": round(pnl_pct, 4),
            "bars_held": bars_held,
            "spread_pct": pos["spread_pct"],
            "tp_pct": pos["tp_pct"],
            "sl_pct": pos["sl_pct"],
            "max_hold_bars": pos["max_hold_bars"],
            "status": "CLOSED",
            "exit_reason": exit_reason,
            "live_orders_enabled": False,
        })
    return still_open, closed


def make_trade_id(strategy: str, exit_rule: str, bar_key: str, symbol: str) -> str:
    return "LAB-" + hashlib.sha1(f"{strategy}:{exit_rule}:{bar_key}:{symbol}".encode("utf-8")).hexdigest()[:10].upper()


def last_processed_bar(signals_path: Path, timeframe: str, symbol: str = "BTCUSD") -> Optional[float]:
    """Start time of the newest candle already recorded for this timeframe and symbol."""
    latest: Optional[float] = None
    if not signals_path.exists():
        return None
    for line in signals_path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        # Only candle rows count. Those without a symbol are BTCUSD.
        if row.get("timeframe") == timeframe and row.get("status") == "IDLE" and row.get("bar_utc") and (row.get("symbol") or "BTCUSD") == symbol:
            started = parse_iso(row["bar_utc"])
            latest = started if latest is None else max(latest, started)
    return latest


def process_bars(
    cfg: Dict[str, Any],
    candles: List[Dict[str, Any]],
    todo: List[int],
    positions: List[Dict[str, Any]],
    pick: Callable[[str, float, float], Dict[str, Any]],
    price_at: Callable[[str, float], Optional[float]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Replay the candles at indexes `todo`, oldest first. Returns (positions, new_rows).

    `pick(direction, spot, at)` returns the option to buy as {"symbol", "spread_pct"}.
    Every signal opens one trade per exit rule, and each strategy + exit rule pair holds at most
    `max_open_per_strategy` trades. Each candle adds one IDLE row holding every strategy's decision, plus one row per trade
    opened or closed.
    """
    tf = cfg["timeframe"]
    bar_seconds = FRAME_SECONDS[tf]
    max_open = int(cfg["risk"]["max_open_per_strategy"])
    spread_max = float(cfg["filters"]["spread_pct_max"])
    rows: List[Dict[str, Any]] = []
    for i in todo:
        history = candles[max(0, i - 100) : i + 1]
        at = float(candles[i]["time"] + bar_seconds)
        positions, closed = evaluate_exits(positions, at, bar_seconds, cfg, price_at)
        rows.extend(closed)

        info: Dict[str, Any] = compute_atr_metrics(history, period=ATR_PERIOD)
        info["trend"], info["sma"] = compute_trend(history, int(cfg["trend"]["sma_period"]))
        spot = float(candles[i]["close"])
        bar_utc = info["bar_utc"] or iso(candles[i]["time"])
        common = {"ts_utc": iso(at), "track": cfg["track"], "timeframe": tf, "bar_utc": bar_utc, "bar_key": f"{tf}:{bar_utc}"}
        options: Dict[str, Dict[str, Any]] = {}
        decisions: Dict[str, str] = {}
        opened: List[Dict[str, Any]] = []
        for name in cfg["strategies"]:
            if cfg.get("no_entries"):
                decisions[name] = "PAUSED"
                continue
            direction, reason = STRATEGIES[name](history, info, cfg)
            if direction is None:
                decisions[name] = reason or "NO_SETUP"
                continue
            held = [p.get("exit_rule", DEFAULT_EXIT_RULE) for p in positions if p.get("strategy", DEFAULT_STRATEGY) == name]
            free = [k for k in cfg["exit_rules"] if held.count(k) < max_open]
            if not free:
                decisions[name] = "POSITION_OPEN"
                continue
            if direction not in options:
                options[direction] = pick(direction, spot, at)
            symbol, spread_pct = options[direction]["symbol"], options[direction]["spread_pct"]
            if symbol is None:
                decisions[name] = "NO_OPTION_QUOTE"
                continue
            if spread_pct > spread_max:
                decisions[name] = "SPREAD_WIDE"
                continue
            mark = price_at(symbol, at)
            if mark is None:
                decisions[name] = "NO_OPTION_PRICE"
                continue
            decisions[name] = "BUY_CALL" if direction == "UP" else "BUY_PUT"
            for rule_key in free:
                rule = cfg["exit_rules"][rule_key]
                trade = {
                    "trade_id": make_trade_id(name, rule_key, common["bar_key"], symbol),
                    "strategy": name,
                    "exit_rule": rule_key,
                    "symbol": symbol,
                    "entry_price": round(mark * (1 + spread_pct / 200.0), 4),
                    "spread_pct": spread_pct,
                    "tp_pct": rule["tp_pct"],
                    "sl_pct": rule["sl_pct"],
                    "max_hold_bars": int(rule["max_hold_bars"]),
                }
                positions.append({**trade, "bar_utc": bar_utc, "bar_key": common["bar_key"], "entry_ts_utc": iso(at), "bars_held": 0})
                opened.append({**common, **trade, "status": "OPEN", "signal": "PAPER_LONG_ENTRY", "spot": spot, "live_orders_enabled": False})
        rows.append({
            **common,
            "status": "IDLE",
            "spot": spot,
            "atr_ratio": info["atr_ratio"],
            "atr_pct": info["atr_pct"],
            "trend": info["trend"],
            "sma": info["sma"],
            "decisions": decisions,
            "open_positions": len(positions),
            "live_orders_enabled": False,
        })
        rows.extend(opened)
    return positions, rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Fast paper lab runner (paper trading only)")
    parser.add_argument("--config", default="paper_lab_config.json", help="Path to config JSON")
    args = parser.parse_args()

    cfg = load_json(Path(args.config), {})
    if not cfg:
        raise SystemExit(f"Missing or empty config: {args.config}")

    # Hard safety invariant
    if bool(cfg.get("live_orders_enabled", False)):
        raise SystemExit("SAFETY LOCK: live_orders_enabled must remain false in Fast Paper Lab.")

    import futures_lab  # imported here because these build on this module
    import hourly_trend
    import learner
    import momentum_bot
    import news
    import pro_bot
    import scout_lab
    import team_bot

    storage = cfg["storage"]
    signals_path = Path(storage["signals_file"])
    positions_path = Path(storage["positions_file"])
    log_path = Path(storage["log_file"])
    tf = cfg["timeframe"]
    bar_seconds = FRAME_SECONDS[tf]
    now = time.time()

    last_bar = last_processed_bar(signals_path, tf)
    oldest = now - MAX_CATCH_UP_SECONDS
    positions: List[Dict[str, Any]] = load_json(positions_path, [])
    try:
        candles = fetch_candles("BTCUSD", tf, oldest - 101 * bar_seconds, now)
        closed_bars = [c for c in candles if c["time"] + bar_seconds <= now]
        if last_bar is None:
            todo = [len(closed_bars) - 1] if closed_bars else []  # first run: only the newest candle
        else:
            todo = [i for i, c in enumerate(closed_bars) if c["time"] > last_bar and c["time"] >= oldest]
        if not todo:
            print("No new closed candles.")
            return
        # Nothing is written until every price is in, so a failed run is simply retried next time
        tickers = fetch_option_tickers()

        def pick(direction: str, spot: float, at: float) -> Dict[str, Any]:
            return pick_option(tickers, direction, spot, cfg["option_selection"], at)

        options = [p for p in positions if p.get("market", "options") == "options"]
        futures = [p for p in positions if futures_lab.is_futures(p)]
        hourly = [p for p in positions if p.get("market") == hourly_trend.MARKET]
        def entries(market: str) -> Dict[str, Any]:
            """A paused market opens no new trades, but its open trades still run to their exit."""
            return {**cfg, "no_entries": True} if market in cfg.get("paused", []) else cfg

        options, rows = process_bars(entries("options"), closed_bars, todo, options, pick, make_price_lookup(now))

        new_rows: List[Dict[str, Any]] = []
        still_open: List[Dict[str, Any]] = []
        for symbol in cfg["futures"]["symbols"]:
            quotes = api_get("/tickers/" + symbol, {})["quotes"]
            bid, ask = float(quotes["best_bid"]), float(quotes["best_ask"])
            spread = (ask - bid) / ask * 100.0
            held, trades, checks = futures_lab.run_symbol(entries("futures"), symbol, signals_path, [p for p in futures if p["symbol"] == symbol], spread, now)
            if symbol == "BTCUSD":
                # Bitcoin's candle rows already exist for the options, so only add the decisions
                for row in rows:
                    if row["status"] == "IDLE" and row["bar_key"] in checks:
                        row["futures_decisions"] = checks[row["bar_key"]]["futures_decisions"]
            else:
                new_rows.extend(checks.values())
            held_hourly, hourly_rows = hourly_trend.run(cfg, symbol, signals_path, [p for p in hourly if p["symbol"] == symbol], spread, now)
            still_open.extend(held + held_hourly)
            new_rows.extend(trades + hourly_rows)
        rows = sorted(rows + new_rows, key=lambda r: parse_iso(r["ts_utc"]))
        team = [p for p in positions if p.get("market") == team_bot.MARKET]
        scouts = [p for p in positions if p.get("market") == scout_lab.MARKET]
        pro = [p for p in positions if p.get("market") == pro_bot.MARKET]
        momentum = [p for p in positions if p.get("market") == momentum_bot.MARKET]
        positions = options + still_open
    except (OSError, ValueError, KeyError, TypeError) as exc:
        append_log(log_path, f"FETCH_WARN: {type(exc).__name__}: {exc}; these candles will be retried next run")
        return

    headlines = news.load()
    try:
        team, team_rows = team_bot.run(cfg, team, now, headlines)
        rows = sorted(rows + team_rows, key=lambda r: parse_iso(r["ts_utc"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # The other markets are still saved; the team catches up next run
        append_log(log_path, f"TEAM_WARN: {type(exc).__name__}: {exc}; the bot team will retry next run")
    try:
        pro, pro_rows, pro_line = pro_bot.run(cfg, pro, now)
        rows = sorted(rows + pro_rows, key=lambda r: parse_iso(r["ts_utc"]))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        pro_line = f"PRO_WARN: {type(exc).__name__}: {exc}; the Pro trader will retry next run"
    try:
        momentum, momentum_rows, momentum_line = momentum_bot.run(cfg, momentum, now)
        rows = sorted(rows + momentum_rows, key=lambda r: parse_iso(r["ts_utc"]))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        momentum_line = f"MOMENTUM_WARN: {type(exc).__name__}: {exc}; the momentum bot will retry next run"
    fear = list(team[0].get("fear", {}).values())[-1:] if team else []
    learned = scouts[0].get("learner") if scouts else None
    try:
        found, scout_rows, scout_line = scout_lab.run(cfg, scouts, lambda t: {
            "news": news.scores(headlines, t), "news_min": cfg["scout"]["news_min"], "fear": fear[0] if fear else None}, Path(cfg["scout"]["folder"]), now)
        if scout_line:
            found[0]["learner"] = learned
            try:
                scout_line += "\n" + learner.update(cfg["scout"], found[0], learned, scout_rows)
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                scout_line += f"\nLEARNER_WARN: {type(exc).__name__}: {exc}; these trades were not scored"
        scout_lab.save(scout_rows, Path(cfg["scout"]["folder"]))
        scouts = found
        if scout_line:
            try:
                scout_line += "\n" + learner.study(cfg["scout"], scouts[0], Path(cfg["scout"]["folder"]))
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                scout_line += f"\nLEARNER_WARN: {type(exc).__name__}: {exc}; learning will be retried next run"
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        scout_line = f"SCOUT_WARN: {type(exc).__name__}: {exc}; the scouts will retry next run"
    if scouts:
        scouts[0]["headlines"] = [h for h in headlines if now - h["at"] < 30 * 3600][:80] or scouts[0].get("headlines", [])
    positions = positions + team + scouts + pro + momentum

    for row in rows:
        append_jsonl(signals_path, row)
        if row["status"] == "OPEN":
            append_log(log_path, f"ENTRY | trade_id={row['trade_id']} | {row['strategy']}/{row['exit_rule']} | {row['symbol']} | at={row['ts_utc']}")
        elif row["status"] == "CLOSED":
            append_log(log_path, f"EXIT | trade_id={row['trade_id']} | {row['strategy']}/{row['exit_rule']} | {row['exit_reason']} | pnl_pct={row['pnl_pct']:+.2f}% | at={row['ts_utc']}")
    save_json(positions_path, positions)
    opened = sum(r["status"] == "OPEN" for r in rows)
    closed = sum(r["status"] == "CLOSED" for r in rows)
    summary = f"RUN | {tf} candles={len(todo)} | opened={opened} | closed={closed} | open={len(positions) - len(team) - len(scouts) - len(pro) - len(momentum)}"
    append_log(log_path, summary)
    for line in scout_line.split("\n") + [pro_line, momentum_line]:
        if line:
            append_log(log_path, line)
    print(summary)


if __name__ == "__main__":
    main()
