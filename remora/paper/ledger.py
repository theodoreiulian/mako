"""SQLite ledger of the paper account. Lives outside the repo (default ~/.remora/paper) so
every checkout and worktree trades the same account, and it never mixes with data/remora.sqlite3.

Cash is an append-only list of movements per currency (deposit, fees, realized PnL, funding),
like a Kraken Futures account: the EUR deposit is collateral, every PnL/fee/funding flow settles
in USD. Balances are sums, so the account can always be audited back to the first deposit.
"""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

PAPER_DIR = Path(os.environ.get("REMORA_PAPER_DIR") or (Path.home() / ".remora" / "paper")).expanduser()
DB_PATH = PAPER_DIR / "paper.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS cash (
  id INTEGER PRIMARY KEY, ts REAL, kind TEXT, ccy TEXT, amount REAL,
  position_id INTEGER, note TEXT
);

CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY, started_at REAL, finished_at REAL, status TEXT,
  equity_eur REAL, eurusd REAL, settings TEXT, summary_gz BLOB, results_gz BLOB,
  n_book INTEGER, n_opened INTEGER, error TEXT
);

CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY, scan_id INTEGER, symbol TEXT, display TEXT, side TEXT, status TEXT,
  opened_at REAL, qty REAL, leverage REAL, maint_margin REAL,
  entry_px REAL, entry_mid REAL, entry_mark REAL, slip_frac REAL, entry_fee_usd REAL,
  margin_usd REAL, liq_px REAL, stop_px REAL, target_px REAL, max_hold_h REAL, deadline_ts REAL,
  eurusd_open REAL, book_rank INTEGER, tier TEXT, strategy TEXT, score REAL,
  p_win REAL, expected_r REAL, plan TEXT, rec TEXT, regime TEXT,
  checked_until REAL, funding_until REAL, funding_usd REAL DEFAULT 0,
  mae_pct REAL DEFAULT 0, mfe_pct REAL DEFAULT 0,
  closed_at REAL, exit_reason TEXT, exit_trigger_px REAL, exit_px REAL, exit_fee_usd REAL,
  price_pnl_usd REAL, net_pnl_usd REAL, net_pnl_eur REAL, r_multiple REAL, eurusd_close REAL
);

CREATE TABLE IF NOT EXISTS skipped (
  id INTEGER PRIMARY KEY, scan_id INTEGER, ts REAL, symbol TEXT, side TEXT, reason TEXT, plan TEXT
);

CREATE TABLE IF NOT EXISTS shadows (
  id INTEGER PRIMARY KEY, scan_id INTEGER, ts REAL, symbol TEXT, side TEXT, tier TEXT,
  score REAL, rank INTEGER, in_book INTEGER, strategy TEXT, archetype TEXT, asset_class TEXT,
  entry_px REAL, stop_px REAL, target_px REAL, max_hold_h REAL, deadline_ts REAL,
  p_win REAL, expected_r REAL, features TEXT,
  status TEXT DEFAULT 'pending', exit_reason TEXT, exit_px REAL, r REAL, pnl_pct REAL,
  mae_pct REAL, mfe_pct REAL, funding_pct REAL, resolved_at REAL
);

CREATE TABLE IF NOT EXISTS equity (
  ts REAL PRIMARY KEY, equity_eur REAL, cash_eur REAL, cash_usd REAL, unrealized_usd REAL,
  margin_used_usd REAL, open_n INTEGER, eurusd REAL
);

CREATE INDEX IF NOT EXISTS ix_pos_status ON positions(status);
CREATE INDEX IF NOT EXISTS ix_shadow_status ON shadows(status);
"""


def conn() -> sqlite3.Connection:
    PAPER_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with conn() as c:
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
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, json.dumps(value)))


def add_cash(kind: str, ccy: str, amount: float, position_id: int | None = None, note: str = "",
             ts: float | None = None, c: sqlite3.Connection | None = None) -> None:
    sql = "INSERT INTO cash(ts, kind, ccy, amount, position_id, note) VALUES (?,?,?,?,?,?)"
    args = (ts or time.time(), kind, ccy, float(amount), position_id, note)
    if c is not None:
        c.execute(sql, args)
    else:
        with conn() as cc:
            cc.execute(sql, args)


def balances() -> dict[str, float]:
    with conn() as c:
        rows = c.execute("SELECT ccy, SUM(amount) s FROM cash GROUP BY ccy").fetchall()
    return {r["ccy"]: float(r["s"] or 0.0) for r in rows}


def rows(sql: str, args: tuple = ()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def open_positions() -> list[dict]:
    return rows("SELECT * FROM positions WHERE status='open' ORDER BY opened_at")


def last_scan() -> dict | None:
    r = rows("SELECT id, started_at, finished_at, status FROM scans WHERE status='done' ORDER BY id DESC LIMIT 1")
    return r[0] if r else None
