"""Public Kraken Futures data the paper account needs: 1m mark/trade candles (paged), the live
order book, hourly funding history and tickers. No keys, nothing private."""

from __future__ import annotations

import numpy as np

from ..net import Fetcher
from ..sources.kraken import FUT

EMPTY = {k: np.array([]) for k in ("t", "o", "h", "l", "c")}


async def candles_1m(f: Fetcher, symbol: str, frm: float, to: float, kind: str = "mark") -> dict[str, np.ndarray]:
    """Every 1m candle (kind = mark | trade) whose open time is in [frm, to). Kraken returns at
    most 2000 per call and flags `more_candles`, so this pages forward. Mark history goes back
    at least 90 days, so a sleeping laptop does not lose anything."""
    out: list[list[float]] = []
    cur = int(frm)
    end = int(to)
    while cur < end:
        data = await f.get_json(f"{FUT}/api/charts/v1/{kind}/{symbol}/1m", params={"from": cur, "to": end}, retries=4)
        rows = data.get("candles") or []
        if not rows:
            break
        for r in rows:
            t = r["time"] / 1000
            if frm <= t < to and (not out or t > out[-1][0]):
                out.append([t, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])])
        last = rows[-1]["time"] / 1000
        if not data.get("more_candles") or last + 60 <= cur:
            break
        cur = int(last) + 60
    if not out:
        return dict(EMPTY)
    a = np.array(out, dtype=float)
    return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4]}


async def candles(f: Fetcher, symbol: str, res: str, frm: float, to: float) -> dict[str, np.ndarray]:
    data = await f.get_json(f"{FUT}/api/charts/v1/trade/{symbol}/{res}", params={"from": int(frm), "to": int(to)}, retries=3)
    rows = data.get("candles") or []
    if not rows:
        return dict(EMPTY)
    a = np.array([[r["time"] / 1000, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])] for r in rows])
    return {"t": a[:, 0], "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4]}


async def order_book(f: Fetcher, symbol: str) -> dict[str, list[list[float]]]:
    data = await f.get_json(f"{FUT}/derivatives/api/v3/orderbook", params={"symbol": symbol}, retries=3)
    ob = data.get("orderBook") or {}
    bids = sorted(([float(p), float(q)] for p, q in ob.get("bids") or []), key=lambda x: -x[0])
    asks = sorted(([float(p), float(q)] for p, q in ob.get("asks") or []), key=lambda x: x[0])
    return {"bids": bids, "asks": asks}


async def funding(f: Fetcher, symbol: str) -> list[tuple[float, float]]:
    """[(ts, fundingRate)] hourly. fundingRate is USD per contract unit for that hour;
    positive means longs pay shorts."""
    from datetime import datetime

    data = await f.get_json(f"{FUT}/derivatives/api/v4/historicalfundingrates", params={"symbol": symbol}, retries=3)
    out = []
    for r in data.get("rates") or []:
        try:
            ts = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp()
            out.append((ts, float(r["fundingRate"])))
        except (KeyError, ValueError, TypeError):
            continue
    return out
