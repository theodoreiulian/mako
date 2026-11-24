"""Local web server: Sunday trades, the Perpetuals scan, the Kraken Futures portfolio manager and their REST API."""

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
    Settings,
    clear_kraken_credentials,
    keys,
    kraken_credentials,
    kraken_credentials_status,
    load_settings,
    save_kraken_credentials,
    update_settings,
)
from .crash import PERP_CRASH_STAGES, PerpCrashScanner, research_perp
from .crash import macro as crash_macro
from .crash.util import sanitize_json
from .net import Fetcher, safe
from .portfolio import PORTFOLIO_STAGES, PortfolioAnalyzer, sync_portfolio_fast
from .sources import kraken as kraken_fut
from .sources import kraken_account as kraken_acct
from .sources import kraken_trade as kraken_tr

log = logging.getLogger("remora")


class Hub:
    """Fan-out of scan events to every connected browser tab."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.history: list[dict] = []
        self.scanner = None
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
_perp_catalog_cache: dict = {"ts": 0.0, "region": "", "items": []}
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


# ---------- Perpetuals scan & research API ----------
# The `mode` query parameter is accepted for older clients but only "perps" exists.

@app.get("/api/crash/status")
async def crash_status():
    s = load_settings()
    k = keys()
    return {
        "running": crash_hub.running,
        "mode": "perps",
        "scan_id": crash_hub.scanner.scan_id if crash_hub.scanner else None,
        "stages": crash_hub.scanner.stage_state if (crash_hub.scanner and crash_hub.running) else None,
        "stage_order": [k_ for k_, _ in PERP_CRASH_STAGES],
        "keys": {"gemini": bool(k.gemini)},
        "settings": s.to_dict(),
    }


@app.post("/api/crash/scan")
async def start_crash_scan(request: Request):
    if crash_hub.running:
        raise HTTPException(409, "A Perpetuals scan is already running")
    body = {}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    s = load_settings()
    patch = {}
    if isinstance(body, dict):
        for key in ("capital_eur", "risk_profile", "max_positions", "region"):
            if body.get(key) is not None:
                patch[key] = body[key]
    if patch:
        s = update_settings(s, patch, persist=True)
    crash_hub.history = []
    scanner = PerpCrashScanner(s, crash_hub.emit)
    crash_hub.scanner = scanner

    async def runner():
        try:
            await scanner.run()
        except Exception:  # noqa: BLE001 - already reported through SSE
            pass

    crash_hub.task = asyncio.create_task(runner())
    return {"scan_id": scanner.scan_id, "mode": "perps"}


@app.post("/api/crash/scan/cancel")
async def cancel_crash_scan():
    if crash_hub.running and crash_hub.scanner:
        crash_hub.scanner.cancelled = True
        crash_hub.task.cancel()
        crash_hub.emit({
            "type": "error",
            "mode": "perps",
            "msg": "Perpetuals scan cancelled",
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
async def latest_crash_scan():
    sc = storage.get_crash_scan(mode="perps")
    if not sc:
        return JSONResponse({"scan": None, "mode": "perps"})
    return {"scan": sanitize_json(sc), "mode": "perps"}


@app.get("/api/crash/macro")
async def crash_macro_live(refresh: bool = False):
    if not refresh and _perp_macro_cache["data"] and (time.time() - _perp_macro_cache["ts"] < 300):
        return {"macro": _perp_macro_cache["data"], "mode": "perps"}
    f = Fetcher()
    try:
        m = await crash_macro.analyze_perp_macro(f)
        pub = sanitize_json({k: v for k, v in m.items() if not k.startswith("_")})
        _perp_macro_cache.update(ts=time.time(), data=pub)
        return {"macro": pub, "mode": "perps"}
    finally:
        await f.close()


@app.get("/api/crash/catalog")
async def crash_catalog():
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


@app.get("/api/crash/research/{ticker}")
async def crash_research(ticker: str, refresh: bool = False, ai: bool = False):
    try:
        data = await research_perp(ticker, load_settings(), force_refresh=refresh, run_ai_deep=ai)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("research failed for %s", ticker)
        raise HTTPException(500, f"Research failed for {ticker}: {exc}") from exc
    return {"research": data, "mode": "perps"}


# ---------- Portfolio Manager (Kraken Futures) API ----------

@app.get("/api/portfolio/status")
async def portfolio_status():
    creds = kraken_credentials_status()
    snap = storage.get_latest_portfolio_snapshot()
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
        "crash_scans": {"perp_ts": (perp_scan or {}).get("finished_at")},
        "settings": load_settings().to_dict(),
    }


@app.get("/api/portfolio")
async def get_portfolio():
    creds = kraken_credentials_status()
    snap = storage.get_latest_portfolio_snapshot()
    if not snap or "spot" in (snap.get("payload") or {}):
        # No snapshot yet, or one saved by a version that still synced Kraken Spot.
        return {
            "connected": False,
            "credentials": creds,
            "combined": {"futures_connected": False, "total_value_eur": 0.0, "overall_health_score": 0.0},
            "derivatives": {"connected": False, "account": {}, "positions": []},
            "audit": {"overall_health_score": 0.0, "alerts": [], "top_swaps": []},
            "lookup": {"deriv_by_symbol": {}},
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
    if not creds["futures_configured"]:
        raise HTTPException(400, "Connect a Kraken Futures API key first")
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

    fut_key = (body.get("futures_key") or "").strip()
    fut_secret = (body.get("futures_secret") or "").strip()
    test_only = bool(body.get("test_only"))

    existing = kraken_credentials()
    eff_key = fut_key or existing.get("futures_key") or ""
    eff_sec = fut_secret or existing.get("futures_secret") or ""
    if not (fut_key or fut_secret or (test_only and eff_key and eff_sec)):
        raise HTTPException(400, "Provide a Kraken Futures API key and secret")

    if not eff_key or not eff_sec:
        result = {"ok": False, "error": "Both Futures API key and secret are required"}
    else:
        f = Fetcher()
        try:
            result = await kraken_acct.KrakenFuturesReadClient(f, eff_key, eff_sec).test_connection()
        finally:
            await f.close()
    test_results = {"futures": result}

    if not result.get("ok"):
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "test_results": test_results,
                "credentials": kraken_credentials_status(),
                "detail": f"futures: {result.get('error')}",
            },
        )

    if not test_only:
        save_kraken_credentials(futures_key=fut_key or None, futures_secret=fut_secret or None)

    return {"ok": True, "test_results": test_results, "credentials": kraken_credentials_status()}


@app.delete("/api/portfolio/credentials")
@app.delete("/api/portfolio/credentials/{venue}")
async def delete_portfolio_credentials(venue: str = "futures"):
    if (venue or "futures").lower() not in ("futures", "derivatives", "all"):
        raise HTTPException(400, "Invalid venue (expected futures)")
    return {"ok": True, "credentials": clear_kraken_credentials()}


@app.post("/api/portfolio/sync-capital")
async def sync_portfolio_capital():
    snap = storage.get_latest_portfolio_snapshot()
    snap_payload = (snap or {}).get("payload") or {}
    if not snap_payload.get("derivatives"):
        snap_payload = await sync_portfolio_fast(load_settings())

    patch: dict[str, float] = {}
    deriv_eq = ((snap_payload.get("derivatives") or {}).get("account") or {}).get("margin_equity_eur")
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


@app.get("/api/trade/candles/{venue}/{symbol}")
async def trade_candles(venue: str, symbol: str, tf: str = "4h", bars: int = 350):
    if venue.lower() != "derivatives":
        raise HTTPException(400, "Only Kraken Futures (derivatives) is supported")
    sym = symbol.strip().upper()
    tf_c = tf if tf in ("15m", "1h", "4h", "1d") else "4h"
    lim = max(40, min(500, bars))
    f = Fetcher()
    try:
        ohlc = await safe(kraken_fut.get_candles(f, sym, tf_c, lim), {}, f"trade candles {sym}")
        return {"venue": "derivatives", "symbol": sym, "tf": tf_c, "candles": sanitize_json(_candles_to_bars(ohlc or {}, limit=lim))}
    finally:
        await f.close()


@app.get("/api/trade/context/{venue}/{symbol}")
async def trade_context(venue: str, symbol: str, tf: str | None = None, bars: int = 350):
    if venue.lower() != "derivatives":
        raise HTTPException(400, "Only Kraken Futures (derivatives) is supported")
    s = load_settings()
    sym_u = symbol.strip().upper()
    snap = storage.get_latest_portfolio_snapshot()
    pf_payload = (snap or {}).get("payload") or {}
    combined = pf_payload.get("combined") or {}

    f = Fetcher()
    try:
        eurusd = combined.get("eurusd") or await safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") or 1.08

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
        return sanitize_json({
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


@app.post("/api/trade/swap")
async def trade_swap(request: Request):
    body = await request.json()
    s = load_settings()
    dry = bool(body.get("dry_run")) if body.get("dry_run") is not None else s.trading_dry_run
    if str(body.get("venue") or "derivatives").lower() != "derivatives":
        raise HTTPException(400, "Only Kraken Futures (derivatives) swaps are supported")
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required for live execution")

    f = Fetcher()
    try:
        res = await kraken_tr.execute_swap(
            f, creds, s,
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
    if str(body.get("venue") or "derivatives").lower() != "derivatives":
        raise HTTPException(400, "Only Kraken Futures (derivatives) orders are supported")
    order_id = str(body.get("order_id") or "")
    if not order_id:
        raise HTTPException(400, "order_id is required")
    creds = kraken_credentials()
    if not dry and (not creds["futures_key"] or not creds["futures_secret"]):
        raise HTTPException(400, "Kraken Futures API key & secret required")

    f = Fetcher()
    try:
        res = await kraken_tr.KrakenFuturesTradeClient(
            f, creds.get("futures_key") or "", creds.get("futures_secret") or ""
        ).cancel_order(order_id, dry_run=dry)
        storage.log_order(
            venue="derivatives", symbol=str(body.get("symbol") or ""), action="cancel_order",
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
