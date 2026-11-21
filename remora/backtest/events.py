"""Event study for every news and social source: does an item predict the price move
of the contract it is about?

For each archived item matched to a contract (same Matcher as the live scan), we enter
15 minutes after the item became available (`ts_avail`) and measure the forward return at
4h, 24h and 72h, minus BTC's return over the same window (market-adjusted; BTC itself is
adjusted against ETH). Items from the same source about the same contract within 4h are
collapsed into one event, so a burst of reposts counts once.

Reported per source, per lexicon direction and per event tag, for TRAIN and HOLDOUT:
the mean market-adjusted return following the item, signed by the item's sentiment
("signed": positive means the headline's tone called the direction right), with a t-stat.
"""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from . import history as H
from .replay import Market, NewsIndex

HORIZONS = (4, 24, 72)
LATENCY = 900


def _px_index(mk: Market, sym: str):
    k = mk.candles[sym]["15m"]
    return k["t"], k["o"]


def _ret(t: np.ndarray, o: np.ndarray, t0: float, h: float) -> float | None:
    i = int(np.searchsorted(t, t0, side="left"))
    j = int(np.searchsorted(t, t0 + h * 3600, side="left"))
    if i >= len(t) or j >= len(t) or t[i] - t0 > 3600 or t[j] - (t0 + h * 3600) > 3600:
        return None
    return float(o[j] / o[i] - 1)


def collect(mk: Market, news: NewsIndex) -> list[dict]:
    px = {s: _px_index(mk, s) for s in mk.candles}
    bench = {s: ("PF_ETHUSD" if s in ("PF_XBTUSD", "PI_XBTUSD") else "PF_XBTUSD") for s in mk.candles}
    out = []
    for sym, items in news.by_sym.items():
        if sym not in px:
            continue
        t, o = px[sym]
        bt, bo = px.get(bench[sym], (None, None))
        last: dict[str, float] = {}
        for it in items:
            src = it["source"].split(":")[0]
            if it["kind"] == "search" and src not in ("Financial Times",):
                src = "Google News (per-ticker search)"
            if it["kind"] == "telegram":
                src = it["source"]
            key = src
            if it["avail"] - last.get(key, -1e18) < 4 * 3600:
                continue
            last[key] = it["avail"]
            t0 = it["avail"] + LATENCY
            rec = {"symbol": sym, "T": it["avail"], "source": src, "lex": it["lex"], "tags": it["tags"],
                   "asset_class": mk.instruments[sym]["asset_class"], "title": it["title"][:120]}
            ok = False
            for h in HORIZONS:
                r = _ret(t, o, t0, h)
                b = _ret(bt, bo, t0, h) if bt is not None else None
                if r is not None and b is not None:
                    rec[f"ar_{h}"] = r - b
                    ok = True
            if ok:
                out.append(rec)
    # Social: Bluesky 48h post-count spikes vs the contract's own trailing median.
    for sym, (ts, vals) in news.social.items():
        if sym not in px or len(ts) < 20:
            continue
        t, o = px[sym]
        bt, bo = px.get(bench[sym], (None, None))
        posts = vals[:, 0].astype(float)
        for i in range(15, len(ts)):
            med = np.median(posts[i - 15:i])
            if posts[i] < 20 or posts[i] < 2.5 * max(1.0, med):
                continue
            rec = {"symbol": sym, "T": float(ts[i]), "source": "Bluesky (post spike)", "lex": 0.0, "tags": ["social_spike"],
                   "asset_class": mk.instruments[sym]["asset_class"], "title": f"{int(posts[i])} posts vs median {med:.0f}"}
            for h in HORIZONS:
                r = _ret(t, o, float(ts[i]) + LATENCY, h)
                b = _ret(bt, bo, float(ts[i]) + LATENCY, h) if bt is not None else None
                if r is not None and b is not None:
                    rec[f"ar_{h}"] = r - b
            out.append(rec)
    return out


def _stat(x: list[float]) -> dict:
    a = np.array([v for v in x if v is not None and math.isfinite(v)])
    if len(a) < 5:
        return {"n": int(len(a))}
    a = np.clip(a, -0.5, 0.5)
    return {"n": int(len(a)), "mean_pct": round(float(a.mean()) * 100, 3),
            "t": round(float(a.mean() / (a.std(ddof=1) / math.sqrt(len(a)))) if a.std() > 0 else 0.0, 2),
            "hit": round(float((a > 0).mean()), 3)}


def summarize(events: list[dict], split: str = "2026-08-01", h: int = 24) -> dict:
    sp = H.ts(split)
    key = f"ar_{h}"
    groups: dict = defaultdict(lambda: {"train": {"signed": [], "raw": [], "pos": [], "neg": []},
                                        "hold": {"signed": [], "raw": [], "pos": [], "neg": []}})
    for e in events:
        if key not in e:
            continue
        per = "train" if e["T"] < sp else "hold"
        v = e[key]
        names = [("source", e["source"])] + [("tag", g) for g in e["tags"]]
        names.append(("class", e["asset_class"]))
        for kind, name in names:
            g = groups[(kind, name)][per]
            g["raw"].append(v)
            if e["lex"] > 0:
                g["pos"].append(v)
                g["signed"].append(v)
            elif e["lex"] < 0:
                g["neg"].append(v)
                g["signed"].append(-v)
    out = {}
    for (kind, name), d in groups.items():
        out[f"{kind}:{name}"] = {per: {k: _stat(v) for k, v in dd.items()} for per, dd in d.items()}
    return out
