"""Monitoring dashboard of the trading bot. Reads the bot's ledger; holds no API keys and cannot
trade. Its only writes are three requests the engine picks up: pause, resume, close all."""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .analysis import weekend as W
from .bot import guardrails, ledger, policy, report
from .bot.__main__ import apply_control
from .config import WEB_DIR

LOCAL_HOSTS = {"127.0.0.1", "localhost", "testserver", *filter(None, os.getenv("MAKO_ALLOWED_HOSTS", "").split(","))}
STALE_AFTER_S = 180


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ledger.init()
    yield


app = FastAPI(title="Mako", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.middleware("http")
async def local_only(request: Request, call_next):
    """The dashboard has no login: it is reached through an SSH tunnel. Checking the Host header stops
    a web page from reaching it by DNS rebinding, and requiring a custom header on writes stops
    cross-site requests."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in LOCAL_HOSTS:
        return JSONResponse({"detail": "unknown host"}, status_code=403)
    if request.method != "GET" and request.headers.get("x-mako") != "1":
        return JSONResponse({"detail": "missing X-Mako header"}, status_code=403)
    res = await call_next(request)
    res.headers["Cache-Control"] = "no-cache"
    return res


@app.get("/")
async def index():
    return FileResponse(WEB_DIR / "index.html")


OPEN_COLS = ("id, source, status, symbol, display, side, asset_class, tier, strategy, score, p_win, expected_r, opened_at, qty, leverage, entry_px, stop_px,"
             " target_px, risk_usd, deadline_ts, extensions, mark_px, upnl_usd, mae_pct, mfe_pct, close_reason, note")


def _next_review() -> float:
    now = datetime.now(timezone.utc)
    d = (now + timedelta(days=(5 - now.weekday()) % 7)).replace(hour=9, minute=0, second=0, microsecond=0)
    return (d if d > now else d + timedelta(days=7)).timestamp()


def _next_sunday(now: float) -> dict:
    """The next weekend the bot may trade, skipping holiday weekends."""
    t, skipped = now, 0
    for _ in range(8):
        s = W.schedule(t)
        if not s["holiday"]:
            return {**s, "skipped_holidays": skipped}
        skipped += 1
        t = s["exit"] + 60
    return {**W.schedule(now), "skipped_holidays": skipped}


@app.get("/api/state")
def state():
    now = time.time()
    live = ledger.get_meta("live") or {}
    strat = guardrails.load_strategy()
    ctl, halt = ledger.get_meta("control") or {}, ledger.get_meta("halt")
    age = now - live["ts"] if live.get("ts") else None
    eur = live.get("eurusd") or 1.0
    adj, start = live.get("adj_eur"), ledger.get_meta("start_equity_eur")
    pos = ledger.rows(f"SELECT {OPEN_COLS} FROM trades WHERE status IN ('opening','open','closing') ORDER BY opened_at")
    for p in pos:
        p["upnl_eur"] = (p.pop("upnl_usd") or 0) / eur
        p["notional_eur"] = (p["qty"] or 0) * (p["mark_px"] or p["entry_px"] or 0) / eur
        p["margin_eur"] = p["notional_eur"] / (p["leverage"] or 1)
        p["risk_eur"] = (p.pop("risk_usd") or 0) / eur
        p["stop_on_exchange"] = bool((live.get("stops") or {}).get(p["symbol"]))
    status = ("never_started" if not live else "offline" if age > STALE_AFTER_S else "closing" if ledger.get_meta("close_all")
              else "paused" if ctl.get("paused") else "halted" if halt else "running")
    return {
        "now": now, "status": status, "status_reason": ctl.get("reason") if ctl.get("paused") else (halt or {}).get("reason"),
        "mode": live.get("mode"), "rev": live.get("rev"), "cycle_age_s": age, "scan": live.get("scan"),
        "account": {k: live.get(k) for k in ("equity_eur", "margin_eur", "available_eur", "open_risk_eur", "eurusd")},
        "started_at": ledger.get_meta("started_at"),
        "result_eur": adj - start if adj is not None and start else None, "start_equity_eur": start,
        "day_eur": report.change_since(now - 86400, adj), "week_eur": report.change_since(now - 7 * 86400, adj),
        "drawdown": max(0.0, 1 - adj / peak) if adj is not None and (peak := ledger.get_meta("peak_adj_eur")) else 0.0,
        "bar": strat["weekly"]["min_score"],
        "limits": {k: strat["risk"][k] for k in ("max_margin_pct", "max_open_risk_pct", "drawdown_halt_pct", "daily_loss_halt_pct")},
        "positions": pos,
        "schedule": {
            "weekly_scan": policy.next_weekly_slot(now, strat["weekly"]["scan_hours_utc"]),
            "entry_weekdays": strat["weekly"]["entry_weekdays"], "sunday": _next_sunday(now),
            "sunday_entry": policy.sunday_entry_at(_next_sunday(now), strat["sunday"]["entry_offset_min"]), "review": _next_review(),
        },
        "events": ledger.rows("SELECT id, ts, level, kind, msg, trade_id FROM events ORDER BY id DESC LIMIT 60"),
    }


RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}


@app.get("/api/equity")
def equity(range: str = "7d"):  # noqa: A002
    if range not in RANGES:
        raise HTTPException(400, "unknown range")
    since = time.time() - RANGES[range] if RANGES[range] else 0
    pts = ledger.rows("SELECT ts, equity_eur, adj_eur FROM equity WHERE ts>=? ORDER BY ts", (since,))
    step = max(1, len(pts) // 600)
    keep = pts[::step] + (pts[-1:] if pts and (len(pts) - 1) % step else [])
    daily: dict[str, list[float]] = {}
    for p in ledger.rows("SELECT ts, adj_eur FROM equity WHERE ts>=? ORDER BY ts", (time.time() - 15 * 86400,)):
        daily.setdefault(datetime.fromtimestamp(p["ts"], timezone.utc).strftime("%Y-%m-%d"), []).append(p["adj_eur"])
    days, prev = [], None
    for d, v in daily.items():
        days.append({"day": d, "eur": v[-1] - (prev if prev is not None else v[0])})
        prev = v[-1]
    return {"points": [[p["ts"], p["equity_eur"]] for p in keep], "days": days[-14:]}


@app.get("/api/trades")
def trades(limit: int = 200):
    cols = ("id, source, symbol, display, side, tier, strategy, regime, score, p_win, expected_r, opened_at, closed_at, qty, leverage, entry_px, plan_entry_px,"
            " stop_px, target_px, exit_px, exit_reason, mae_pct, mfe_pct, extensions, pnl_usd, fees_usd, funding_usd, net_eur, r, eurusd, code_rev, note")
    return {"trades": ledger.rows(f"SELECT {cols} FROM trades WHERE status='closed' ORDER BY closed_at DESC LIMIT ?", (max(1, min(limit, 1000)),)),
            "performance": report.performance()}


@app.get("/api/trades/{trade_id}")
def trade(trade_id: int):
    r = ledger.rows("SELECT id, scan_id, plan, rec, note FROM trades WHERE id=?", (trade_id,))
    if not r:
        raise HTTPException(404, "no such trade")
    rec = json.loads(r[0]["rec"] or "{}")
    return {"id": trade_id, "note": r[0]["note"], "plan": json.loads(r[0]["plan"] or "{}"),
            "tier_reason": rec.get("tier_reason"), "archetype": rec.get("archetype"), "flags": rec.get("flags") or [],
            "pillars": {k: v.get("score") for k, v in (rec.get("pillars") or {}).items()},
            "headline": (rec.get("narrative") or {}).get("headline"), "thesis": (rec.get("narrative") or {}).get("thesis"),
            "events": ledger.rows("SELECT ts, level, kind, msg FROM events WHERE trade_id=? ORDER BY id", (trade_id,))}


@app.get("/api/signals")
def signals(scan_id: int | None = None):
    scans = ledger.rows("SELECT id, kind, started_at, finished_at, status, error, equity_eur FROM scans ORDER BY id DESC LIMIT 40")
    sid = scan_id or next((s["id"] for s in scans if s["status"] == "done"), None)
    cur = ledger.rows("SELECT * FROM scans WHERE id=?", (sid,)) if sid else []
    out = {"scans": scans, "scan": None, "decisions": [], "watch": []}
    if cur:
        s = cur[0]
        summ, res = ledger.ungz(s["summary_gz"]) or {}, ledger.ungz(s["results_gz"]) or []
        macro = summ.get("macro") or {}
        dec = ledger.rows("SELECT * FROM decisions WHERE scan_id=? ORDER BY id", (sid,))
        seen = {d["symbol"] for d in dec}
        out |= {
            "scan": {"id": sid, "kind": s["kind"], "started_at": s["started_at"], "finished_at": s["finished_at"], "status": s["status"], "error": s["error"],
                     "regime": macro.get("perp_regime"), "diagnosis": macro.get("diagnosis"), "counts": summ.get("counts"), "coverage": summ.get("coverage"),
                     "equity_feed_ok": summ.get("equity_feed_ok")},
            "decisions": dec,
            "watch": [{"symbol": r["symbol"], "display": r.get("display"), "side": r.get("best_side"), "score": r.get("score"), "reason": r.get("tier_reason")}
                      for r in res if r.get("tier") == "watch" and r["symbol"] not in seen][:40] if s["kind"] == "weekly" else
                     [{"symbol": r["symbol"], "display": r.get("display"), "side": r.get("signal"), "score": None, "move": r.get("move"), "reason": r.get("reason")}
                      for r in res if r["symbol"] not in seen],
        }
    out["shadows"] = report.performance()["shadows"]
    return out


@app.get("/api/reviews")
def reviews():
    rows = ledger.rows("SELECT * FROM reviews ORDER BY id DESC LIMIT 60")
    for r in rows:
        r["files"], r["gate"] = json.loads(r["files"] or "[]"), json.loads(r["gate"] or "[]")
    return {"reviews": rows, "next": _next_review(), "strategy": guardrails.load_strategy(), "bounds": guardrails.BOUNDS}


@app.post("/api/control")
async def control(body: dict):
    try:
        apply_control(str(body.get("action")))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


def main() -> None:
    import uvicorn

    ap = argparse.ArgumentParser(prog="mako", description="Mako dashboard")
    ap.add_argument("--demo", action="store_true", help="show an invented account; needs no API keys and touches no real data")
    if ap.parse_args().demo:
        from . import demo
        demo.start()
    port = int(os.getenv("MAKO_PORT", "8787"))
    url = f"http://127.0.0.1:{port}"
    if os.getenv("MAKO_NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f"\n  Mako dashboard at {url}\n")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
