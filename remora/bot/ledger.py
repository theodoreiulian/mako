"""SQLite ledger of the bot. Lives outside the code (REMORA_BOT_DIR), so releases can be swapped
without touching history. The engine is the only writer of trades; the dashboard reads it and
writes nothing but control requests."""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

BOT_DIR = Path(os.environ.get("REMORA_BOT_DIR") or (Path.home() / ".remora" / "bot")).expanduser()
DB_PATH = BOT_DIR / "bot.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY, mode TEXT, source TEXT, status TEXT, symbol TEXT, display TEXT, side TEXT,
  asset_class TEXT, grp TEXT, scan_id INTEGER, tier TEXT, strategy TEXT, regime TEXT,
  score REAL, p_win REAL, expected_r REAL,
  requested_at REAL, opened_at REAL, qty REAL, leverage REAL, entry_px REAL, plan_entry_px REAL,
  stop_px REAL, target_px REAL, risk_usd REAL, deadline_ts REAL, max_hold_h REAL, extensions INTEGER DEFAULT 0,
  cli_id TEXT, log_from INTEGER, plan TEXT, rec TEXT,
  mark_px REAL, upnl_usd REAL, mae_pct REAL DEFAULT 0, mfe_pct REAL DEFAULT 0,
  close_reason TEXT, close_requested_at REAL, missing_since REAL,
  closed_at REAL, exit_px REAL, exit_reason TEXT, pnl_usd REAL, fees_usd REAL, funding_usd REAL,
  net_usd REAL, net_eur REAL, r REAL, eurusd REAL, code_rev TEXT, note TEXT
);
CREATE INDEX IF NOT EXISTS ix_trades_status ON trades(status);

CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY, kind TEXT, slot TEXT, started_at REAL, finished_at REAL, status TEXT,
  equity_eur REAL, error TEXT, summary_gz BLOB, results_gz BLOB, code_rev TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY, scan_id INTEGER, ts REAL, symbol TEXT, display TEXT, side TEXT,
  tier TEXT, score REAL, expected_r REAL, action TEXT, reason TEXT, trade_id INTEGER
);

CREATE TABLE IF NOT EXISTS shadows (
  id INTEGER PRIMARY KEY, scan_id INTEGER, ts REAL, kind TEXT, symbol TEXT, side TEXT, tier TEXT,
  score REAL, rank INTEGER, traded INTEGER, strategy TEXT, asset_class TEXT, regime TEXT,
  entry_px REAL, stop_px REAL, target_px REAL, deadline_ts REAL, spread_frac REAL,
  p_win REAL, expected_r REAL, features TEXT,
  status TEXT DEFAULT 'pending', exit_reason TEXT, r REAL, pnl_pct REAL, mae_pct REAL, mfe_pct REAL, resolved_at REAL
);
CREATE INDEX IF NOT EXISTS ix_shadows_status ON shadows(status);

CREATE TABLE IF NOT EXISTS equity (
  ts REAL PRIMARY KEY, equity_eur REAL, adj_eur REAL, margin_eur REAL, upnl_eur REAL, open_n INTEGER, eurusd REAL
);

CREATE TABLE IF NOT EXISTS account_log (
  id INTEGER PRIMARY KEY, ts REAL, info TEXT, asset TEXT, contract TEXT,
  delta REAL, new_balance REAL, realized_pnl REAL, fee REAL, funding REAL, trade_px REAL
);
CREATE INDEX IF NOT EXISTS ix_alog_contract ON account_log(contract, id);

CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, level TEXT, kind TEXT, msg TEXT, trade_id INTEGER);

CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY, started_at REAL, finished_at REAL, status TEXT, base_rev TEXT, new_rev TEXT,
  title TEXT, body TEXT, files TEXT, gate TEXT
);
"""


@contextmanager
def conn() -> Iterator[sqlite3.Connection]:
    BOT_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def init() -> None:
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)


def gz(obj: Any) -> bytes:
    return gzip.compress(json.dumps(obj, default=str, separators=(",", ":")).encode())


def ungz(blob: bytes | None) -> Any:
    return json.loads(gzip.decompress(blob)) if blob else None


def get_meta(key: str, default: Any = None) -> Any:
    with conn() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_meta(key: str, value: Any) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, json.dumps(value, default=str)))


def rows(sql: str, args: tuple = ()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def insert(table: str, **kw: Any) -> int:
    cols = ", ".join(kw)
    with conn() as c:
        return int(c.execute(f"INSERT INTO {table}({cols}) VALUES ({', '.join('?' * len(kw))})", tuple(kw.values())).lastrowid)


def update(table: str, row_id: int, **kw: Any) -> None:
    with conn() as c:
        c.execute(f"UPDATE {table} SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), row_id))


def event(kind: str, msg: str, level: str = "info", trade_id: int | None = None) -> None:
    """Append to the activity feed. The same message is not repeated within 10 minutes."""
    now = time.time()
    if rows("SELECT 1 FROM events WHERE kind=? AND msg=? AND ts>? LIMIT 1", (kind, msg[:1000], now - 600)):
        return
    insert("events", ts=now, level=level, kind=kind, msg=msg[:1000], trade_id=trade_id)


def active_trades(mode: str) -> list[dict]:
    return rows("SELECT * FROM trades WHERE status IN ('opening','open','closing') AND mode=? ORDER BY id", (mode,))


def last_log_id() -> int:
    return int((rows("SELECT MAX(id) m FROM account_log") or [{}])[0].get("m") or 0)
