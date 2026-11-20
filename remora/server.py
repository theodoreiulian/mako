"""Local web server: REST API + Server-Sent Events for scan progress + the static UI."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import webbrowser
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import storage, tracker
from .config import WEB_DIR, keys, load_settings, update_settings
from .net import Fetcher
from .pipeline import STAGES, Scanner

log = logging.getLogger("remora")


class Hub:
    """Fan-out of scan events to every connected browser tab."""

    def __init__(self):
        self.subs: set[asyncio.Queue] = set()
        self.history: list[dict] = []
        self.scanner: Scanner | None = None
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


hub = Hub()


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init()
    yield
    if hub.running and hub.scanner:
        hub.scanner.cancelled = True


app = FastAPI(title="Remora", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/status")
async def status():
    s = load_settings()
    k = keys()
    usage = storage.month_usage()
    return {
        "running": hub.running,
        "scan_id": hub.scanner.scan_id if hub.scanner else None,
        "stages": hub.scanner.stage_state if (hub.scanner and hub.running) else None,
        "stage_order": [k_ for k_, _ in STAGES],
        "keys": {"gemini": bool(k.gemini), "typesafe": bool(k.typesafe)},
        "settings": s.to_dict(),
        "usage": usage,
    }


@app.post("/api/scan")
async def start_scan():
    if hub.running:
        raise HTTPException(409, "A scan is already running")
    hub.history = []
    scanner = Scanner(load_settings(), hub.emit)
    hub.scanner = scanner

    async def runner():
        try:
            await scanner.run()
        except Exception:  # noqa: BLE001 - already reported through events
            pass

    hub.task = asyncio.create_task(runner())
    return {"scan_id": scanner.scan_id}


@app.post("/api/scan/cancel")
async def cancel_scan():
    if hub.running and hub.scanner:
        hub.scanner.cancelled = True
        hub.task.cancel()
        hub.emit({"type": "error", "msg": "Scan cancelled", "scan_id": hub.scanner.scan_id})
        storage.finish_scan(hub.scanner.scan_id, "cancelled", {}, [])
    return {"ok": True}


@app.get("/api/events")
async def events(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    if hub.running:  # late joiners catch up on the scan in progress
        for ev in hub.history:
            q.put_nowait(ev)
    hub.subs.add(q)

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
            hub.subs.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/scan/latest")
async def latest_scan():
    sc = storage.get_scan()
    if not sc:
        return JSONResponse({"scan": None})
    return {"scan": sc}


@app.get("/api/scan/{scan_id}")
async def get_scan(scan_id: int):
    sc = storage.get_scan(scan_id)
    if not sc:
        raise HTTPException(404, "scan not found")
    return {"scan": sc}


@app.get("/api/scans")
async def scans():
    return {"scans": storage.list_scans()}


@app.get("/api/settings")
async def get_settings():
    return load_settings().to_dict()


@app.post("/api/settings")
async def post_settings(patch: dict):
    s = update_settings(load_settings(), patch, persist=True)
    return s.to_dict()


@app.get("/api/track")
async def track():
    return {"stats": tracker.stats(), "recs": storage.all_recs(300)}


@app.post("/api/track/refresh")
async def track_refresh():
    f = Fetcher()
    try:
        n = await tracker.evaluate_open(f)
    finally:
        await f.close()
    return {"closed": n, "stats": tracker.stats()}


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
