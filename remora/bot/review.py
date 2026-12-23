"""Data in, verdict out: what the weekly Claude Code review reads, and how its result is recorded."""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from . import guardrails, ledger, report

TRADE_COLS = ("id, source, symbol, side, asset_class, grp, tier, strategy, regime, score, p_win, expected_r, opened_at, closed_at, qty, leverage,"
              " plan_entry_px, entry_px, stop_px, target_px, exit_px, exit_reason, mae_pct, mfe_pct, extensions, pnl_usd, fees_usd, funding_usd,"
              " net_eur, r, code_rev, note")


def _csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as fh:
        if rows:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def export(out: Path) -> None:
    """Everything the review needs, as plain files. Headlines and AI texts are left out on purpose:
    they are written by strangers and this session edits trading code."""
    out.mkdir(parents=True, exist_ok=True)
    week = time.time() - 7 * 86400
    (out / "report.txt").write_text(report.text())
    (out / "performance.json").write_text(json.dumps(report.performance(), indent=1))
    (out / "strategy.json").write_text(json.dumps(guardrails.load_strategy(), indent=1))
    (out / "hard_limits.json").write_text(json.dumps(guardrails.BOUNDS, indent=1))
    _csv(out / "trades.csv", ledger.rows(f"SELECT {TRADE_COLS} FROM trades WHERE status='closed' ORDER BY id"))
    _csv(out / "open_trades.csv", ledger.rows(f"SELECT {TRADE_COLS}, mark_px, upnl_usd, deadline_ts FROM trades WHERE status IN ('open','closing') ORDER BY id"))
    _csv(out / "shadows.csv", ledger.rows("SELECT id, scan_id, ts, kind, symbol, side, tier, score, rank, traded, strategy, asset_class, regime, entry_px, stop_px,"
                                          " target_px, deadline_ts, p_win, expected_r, status, exit_reason, r, pnl_pct, mae_pct, mfe_pct, features FROM shadows ORDER BY id"))
    _csv(out / "decisions_week.csv", ledger.rows("SELECT * FROM decisions WHERE ts>? ORDER BY id", (week,)))
    _csv(out / "events_week.csv", ledger.rows("SELECT ts, level, kind, msg, trade_id FROM events WHERE ts>? ORDER BY id", (week,)))
    _csv(out / "equity.csv", ledger.rows("SELECT * FROM equity ORDER BY ts"))
    _csv(out / "past_reviews.csv", ledger.rows("SELECT id, started_at, status, title, base_rev, new_rev, files FROM reviews ORDER BY id"))
    recs = []
    for t in ledger.rows("SELECT id, plan, rec FROM trades WHERE status='closed' AND closed_at>? ORDER BY id", (week,)):
        rec = json.loads(t["rec"] or "{}")
        recs.append({"trade_id": t["id"], "plan": json.loads(t["plan"] or "{}"),
                     "record": {k: v for k, v in rec.items() if k not in ("narrative", "ai", "catalysts", "news", "equity_analysts")}})
    (out / "closed_trade_context.json").write_text(json.dumps(recs, default=str))


def begin(base_rev: str) -> int:
    return ledger.insert("reviews", started_at=time.time(), status="running", base_rev=base_rev, title="Review in progress")


def finish(review_id: int, status: str, new_rev: str | None, doc: Path | None, gate: dict | None, note: str = "") -> None:
    body = doc.read_text()[:60_000] if doc and doc.exists() else note
    title = next((ln.lstrip("# ").strip() for ln in body.splitlines() if ln.strip()), "") or note or status
    ledger.update("reviews", review_id, finished_at=time.time(), status=status, new_rev=new_rev, title=title[:200], body=body,
                  files=json.dumps((gate or {}).get("files") or []), gate=json.dumps((gate or {}).get("problems") or ([note] if note else [])))
    ledger.event("review", f"Weekly review {status.replace('_', ' ')}: {title[:160]}", "error" if status in ("failed", "rejected", "rolled_back") else "info")
