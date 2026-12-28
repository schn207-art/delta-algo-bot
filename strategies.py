"""Entry rules for the paper lab.

Each rule looks only at closed candles and returns (direction, reason):
direction is "UP" (buy a call), "DOWN" (buy a put) or None, and reason says why there is no trade.
All rules share the same option choice, target, stop and time limit, so results compare entries only.
"""
import hashlib
from typing import Any, Callable, Dict, List, Optional, Tuple

Candles = List[Dict[str, Any]]
Signal = Tuple[Optional[str], Optional[str]]


def closes(candles: Candles) -> List[float]:
    return [float(c["close"]) for c in candles]


def ema(values: List[float], period: int) -> List[float]:
    out = [values[0]]
    k = 2.0 / (period + 1)
    for v in values[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def rsi(values: List[float], period: int) -> List[Optional[float]]:
    """Wilder's RSI, aligned with `values`."""
    out: List[Optional[float]] = [None] * len(values)
    if len(values) <= period:
        return out
    moves = [b - a for a, b in zip(values, values[1:])]
    gain = sum(max(m, 0.0) for m in moves[:period]) / period
    loss = sum(max(-m, 0.0) for m in moves[:period]) / period
    for i in range(period, len(values)):
        if i > period:
            m = moves[i - 1]
            gain = (gain * (period - 1) + max(m, 0.0)) / period
            loss = (loss * (period - 1) + max(-m, 0.0)) / period
        out[i] = 50.0 if gain == loss == 0 else 100.0 * gain / (gain + loss)
    return out


def trend_vol(candles: Candles, info: Dict[str, Any], cfg: Dict[str, Any]) -> Signal:
    """Volatility is rising and high enough: trade in the direction of the average."""
    f, reasons = cfg["filters"], []
    if info["atr_ratio"] is None or info["atr_pct"] is None:
        reasons.append("NO_ATR_DATA")
    else:
        if info["atr_ratio"] < float(f["atr_ratio_min"]):
            reasons.append("ATR_RATIO_LOW")
        if info["atr_pct"] < float(f["atr_pct_min"]):
            reasons.append("ATR_PCT_LOW")
    if info["trend"] is None:
        reasons.append("NO_TREND")
    return (None, "|".join(reasons)) if reasons else (info["trend"], None)


def ema_cross(candles: Candles, info: Dict[str, Any], cfg: Dict[str, Any]) -> Signal:
    """The 9-candle EMA crosses the 21-candle EMA."""
    c = closes(candles)
    if len(c) < 60:
        return None, "NO_SETUP"
    fast, slow = ema(c, 9), ema(c, 21)
    before, now = fast[-2] - slow[-2], fast[-1] - slow[-1]
    if before <= 0 < now:
        return "UP", None
    if before >= 0 > now:
        return "DOWN", None
    return None, "NO_SETUP"


def breakout(candles: Candles, info: Dict[str, Any], cfg: Dict[str, Any]) -> Signal:
    """The close leaves the high-low range of the previous 20 candles."""
    if len(candles) < 21:
        return None, "NO_SETUP"
    prior, last = candles[-21:-1], float(candles[-1]["close"])
    if last > max(float(c["high"]) for c in prior):
        return "UP", None
    if last < min(float(c["low"]) for c in prior):
        return "DOWN", None
    return None, "NO_SETUP"


def rsi_reversal(candles: Candles, info: Dict[str, Any], cfg: Dict[str, Any]) -> Signal:
    """RSI(14) comes back from oversold (below 30) or overbought (above 70)."""
    r = rsi(closes(candles), 14)
    if len(r) < 2 or r[-1] is None or r[-2] is None:
        return None, "NO_SETUP"
    if r[-2] < 30 <= r[-1]:
        return "UP", None
    if r[-2] > 70 >= r[-1]:
        return "DOWN", None
    return None, "NO_SETUP"


def random_pick(candles: Candles, info: Dict[str, Any], cfg: Dict[str, Any]) -> Signal:
    """Coin flip on about 1 candle in 12. A real strategy has to beat this one."""
    n = int(hashlib.sha1(f"random:{candles[-1]['time']}".encode()).hexdigest(), 16)
    if n % 12:
        return None, "NO_SETUP"
    return ("UP" if (n // 12) % 2 else "DOWN"), None


STRATEGIES: Dict[str, Callable[[Candles, Dict[str, Any], Dict[str, Any]], Signal]] = {
    "trend_vol": trend_vol,
    "ema_cross": ema_cross,
    "breakout": breakout,
    "rsi_reversal": rsi_reversal,
    "random": random_pick,
}
DEFAULT_STRATEGY = "trend_vol"  # trades recorded before there were several strategies
