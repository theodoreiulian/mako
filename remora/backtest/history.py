"""Download and cache the market history the replay needs.

Everything is stored under data/history/ so a backtest can be re-run offline:

- candles/{symbol}_{tf}.npz   Kraken trade candles (t, o, h, l, c, v), paged 2000 at a time
- funding/{symbol}.npz        Kraken hourly funding (t, relative rate per hour)
- instruments.json            the contract list at download time (current listings only:
                              contracts Kraken has delisted are missing, so results carry
                              some survivorship bias)
- fear_greed.json             the full Crypto Fear & Greed history

Downloads are incremental: re-running only fetches bars newer than what is cached.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from ..config import DATA_DIR
from ..net import Fetcher, safe
from ..sources import kraken

log = logging.getLogger("remora.backtest.history")

HIST_DIR = DATA_DIR / "history"
FUT = "https://futures.kraken.com"
RES = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
FIELDS = ("t", "o", "h", "l", "c", "v")


def ts(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


def _cpath(symbol: str, tf: str) -> Path:
    return HIST_DIR / "candles" / f"{symbol}_{tf}.npz"


def _fpath(symbol: str) -> Path:
    return HIST_DIR / "funding" / f"{symbol}.npz"


def load_candles(symbol: str, tf: str) -> dict[str, np.ndarray] | None:
    p = _cpath(symbol, tf)
    if not p.exists():
        return None
    z = np.load(p)
    return {k: z[k] for k in FIELDS}


def load_funding(symbol: str) -> dict[str, np.ndarray] | None:
    p = _fpath(symbol)
    if not p.exists():
        return None
    z = np.load(p)
    return {"t": z["t"], "r": z["r"]}


def load_instruments() -> list[dict]:
    p = HIST_DIR / "instruments.json"
    return json.loads(p.read_text()) if p.exists() else []


def load_fear_greed() -> dict[int, int]:
    """day-start timestamp -> index value."""
    p = HIST_DIR / "fear_greed.json"
    if not p.exists():
        return {}
    return {int(k): v for k, v in json.loads(p.read_text()).items()}


async def _candles(f: Fetcher, symbol: str, tf: str, frm: int, to: int) -> np.ndarray:
    step = RES[tf]
    rows: list = []
    cur = frm
    while cur < to:
        data = await safe(
            f.get_json(f"{FUT}/api/charts/v1/trade/{symbol}/{tf}", params={"from": cur, "to": to}, retries=4),
            None, f"hist {symbol} {tf}",
        )
        cs = (data or {}).get("candles") or []
        if not cs:
            if data is None:
                raise RuntimeError(f"candle download failed for {symbol} {tf} at {cur}")
            break
        rows.extend(cs)
        last = cs[-1]["time"] // 1000
        if not data.get("more_candles") or last + step <= cur:
            break
        cur = last + step
    if not rows:
        return np.empty((0, 6))
    arr = np.array([[r["time"] / 1000, r["open"], r["high"], r["low"], r["close"], r["volume"]] for r in rows], float)
    _, idx = np.unique(arr[:, 0], return_index=True)
    return arr[idx]


async def sync_candles(f: Fetcher, symbol: str, tf: str, frm: int, to: int) -> int:
    p = _cpath(symbol, tf)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = load_candles(symbol, tf)
    if old is not None and len(old["t"]):
        have_from, have_to = old["t"][0], old["t"][-1]
        parts = [np.column_stack([old[k] for k in FIELDS])]
        if frm < have_from - RES[tf]:
            parts.insert(0, await _candles(f, symbol, tf, frm, int(have_from)))
        if to > have_to + RES[tf]:
            parts.append(await _candles(f, symbol, tf, int(have_to), to))
        arr = np.concatenate([x for x in parts if len(x)])
        _, idx = np.unique(arr[:, 0], return_index=True)
        arr = arr[idx]
    else:
        arr = await _candles(f, symbol, tf, frm, to)
    np.savez_compressed(p, **{k: arr[:, i] if len(arr) else np.array([]) for i, k in enumerate(FIELDS)})
    return len(arr)


async def sync_funding(f: Fetcher, symbol: str) -> int:
    data = await safe(f.get_json(f"{FUT}/derivatives/api/v4/historicalfundingrates", params={"symbol": symbol}, retries=3),
                      None, f"funding {symbol}")
    rates = (data or {}).get("rates") or []
    p = _fpath(symbol)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = {}
    for r in rates:
        try:
            t = datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp()
            new[t] = float(r["relativeFundingRate"])
        except (KeyError, TypeError, ValueError):
            continue
    old = load_funding(symbol)
    if old is not None:
        for t, r in zip(old["t"], old["r"]):
            new.setdefault(float(t), float(r))
    if not new:
        return 0
    t = np.array(sorted(new))
    np.savez_compressed(p, t=t, r=np.array([new[x] for x in t]))
    return len(t)


async def sync_fear_greed(f: Fetcher) -> int:
    d = await safe(f.get_json("https://api.alternative.me/fng/", params={"limit": 0}), {})
    rows = (d or {}).get("data") or []
    out = {int(r["timestamp"]): int(r["value"]) for r in rows if r.get("timestamp")}
    if out:
        (HIST_DIR / "fear_greed.json").write_text(json.dumps(out))
    return len(out)


# Warm-up needed before the first decision: the live scan looks back 1900 1h bars,
# 1200 4h bars and 400 daily bars, and 672 15m bars.
WARMUP_S = {"15m": 8 * 86400, "1h": 80 * 86400, "4h": 201 * 86400, "1d": 401 * 86400}


async def sync_all(start: str, end: str | None = None, tfs=("15m", "1h", "4h", "1d"), symbols: list[str] | None = None,
                   region: str = "eu", progress=print) -> dict:
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    f = Fetcher(timeout=40)
    try:
        insts, _ = await kraken.get_perpetuals(f, region)
        (HIST_DIR / "instruments.json").write_text(json.dumps([i.to_dict() for i in insts]))
        if symbols:
            insts = [i for i in insts if i.symbol in symbols]
        t0 = ts(start)
        t1 = ts(end) if end else int(time.time())
        await sync_fear_greed(f)
        sem = asyncio.Semaphore(6)
        done = 0
        stats: dict = {}

        async def one(inst):
            nonlocal done
            async with sem:
                st = {}
                for tf in tfs:
                    try:
                        st[tf] = await sync_candles(f, inst.symbol, tf, t0 - WARMUP_S[tf], t1)
                    except Exception as exc:  # noqa: BLE001
                        st[tf] = f"error: {exc}"
                st["funding"] = await sync_funding(f, inst.symbol)
                stats[inst.symbol] = st
                done += 1
                if done % 10 == 0 or done == len(insts):
                    progress(f"[history] {done}/{len(insts)} contracts synced")

        await asyncio.gather(*(one(i) for i in insts))
        return stats
    finally:
        await f.close()
