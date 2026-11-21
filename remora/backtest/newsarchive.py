"""Historical archive of every news and social source the live scan reads.

Each live source is mapped to the best public archive of it:

| Live source                         | Archive used here                                     |
|-------------------------------------|-------------------------------------------------------|
| RSS: CryptoPotato, NewsBTC,         | WordPress REST API (exact publish time, title, excerpt)|
|      Bitcoinist, crypto.news        |                                                       |
| RSS: Cointelegraph, The Block,      | Article sitemaps (URL slug as title; <lastmod> as the |
|      U.Today, Decrypt, Bitcoin Mag, | time, which is never earlier than publication, so no  |
|      Kraken Blog                    | look-ahead)                                           |
| RSS: CoinDesk, BeInCrypto           | Google News, `site:` + date-bounded queries            |
| Financial Times (new)               | Google News `site:ft.com`, date-bounded, per tradfi    |
|                                     | underlying plus markets/crypto/macro topics           |
| Telegram news channels              | t.me/s/<channel>?before=<id> paging                   |
| Binance / Upbit announcements       | Their paged announcement APIs                         |
| Google/Bing per-ticker search       | Google News with after:/before: per ticker per week   |
| Bluesky                             | searchPosts with since/until, one 48h window per day  |
| 4chan /biz/                         | No usable public archive search (recorded as a gap)   |

Every item gets `ts_avail`, the earliest time the replay may use it. For
sources with exact timestamps it is the publish time. Google News archive
dates are day-precision, so those items only become visible 24h later.
"""

from __future__ import annotations

import asyncio
import calendar
import html
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser

from ..net import Fetcher, safe
from .history import HIST_DIR, load_instruments, ts

log = logging.getLogger("remora.backtest.news")
DB = HIST_DIR / "news.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  url TEXT PRIMARY KEY, source TEXT, kind TEXT, ts_pub REAL, ts_avail REAL,
  title TEXT, summary TEXT, query_symbol TEXT
);
CREATE INDEX IF NOT EXISTS items_avail ON items(ts_avail);
CREATE INDEX IF NOT EXISTS items_sym ON items(query_symbol, ts_avail);
CREATE TABLE IF NOT EXISTS social (
  symbol TEXT, source TEXT, t0 REAL, t1 REAL, posts INTEGER, engagement INTEGER, samples TEXT,
  PRIMARY KEY (symbol, source, t1)
);
CREATE TABLE IF NOT EXISTS progress (task TEXT PRIMARY KEY, done INTEGER, note TEXT, at REAL);
"""


def conn() -> sqlite3.Connection:
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=60)
    c.executescript(SCHEMA)
    return c


def _done(task: str) -> bool:
    with conn() as c:
        r = c.execute("SELECT done FROM progress WHERE task=?", (task,)).fetchone()
    return bool(r and r[0])


def _mark(task: str, note: str = "") -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO progress VALUES (?,?,?,?)", (task, 1, note, time.time()))


def _save(rows: list[tuple]) -> int:
    if not rows:
        return 0
    with conn() as c:
        c.executemany("INSERT OR IGNORE INTO items VALUES (?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def _clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _slug_title(url: str) -> str:
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"\.html?$", "", slug)
    slug = re.sub(r"-\d{4,}$", "", slug)
    return slug.replace("-", " ").strip()


def _iso(s: str) -> float | None:
    try:
        return datetime.fromisoformat(s.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _weeks(start: int, end: int, days: int = 7):
    t = start
    while t < end:
        yield t, min(end, t + days * 86400)
        t += days * 86400


def _d(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------- WordPress
WP_OUTLETS = {
    "CryptoPotato": "https://cryptopotato.com",
    "NewsBTC": "https://www.newsbtc.com",
    "Bitcoinist": "https://bitcoinist.com",
    "crypto.news": "https://crypto.news",
}


async def wp_outlet(f: Fetcher, name: str, base: str, start: int, end: int) -> int:
    n = 0
    for w0, w1 in _weeks(start, end):
        task = f"wp:{name}:{w0}"
        if _done(task):
            continue
        page, rows = 1, []
        while True:
            data = await safe(f.get_json(f"{base}/wp-json/wp/v2/posts", params={
                "after": datetime.fromtimestamp(w0, timezone.utc).isoformat()[:19],
                "before": datetime.fromtimestamp(w1, timezone.utc).isoformat()[:19],
                "per_page": 100, "page": page, "_fields": "date_gmt,title,link,excerpt"}, retries=2), None, name)
            if not data or not isinstance(data, list):
                break
            for p in data:
                t = _iso(p["date_gmt"] + "+00:00")
                if t:
                    rows.append((p["link"], name, "news", t, t, _clean(p["title"]["rendered"]),
                                 _clean((p.get("excerpt") or {}).get("rendered", ""))[:500], None))
            if len(data) < 100:
                break
            page += 1
        n += _save(rows)
        _mark(task, str(len(rows)))
    return n


# ---------------------------------------------------------------- sitemaps
SITEMAP_OUTLETS = {
    "Cointelegraph": ("https://cointelegraph.com/sitemap.xml", r"/sitemap/articles/(\d{4})-(\d{1,2})\.xml"),
    "The Block": ("https://www.theblock.co/sitemap.xml", r"post_type_post_\d+\.xml"),
    "U.Today": ("https://u.today/sitemap.xml", r"sitemap\.xml\?page=\d+"),
    "Decrypt": ("https://decrypt.co/sitemap_index.xml", r"post-sitemap\d*\.xml"),
    "Bitcoin Magazine": ("https://bitcoinmagazine.com/sitemap.xml", r"post-sitemap\d*\.xml"),
    "Kraken Blog": ("https://blog.kraken.com/sitemap_index.xml", r"post-sitemap\d*\.xml"),
}
_URL_RX = re.compile(r"<url>\s*<loc>\s*(.*?)\s*</loc>(?:(?!</url>).)*?<lastmod>\s*(.*?)\s*</lastmod>", re.S)


async def sitemap_outlet(f: Fetcher, name: str, index: str, pat: str, start: int, end: int) -> int:
    task = f"sitemap:{name}:{start}:{end}"
    if _done(task):
        return 0
    txt = await safe(f.get_text(index, retries=2, timeout=40), "", name)
    maps = [m for m in re.findall(r"<loc>\s*(.*?)\s*</loc>", txt) if re.search(pat, m)]
    m_month = re.compile(r"(\d{4})-(\d{1,2})\.xml")
    keep = []
    for m in maps:
        mm = m_month.search(m)
        if mm and "cointelegraph" in m:
            y, mo = int(mm.group(1)), int(mm.group(2))
            first = datetime(y, mo, 1, tzinfo=timezone.utc).timestamp()
            if first > end or first + 32 * 86400 < start:
                continue
        keep.append(html.unescape(m))
    n = 0
    for m in keep:
        body = await safe(f.get_text(m, retries=2, timeout=60), "", f"{name} map")
        rows = []
        for url, lm in _URL_RX.findall(body):
            t = _iso(lm)
            if t is None or t < start - 3 * 86400 or t > end:
                continue
            # <lastmod> moves when an old article is edited. When the URL carries the
            # publish date, drop articles that were only re-touched.
            ud = re.search(r"(20\d\d)[/-](\d\d)[/-](\d\d)", url)
            if ud:
                pub = datetime(int(ud.group(1)), int(ud.group(2)), int(ud.group(3)), tzinfo=timezone.utc).timestamp()
                if t - pub > 3 * 86400:
                    continue
            title = re.sub(r"^20\d\d \d\d \d\d ", "", _slug_title(url))
            if len(title) < 12:
                continue
            rows.append((url, name, "news", t, t, title, "", None))
        n += _save(rows)
    _mark(task, str(n))
    return n


# ---------------------------------------------------------------- Google News (dated)
def _gn_items(xml: str, source: str, kind: str, sym: str | None) -> list[tuple]:
    feed = feedparser.parse(xml)
    rows = []
    for e in feed.entries:
        tt = e.get("published_parsed")
        if not tt:
            continue
        t = float(calendar.timegm(tt))
        title = _clean(e.get("title", ""))
        src = getattr(e.get("source"), "title", None) or source
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        # Archive results carry day precision: only usable once the day is over.
        avail = t + 86400 if tt.tm_min == 0 and tt.tm_sec == 0 else t
        rows.append((e.get("link", "") + (f"#{sym}" if sym else ""), f"{source}:{src}", kind, t, avail, title,
                     _clean(e.get("summary", ""))[:300], sym))
    return rows


async def gnews(f: Fetcher, q: str, w0: int, w1: int, source: str, kind: str, sym: str | None) -> int:
    task = f"gn:{source}:{sym}:{q}:{w0}"
    if _done(task):
        return 0
    query = f"{q} after:{_d(w0)} before:{_d(w1 + 86400)}"
    url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    txt = await safe(f.get_text(url, retries=3, timeout=30), None, "gnews-hist")
    if txt is None:
        return 0
    n = _save(_gn_items(txt, source, kind, sym))
    _mark(task, str(n))
    return n


def ticker_query(inst: dict) -> str:
    """Same query the live per-ticker search uses, without the when: window."""
    from types import SimpleNamespace

    from ..sources import news as live

    return re.sub(r"\s+when:\d+d$", "", live.search_query(SimpleNamespace(**inst), None))


FT_TOPICS = ["markets", "bitcoin OR crypto", "Federal Reserve OR inflation OR interest rates", "oil OR gold OR commodities",
             "stocks OR equities OR Wall Street", "dollar OR euro OR currencies"]


# ---------------------------------------------------------------- Telegram
async def telegram(f: Fetcher, channel: str, start: int) -> int:
    task = f"tg:{channel}:{start}"
    if _done(task):
        return 0
    before, n = None, 0
    for _ in range(4000):
        url = f"https://t.me/s/{channel}" + (f"?before={before}" if before else "")
        page = await safe(f.get_text(url, retries=3), "", channel)
        if not page:
            break
        rows, ids, oldest = [], [], None
        for block in page.split('class="tgme_widget_message_wrap')[1:]:
            post = re.search(r'data-post="[^/"]+/(\d+)"', block)
            txt = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', block, re.S)
            when = re.search(r'<time datetime="([^"]+)"', block)
            if not (post and when):
                continue
            ids.append(int(post.group(1)))
            t = _iso(when.group(1))
            if t is None:
                continue
            oldest = t if oldest is None else min(oldest, t)
            if not txt:
                continue
            text = _clean(txt.group(1).replace("<br/>", " ").replace("<br>", " "))
            if len(text) >= 12:
                rows.append((f"https://t.me/{channel}/{post.group(1)}", f"Telegram @{channel}", "telegram", t, t,
                             text[:280], text[:600], None))
        n += _save(rows)
        if not ids or (oldest is not None and oldest < start):
            break
        nb = min(ids)
        if before is not None and nb >= before:
            break
        before = nb
        await asyncio.sleep(0.4)
    _mark(task, str(n))
    return n


# ---------------------------------------------------------------- announcements
async def binance_announcements(f: Fetcher, start: int) -> int:
    """The list endpoint pages all catalogs at once and carries releaseDate."""
    task = f"binance2:{start}"
    if _done(task):
        return 0
    n, finished = 0, set()
    for page in range(1, 40):
        d = await safe(f.get_json("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query",
                                  params={"type": 1, "pageNo": page, "pageSize": 50}, retries=2), {}, "binance")
        rows = []
        for cat in ((d or {}).get("data") or {}).get("catalogs", []):
            cid = cat.get("catalogId")
            if cid not in (48, 161, 49) or cid in finished:
                continue
            arts = cat.get("articles") or []
            if not arts:
                finished.add(cid)
            for a in arts:
                t = (a.get("releaseDate") or 0) / 1000
                if not t:
                    continue
                if t < start:
                    finished.add(cid)
                rows.append((f"https://www.binance.com/en/support/announcement/{a.get('code', '')}", "Binance announcements",
                             "announcement", t, t, f"Binance: {a.get('title')}", "", None))
        n += _save(rows)
        if len(finished) == 3:
            break
    _mark(task, str(n))
    return n


_UPBIT_TAGS = [("신규 거래지원", "Upbit NEW LISTING"), ("거래지원 종료", "Upbit DELISTING"),
               ("유의 종목 지정", "Upbit WARNING designation"), ("유의 촉구", "Upbit caution notice"),
               ("유의 종목 지정 해제", "Upbit warning lifted")]


async def upbit_announcements(f: Fetcher, start: int) -> int:
    task = f"upbit:{start}"
    if _done(task):
        return 0
    n = 0
    for page in range(1, 60):
        d = await safe(f.get_json("https://api-manager.upbit.com/api/v1/announcements",
                                  params={"os": "web", "page": page, "per_page": 30, "category": "trade"}, retries=2), {}, "upbit")
        notices = ((d or {}).get("data") or {}).get("notices") or []
        if not notices:
            break
        rows, oldest = [], None
        for x in notices:
            title = x.get("title", "")
            t = _iso(x.get("listed_at") or x.get("first_listed_at") or "")
            if t is None:
                continue
            oldest = t if oldest is None else min(oldest, t)
            label = next((en for ko, en in reversed(_UPBIT_TAGS) if ko in title), None)
            if not label:
                continue
            syms = re.findall(r"\(([A-Z0-9]{2,12})\)", title)
            rows.append((f"https://upbit.com/service_center/notice?id={x.get('id', '')}", "Upbit notices", "announcement",
                         t, t, f"{label}: {', '.join(syms) or title}", "", None))
        n += _save(rows)
        if oldest is not None and oldest < start:
            break
    _mark(task, str(n))
    return n


# ---------------------------------------------------------------- Bluesky
async def bluesky(f: Fetcher, sym: str, query: str, start: int, end: int, step_h: int = 48) -> int:
    from types import SimpleNamespace

    from ..sources import news as live

    task = f"bsky:{sym}:{start}:{end}:{step_h}"
    if _done(task):
        return 0
    inst = next((i for i in load_instruments() if i["symbol"] == sym), None)
    matcher = live.Matcher(SimpleNamespace(**inst), None) if inst else None
    rows = []
    t1 = start
    while t1 <= end:
        t0 = t1 - 48 * 3600
        data = await safe(f.get_json("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts", params={
            "q": query, "limit": 100, "sort": "latest", "lang": "en",
            "since": datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "until": datetime.fromtimestamp(t1, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}, retries=2), None, "bsky")
        if data is not None:
            posts = [p for p in data.get("posts", []) if not matcher or matcher.hits((p.get("record") or {}).get("text", ""))]
            eng = sum((p.get("likeCount") or 0) + (p.get("repostCount") or 0) for p in posts)
            top = sorted(posts, key=lambda p: -((p.get("likeCount") or 0) + 2 * (p.get("repostCount") or 0)))[:3]
            rows.append((sym, "bluesky", t0, t1, len(posts), eng,
                         json.dumps([(p.get("record") or {}).get("text", "")[:200] for p in top])))
        t1 += step_h * 3600
    with conn() as c:
        c.executemany("INSERT OR REPLACE INTO social VALUES (?,?,?,?,?,?,?)", rows)
    _mark(task, str(len(rows)))
    return len(rows)


# ---------------------------------------------------------------- driver
async def build(start: str, end: str | None = None, parts: tuple = ("wp", "sitemap", "telegram", "announce", "gnews_outlets",
                                                                     "ft", "gnews_tickers", "bluesky"),
                progress=print, symbols: list[str] | None = None) -> dict:
    from ..sources.news import TELEGRAM_CHANNELS

    t0 = ts(start)
    t1 = ts(end) if end else int(time.time())
    f = Fetcher(timeout=40)
    out: dict = {}
    insts = load_instruments()
    if symbols:
        insts = [i for i in insts if i["symbol"] in symbols]
    try:
        jobs = []
        if "wp" in parts:
            jobs += [("wp:" + n, wp_outlet(f, n, b, t0, t1)) for n, b in WP_OUTLETS.items()]
        if "sitemap" in parts:
            jobs += [("sitemap:" + n, sitemap_outlet(f, n, ix, pat, t0, t1)) for n, (ix, pat) in SITEMAP_OUTLETS.items()]
        if "telegram" in parts:
            jobs += [("tg:" + ch, telegram(f, ch, t0)) for ch in TELEGRAM_CHANNELS]
        if "announce" in parts:
            jobs += [("binance", binance_announcements(f, t0)), ("upbit", upbit_announcements(f, t0))]

        async def run(name, coro):
            try:
                out[name] = await coro
            except Exception as exc:  # noqa: BLE001
                out[name] = f"error: {exc}"
            progress(f"[news] {name}: {out[name]}")

        await asyncio.gather(*(run(n, c) for n, c in jobs))

        # Google News queries are throttled hard: run them one week at a time.
        gq: list[tuple] = []
        weeks = list(_weeks(t0, t1))
        if "gnews_outlets" in parts:
            for site, label in (("coindesk.com", "CoinDesk"), ("beincrypto.com", "BeInCrypto")):
                for w0, w1 in _weeks(t0, t1, 2):
                    gq.append((f"site:{site} crypto", w0, w1, label, "news", None))
        if "ft" in parts:
            for w0, w1 in weeks:
                for topic in FT_TOPICS:
                    gq.append((f"site:ft.com {topic}", w0, w1, "Financial Times", "news", None))
            for i in insts:
                if i["asset_class"] in ("stock", "index", "commodity", "forex", "pre_ipo"):
                    for w0, w1 in weeks:
                        gq.append((f'site:ft.com "{i["name_hint"]}"', w0, w1, "Financial Times", "search", i["symbol"]))
        if "gnews_tickers" in parts:
            for i in insts:
                q = ticker_query(i)
                for w0, w1 in _weeks(t0, t1, 14):
                    gq.append((q, w0, w1, "Google News", "search", i["symbol"]))
        sem = asyncio.Semaphore(6)
        done = 0

        async def g(q, w0, w1, src, kind, sym):
            nonlocal done
            async with sem:
                await gnews(f, q, w0, w1, src, kind, sym)
                await asyncio.sleep(0.35)
            done += 1
            if done % 250 == 0:
                progress(f"[news] google news {done}/{len(gq)}")

        await asyncio.gather(*(g(*x) for x in gq))
        out["google_news_queries"] = len(gq)

        if "bluesky" in parts:
            from ..sources import news as live
            from types import SimpleNamespace
            bsem = asyncio.Semaphore(8)
            bdone = 0

            async def b(i):
                nonlocal bdone
                inst = SimpleNamespace(**i)
                bq = (f"${i['equity_ticker']}" if i.get("equity_ticker") else i["name_hint"]) \
                    if i["asset_class"] not in ("crypto", "stablecoin") else live.Matcher(inst, None).sym
                if i["base"].upper() in ("XBT",):
                    bq = "bitcoin"
                async with bsem:
                    await bluesky(f, i["symbol"], bq, t0, t1)
                bdone += 1
                if bdone % 10 == 0:
                    progress(f"[news] bluesky {bdone}/{len(insts)} tickers")

            await asyncio.gather(*(b(i) for i in insts))
        out["4chan_biz"] = "no public archive with date-bounded search; excluded from replay"
        return out
    finally:
        await f.close()


def counts() -> dict:
    with conn() as c:
        rows = c.execute("SELECT source, kind, COUNT(*), MIN(ts_pub), MAX(ts_pub) FROM items GROUP BY source, kind").fetchall()
        soc = c.execute("SELECT source, COUNT(*), SUM(posts) FROM social GROUP BY source").fetchall()
    agg: dict = {}
    for src, kind, n, lo, hi in rows:
        key = src.split(":")[0] if src.startswith(("Google News", "Financial Times", "CoinDesk", "BeInCrypto")) else src
        a = agg.setdefault(key, {"n": 0, "from": lo, "to": hi})
        a["n"] += n
        a["from"], a["to"] = min(a["from"], lo), max(a["to"], hi)
    return {"items": {k: {"n": v["n"], "from": _d(v["from"]), "to": _d(v["to"])} for k, v in sorted(agg.items())},
            "social": {s: {"windows": n, "posts": p} for s, n, p in soc}}
