"""Local web server: the Sunday trades page and its small REST API."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import webbrowser
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import storage, weekend_scan
from .analysis import weekend as W
from .config import (
    WEB_DIR,
    clear_kraken_credentials,
    keys,
    kraken_credentials,
    kraken_credentials_status,
    load_settings,
    save_kraken_credentials,
    update_settings,
)
from .crash import CRASH_STAGES, PERP_CRASH_STAGES, CrashScanner, PerpCrashScanner, research_perp, research_ticker
from .crash import macro as crash_macro
from .crash import universe as crash_universe
from .net import Fetcher, safe
from .portfolio import PORTFOLIO_STAGES, PortfolioAnalyzer, sync_portfolio_fast
from .sources import kraken as kraken_fut
from .sources import kraken_account as kraken_acct
from .sources import kraken_trade as kraken_tr

log = logging.getLogger("remora")


class Hub:
    """Fan-out of crash scan events to every connected browser tab."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.history: list[dict] = []
        self.scanner: CrashScanner | PerpCrashScanner | None = None
        self.mode: str = "spot"
        self.task: asyncio.Task | None = None

    def emit(self, ev: dict) -> None:
        self.history.append(ev)
        self.history = self.history[-400:]
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()


crash_hub = Hub()
portfolio_hub = Hub()
_catalog_cache: dict = {"ts": 0.0, "items": []}
_perp_catalog_cache: dict = {"ts": 0.0, "region": "", "items": []}
_macro_cache: dict = {"ts": 0.0, "data": None}
_perp_macro_cache: dict = {"ts": 0.0, "data": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init()
    yield
    if crash_hub.running and crash_hub.scanner:
        crash_hub.scanner.cancelled = True
    if portfolio_hub.running and portfolio_hub.scanner:
        portfolio_hub.scanner.cancelled = True


app = FastAPI(title="Remora", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/settings")
async def get_settings():
    return load_settings().to_dict()


@app.post("/api/settings")
async def post_settings(patch: dict):
    s = update_settings(load_settings(), patch, persist=True)
    return s.to_dict()


@app.get("/api/weekend")
async def weekend_latest():
    return {"latest": weekend_scan.latest(), "schedule": W.schedule(time.time())}


@app.post("/api/weekend/scan")
async def weekend_run():
    return await weekend_scan.run(load_settings())


# ---------- Crash Dips & Spot xStocks Research API ----------

@app.get("/api/crash/status")
async def crash_status():
    s = load_settings()
    k = keys()
    active_mode = crash_hub.mode if crash_hub.running else s.crash_mode
    active_order = (
        [k_ for k_, _ in PERP_CRASH_STAGES]
        if (crash_hub.running and crash_hub.mode == "perps")
        else [k_ for k_, _ in CRASH_STAGES]
    )
    return {
        "running": crash_hub.running,
        "mode": active_mode,
        "running_mode": crash_hub.mode if crash_hub.running else None,
        "scan_id": crash_hub.scanner.scan_id if crash_hub.scanner else None,
        "stages": crash_hub.scanner.stage_state if (crash_hub.scanner and crash_hub.running) else None,
        "stage_order": active_order,
        "spot_stage_order": [k_ for k_, _ in CRASH_STAGES],
        "perp_stage_order": [k_ for k_, _ in PERP_CRASH_STAGES],
        "keys": {"gemini": bool(k.gemini)},
        "settings": s.to_dict(),
    }


@app.post("/api/crash/scan")
async def start_crash_scan(request: Request):
    if crash_hub.running:
        raise HTTPException(409, "A crash dip scan is already running")
    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    s = load_settings()
    patch = {}
    mode = s.crash_mode
    if isinstance(body, dict):
        if body.get("mode") in ("spot", "perps"):
            mode = body["mode"]
            patch["crash_mode"] = mode
        if body.get("spot_capital_eur"):
            patch["spot_capital_eur"] = body["spot_capital_eur"]
        if body.get("scope") in ("core", "all"):
            patch["crash_scan_scope"] = body["scope"]
        for key in ("capital_eur", "risk_profile", "max_positions", "region"):
            if body.get(key) is not None:
                patch[key] = body[key]
    if patch:
        s = update_settings(s, patch, persist=True)
    scope = (body or {}).get("scope") if isinstance(body, dict) else None
    crash_hub.history = []
    crash_hub.mode = mode
    if mode == "perps":
        scanner: CrashScanner | PerpCrashScanner = PerpCrashScanner(s, crash_hub.emit)
    else:
        scanner = CrashScanner(s, crash_hub.emit, scope=scope)
    crash_hub.scanner = scanner

    async def runner():
        try:
            await scanner.run()
        except Exception:  # noqa: BLE001 - already reported through SSE
            pass

    crash_hub.task = asyncio.create_task(runner())
    return {"scan_id": scanner.scan_id, "mode": mode, "scope": getattr(scanner, "scope", "all")}


@app.post("/api/crash/scan/cancel")
async def cancel_crash_scan():
    if crash_hub.running and crash_hub.scanner:
        crash_hub.scanner.cancelled = True
        crash_hub.task.cancel()
        crash_hub.emit({
            "type": "error",
            "mode": crash_hub.mode,
            "msg": "Crash scan cancelled",
            "scan_id": crash_hub.scanner.scan_id,
        })
        storage.finish_crash_scan(crash_hub.scanner.scan_id, "cancelled", {}, [])
    return {"ok": True}


@app.get("/api/crash/events")
async def crash_events(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    if crash_hub.running:
        for ev in crash_hub.history:
            q.put_nowait(ev)
    crash_hub.subs.add(q)

    async def stream():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            crash_hub.subs.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/crash/latest")
async def latest_crash_scan(mode: str = "spot"):
    from .crash.pipeline import _sanitize_json

    m = mode if mode in ("spot", "perps") else "spot"
    sc = storage.get_crash_scan(mode=m)
    if not sc:
        return JSONResponse({"scan": None, "mode": m})
    return {"scan": _sanitize_json(sc), "mode": m}


@app.get("/api/crash/macro")
async def crash_macro_live(refresh: bool = False, mode: str = "spot"):
    from .crash.pipeline import _sanitize_json

    m_mode = mode if mode in ("spot", "perps") else "spot"
    if m_mode == "perps":
        if not refresh and _perp_macro_cache["data"] and (time.time() - _perp_macro_cache["ts"] < 300):
            return {"macro": _perp_macro_cache["data"], "mode": "perps"}
        f = Fetcher()
        try:
            m = await crash_macro.analyze_perp_macro(f)
            pub = _sanitize_json({k: v for k, v in m.items() if not k.startswith("_")})
            _perp_macro_cache.update(ts=time.time(), data=pub)
            return {"macro": pub, "mode": "perps"}
        finally:
            await f.close()

    if not refresh and _macro_cache["data"] and (time.time() - _macro_cache["ts"] < 600):
        return {"macro": _macro_cache["data"], "mode": "spot"}
    f = Fetcher()
    try:
        m = await crash_macro.analyze_macro(f)
        pub = _sanitize_json({k: v for k, v in m.items() if not k.startswith("_")})
        _macro_cache.update(ts=time.time(), data=pub)
        return {"macro": pub, "mode": "spot"}
    finally:
        await f.close()


@app.get("/api/crash/catalog")
async def crash_catalog(mode: str = "spot"):
    m_mode = mode if mode in ("spot", "perps") else "spot"
    if m_mode == "perps":
        reg = load_settings().region
        if _perp_catalog_cache["items"] and _perp_catalog_cache["region"] == reg and (time.time() - _perp_catalog_cache["ts"] < 600):
            return {"items": _perp_catalog_cache["items"], "mode": "perps", "total_count": len(_perp_catalog_cache["items"])}
        f = Fetcher()
        try:
            insts, _ = await kraken_fut.get_perpetuals(f, reg)
            tks = await safe(kraken_fut.get_tickers(f), {}, "perp cat tickers")
            items = []
            for i in insts:
                tk = (tks or {}).get(i.symbol) or {}
                items.append({
                    "symbol": i.symbol,
                    "base": i.base,
                    "display": i.base[:-1].upper() + "x" if (i.asset_class == "stock" and i.base.upper().endswith("X")) else i.base.upper(),
                    "name": i.name_hint,
                    "asset_class": i.asset_class,
                    "category": i.category,
                    "max_leverage": i.max_leverage,
                    "region_ok": i.region_ok,
                    "volume_usd": float(tk.get("volumeQuote") or 0.0),
                })
            items.sort(key=lambda x: (-x["volume_usd"], x["symbol"]))
            _perp_catalog_cache.update(ts=time.time(), region=reg, items=items)
            return {"items": items, "mode": "perps", "total_count": len(items)}
        finally:
            await f.close()

    if _catalog_cache["items"] and (time.time() - _catalog_cache["ts"] < 900):
        return {"items": _catalog_cache["items"], "mode": "spot"}
    f = Fetcher()
    try:
        all_spot, convert_cat = await crash_universe.fetch_kraken_xstocks(f)
        items = sorted(
            convert_cat.values(),
            key=lambda x: (
                0 if x["tradability"] == "online_24_7" else 1 if x["tradability"] == "spot_market_hours" else 2,
                x["underlying"],
            ),
        )
        _catalog_cache.update(ts=time.time(), items=items)
        return {"items": items, "spot_count": len(all_spot), "total_count": len(items), "mode": "spot"}
    finally:
        await f.close()


@app.get("/api/crash/research/{ticker}")
async def crash_research(ticker: str, refresh: bool = False, ai: bool = False, mode: str = "spot"):
    m_mode = mode if mode in ("spot", "perps") else "spot"
    try:
        if m_mode == "perps":
            data = await research_perp(ticker, load_settings(), force_refresh=refresh, run_ai_deep=ai)
        else:
            data = await research_ticker(ticker, load_settings(), force_refresh=refresh, run_ai_deep=ai)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("research failed for %s (%s)", ticker, m_mode)
        raise HTTPException(500, f"Research failed for {ticker}: {exc}") from exc
    return {"research": data, "mode": m_mode}


# ---------- Portfolio Manager (Kraken Pro Read-Only) API ----------

@app.get("/api/portfolio/status")
async def portfolio_status():
    creds = kraken_credentials_status()
    snap = storage.get_latest_portfolio_snapshot()
    spot_scan = storage.get_crash_scan(mode="spot")
    perp_scan = storage.get_crash_scan(mode="perps")
    k = keys()
    return {
        "running": portfolio_hub.running,
        "scan_id": portfolio_hub.scanner.scan_id if portfolio_hub.scanner else None,
        "stages": portfolio_hub.scanner.stage_state if (portfolio_hub.scanner and portfolio_hub.running) else None,
        "stage_order": [k_ for k_, _ in PORTFOLIO_STAGES],
        "credentials": creds,
        "keys": {"gemini": bool(k.gemini)},
        "has_snapshot": snap is not None,
        "last_synced_at": (snap or {}).get("created_at"),
        "last_analyzed_at": ((snap or {}).get("summary") or {}).get("analyzed_at"),
        "crash_scans": {
            "spot_ts": (spot_scan or {}).get("finished_at"),
            "perp_ts": (perp_scan or {}).get("finished_at"),
        },
        "settings": load_settings().to_dict(),
    }


@app.get("/api/portfolio")
async def get_portfolio():
    creds = kraken_credentials_status()
    snap = storage.get_latest_portfolio_snapshot()
    if not snap:
        return {
            "connected": False,
            "credentials": creds,
            "combined": {
                "spot_connected": False,
                "futures_connected": False,
                "total_value_eur": 0.0,
                "overall_health_score": 0.0,
            },
            "spot": {"connected": False, "summary": {}, "positions": [], "dust_positions": []},
            "derivatives": {"connected": False, "account": {}, "positions": []},
            "audit": {"overall_health_score": 0.0, "alerts": [], "top_swaps": [], "idle_cash_ideas": []},
            "lookup": {"spot_by_underlying": {}, "spot_by_asset": {}, "deriv_by_symbol": {}},
        }
    payload = dict(snap["payload"] or {})
    payload["credentials"] = creds
    return payload


@app.post("/api/portfolio/sync")
async def sync_portfolio():
    return await sync_portfolio_fast(load_settings())


@app.post("/api/portfolio/analyze")
async def start_portfolio_analysis():
    if portfolio_hub.running:
        raise HTTPException(409, "Portfolio analysis is already running")
    creds = kraken_credentials_status()
    if not creds["any_configured"]:
        raise HTTPException(400, "Connect at least one read-only Kraken Pro API key first")
    s = load_settings()
    portfolio_hub.history = []
    analyzer = PortfolioAnalyzer(s, portfolio_hub.emit)
    portfolio_hub.scanner = analyzer

    async def runner():
        try:
            await analyzer.run()
        except Exception:  # noqa: BLE001 - reported via SSE
            pass

    portfolio_hub.task = asyncio.create_task(runner())
    return {"scan_id": analyzer.scan_id}


@app.post("/api/portfolio/analyze/cancel")
async def cancel_portfolio_analysis():
    if portfolio_hub.running and portfolio_hub.scanner:
        portfolio_hub.scanner.cancelled = True
        portfolio_hub.task.cancel()
        portfolio_hub.emit({
            "type": "error",
            "msg": "Portfolio analysis cancelled",
            "scan_id": portfolio_hub.scanner.scan_id,
        })
    return {"ok": True}


@app.get("/api/portfolio/events")
async def portfolio_events(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    if portfolio_hub.running:
        for ev in portfolio_hub.history:
            q.put_nowait(ev)
    portfolio_hub.subs.add(q)

    async def stream():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            portfolio_hub.subs.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.post("/api/portfolio/credentials")
async def set_portfolio_credentials(request: Request):
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "Invalid JSON payload") from exc
    if not isinstance(body, dict):
        raise HTTPException(400, "JSON object required")

    spot_key = (body.get("spot_key") or "").strip()
    spot_secret = (body.get("spot_secret") or "").strip()
    fut_key = (body.get("futures_key") or "").strip()
    fut_secret = (body.get("futures_secret") or "").strip()
    test_only = bool(body.get("test_only"))

    existing = kraken_credentials()
    eff_spot_key = spot_key or existing.get("spot_key") or ""
    eff_spot_sec = spot_secret or existing.get("spot_secret") or ""
    eff_fut_key = fut_key or existing.get("futures_key") or ""
    eff_fut_sec = fut_secret or existing.get("futures_secret") or ""

    testing_spot = bool(spot_key or spot_secret or (test_only and eff_spot_key and eff_spot_sec))
    testing_fut = bool(fut_key or fut_secret or (test_only and eff_fut_key and eff_fut_sec))

    if not testing_spot and not testing_fut:
        raise HTTPException(400, "Provide Spot or Futures API key and secret")

    test_results: dict[str, Any] = {}
    f = Fetcher()
    try:
        if testing_spot:
            if not eff_spot_key or not eff_spot_sec:
                test_results["spot"] = {"ok": False, "error": "Both Spot API key and secret are required"}
            else:
                test_results["spot"] = await kraken_acct.KrakenSpotReadClient(f, eff_spot_key, eff_spot_sec).test_connection()
        if testing_fut:
            if not eff_fut_key or not eff_fut_sec:
                test_results["futures"] = {"ok": False, "error": "Both Futures API key and secret are required"}
            else:
                test_results["futures"] = await kraken_acct.KrakenFuturesReadClient(f, eff_fut_key, eff_fut_sec).test_connection()
    finally:
        await f.close()

    all_ok = all(r.get("ok") for r in test_results.values())
    if not all_ok:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "test_results": test_results,
                "credentials": kraken_credentials_status(),
                "detail": "; ".join(
                    f"{k}: {v.get('error')}" for k, v in test_results.items() if not v.get("ok")
                ),
            },
        )

    if not test_only:
        save_kraken_credentials(
            spot_key=spot_key or None,
            spot_secret=spot_secret or None,
            futures_key=fut_key or None,
            futures_secret=fut_secret or None,
        )

    return {
        "ok": True,
        "test_results": test_results,
        "credentials": kraken_credentials_status(),
    }


@app.delete("/api/portfolio/credentials/{venue}")
async def delete_portfolio_credentials(venue: str):
    v = (venue or "all").lower()
    if v not in ("spot", "futures", "derivatives", "all"):
        raise HTTPException(400, "Invalid venue (expected spot, futures, or all)")
    status = clear_kraken_credentials(v)
    return {"ok": True, "credentials": status}


@app.post("/api/portfolio/sync-capital")
async def sync_portfolio_capital():
    snap = storage.get_latest_portfolio_snapshot()
    if not snap:
        snap_payload = await sync_portfolio_fast(load_settings())
    else:
        snap_payload = snap.get("payload") or {}

    patch: dict[str, float] = {}
    spot_val = ((snap_payload.get("spot") or {}).get("summary") or {}).get("total_value_eur")
    deriv_eq = ((snap_payload.get("derivatives") or {}).get("account") or {}).get("margin_equity_eur")
    if (snap_payload.get("spot") or {}).get("connected") and spot_val and float(spot_val) >= 25.0:
        patch["spot_capital_eur"] = round(float(spot_val), 2)
    if (snap_payload.get("derivatives") or {}).get("connected") and deriv_eq and float(deriv_eq) >= 10.0:
        patch["capital_eur"] = round(float(deriv_eq), 2)

    s = update_settings(load_settings(), patch, persist=True) if patch else load_settings()
    return {"ok": True, "updated": patch, "settings": s.to_dict()}


# ---------- Direct Order Execution & Interactive Trade Context API ----------

def _trade_err_response(exc: kraken_tr.KrakenTradeError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={"ok": False, "detail": str(exc), "permission_error": exc.permission_error},
    )


def _candles_to_bars(ohlc: dict, limit: int = 380) -> list[list]:
    import numpy as np

    c = ohlc.get("c")
    if c is None or len(c) == 0:
        return []
    o, h, l, v, t = ohlc["o"], ohlc["h"], ohlc["l"], ohlc["v"], ohlc["t"]
    n = len(c)
    start = max(0, n - limit)
    px_last = float(c[-1])
    dec = 2 if px_last >= 1000 else 3 if px_last >= 100 else 4 if px_last >= 1 else 6
    out = []
    for i in range(start, n):
        s20 = round(float(np.mean(c[i - 19 : i + 1])), dec) if i >= 19 else None
        s50 = round(float(np.mean(c[i - 49 : i + 1])), dec) if i >= 49 else None
        s200 = round(float(np.mean(c[i - 199 : i + 1])), dec) if i >= 199 else None
        out.append([
            int(t[i]),
            round(float(o[i]), dec),
            round(float(h[i]), dec),
            round(float(l[i]), dec),
            round(float(c[i]), dec),
            round(float(v[i]), 2),
            s20,
            s50,
            s200,
        ])
    return out


async def _fetch_spot_candles(f: Fetcher, symbol: str, pair: str, asset_class: str | None, tf: str, bars: int) -> list[list]:
    from .crash import equity_data
    from .crash import universe as cu

    if tf == "1d" and asset_class == "tokenized_asset":
        u, _ = cu.normalize_user_ticker(symbol)
        ohlc, _, _ = await equity_data.fetch_nasdaq_history(f, cu.underlying_to_nasdaq(u), u in cu.KNOWN_ETFS, days=max(400, bars + 60))
        if len(ohlc.get("c", [])) >= 10:
            return _candles_to_bars(ohlc, limit=bars)

    interval_map = {"15m": 15, "1h": 60, "4h": 240, "1d": 1440}
    iv = interval_map.get(tf, 240)
    pair_q = (pair or "").strip()
    if pair_q:
        params: dict[str, str | int] = {"pair": pair_q.replace("/", ""), "interval": iv}
        if asset_class == "tokenized_asset":
            params["asset_class"] = "tokenized_asset"
        js = await safe(f.get_json(f"{kraken_acct.SPOT_BASE}/0/public/OHLC", params=params, ttl=120), {}, f"spot ohlc {pair_q}")
        res = (js or {}).get("result") or {}
        rows = next((val for key, val in res.items() if key != "last" and isinstance(val, list)), [])
        if rows:
            import numpy as np
            arr = np.array([[float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[6])] for r in rows], dtype=float)
            return _candles_to_bars({"t": arr[:, 0], "o": arr[:, 1], "h": arr[:, 2], "l": arr[:, 3], "c": arr[:, 4], "v": arr[:, 5]}, limit=bars)
    return []


@app.get("/api/trade/candles/{venue}/{symbol}")
async def trade_candles(venue: str, symbol: str, tf: str = "4h", bars: int = 350):
    from .crash.pipeline import _sanitize_json

    s = load_settings()
    v = venue.lower()
    sym = symbol.strip().upper()
    tf_c = tf if tf in ("15m", "1h", "4h", "1d") else "4h"
    lim = max(40, min(500, bars))

    f = Fetcher()
    try:
        if v == "derivatives":
            ohlc = await safe(kraken_fut.get_candles(f, sym, tf_c, lim), {}, f"trade candles {sym}")
            return {"venue": v, "symbol": sym, "tf": tf_c, "candles": _sanitize_json(_candles_to_bars(ohlc or {}, limit=lim))}
        # Spot: resolve pair & asset_class from portfolio or xstocks
        snap = storage.get_latest_portfolio_snapshot()
        payload = (snap or {}).get("payload") or {}
        pos = next(
            (p for p in (payload.get("spot") or {}).get("positions") or [] if sym in (str(p.get("asset") or "").upper(), str(p.get("underlying") or "").upper())),
            None,
        )
        pair = (pos or {}).get("pair") or ""
        ac = "tokenized_asset" if (pos or {}).get("asset_type") == "xstock" else None
        if not pair:
            xlist, _ = await safe(crash_universe.fetch_kraken_xstocks(f), ([], {}), "xstocks pair")
            for xi in xlist or []:
                if sym in (xi.underlying.upper(), xi.base.upper()):
                    pair = xi.pair
                    ac = "tokenized_asset"
                    break
        if not pair and ac is None:
            pair = f"{sym}USD"
        out = await _fetch_spot_candles(f, sym, pair, ac, tf_c, lim)
        if not out:
            # Fallback to Kraken Perpetual candles if Spot OHLC empty
            p_sym = "PF_XBTUSD" if sym == "BTC" else f"PF_{sym}USD"
            ohlc = await safe(kraken_fut.get_candles(f, p_sym, tf_c, lim), {}, f"spot fb candles {sym}")
            out = _candles_to_bars(ohlc or {}, limit=lim)
        return {"venue": "spot", "symbol": sym, "tf": tf_c, "candles": _sanitize_json(out)}
    finally:
        await f.close()


@app.get("/api/trade/context/{venue}/{symbol}")
async def trade_context(venue: str, symbol: str, tf: str | None = None, bars: int = 350):
    from .crash.pipeline import _sanitize_json

    s = load_settings()
    v = venue.lower()
    sym_raw = symbol.strip()
    sym_u = sym_raw.upper()
    snap = storage.get_latest_portfolio_snapshot()
    pf_payload = (snap or {}).get("payload") or {}
    combined = pf_payload.get("combined") or {}

    f = Fetcher()
    try:
        eurusd = combined.get("eurusd") or await safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") or 1.08

        if v == "derivatives":
            tf_c = tf if tf in ("15m", "1h", "4h", "1d") else "4h"
            insts, _ = await safe(kraken_fut.get_perpetuals(f, s.region), ([], []), "trade ctx perps")
            inst = next((i for i in insts if i.symbol.upper() == sym_u or i.base.upper() == sym_u), None)
            resolved_sym = inst.symbol if inst else sym_u

            tks, ohlc = await asyncio.gather(
                safe(kraken_fut.get_tickers(f), {}, "trade ctx tks"),
                safe(kraken_fut.get_candles(f, resolved_sym, tf_c, min(500, bars)), {}, "trade ctx candles"),
            )
            tk = (tks or {}).get(resolved_sym) or {}
            bid, ask = float(tk.get("bid") or 0), float(tk.get("ask") or 0)
            mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
            mark = float(tk.get("markPrice") or tk.get("last") or mid or 0.0)
            pos = next((p for p in (pf_payload.get("derivatives") or {}).get("positions") or [] if str(p.get("symbol") or "").upper() == resolved_sym.upper()), None)

            perp_scan = storage.get_crash_scan(mode="perps")
            scan_rec = next((r for r in (perp_scan or {}).get("results") or [] if str(r.get("symbol") or "").upper() == resolved_sym.upper()), None)
            an = (pos or {}).get("analysis") or scan_rec or storage.get_research_cache(f"PERP:{resolved_sym}:r={s.region}:ai=0", max_age_s=7200) or {}

            deriv_acct = (pf_payload.get("derivatives") or {}).get("account") or {}
            disp = (
                (inst.base[:-1].upper() + "x" if (inst.asset_class == "stock" and inst.base.upper().endswith("X")) else inst.base.upper())
                if inst
                else resolved_sym
            )
            spec = {
                "symbol": resolved_sym,
                "display": disp,
                "name": (inst.name_hint if inst else None) or (an.get("name")) or disp,
                "asset_class": inst.asset_class if inst else "crypto",
                "tick_size": inst.tick_size if inst else 0.01,
                "min_qty": inst.min_qty if inst else 0.001,
                "max_leverage": inst.max_leverage if inst else 10.0,
                "maint_margin": inst.maint_margin if inst else 0.05,
                "is_inverse": resolved_sym.upper().startswith(("PI_", "FI_")),
                "region_ok": inst.region_ok if inst else True,
            }
            fh = tk.get("relativeFundingRate")
            ticker_out = {
                "price": mark,
                "mark": mark,
                "index": float(tk.get("indexPrice") or mark),
                "bid": bid or None,
                "ask": ask or None,
                "spread_pct": round((ask - bid) / mark * 100.0, 3) if (bid > 0 and ask > 0 and mark > 0) else None,
                "chg_24h_pct": float(tk["change24h"]) if tk.get("change24h") is not None else None,
                "funding_8h_pct": round(float(fh) * 8 * 100.0, 4) if fh is not None else None,
            }
            account_out = {
                "equity_eur": deriv_acct.get("margin_equity_eur") or s.capital_eur,
                "available_margin_eur": deriv_acct.get("available_margin_eur") or s.capital_eur,
                "eurusd": eurusd,
                "fee_rate": s.taker_fee,
            }
            return _sanitize_json({
                "venue": "derivatives",
                "symbol": resolved_sym,
                "tf": tf_c,
                "available_tfs": ["15m", "1h", "4h", "1d"],
                "candles": _candles_to_bars(ohlc or {}, limit=bars),
                "spec": spec,
                "ticker": ticker_out,
                "position": pos,
                "open_orders": (pos or {}).get("open_orders") or [],
                "account": account_out,
                "analysis": an,
                "dry_run": s.trading_dry_run,
            })

        # Spot context (xStock or Crypto)
        tf_c = tf if tf in ("1h", "4h", "1d") else "1d"
        spot_positions = (pf_payload.get("spot") or {}).get("positions") or []
        pos = next(
            (
                p for p in spot_positions
                if sym_u in (str(p.get("asset") or "").upper(), str(p.get("underlying") or "").upper(), str(p.get("xstock") or "").upper())
            ),
            None,
        )
        spot_scan = storage.get_crash_scan(mode="spot")
        scan_rec = next(
            (
                r for r in (spot_scan or {}).get("results") or []
                if sym_u in (str(r.get("underlying") or "").upper(), str(r.get("xstock") or "").upper())
            ),
            None,
        )

        xstocks_list, convert_cat = await safe(crash_universe.fetch_kraken_xstocks(f), ([], {}), "trade ctx xstocks")
        x_inst = next((x for x in xstocks_list or [] if sym_u in (x.underlying.upper(), x.base.upper())), None)
        u_clean, _ = crash_universe.normalize_user_ticker(sym_raw)
        is_xstock = bool(x_inst or (pos or {}).get("asset_type") == "xstock" or u_clean in (convert_cat or {}) or scan_rec)

        pair = (pos or {}).get("pair") or (x_inst.pair if x_inst else "") or (scan_rec or {}).get("pair") or ""
        ac = "tokenized_asset" if is_xstock else None
        if not pair and not is_xstock:
            pair = f"{sym_u}USD"
        tradability = (x_inst.tradability if x_inst else None) or (pos or {}).get("tradability") or ((scan_rec or {}).get("inst") or {}).get("tradability") or ("online_24_7" if not is_xstock else "convert_only")

        an = (
            (pos or {}).get("analysis")
            or scan_rec
            or storage.get_research_cache(f"{u_clean}:ai=0", max_age_s=7200)
            or {}
        )
        candles = await _fetch_spot_candles(f, u_clean if is_xstock else sym_u, pair, ac, tf_c, min(400, bars))
        if not candles and not is_xstock:
            p_sym = "PF_XBTUSD" if sym_u == "BTC" else f"PF_{sym_u}USD"
            ohlc = await safe(kraken_fut.get_candles(f, p_sym, tf_c, min(400, bars)), {}, "trade ctx spot fb")
            candles = _candles_to_bars(ohlc or {}, limit=bars)

        live_px = (pos or {}).get("price_usd") or (x_inst.kraken_mid if x_inst else None) or ((an.get("tech") or {}).get("price")) or (candles[-1][4] if candles else 0.0)
        tick_sz = (x_inst.tick_size if x_inst else None) or (0.01 if float(live_px or 0) >= 1 else 0.0001)
        spot_sum = (pf_payload.get("spot") or {}).get("summary") or {}
        spec = {
            "symbol": sym_u,
            "display": (pos or {}).get("display") or (u_clean if is_xstock else sym_u),
            "name": (pos or {}).get("display") or (an.get("name")) or sym_u,
            "pair": pair,
            "asset_class": ac,
            "tradability": tradability,
            "tick_size": tick_sz,
            "min_qty": (x_inst.ordermin if x_inst and x_inst.ordermin else 0.0001),
            "max_leverage": 1.0,
            "is_inverse": False,
        }
        return _sanitize_json({
            "venue": "spot",
            "symbol": spec["display"],
            "tf": tf_c,
            "available_tfs": ["1h", "4h", "1d"],
            "candles": candles,
            "spec": spec,
            "ticker": {
                "price": float(live_px or 0.0),
                "mark": float(live_px or 0.0),
                "bid": x_inst.kraken_bid if x_inst else None,
                "ask": x_inst.kraken_ask if x_inst else None,
                "spread_pct": x_inst.kraken_spread_pct if x_inst else None,
                "chg_24h_pct": (pos or {}).get("chg_24h_pct") or ((an.get("tech") or {}).get("ret_1d")),
            },
            "position": pos,
            "open_orders": (pos or {}).get("open_orders") or [],
            "account": {
                "equity_eur": spot_sum.get("total_value_eur") or s.spot_capital_eur,
                "spot_cash_eur": spot_sum.get("cash_value_eur") or s.spot_capital_eur,
                "spot_total_eur": spot_sum.get("total_value_eur") or s.spot_capital_eur,
                "eurusd": eurusd,
                "fee_rate": s.spot_fee_pct,
            },
            "analysis": an,
            "dry_run": s.trading_dry_run,
        })
    finally:
        await f.close()


async def _after_trade(settings: Settings, dry_run: bool) -> dict | None:
    if dry_run:
        return None
    return await safe(sync_portfolio_fast(settings), None, "post-trade sync")


@app.post("/api/trade/deriv/protect")
async def trade_deriv_protect(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_deriv_protect(
            f, creds, s,
            symbol=str(body["symbol"]).upper(),
            side=str(body["side"]).lower(),
            size=float(body["size"]),
            mark_price=float(body.get("mark_price") or 0),
            stop_loss=float(body["stop_loss"]) if body.get("stop_loss") is not None else None,
            take_profit=float(body["take_profit"]) if body.get("take_profit") is not None else None,
            portion_pct=float(body.get("portion_pct") or 100.0),
            trigger_signal=str(body.get("trigger_signal") or "mark"),
            limit_offset_pct=float(body["limit_offset_pct"]) if body.get("limit_offset_pct") else None,
            replace_existing=bool(body.get("replace_existing", True)),
            existing_orders=body.get("existing_orders"),
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/deriv/protect-all-missing")
async def trade_deriv_protect_all_missing(request: Request):
    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    s = load_settings()
    dry = bool(body.get("dry_run")) if (isinstance(body, dict) and body.get("dry_run") is not None) else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required for live execution")

    snap = storage.get_latest_portfolio_snapshot()
    pf_payload = (snap or {}).get("payload") or await sync_portfolio_fast(s)
    positions = (pf_payload.get("derivatives") or {}).get("positions") or []

    results, errors = [], []
    f = Fetcher()
    try:
        for p in positions:
            if p.get("has_stop_loss"):
                continue
            h = p.get("health") or {}
            sl = h.get("recommended_stop")
            if not sl:
                mark = float(p.get("mark_price") or p.get("entry_price") or 0)
                if mark > 0:
                    sgn = 1 if p["side"] == "long" else -1
                    sl = round(mark * (1.0 - sgn * 0.05), 4)
            if not sl:
                continue
            try:
                r = await kraken_tr.execute_deriv_protect(
                    f, creds, s,
                    symbol=p["symbol"],
                    side=p["side"],
                    size=float(p["size"]),
                    mark_price=float(p.get("mark_price") or p.get("entry_price") or 0),
                    stop_loss=float(sl),
                    take_profit=h.get("recommended_target") if not p.get("take_profit_price") else None,
                    replace_existing=False,
                    dry_run=dry,
                )
                results.append({"symbol": p["symbol"], **r})
            except kraken_tr.KrakenTradeError as exc:
                errors.append({"symbol": p["symbol"], "error": str(exc), "permission_error": exc.permission_error})
        if errors and not results:
            return JSONResponse(
                status_code=400,
                content={"ok": False, "detail": "; ".join(f"{e['symbol']}: {e['error']}" for e in errors), "permission_error": any(e["permission_error"] for e in errors)},
            )
        pf = await _after_trade(s, dry)
        return {"ok": True, "dry_run": dry, "count": len(results), "results": results, "errors": errors, "portfolio": pf}
    finally:
        await f.close()


@app.post("/api/trade/deriv/close")
async def trade_deriv_close(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_deriv_close(
            f, creds, s,
            symbol=str(body["symbol"]).upper(),
            side=str(body["side"]).lower(),
            size=float(body["size"]),
            portion_pct=float(body.get("portion_pct") or 100.0),
            order_type=str(body.get("order_type") or "mkt"),
            limit_price=float(body["limit_price"]) if body.get("limit_price") else None,
            flip=bool(body.get("flip", False)),
            flip_size=float(body["flip_size"]) if body.get("flip_size") else None,
            flip_stop=float(body["flip_stop"]) if body.get("flip_stop") else None,
            flip_target=float(body["flip_target"]) if body.get("flip_target") else None,
            flip_leverage=float(body["flip_leverage"]) if body.get("flip_leverage") else None,
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/deriv/open")
async def trade_deriv_open(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_deriv_open(
            f, creds, s,
            symbol=str(body["symbol"]).upper(),
            side=str(body["side"]).lower(),
            size=float(body["size"]),
            order_type=str(body.get("order_type") or "mkt"),
            limit_price=float(body["limit_price"]) if body.get("limit_price") else None,
            leverage=float(body["leverage"]) if body.get("leverage") else None,
            margin_mode=str(body.get("margin_mode") or "isolated"),
            stop_loss=float(body["stop_loss"]) if body.get("stop_loss") is not None else None,
            take_profit=float(body["take_profit"]) if body.get("take_profit") is not None else None,
            trigger_signal=str(body.get("trigger_signal") or "mark"),
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/spot/protect")
async def trade_spot_protect(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["spot_key"] or not creds["spot_secret"]):
        raise HTTPException(400, "Kraken Spot API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_spot_protect(
            f, creds, s,
            pair=str(body.get("pair") or ""),
            asset_class=body.get("asset_class"),
            qty=float(body["qty"]),
            live_price=float(body.get("live_price") or 0),
            stop_loss=float(body["stop_loss"]) if body.get("stop_loss") is not None else None,
            take_profit=float(body["take_profit"]) if body.get("take_profit") is not None else None,
            sl_pct_split=float(body.get("sl_pct_split") or 100.0),
            tp_pct_split=float(body.get("tp_pct_split") or 100.0),
            replace_existing=bool(body.get("replace_existing", True)),
            existing_orders=body.get("existing_orders"),
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/spot/order")
async def trade_spot_order(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    creds = kraken_credentials()
    if not dry and (not creds["spot_key"] or not creds["spot_secret"]):
        raise HTTPException(400, "Kraken Spot API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_spot_order(
            f, creds, s,
            pair=str(body.get("pair") or ""),
            asset_class=body.get("asset_class"),
            side=str(body.get("side") or "buy").lower(),
            order_type=str(body.get("order_type") or "limit").lower(),
            volume=float(body["volume"]) if body.get("volume") is not None else None,
            price=float(body["price"]) if body.get("price") is not None else None,
            tranches=body.get("tranches"),
            eurusd=float(body.get("eurusd") or 1.08),
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/swap")
async def trade_swap(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    venue = str(body.get("venue") or "derivatives").lower()
    creds = kraken_credentials()
    if not dry:
        if venue == "derivatives" and (not creds["futures_key"] or not creds["futures_secret"]):
            raise HTTPException(400, "Kraken Futures API key & secret required for live execution")
        if venue == "spot" and (not creds["spot_key"] or not creds["spot_secret"]):
            raise HTTPException(400, "Kraken Spot API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_swap(
            f, creds, s,
            venue=venue,
            close_spec=body["close_spec"],
            open_spec=body["open_spec"],
            dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {**res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.post("/api/trade/cancel")
async def trade_cancel(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    venue = str(body.get("venue") or "derivatives").lower()
    order_id = str(body.get("order_id") or "")
    if not order_id:
        raise HTTPException(400, "order_id is required")
    creds = kraken_credentials()
    if not dry:
        if venue == "derivatives" and (not creds["futures_key"] or not creds["futures_secret"]):
            raise HTTPException(400, "Kraken Futures API key & secret required")
        if venue == "spot" and (not creds["spot_key"] or not creds["spot_secret"]):
            raise HTTPException(400, "Kraken Spot API key & secret required")

    f = Fetcher()
    try:
        if venue == "derivatives":
            res = await kraken_tr.KrakenFuturesTradeClient(
                f, creds.get("futures_key") or "", creds.get("futures_secret") or ""
            ).cancel_order(order_id, dry_run=dry)
        else:
            res = await kraken_tr.KrakenSpotTradeClient(
                f, creds.get("spot_key") or "", creds.get("spot_secret") or ""
            ).cancel_order(order_id, dry_run=dry)
        storage.log_order(
            venue=venue, symbol=str(body.get("symbol") or ""), action="cancel_order",
            side="", order_type="", size=0.0, price=None, stop_price=None,
            status=res["status"], order_id=order_id, dry_run=dry,
        )
        pf = await _after_trade(s, dry)
        return {"ok": True, "dry_run": dry, **res, "portfolio": pf}
    except kraken_tr.KrakenTradeError as exc:
        return _trade_err_response(exc)
    finally:
        await f.close()


@app.get("/api/trade/orders")
async def trade_orders(limit: int = 50):
    return {"orders": storage.list_orders(limit=max(1, min(200, limit)))}


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    port = int(os.getenv("REMORA_PORT", "8787"))
    url = f"http://127.0.0.1:{port}"
    if os.getenv("REMORA_NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"\n  Remora running at {url}\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
