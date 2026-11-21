"""Keyword-based headline sentiment and event tagging.

This is the fallback when no decision model (Jev / Gemini Decision) is
configured. It also tags event types for every headline either way, because
regexes are cheap and precise for things like "hack" or "delist".
"""

from __future__ import annotations

import math
import re
import time

POS = [
    "surge", "surges", "soar", "soars", "rally", "rallies", "jump", "jumps", "gain", "gains", "climb",
    "breakout", "breaks out", "record high", "all-time high", "ath", "approval", "approved", "approves",
    "partnership", "partners with", "lists", "listing", "will list", "launches", "adopt", "adoption",
    "accumulate", "accumulating", "inflow", "inflows", "upgrade", "bullish", "rebound", "rebounds",
    "recover", "recovers", "beat", "beats", "raises", "integrates", "buyback", "burn", "outperform",
    "golden cross", "higher high", "whale buy", "whales buy", "short squeeze", "etf filing", "mainnet",
]
NEG = [
    "plunge", "plunges", "crash", "crashes", "drop", "drops", "fall", "falls", "slump", "slumps", "dump",
    "dumps", "hack", "hacked", "exploit", "exploited", "breach", "lawsuit", "sues", "sued", "charges",
    "delist", "delisting", "outflow", "outflows", "bearish", "sell-off", "selloff", "liquidation",
    "liquidations", "warning", "investigation", "fraud", "ban", "bans", "unlock", "unlocks", "downgrade",
    "misses", "layoffs", "halt", "halts", "outage", "bankrupt", "bankruptcy", "insolvency", "rug",
    "death cross", "lower low", "sinks", "tumbles", "tumble", "slides", "whale sell", "whales sell",
    "dumped", "probe", "fine", "fined", "shut down", "exit scam",
]
_POS = re.compile(r"\b(" + "|".join(map(re.escape, POS)) + r")\b", re.I)
_NEG = re.compile(r"\b(" + "|".join(map(re.escape, NEG)) + r")\b", re.I)

EVENTS = {
    "hack_exploit": r"\b(hack(ed)?|exploit(ed)?|drain(ed)?|breach|stolen|attacker)\b",
    "delisting": r"\b(delist(ing|s|ed)?|removal of .*trading pairs|거래지원 종료|DELISTING)\b",
    "listing": r"\b(will list|lists|listing|new listing|NEW LISTING|launch(es)? .*perpetual|adds? .* to (spot|futures))\b",
    "token_unlock": r"\b(token unlock|unlocks?|vesting|cliff)\b",
    "regulatory": r"\b(SEC|CFTC|regulat\w+|lawsuit|sue[sd]?|court|ban(s|ned)?|sanction\w*|MiCA)\b",
    "etf": r"\bETFs?\b",
    "earnings": r"\b(earnings|revenue|guidance|EPS|quarterly results)\b",
    "partnership": r"\b(partner(s|ship)?|integrat\w+|collaborat\w+|adopt\w*)\b",
    "upgrade_launch": r"\b(mainnet|upgrade|hard fork|launch(es|ed)?|v\d)\b",
    "whale_flow": r"\b(whale|transferred|moved .* to|inflows?|outflows?)\b",
    "macro": r"\b(Fed|FOMC|CPI|inflation|rate cut|rate hike|tariff|Powell|jobs report|NFP)\b",
}
_EVENTS = {k: re.compile(v, re.I) for k, v in EVENTS.items()}


def headline_score(text: str) -> float:
    p, n = len(_POS.findall(text)), len(_NEG.findall(text))
    if p == n == 0:
        return 0.0
    return (p - n) / (p + n)


def event_tags(text: str) -> list[str]:
    return [k for k, rx in _EVENTS.items() if rx.search(text)]


def aggregate(items: list[dict], half_life_h: float = 24.0, scores: list[float] | None = None,
              weights: list[float] | None = None, now: float | None = None) -> dict:
    """Recency-weighted average sentiment in [-1, 1]. `scores` overrides the lexicon."""
    now = time.time() if now is None else now
    num = den = 0.0
    for i, it in enumerate(items):
        s = scores[i] if scores is not None else headline_score(it["title"] + " " + it.get("summary", ""))
        rel = weights[i] if weights is not None else 1.0
        age_h = max(0.0, (now - it["ts"]) / 3600)
        w = math.exp(-age_h * math.log(2) / half_life_h) * rel
        num += s * w
        den += w
    return {"score": round(num / den, 3) if den else 0.0, "weight": round(den, 2)}
