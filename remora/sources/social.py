"""Social chatter: Bluesky search (keyless) and 4chan /biz/ (the catalog JSON)."""

from __future__ import annotations

import html
import re
import time
from datetime import datetime, timedelta, timezone

from ..net import Fetcher, safe


def _clean(t: str) -> str:
    t = re.sub(r"<br\s*/?>", " ", t or "")
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", html.unescape(t)).strip()


async def bluesky(f: Fetcher, query: str, matcher) -> dict:
    since = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = await safe(
        f.get_json(
            "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts",
            params={"q": query, "limit": 100, "sort": "latest", "lang": "en", "since": since},
            ttl=900,
            retries=1,
        ),
        None,
        "bluesky",
    )
    if data is None:
        return {"ok": False}
    now = time.time()
    posts = []
    for p in data.get("posts", []):
        text = (p.get("record") or {}).get("text", "")
        if not matcher.hits(text):
            continue
        try:
            ts = datetime.fromisoformat(p["indexedAt"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        handle = (p.get("author") or {}).get("handle", "")
        rkey = p.get("uri", "").rsplit("/", 1)[-1]
        posts.append({
            "text": text[:300],
            "likes": p.get("likeCount", 0) or 0,
            "reposts": p.get("repostCount", 0) or 0,
            "ts": ts,
            "url": f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else "",
        })
    p24 = [p for p in posts if now - p["ts"] < 86400]
    top = sorted(posts, key=lambda p: -(p["likes"] + 2 * p["reposts"]))[:8]
    return {
        "ok": True,
        "posts_48h": len(posts),
        "posts_24h": len(p24),
        "engagement_48h": sum(p["likes"] + p["reposts"] for p in posts),
        "samples": top,
    }


async def biz_catalog(f: Fetcher) -> list[dict]:
    pages = await safe(f.get_json("https://a.4cdn.org/biz/catalog.json", ttl=600), [], "4chan")
    threads = []
    for page in pages or []:
        for t in page.get("threads", []):
            text = _clean((t.get("sub") or "") + " " + (t.get("com") or ""))
            for r in t.get("last_replies", []) or []:
                text += " " + _clean(r.get("com") or "")
            threads.append({
                "no": t.get("no"),
                "subject": _clean(t.get("sub") or t.get("com") or "")[:140],
                "text": text,
                "replies": t.get("replies", 0),
                "last_modified": t.get("last_modified", 0),
            })
    return threads


def biz_mentions(threads: list[dict], matcher) -> dict:
    hits = [t for t in threads if matcher.hits(t["text"])]
    return {
        "threads": len(hits),
        "replies": sum(t["replies"] for t in hits),
        "subjects": [
            {"subject": t["subject"], "replies": t["replies"],
             "url": f"https://boards.4chan.org/biz/thread/{t['no']}"}
            for t in sorted(hits, key=lambda t: -t["replies"])[:5]
        ],
    }
