"""Public Kraken Futures data the bot needs: candles, the live order book and funding history. No keys."""

from __future__ import annotations

import numpy as np

from ..net import Fetcher
from ..sources.kraken import FUT

EMPTY = {k: np.array([]) for k in ("t", "o", "h", "l", "c")}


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
