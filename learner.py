"""Learner: scores every scout signal from past results, and takes only those it expects to profit.

The scouts keep trading by fixed rules, so their data stays clean. The Learner sits on top. For each signal
it predicts the result after costs from the idea, exit rule, coin, time of day and market conditions. Once a
day it learns from every scout trade that closed the day before. Older days slowly count for less.

Fills are strict: the Learner enters at the next candle's open, not at the close that gave the signal. With
the easier fill it looked profitable in tests, but only because small coins still showed an old price.

The model is a ridge regression kept as running sums, so learning a day needs no history. It was started from
6.9 million replayed scout trades (April 2024 to December 2026). Paper trading only: nothing here can place an order.

Extra keys on scout rows: w cost of waiting for the next open (%), k the Learner's expected result (%).
"""
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import run_fast_paper_lab as lab

MODEL = Path("learner_model.json")
CLIP = 3.0  # one huge result must not teach too much
BANDS = [-0.3, -0.2, -0.1, 0.0]  # expected result, percent of the position
MIXED = (0, 1, 2, 3, 6, 7, 8)  # conditions whose effect may differ per idea


def clip(v: float, m: float) -> float:
    return max(-m, min(m, v))


def features(cfg: Dict[str, Any], r: Dict[str, Any]) -> List[Tuple[int, float]]:
    """(position, value) of everything the model knows about a trade when it opens. live-engine.js has a copy."""
    f, d, ideas = r["f"], r["d"], list(cfg["strategies"])
    s, x, c = ideas.index(r["s"]), list(cfg["exit_rules"]).index(r["x"]), list(cfg["symbols"]).index(r["c"])
    n, atr = len(ideas), max(f["atr"], 0.01)
    num = [clip(math.log(atr / 0.2), 2), clip(f["atrx"] - 1, 1.5), clip(math.log(f["vol"] + 0.1), 3) / 2, d * f["trend"], clip(d * (f["rsi"] - 50) / 20, 2), clip(d * f["z"] / 2, 2),
           clip(d * f["h1"] / (atr * 3.5), 3), clip(d * f["d1"] / (atr * 17), 3), clip(d * f["btc1"] / 0.5, 3), d]
    out = [(0, 1.0)] + [(1 + i, float(v)) for i, v in enumerate(num)]
    out += [(11 + r["t"] // 3600 % 24 // 4, 1.0), (17 + s * 3 + x, 1.0), (17 + 3 * n + c, 1.0)]
    return out + [(33 + 3 * n + s * 7 + j, float(num[m])) for j, m in enumerate(MIXED)]


def score(weights: List[float], found: List[Tuple[int, float]]) -> float:
    return sum(weights[i] * v for i, v in found)


def result(r: Dict[str, Any]) -> float:
    """After-cost result in percent of the position, entering at the next open."""
    return r["p"] - r["w"]


def solve(a: List[float], b: List[float], ridge: float) -> List[float]:
    """Weights from the running sums, by Cholesky decomposition. `a` holds the lower triangle row by row."""
    n = len(b)
    low: List[List[float]] = []
    for i in range(n):
        start, row = i * (i + 1) // 2, []
        for j in range(i + 1):
            v = a[start + j] + ((1.0 if i == 0 else ridge) if i == j else 0.0)
            v -= math.fsum(p * q for p, q in zip(row, low[j])) if j < i else math.fsum(p * p for p in row)
            row.append(math.sqrt(v) if i == j else v / low[j][j])
        low.append(row)
    y: List[float] = []
    for i in range(n):
        y.append((b[i] - sum(low[i][j] * y[j] for j in range(i))) / low[i][i])
    w = [0.0] * n
    for i in reversed(range(n)):
        w[i] = (y[i] - sum(low[j][i] * w[j] for j in range(i + 1, n))) / low[i][i]
    return w


def summary(rows: List[Dict[str, Any]], key: str) -> Dict[str, List[float]]:
    """{name: [trades, average expected, average real]}"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(r[key], []).append(r)
    return {k: [len(g), round(sum(r["k"] for r in g) / len(g), 3), round(sum(result(r) for r in g) / len(g), 3)] for k, g in groups.items()}


def learn(cfg: Dict[str, Any], model: Dict[str, Any], folder: Path, today: str) -> Optional[Dict[str, Any]]:
    """Learn every finished day before `today`. Returns what the last day showed, if there was a new one."""
    day, note = datetime.fromisoformat(model["through"]), None
    a, b = model["a"], model["b"]
    fade = 0.5 ** (1 / cfg["learner"]["half_life_days"])
    while (day := day + timedelta(days=1)).strftime("%Y-%m-%d") < today:
        name = day.strftime("%Y-%m-%d")
        path = folder / f"{name}.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []
        rows = [r for r in rows if "w" in r]
        model["through"] = name
        if not rows:
            continue
        a, b = [v * fade for v in a], [v * fade for v in b]
        for r in rows:
            found, y = features(cfg, r), clip(result(r), CLIP)
            for i, v in found:
                b[i] += v * y
                base = i * (i + 1) // 2
                for j, u in found:
                    if j <= i:
                        a[base + j] += v * u
        known = [r for r in rows if "k" in r]
        note = {"day": name, "trades": len(rows), "ideas": summary(known, "s"), "coins": summary(known, "c")}
    if note:
        model["a"], model["b"] = [float(f"{v:.7g}") for v in a], [float(f"{v:.7g}") for v in b]
        model["w"] = [round(v, 6) for v in solve(model["a"], model["b"], cfg["learner"]["ridge"])]
    return note


def update(cfg: Dict[str, Any], state: Dict[str, Any], old: Dict[str, Any], rows: List[Dict[str, Any]]) -> str:
    """Score this run's new trades with what was known before the run, book its finished trades, then learn.

    Changes `state` and `rows` in place. Call it before the rows are saved, and `study` after."""
    model, opts = lab.load_json(MODEL, {}), cfg["learner"]
    mine = old or {"started_utc": state["at_utc"], "n": 0, "won": 0, "pct": 0.0, "usd": 0.0, "bands": [[0, 0.0] for _ in range(len(BANDS) + 1)], "recent": [], "days": []}
    trades = json.loads(state["open"])
    begin = lab.parse_iso(mine["started_utc"])
    for t in trades + rows:
        if "k" not in t and t["t"] >= begin:
            t["k"] = round(score(model["w"], features(cfg, t)), 3)
    for r in rows:
        if "k" not in r or "w" not in r:
            continue
        made = result(r)
        band = mine["bands"][sum(r["k"] > edge for edge in BANDS)]
        band[0], band[1] = band[0] + 1, round(band[1] + made, 3)
        if r["k"] > opts["min_score_pct"]:
            dollars = made * cfg["symbols"][r["c"]]["leverage"] / 100 * cfg["margin_usd"]
            mine["n"], mine["won"] = mine["n"] + 1, mine["won"] + (made > 0)
            mine["pct"], mine["usd"] = round(mine["pct"] + made, 3), round(mine["usd"] + dollars, 2)
            mine["recent"] = [{**{k: r[k] for k in ("ts_utc", "s", "x", "c", "d", "t", "e", "m", "r", "k")}, "p": round(made, 3), "u": round(dollars, 2)}] + mine["recent"][:99]
    state["open"], state["learner"] = json.dumps(trades, separators=(",", ":")), mine
    mine["w"], mine["through"] = model["w"], model["through"]
    return f"LEARNER | taken={mine['n']} | open={sum(t.get('k', -9) > opts['min_score_pct'] for t in trades)} | learned to {model['through']}"


def study(cfg: Dict[str, Any], state: Dict[str, Any], folder: Path) -> str:
    """Once a day has fully closed, learn from it."""
    model = lab.load_json(MODEL, {})
    before = model["through"]
    note = learn(cfg, model, folder, datetime.fromtimestamp(state["next_bar"], timezone.utc).strftime("%Y-%m-%d"))
    if model["through"] == before:
        return ""
    MODEL.write_text(json.dumps(model, separators=(",", ":")), encoding="utf-8")
    state["learner"]["w"], state["learner"]["through"] = model["w"], model["through"]
    if note:
        state["learner"]["days"] = [note] + state["learner"]["days"][:29]
    return f"LEARNER | learned {note['trades'] if note else 0} trades up to {model['through']}"
