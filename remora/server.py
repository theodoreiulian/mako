"""Local web server: the Sunday trades page and its small REST API."""

from __future__ import annotations

import logging
import os
import threading
import time
import webbrowser

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import weekend_scan
from .analysis import weekend as W
from .config import WEB_DIR, load_settings, update_settings

log = logging.getLogger("remora")

app = FastAPI(title="Remora")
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
