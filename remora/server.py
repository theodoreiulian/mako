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
from .config import WEB_DIR, keys, load_settings, update_settings
from .crash import CRASH_STAGES, CrashScanner, research_ticker
from .crash import macro as crash_macro
from .crash import universe as crash_universe
from .net import Fetcher

log = logging.getLogger("remora")


class Hub:
    """Fan-out of crash scan events to every connected browser tab."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.history: list[dict] = []
        self.scanner: CrashScanner | None = None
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
_catalog_cache: dict = {"ts": 0.0, "items": []}
_macro_cache: dict = {"ts": 0.0, "data": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init()
    yield
    if crash_hub.running and crash_hub.scanner:
        crash_hub.scanner.cancelled = True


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
    return {
        "running": crash_hub.running,
        "scan_id": crash_hub.scanner.scan_id if crash_hub.scanner else None,
        "stages": crash_hub.scanner.stage_state if (crash_hub.scanner and crash_hub.running) else None,
        "stage_order": [k_ for k_, _ in CRASH_STAGES],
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
    if isinstance(body, dict):
        if body.get("spot_capital_eur"):
            patch["spot_capital_eur"] = body["spot_capital_eur"]
        if body.get("scope") in ("core", "all"):
            patch["crash_scan_scope"] = body["scope"]
    if patch:
        s = update_settings(s, patch, persist=True)
    scope = (body or {}).get("scope") if isinstance(body, dict) else None
    crash_hub.history = []
    scanner = CrashScanner(s, crash_hub.emit, scope=scope)
    crash_hub.scanner = scanner

    async def runner():
        try:
            await scanner.run()
        except Exception:  # noqa: BLE001 - already reported through SSE
            pass

    crash_hub.task = asyncio.create_task(runner())
    return {"scan_id": scanner.scan_id, "scope": scanner.scope}


@app.post("/api/crash/scan/cancel")
async def cancel_crash_scan():
    if crash_hub.running and crash_hub.scanner:
        crash_hub.scanner.cancelled = True
        crash_hub.task.cancel()
        crash_hub.emit({"type": "error", "msg": "Crash scan cancelled", "scan_id": crash_hub.scanner.scan_id})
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
    from .crash.pipeline import _sanitize_json

    sc = storage.get_crash_scan()
    if not sc:
        return JSONResponse({"scan": None})
    return {"scan": _sanitize_json(sc)}


@app.get("/api/crash/macro")
async def crash_macro_live(refresh: bool = False):
    import time
    from .crash.pipeline import _sanitize_json

    if not refresh and _macro_cache["data"] and (time.time() - _macro_cache["ts"] < 600):
        return {"macro": _macro_cache["data"]}
    f = Fetcher()
    try:
        m = await crash_macro.analyze_macro(f)
        pub = _sanitize_json({k: v for k, v in m.items() if not k.startswith("_")})
        _macro_cache.update(ts=time.time(), data=pub)
        return {"macro": pub}
    finally:
        await f.close()


@app.get("/api/crash/catalog")
async def crash_catalog():
    import time

    if _catalog_cache["items"] and (time.time() - _catalog_cache["ts"] < 900):
        return {"items": _catalog_cache["items"]}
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
        return {"items": items, "spot_count": len(all_spot), "total_count": len(items)}
    finally:
        await f.close()


@app.get("/api/crash/research/{ticker}")
async def crash_research(ticker: str, refresh: bool = False, ai: bool = False):
    try:
        data = await research_ticker(ticker, load_settings(), force_refresh=refresh, run_ai_deep=ai)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("research failed for %s", ticker)
        raise HTTPException(500, f"Research failed for {ticker}: {exc}") from exc
    return {"research": data}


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
