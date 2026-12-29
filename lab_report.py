import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List


def load_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    raw = path.read_text(encoding="utf-8-sig").strip()
    if not raw:
        return default
    return json.loads(raw)


def load_jsonl_rows(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Fast Paper Lab Win-Rate Report")
    parser.add_argument("--signals", default="paper_lab_signals.jsonl", help="Path to signals JSONL")
    parser.add_argument("--positions", default="paper_lab_positions.json", help="Path to open positions JSON")
    args = parser.parse_args()

    signals_path = Path(args.signals)
    positions_path = Path(args.positions)

    everything = load_jsonl_rows(signals_path)
    all_positions = load_json_safe(positions_path, [])
    for market in ("options", "futures", "hourly"):
        # Candle rows carry the decisions for both markets
        rows = [r for r in everything if (r.get("market") or "options") == market or (market == "futures" and "futures_decisions" in r)]
        report(market, signals_path, rows, [p for p in all_positions if (p.get("market") or "options") == market])


def report(market: str, signals_path: Path, rows: List[Dict[str, Any]], open_positions: List[Dict[str, Any]]) -> None:

    # Deduplicate closed trades by trade_id if present
    closed_by_id: Dict[str, Dict[str, Any]] = {}
    closed_fallback: List[Dict[str, Any]] = []

    for r in rows:
        if r.get("status") == "CLOSED":
            tid = r.get("trade_id")
            if tid:
                closed_by_id[str(tid)] = r
            else:
                closed_fallback.append(r)

    closed_trades = list(closed_by_id.values()) + closed_fallback
    pnls = [float(r["pnl_pct"]) for r in closed_trades if r.get("pnl_pct") is not None]

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    reasons = Counter(str(r.get("exit_reason") or "UNKNOWN") for r in closed_trades)
    statuses = Counter(str(r.get("status") or "UNKNOWN") for r in rows)

    rejects = Counter(
        reason
        for r in rows
        for text in [r.get("reject_reason") or "", *(r.get("futures_decisions" if market == "futures" else "decisions") or {}).values()]
        for reason in str(text).split("|")
        if reason and not reason.startswith("BUY_") and reason not in ("LONG", "SHORT")
    )

    total_closed = len(closed_trades)
    win_rate = (len(wins) / total_closed * 100.0) if total_closed > 0 else None
    avg_pnl = (sum(pnls) / len(pnls)) if pnls else None
    avg_win = (sum(wins) / len(wins)) if wins else None
    avg_loss = (sum(losses) / len(losses)) if losses else None

    print(f"=== FAST PAPER LAB REPORT: {market.upper()} ===")
    print(f"Signals file   : {signals_path} (rows={len(rows)})")
    print(f"Status counts  : {dict(statuses)}")
    print(f"Reject reasons : {dict(rejects)}")
    print(f"Open positions : {len(open_positions)}")
    print(f"Closed trades  : {total_closed}")
    print(f"Exit reasons   : {dict(reasons)}")
    print(f"Win rate       : {f'{win_rate:.2f}%' if win_rate is not None else 'N/A (0 closed trades)'}")
    print(f"Avg PnL        : {f'{avg_pnl:+.2f}%' if avg_pnl is not None else 'N/A'}")
    print(f"Avg Win / Loss : {f'{avg_win:+.2f}%' if avg_win is not None else 'N/A'} / {f'{avg_loss:+.2f}%' if avg_loss is not None else 'N/A'}")

    label = lambda r: f"{r.get('strategy') or 'trend_vol'}/{r.get('exit_rule') or 'standard'}"
    names = sorted({label(r) for r in closed_trades})
    if names:
        print("--- By strategy and exit rule ---")
    for name in names:
        mine = [float(r["pnl_pct"]) for r in closed_trades if label(r) == name and r.get("pnl_pct") is not None]
        if mine:
            print(f"{name:<22} : trades={len(mine)} win={sum(p > 0 for p in mine) / len(mine) * 100:.0f}% avg={sum(mine) / len(mine):+.2f}%")


if __name__ == "__main__":
    main()
