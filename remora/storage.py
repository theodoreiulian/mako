"""SQLite persistence: scans, AI usage ledger (for the monthly budget) and the
recommendation journal used to measure the scanner's real hit rate."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone

from .config import DATA_DIR, DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at REAL, finished_at REAL, status TEXT,
  summary TEXT, results TEXT
);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, month TEXT, provider TEXT, model TEXT,
  input_tokens INTEGER, output_tokens INTEGER, searches INTEGER,
  cost_usd REAL, scan_id INTEGER
);
CREATE TABLE IF NOT EXISTS recs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scan_id INTEGER, ts REAL, symbol TEXT, side TEXT,
  entry REAL, stop REAL, target REAL, max_hold_h REAL,
  p_win REAL, expected_r REAL, margin_eur REAL, leverage REAL, rank INTEGER,
  status TEXT DEFAULT 'open', outcome_r REAL, closed_at REAL, exit_price REAL, note TEXT
);
CREATE INDEX IF NOT EXISTS recs_status ON recs(status);
CREATE TABLE IF NOT EXISTS crash_scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at REAL, finished_at REAL, status TEXT,
  scope TEXT, mode TEXT DEFAULT 'spot', summary TEXT, results TEXT
);
CREATE TABLE IF NOT EXISTS research_cache (
  ticker TEXT PRIMARY KEY,
  fetched_at REAL,
  payload TEXT
);
CREATE TABLE IF NOT EXISTS portfolio_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at REAL,
  kind TEXT,
  summary TEXT,
  payload TEXT
);
CREATE TABLE IF NOT EXISTS order_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, venue TEXT, symbol TEXT, action TEXT,
  side TEXT, order_type TEXT, size REAL, price REAL,
  stop_price REAL, status TEXT, order_id TEXT,
  dry_run INTEGER DEFAULT 0, detail TEXT
);
"""


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, _conn() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(recs)")}
        if "features" not in cols:  # inputs of each call, so the edge model can learn from live outcomes
            c.execute("ALTER TABLE recs ADD COLUMN features TEXT")
        if "strategy" not in cols:  # "scanner" (weekday) or "weekend" (Sunday reversal)
            c.execute("ALTER TABLE recs ADD COLUMN strategy TEXT DEFAULT 'scanner'")
        crash_cols = {r[1] for r in c.execute("PRAGMA table_info(crash_scans)")}
        if "mode" not in crash_cols:
            c.execute("ALTER TABLE crash_scans ADD COLUMN mode TEXT DEFAULT 'spot'")


def month_key(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m")


def log_usage(provider: str, model: str, inp: int, out: int, searches: int, cost_usd: float, scan_id: int | None) -> None:
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO usage(ts, month, provider, model, input_tokens, output_tokens, searches, cost_usd, scan_id)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (time.time(), month_key(), provider, model, inp, out, searches, cost_usd, scan_id),
        )


def month_usage(month: str | None = None) -> dict:
    month = month or month_key()
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT provider, model, SUM(input_tokens) i, SUM(output_tokens) o, SUM(searches) s,"
            " SUM(cost_usd) usd, COUNT(*) n FROM usage WHERE month=? GROUP BY provider, model",
            (month,),
        ).fetchall()
    by = [dict(r) for r in rows]
    return {
        "month": month,
        "cost_usd": sum(r["usd"] or 0 for r in by),
        "searches": sum(r["s"] or 0 for r in by),
        "by_model": by,
    }


def scan_usage(scan_id: int) -> dict:
    with _lock, _conn() as c:
        r = c.execute(
            "SELECT SUM(input_tokens) i, SUM(output_tokens) o, SUM(searches) s, SUM(cost_usd) usd, COUNT(*) n"
            " FROM usage WHERE scan_id=?",
            (scan_id,),
        ).fetchone()
    return dict(r) if r else {}


def create_scan() -> int:
    with _lock, _conn() as c:
        cur = c.execute("INSERT INTO scans(started_at, status) VALUES (?, 'running')", (time.time(),))
        return int(cur.lastrowid)


def finish_scan(scan_id: int, status: str, summary: dict, results: list[dict]) -> None:
    with _lock, _conn() as c:
        c.execute(
            "UPDATE scans SET finished_at=?, status=?, summary=?, results=? WHERE id=?",
            (time.time(), status, json.dumps(summary, default=str), json.dumps(results, default=str), scan_id),
        )


def get_scan(scan_id: int | None = None) -> dict | None:
    with _lock, _conn() as c:
        if scan_id is None:
            r = c.execute("SELECT * FROM scans WHERE status='done' ORDER BY id DESC LIMIT 1").fetchone()
        else:
            r = c.execute("SELECT * FROM scans WHERE id=?", (scan_id,)).fetchone()
    if not r:
        return None
    return {
        "id": r["id"],
        "started_at": r["started_at"],
        "finished_at": r["finished_at"],
        "status": r["status"],
        "summary": json.loads(r["summary"] or "{}"),
        "results": json.loads(r["results"] or "[]"),
    }


def list_scans(limit: int = 30) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT id, started_at, finished_at, status FROM scans ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def save_recs(scan_id: int, recs: list[dict]) -> None:
    with _lock, _conn() as c:
        for r in recs:
            c.execute(
                "INSERT INTO recs(scan_id, ts, symbol, side, entry, stop, target, max_hold_h, p_win, expected_r,"
                " margin_eur, leverage, rank, features, strategy) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scan_id, time.time(), r["symbol"], r["side"], r["entry"], r["stop"], r["target"], r["max_hold_h"],
                 r["p_win"], r["expected_r"], r["margin_eur"], r["leverage"], r["rank"],
                 json.dumps(r.get("features"), default=str) if r.get("features") else None,
                 r.get("strategy") or "scanner"),
            )


def open_recs() -> list[dict]:
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM recs WHERE status='open'").fetchall()]


def close_rec(rec_id: int, status: str, outcome_r: float, closed_at: float, exit_price: float, note: str) -> None:
    with _lock, _conn() as c:
        c.execute(
            "UPDATE recs SET status=?, outcome_r=?, closed_at=?, exit_price=?, note=? WHERE id=?",
            (status, outcome_r, closed_at, exit_price, note, rec_id),
        )


def all_recs(limit: int = 500, strategy: str | None = None) -> list[dict]:
    with _lock, _conn() as c:
        if strategy:
            rows = c.execute("SELECT * FROM recs WHERE COALESCE(strategy, 'scanner')=? ORDER BY id DESC LIMIT ?",
                             (strategy, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM recs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


# ---------- Perpetuals scan persistence ----------
# Rows without a mode predate the Perpetuals scan and were spot xStocks scans ('spot').

def create_crash_scan(scope: str = "all", mode: str = "perps") -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO crash_scans(started_at, status, scope, mode) VALUES (?, 'running', ?, ?)",
            (time.time(), scope, mode),
        )
        return int(cur.lastrowid)


def finish_crash_scan(scan_id: int, status: str, summary: dict, results: list[dict]) -> None:
    with _lock, _conn() as c:
        c.execute(
            "UPDATE crash_scans SET finished_at=?, status=?, summary=?, results=? WHERE id=?",
            (time.time(), status, json.dumps(summary, default=str), json.dumps(results, default=str), scan_id),
        )


def get_crash_scan(scan_id: int | None = None, mode: str | None = "perps") -> dict | None:
    with _lock, _conn() as c:
        if scan_id is not None:
            r = c.execute("SELECT * FROM crash_scans WHERE id=?", (scan_id,)).fetchone()
        elif mode is not None:
            r = c.execute(
                "SELECT * FROM crash_scans WHERE status='done' AND COALESCE(mode, 'spot')=? ORDER BY id DESC LIMIT 1",
                (mode,),
            ).fetchone()
        else:
            r = c.execute("SELECT * FROM crash_scans WHERE status='done' ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return None
    row_mode = r["mode"] if "mode" in r.keys() and r["mode"] else "spot"
    return {
        "id": r["id"],
        "started_at": r["started_at"],
        "finished_at": r["finished_at"],
        "status": r["status"],
        "scope": r["scope"],
        "mode": row_mode,
        "summary": json.loads(r["summary"] or "{}"),
        "results": json.loads(r["results"] or "[]"),
    }


def list_crash_scans(limit: int = 20, mode: str | None = None) -> list[dict]:
    with _lock, _conn() as c:
        if mode is not None:
            rows = c.execute(
                "SELECT id, started_at, finished_at, status, scope, COALESCE(mode, 'spot') AS mode "
                "FROM crash_scans WHERE COALESCE(mode, 'spot')=? ORDER BY id DESC LIMIT ?",
                (mode, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id, started_at, finished_at, status, scope, COALESCE(mode, 'spot') AS mode "
                "FROM crash_scans ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


def save_research_cache(ticker: str, payload: dict) -> None:
    with _lock, _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO research_cache(ticker, fetched_at, payload) VALUES (?, ?, ?)",
            (ticker.upper(), time.time(), json.dumps(payload, default=str)),
        )


def get_research_cache(ticker: str, max_age_s: float = 1800) -> dict | None:
    with _lock, _conn() as c:
        r = c.execute("SELECT fetched_at, payload FROM research_cache WHERE ticker=?", (ticker.upper(),)).fetchone()
    if not r:
        return None
    if time.time() - r["fetched_at"] > max_age_s:
        return None
    return json.loads(r["payload"] or "{}")


# ---------- portfolio manager snapshots ----------

def save_portfolio_snapshot(kind: str, summary: dict, payload: dict) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO portfolio_snapshots(created_at, kind, summary, payload) VALUES (?,?,?,?)",
            (time.time(), kind, json.dumps(summary, default=str), json.dumps(payload, default=str)),
        )
        return int(cur.lastrowid)


def get_latest_portfolio_snapshot(kind: str | None = None) -> dict | None:
    with _lock, _conn() as c:
        if kind:
            r = c.execute(
                "SELECT * FROM portfolio_snapshots WHERE kind=? ORDER BY id DESC LIMIT 1",
                (kind,),
            ).fetchone()
        else:
            r = c.execute("SELECT * FROM portfolio_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return None
    return {
        "id": r["id"],
        "created_at": r["created_at"],
        "kind": r["kind"],
        "summary": json.loads(r["summary"] or "{}"),
        "payload": json.loads(r["payload"] or "{}"),
    }


def list_portfolio_snapshots(limit: int = 20) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT id, created_at, kind, summary FROM portfolio_snapshots ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "created_at": r["created_at"],
            "kind": r["kind"],
            "summary": json.loads(r["summary"] or "{}"),
        }
        for r in rows
    ]


# ---------- order execution audit log ----------

def log_order(
    *,
    venue: str,
    symbol: str,
    action: str,
    side: str,
    order_type: str,
    size: float,
    price: float | None,
    stop_price: float | None,
    status: str,
    order_id: str | None,
    dry_run: bool = False,
    detail: str = "",
) -> int:
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO order_log(ts, venue, symbol, action, side, order_type, size, price, stop_price, status, order_id, dry_run, detail)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                time.time(),
                venue,
                symbol,
                action,
                side,
                order_type,
                size,
                price,
                stop_price,
                status,
                order_id or "",
                1 if dry_run else 0,
                detail,
            ),
        )
        return int(cur.lastrowid)


def list_orders(limit: int = 50) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute("SELECT * FROM order_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
