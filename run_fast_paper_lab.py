import argparse
import hashlib
import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def load_seen_bar_keys(signals_path: Path) -> set:
    seen = set()
    if not signals_path.exists():
        return seen
    for line in signals_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if row.get("status") == "OPEN":
                continue
            bk = row.get("bar_key")
            if bk:
                seen.add(str(bk))
        except json.JSONDecodeError:
            continue
    return seen


def fetch_delta_15m_candles(limit: int = 120) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    end_ts = int(datetime.now(timezone.utc).timestamp())
    start_ts = end_ts - limit * 15 * 60
    url = (
        "https://api.india.delta.exchange/v2/history/candles"
        f"?resolution=15m&symbol=BTCUSD&start={start_ts}&end={end_ts}"
    )
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DeltaAlgoBot-Lab/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        candles = payload.get("result") or []
        candles = sorted(candles, key=lambda c: c.get("time", 0))
        return candles, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return [], f"OHLC_FETCH_WARN: {exc}"


def drop_forming_candles(candles: List[Dict[str, Any]], now_ts: float, bar_seconds: int = 900) -> List[Dict[str, Any]]:
    """Keep only bars whose full interval has elapsed."""
    return [c for c in candles if int(c["time"]) + bar_seconds <= now_ts]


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
        return {"spot": None, "close_15m": None, "atr_pct": None, "atr_ratio": None, "bar_utc": None}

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
        "close_15m": close_px,
        "atr_pct": round(atr_pct, 4) if atr_pct is not None else None,
        "atr_ratio": round(atr_ratio, 4) if atr_ratio is not None else None,
        "bar_utc": bar_utc,
    }


def fetch_option_quote(
    mock_mark: Optional[float] = None,
    symbol: Optional[str] = None,
    spot: Optional[float] = None,
    selection: Optional[Dict[str, Any]] = None,
    trend: Optional[str] = None,
) -> Dict[str, Any]:
    """Quote `symbol` if given (exits), otherwise the tightest-spread option inside `selection` (entries).

    Entries buy calls when `trend` is "UP" and puts when it is "DOWN".
    """
    if mock_mark is not None:
        spread_pct = 0.25
        return {
            "symbol": "MOCK-BTC-15M-OPT",
            "side": "LONG_OPTION",
            "bid": round(mock_mark * 0.99875, 4),
            "ask": round(mock_mark * 1.00125, 4),
            "mark": float(mock_mark),
            "spread_pct": spread_pct,
            "source": "mock",
        }

    # Hook: Replace or wire to your existing option_chain_check / fetch_options helper if desired.
    url = "https://api.india.delta.exchange/v2/tickers?contract_types=call_options,put_options"
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "DeltaAlgoBot-Lab/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        tickers = payload.get("result") or []
        if symbol is not None:
            tickers = [t for t in tickers if t.get("symbol") == symbol]
        else:
            if spot is None or selection is None or trend is None:
                raise ValueError("entry quotes need spot, selection and trend")
            now = datetime.now(timezone.utc)
            prefix = "C-BTC-" if trend == "UP" else "P-BTC-"
            tickers = [
                t for t in tickers
                if str(t.get("symbol", "")).startswith(prefix)
                and option_in_range(str(t["symbol"]), spot, selection, now)
            ]
        btc_opts = [
            t for t in tickers
            if str(t.get("symbol", "")).startswith(("C-BTC-", "P-BTC-"))
            and t.get("quotes", {}).get("best_bid")
            and t.get("quotes", {}).get("best_ask")
        ]
        # Pick the tightest-spread option as paper reference
        candidates = []
        for t in btc_opts:
            q = t["quotes"]
            bid = float(q["best_bid"])
            ask = float(q["best_ask"])
            mark = float(t.get("mark_price") or (bid + ask) / 2.0)
            if bid > 0 and ask >= bid and (symbol is not None or mark >= 20):
                spread_pct = ((ask - bid) / mark) * 100.0
                candidates.append((spread_pct, t.get("symbol"), bid, ask, mark))
        candidates.sort(key=lambda x: x[0])
        if candidates:
            spread_pct, sym, bid, ask, mark = candidates[0]
            return {
                "symbol": sym,
                "side": "P-BTC" if str(sym).startswith("P-BTC") else "C-BTC",
                "bid": bid,
                "ask": ask,
                "mark": mark,
                "spread_pct": round(spread_pct, 4),
                "source": "delta_tickers_fallback",
            }
    except Exception:
        pass

    return {"symbol": None, "side": None, "bid": None, "ask": None, "mark": None, "spread_pct": None, "source": "unavailable"}


def compute_reject_reason(
    atr_ratio: Optional[float],
    atr_pct: Optional[float],
    spread_pct: Optional[float],
    filters: Dict[str, Any],
    trend: Optional[str],
) -> Optional[str]:
    """Return every failed entry gate joined by '|', or None if all gates pass."""
    reasons: List[str] = []
    if atr_ratio is None or atr_pct is None:
        reasons.append("NO_ATR_DATA")
    else:
        if atr_ratio < float(filters["atr_ratio_min"]):
            reasons.append("ATR_RATIO_LOW")
        if atr_pct < float(filters["atr_pct_min"]):
            reasons.append("ATR_PCT_LOW")
    if trend is None:
        reasons.append("NO_TREND")
    elif spread_pct is None:
        reasons.append("NO_OPTION_QUOTE")
    if spread_pct is not None and spread_pct > float(filters["spread_pct_max"]):
        reasons.append("SPREAD_WIDE")
    return "|".join(reasons) or None


def evaluate_exits(
    positions: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    signals_path: Path,
    log_path: Path,
    mock_mark: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    risk_cfg = cfg["risk"]
    tp_pct = float(risk_cfg["tp_pct"])
    sl_pct = float(risk_cfg["sl_pct"])
    max_hold_bars = int(risk_cfg["max_hold_bars"])

    still_open: List[Dict[str, Any]] = []
    closed_count = 0

    for pos in positions:
        entry_price = float(pos["entry_price"])
        quote = fetch_option_quote(mock_mark=mock_mark, symbol=pos.get("symbol"))
        mark = quote.get("mark")
        if mark is None or entry_price <= 0:
            append_log(log_path, f"EXIT_QUOTE_WARN: no quote for {pos.get('symbol')} | trade_id={pos['trade_id']}")
            still_open.append(pos)
            continue

        # Exit uses bid/mark conservative reference
        exit_ref = float(quote.get("bid") or mark)
        pnl_pct = ((exit_ref - entry_price) / entry_price) * 100.0
        bars_held = int(pos.get("bars_held", 0)) + 1
        pos["bars_held"] = bars_held

        exit_reason: Optional[str] = None
        if pnl_pct >= tp_pct:
            exit_reason = "TP"
        elif pnl_pct <= sl_pct:
            exit_reason = "SL"
        elif bars_held >= max_hold_bars:
            exit_reason = "TIME_STOP"

        if exit_reason:
            closed_row = {
                "ts_utc": utc_now_iso(),
                "track": cfg["track"],
                "timeframe": cfg["timeframe"],
                "bar_utc": pos.get("bar_utc"),
                "bar_key": pos.get("bar_key"),
                "trade_id": pos["trade_id"],
                "symbol": pos.get("symbol"),
                "entry_price": entry_price,
                "exit_price": round(exit_ref, 4),
                "pnl_pct": round(pnl_pct, 4),
                "bars_held": bars_held,
                "status": "CLOSED",
                "exit_reason": exit_reason,
                "live_orders_enabled": False,
            }
            append_jsonl(signals_path, closed_row)
            append_log(
                log_path,
                f"EXIT | trade_id={pos['trade_id']} | reason={exit_reason} | pnl_pct={pnl_pct:+.2f}% | bars={bars_held}",
            )
            closed_count += 1
        else:
            pos["last_mark"] = mark
            pos["last_pnl_pct"] = round(pnl_pct, 4)
            still_open.append(pos)

    return still_open, closed_count


def make_trade_id(bar_key: str, symbol: Optional[str]) -> str:
    raw = f"{bar_key}:{symbol or 'OPT'}".encode("utf-8")
    return "LAB-" + hashlib.sha1(raw).hexdigest()[:10].upper()


def main() -> None:
    parser = argparse.ArgumentParser(description="15m Fast Paper Lab Runner + TP/SL Exit Tracker")
    parser.add_argument("--config", default="paper_lab_config.json", help="Path to config JSON")
    parser.add_argument("--mock-mark", type=float, default=None, help="Optional mock option mark price for testing")
    args = parser.parse_args()

    cfg = load_json(Path(args.config), {})
    if not cfg:
        raise SystemExit(f"Missing or empty config: {args.config}")

    # Hard safety invariant
    if bool(cfg.get("live_orders_enabled", False)):
        raise SystemExit("SAFETY LOCK: live_orders_enabled must remain false in Fast Paper Lab.")

    storage = cfg["storage"]
    signals_path = Path(storage["signals_file"])
    positions_path = Path(storage["positions_file"])
    log_path = Path(storage["log_file"])

    positions: List[Dict[str, Any]] = load_json(positions_path, [])
    positions, closed_count = evaluate_exits(positions, cfg, signals_path, log_path, mock_mark=args.mock_mark)

    candles, fetch_warn = fetch_delta_15m_candles(limit=120)
    spot = float(candles[-1]["close"]) if candles else None
    closed_candles = drop_forming_candles(candles, datetime.now(timezone.utc).timestamp())
    metrics = compute_atr_metrics(closed_candles, period=14)
    trend, sma = compute_trend(closed_candles, int(cfg["trend"]["sma_period"]))
    quote = fetch_option_quote(
        mock_mark=args.mock_mark, spot=spot, selection=cfg["option_selection"], trend=trend
    )

    tf = cfg.get("timeframe", "15m")
    bar_utc = metrics.get("bar_utc") or utc_now_iso()
    bar_key = f"{tf}:{bar_utc}"

    seen_keys = load_seen_bar_keys(signals_path)
    filters = cfg["filters"]
    atr_ratio = metrics.get("atr_ratio")
    atr_pct = metrics.get("atr_pct")
    spread_pct = quote.get("spread_pct")

    signal = "NO_SIGNAL"
    status = "IDLE"
    trade_id = None
    reject_reason: Optional[str] = None

    if fetch_warn:
        append_log(log_path, fetch_warn)

    if bar_key in seen_keys:
        status = "DUPLICATE_SKIP"
        reject_reason = "DUPLICATE_BAR"
    else:
        reject_reason = compute_reject_reason(atr_ratio, atr_pct, spread_pct, filters, trend)

    if reject_reason is None:
        signal = "PAPER_LONG_ENTRY"
        status = "OPEN"
        trade_id = make_trade_id(bar_key, quote.get("symbol"))
        entry_price = float(quote["ask"])
        pos = {
            "trade_id": trade_id,
            "bar_utc": bar_utc,
            "bar_key": bar_key,
            "symbol": quote.get("symbol"),
            "entry_ts_utc": utc_now_iso(),
            "entry_price": entry_price,
            "bars_held": 0,
            "tp_pct": float(cfg["risk"]["tp_pct"]),
            "sl_pct": float(cfg["risk"]["sl_pct"]),
            "max_hold_bars": int(cfg["risk"]["max_hold_bars"]),
        }
        positions.append(pos)

    save_json(positions_path, positions)

    row = {
        "ts_utc": utc_now_iso(),
        "track": cfg["track"],
        "timeframe": tf,
        "bar_utc": bar_utc,
        "bar_key": bar_key,
        "trade_id": trade_id,
        "status": status,
        "signal": signal,
        "reject_reason": reject_reason,
        "spot": spot,
        "close_15m": metrics.get("close_15m"),
        "atr_ratio": atr_ratio,
        "atr_pct": atr_pct,
        "trend": trend,
        "sma": sma,
        "best_option": quote,
        "spread_gate_pass": (spread_pct is not None and spread_pct <= float(filters["spread_pct_max"])),
        "exit_reason": None,
        "pnl_pct": None,
        "closed_exits_this_run": closed_count,
        "open_positions": len(positions),
        "live_orders_enabled": False,
    }
    append_jsonl(signals_path, row)
    append_log(
        log_path,
        f"{status} | bar_key={bar_key} | sig={signal} | reject={reject_reason} | trend={trend} | atr_ratio={atr_ratio} | atr_pct={atr_pct} | spread={spread_pct} | closed={closed_count} | open={len(positions)}",
    )
    print(json.dumps(row, indent=2))


if __name__ == "__main__":
    main()
