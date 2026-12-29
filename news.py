"""Crypto news sentiment from public headline feeds: a simple word count, not real reading.

Each headline scores +1 (good for prices), -1 (bad) or 0. A coin's score is the average of the last day's
headlines, newer ones counting more, pulled towards 0 when there are few. It runs from -1 to +1.
"""
import html
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

FEEDS = ["https://cointelegraph.com/rss", "https://www.coindesk.com/arc/outboundfeeds/rss/", "https://decrypt.co/feed"]
HALF_LIFE = 6 * 3600
MAX_AGE = 24 * 3600
GOOD = """surge surges surged soar soars soared jump jumps jumped rally rallies rallied climb climbs climbed gain gains gained rise rises rose
rebound rebounds recover recovers recovery record high highs bull bullish breakout inflow inflows approve approves approved approval adopt adopts
adoption launch launches partnership upgrade upgrades buy buys bought accumulate accumulates accumulation boost boosts wins win support supports
expand expands outperform outperforms optimism optimistic milestone""".split()
BAD = """crash crashes crashed plunge plunges plunged drop drops dropped fall falls fell slump slumps slide slides slid sink sinks tumble tumbles
decline declines declined loss losses lose loses low lows bear bearish outflow outflows hack hacks hacked hacker exploit exploited exploits scam
scams fraud steal steals stolen theft lawsuit sue sues sued charges charged ban bans banned reject rejects rejected delay delays delayed probe
investigation liquidation liquidations liquidated selloff sell sells dump dumps fear fears warning warns warn risk risks attack attacks war tariff
tariffs slip slips slipped worst malware strikes shut bankruptcy bankrupt collapse collapses crisis penalty fine fined sanctions bombs withhold""".split()
COINS = {
    "BTCUSD": "bitcoin btc", "ETHUSD": "ethereum ether eth", "SOLUSD": "solana sol", "XRPUSD": "xrp ripple", "BNBUSD": "bnb binance", "DOGEUSD": "dogecoin doge",
    "LTCUSD": "litecoin ltc", "LINKUSD": "chainlink", "BCHUSD": "bch", "UNIUSD": "uniswap uni", "AAVEUSD": "aave", "ADAUSD": "cardano ada",
    "AVAXUSD": "avalanche avax", "DOTUSD": "polkadot", "SUIUSD": "sui", "NEARUSD": "",
}
# Headlines without any of these words are not about crypto and are left out
TOPIC = set("crypto cryptocurrency cryptocurrencies token tokens stablecoin stablecoins blockchain defi etf etfs altcoin altcoins fed coinbase".split()) | {w for v in COINS.values() for w in v.split()}


def words(title: str) -> List[str]:
    return re.findall(r"[a-z]+", title.lower().replace("sell-off", "selloff"))


def judge(title: str) -> int:
    found = words(title)
    total = sum(w in GOOD for w in found) - sum(w in BAD for w in found)
    return (total > 0) - (total < 0)


def parse(xml: str) -> List[Dict[str, Any]]:
    items = []
    for block in re.findall(r"<item\b.*?</item>", xml, re.S)[:100]:
        def field(name: str) -> str:
            m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.S)
            return html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
        try:
            at = int(parsedate_to_datetime(field("pubDate")).timestamp())
        except (TypeError, ValueError):
            continue
        title = re.sub(r"\s+", " ", field("title"))[:160]
        if title and TOPIC & set(words(title)):
            coins = [c for c, names in COINS.items() if set(names.split()) & set(words(title))]
            items.append({"at": at, "title": title, "score": judge(title), "coins": coins})
    return items


def load() -> List[Dict[str, Any]]:
    """Headlines from every feed that answers, newest first."""
    def fetch(url: str) -> List[Dict[str, Any]]:
        req = urllib.request.Request(url, headers={"User-Agent": "DeltaAlgoBot-Lab/2.0"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return parse(resp.read(3_000_000).decode("utf-8", "replace"))
        except (OSError, ValueError) as exc:
            print(f"News feed not loaded: {url.split('/')[2]}: {type(exc).__name__}")
            return []

    with ThreadPoolExecutor(len(FEEDS)) as pool:
        found = {i["title"]: i for items in pool.map(fetch, FEEDS) for i in items}
    return sorted(found.values(), key=lambda i: -i["at"])


def scores(items: List[Dict[str, Any]], at: float) -> Dict[str, Optional[float]]:
    """Sentiment known at time `at`: "ALL" for the market, and a coin's own score where it has headlines."""
    recent = [i for i in items if 0 <= at - i["at"] <= MAX_AGE]
    if not recent:
        return {}
    out: Dict[str, Optional[float]] = {}
    for coin, names in [("ALL", None)] + list(COINS.items()):
        mine = recent if names is None else [i for i in recent if coin in i["coins"]]
        if mine:
            weights = [0.5 ** ((at - i["at"]) / HALF_LIFE) for i in mine]
            out[coin] = round(sum(w * i["score"] for w, i in zip(weights, mine)) / (sum(weights) + 0.5), 3)
    return out


if __name__ == "__main__":
    import time

    headlines = load()
    for h in headlines[:25]:
        print(f"{h['score']:+d} {h['title']}")
    print(len(headlines), scores(headlines, time.time()))
