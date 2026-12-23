"""News collection: crypto RSS feeds, Telegram news channels, exchange
announcements (Binance, Upbit, Kraken) and per-ticker Google News / Bing News search."""

from __future__ import annotations

import asyncio
import calendar
import html
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote_plus

import feedparser

from ..net import Fetcher, safe

RSS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "The Block": "https://www.theblock.co/rss.xml",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/.rss/full/",
    "CryptoPotato": "https://cryptopotato.com/feed/",
    "U.Today": "https://u.today/rss",
    "NewsBTC": "https://www.newsbtc.com/feed/",
    "Bitcoinist": "https://bitcoinist.com/feed/",
    "BeInCrypto": "https://beincrypto.com/feed/",
    "crypto.news": "https://crypto.news/feed/",
    "Kraken Blog": "https://blog.kraken.com/feed",
}

TELEGRAM_CHANNELS = [
    "WatcherGuru",
    "wublockchainenglish",
    "whale_alert_io",
    "CoinDeskGlobal",
    "cointelegraph",
    "db_news",
    "glassnode",
]

MAX_AGE_H = 72

# Symbols that are also everyday words or acronyms. These only match as a
# $CASHTAG, "(SYM)", or via the project name.
AMBIGUOUS = {
    "AI", "ONE", "ME", "OP", "GAS", "SUN", "MOVE", "OPEN", "NOT", "S", "T", "W", "ACE", "ARC",
    "BIO", "CAT", "GPS", "EUR", "GBP", "CHF", "US", "BB", "MU", "CAKE", "PEOPLE", "SUPER", "SOON",
    "USUAL", "NIGHT", "RIVER", "SAGA", "PORTAL", "PIXEL", "GOAT", "PUMP", "FLOW", "GRASS", "MON",
    "SYN", "OPN", "PONS", "WIN", "COOKIE", "ZK", "APE", "SAND", "DOT", "NEAR", "LINK", "COMP",
    "ENS", "BAT", "FET", "FIL", "ICP", "SPX", "ANT", "HYPE", "TRUMP", "XPL", "ZIG", "ROSE",
    "STX", "TREAD", "SPK", "MOG", "MEW", "NEIRO", "TURBO", "CHILLGUY", "LUNA2", "INTC", "AMD",
    "SKHY", "SNDK", "NBIS", "EWY", "EWZ", "SOXL", "SOXS", "US100", "XAU", "XAG", "XCU",
}
COMMON_NAMES = {
    "open", "one", "pump", "river", "saga", "portal", "pixel", "goat", "super", "usual", "night",
    "people", "soon", "cookie", "grass", "flow", "ace", "arc", "bio", "cat", "gas", "sun", "move",
    "maker", "official trump", "trump", "hyperliquid", "plasma", "sonic", "bitcoin", "ethereum",
}
EXTRA_KEYWORDS = {
    "XAU": ["gold"], "PAXG": ["gold"], "XAUT": ["gold"], "GLDX": ["gold"],
    "XAG": ["silver"], "XCU": ["copper"], "WTIOIL": ["crude oil", "oil prices", "WTI"],
    "BRENTOIL": ["crude oil", "oil prices", "Brent"], "NATGAS": ["natural gas"],
    "US100": ["Nasdaq"], "QQQX": ["Nasdaq"], "SPYX": ["S&P 500"],
    "BTC": ["Bitcoin"], "ETH": ["Ethereum", "Ether"], "SOXL": ["semiconductor", "chip stocks"],
    "SOXS": ["semiconductor", "chip stocks"],
}


@dataclass
class Item:
    title: str
    url: str
    source: str
    ts: float
    summary: str = ""
    kind: str = "news"  # news | telegram | announcement | search
    tickers: list[str] = field(default_factory=list)

    def age_h(self) -> float:
        return (time.time() - self.ts) / 3600

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "url": self.url,
            "source": self.source,
            "ts": self.ts,
            "age_h": round(self.age_h(), 1),
            "summary": self.summary[:400],
            "kind": self.kind,
        }


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _entry_ts(e) -> float | None:
    for key in ("published_parsed", "updated_parsed"):
        t = e.get(key)
        if t:
            return float(calendar.timegm(t))
    return None


def parse_feed(text: str, source: str, kind: str = "news") -> list[Item]:
    feed = feedparser.parse(text)
    out = []
    cutoff = time.time() - MAX_AGE_H * 3600
    for e in feed.entries:
        ts = _entry_ts(e)
        if not ts or ts < cutoff:
            continue
        title = _clean(e.get("title", ""))
        src = source
        if kind == "search":
            s = e.get("source")
            if s and getattr(s, "title", None):
                src = s.title
            # Google News appends " - Publisher" to titles.
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
        out.append(Item(title=title, url=e.get("link", ""), source=src, ts=ts,
                        summary=_clean(e.get("summary", ""))[:500], kind=kind))
    return out


async def fetch_rss(f: Fetcher) -> list[Item]:
    async def one(name, url):
        txt = await safe(f.get_text(url, ttl=600, retries=1, timeout=20), "", name)
        return parse_feed(txt, name) if txt else []

    res = await asyncio.gather(*(one(n, u) for n, u in RSS_FEEDS.items()))
    return [i for lst in res for i in lst]


def parse_telegram(page: str, channel: str) -> list[Item]:
    from datetime import datetime

    out = []
    cutoff = time.time() - MAX_AGE_H * 3600
    for block in page.split('class="tgme_widget_message_wrap')[1:]:
        post = re.search(r'data-post="([^"]+)"', block)
        txt = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
        when = re.search(r'<time datetime="([^"]+)"', block)
        if not (post and txt and when):
            continue
        try:
            ts = datetime.fromisoformat(when.group(1)).timestamp()
        except ValueError:
            continue
        if ts < cutoff:
            continue
        text = _clean(txt.group(1).replace("<br/>", " ").replace("<br>", " "))
        if len(text) < 12:
            continue
        out.append(Item(title=text[:280], url=f"https://t.me/{post.group(1)}", source=f"Telegram @{channel}",
                        ts=ts, summary=text[:600], kind="telegram"))
    return out


async def fetch_telegram(f: Fetcher) -> list[Item]:
    async def one(ch):
        page = await safe(f.get_text(f"https://t.me/s/{ch}", ttl=300, retries=1), "", ch)
        return parse_telegram(page, ch) if page else []

    res = await asyncio.gather(*(one(c) for c in TELEGRAM_CHANNELS))
    return [i for lst in res for i in lst]


_UPBIT_TAGS = [
    ("신규 거래지원", "Upbit NEW LISTING"),
    ("거래지원 종료", "Upbit DELISTING"),
    ("유의 종목 지정", "Upbit WARNING designation"),
    ("유의 촉구", "Upbit caution notice"),
    ("유의 종목 지정 해제", "Upbit warning lifted"),
]


async def fetch_announcements(f: Fetcher) -> list[Item]:
    out: list[Item] = []
    cutoff = time.time() - 7 * 86400
    bn = await safe(
        f.get_json("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query",
                   params={"type": 1, "pageNo": 1, "pageSize": 20}, ttl=600),
        {},
    )
    for cat in ((bn or {}).get("data") or {}).get("catalogs", []):
        if cat.get("catalogId") not in (48, 161, 49):  # listings, delistings, news
            continue
        for a in cat.get("articles", []):
            ts = (a.get("releaseDate") or 0) / 1000
            if ts < cutoff:
                continue
            out.append(Item(title=f"Binance: {a.get('title')}",
                            url=f"https://www.binance.com/en/support/announcement/{a.get('code', '')}",
                            source="Binance announcements", ts=ts, kind="announcement"))
    up = await safe(
        f.get_json("https://api-manager.upbit.com/api/v1/announcements",
                   params={"os": "web", "page": 1, "per_page": 30, "category": "trade"}, ttl=600),
        {},
    )
    from datetime import datetime

    for n in ((up or {}).get("data") or {}).get("notices", []):
        title = n.get("title", "")
        label = next((en for ko, en in reversed(_UPBIT_TAGS) if ko in title), None)
        if not label:
            continue
        try:
            ts = datetime.fromisoformat(n.get("listed_at") or n.get("first_listed_at")).timestamp()
        except (TypeError, ValueError):
            continue
        if ts < cutoff:
            continue
        syms = re.findall(r"\(([A-Z0-9]{2,12})\)", title)
        out.append(Item(title=f"{label}: {', '.join(syms) or title}",
                        url=f"https://upbit.com/service_center/notice?id={n.get('id', '')}",
                        source="Upbit notices", ts=ts, kind="announcement"))
    return out


def search_query(inst, cg_name: str | None) -> str:
    sym = inst.base.upper()
    if inst.asset_class == "crypto" or inst.asset_class == "stablecoin":
        name = cg_name or inst.name_hint
        if name and name.upper() != sym:
            q = f'"{name}" crypto'
        else:
            q = f'"{sym}" crypto token'
        return q + " when:3d"
    if inst.asset_class == "stock":
        return f'"{inst.name_hint}" stock when:2d'
    if inst.asset_class == "pre_ipo":
        return f'"{inst.name_hint}" when:4d'
    return f"{inst.name_hint} when:2d"


async def search_news(f: Fetcher, query: str) -> list[Item]:
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    txt = await safe(f.get_text(url, ttl=900, retries=2), "", "gnews")
    items = parse_feed(txt, "Google News", kind="search") if txt else []
    if not items:
        q = query.replace(" when:3d", "").replace(" when:2d", "").replace(" when:4d", "")
        burl = f"https://www.bing.com/news/search?q={quote_plus(q)}&format=rss&qft=interval%3d%228%22"
        txt = await safe(f.get_text(burl, ttl=900, retries=1), "", "bing")
        items = parse_feed(txt, "Bing News", kind="search") if txt else []
    return items[:25]


class Matcher:
    """Decides whether a piece of text is about a given instrument."""

    def __init__(self, inst, cg_name: str | None):
        sym = inst.base.upper().rstrip("X") if inst.asset_class == "stock" and inst.base.endswith("x") else inst.base.upper()
        self.sym = sym
        pats = [rf"\${re.escape(sym)}\b", rf"\({re.escape(sym)}\)"]
        if sym not in AMBIGUOUS and len(sym) >= 3:
            pats.append(rf"(?<![A-Za-z0-9$]){re.escape(sym)}(?![A-Za-z0-9])")
        self.case_sensitive = re.compile("|".join(pats))
        names = []
        for n in [cg_name, inst.name_hint if inst.asset_class != "crypto" else None]:
            if n and len(n) >= 4 and n.lower() not in COMMON_NAMES and n.upper() != sym:
                names.append(re.escape(n))
        for kw in EXTRA_KEYWORDS.get(inst.base.upper(), []):
            names.append(re.escape(kw))
        if cg_name and cg_name.lower() in COMMON_NAMES and cg_name.lower() not in ("bitcoin", "ethereum"):
            names.append(rf"{re.escape(cg_name)}\s+(?:token|coin|price|crypto|network|protocol)")
        if cg_name and cg_name.lower() in ("bitcoin", "ethereum", "hyperliquid", "sonic", "plasma"):
            names.append(re.escape(cg_name))
        self.names = re.compile(r"\b(?:" + "|".join(names) + r")\b", re.I) if names else None

    def hits(self, text: str) -> bool:
        if self.case_sensitive.search(text):
            return True
        return bool(self.names and self.names.search(text))


def dedupe(items: list[Item]) -> list[Item]:
    seen, out = set(), []
    for it in sorted(items, key=lambda x: -x.ts):
        key = re.sub(r"[^a-z0-9]", "", it.title.lower())[:70]
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out
