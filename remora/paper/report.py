"""Performance and post-mortem views of the paper account, meant for studying the recommender:
what the scanner promised (p_win, expected R) against what the market paid, sliced by every
dimension the scanner decides on, plus the full context of each losing trade."""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone

from . import ledger
from .engine import config


def _d(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "-"


def _agg(xs: list[dict], r_key: str, pwin_key: str = "p_win", er_key: str = "expected_r") -> dict:
    rs = [x[r_key] for x in xs if x.get(r_key) is not None]
    if not rs:
        return {"n": 0}
    tgt = sum(1 for x in xs if x.get("exit_reason") == "target")
    pw = [x[pwin_key] for x in xs if x.get(pwin_key) is not None]
    er = [x[er_key] for x in xs if x.get(er_key) is not None]
    return {
        "n": len(rs),
        "win_rate": round(sum(1 for r in rs if r > 0) / len(rs), 3),
        "target_rate": round(tgt / len(xs), 3),
        "pred_p_win": round(sum(pw) / len(pw), 3) if pw else None,
        "avg_r": round(sum(rs) / len(rs), 3),
        "pred_r": round(sum(er) / len(er), 3) if er else None,
        "sum_r": round(sum(rs), 2),
        "stops": sum(1 for x in xs if x.get("exit_reason") == "stop"),
        "times": sum(1 for x in xs if x.get("exit_reason") == "time"),
        "liqs": sum(1 for x in xs if x.get("exit_reason") == "liquidation"),
    }


def _group(xs: list[dict], key, r_key: str) -> dict:
    g: dict[str, list] = defaultdict(list)
    for x in xs:
        g[str(key(x))].append(x)
    return {k: _agg(v, r_key) for k, v in sorted(g.items())}


def _drawdown(curve: list[dict]) -> float:
    peak, dd = -math.inf, 0.0
    for p in curve:
        peak = max(peak, p["equity_eur"])
        if peak > 0:
            dd = max(dd, 1 - p["equity_eur"] / peak)
    return dd


def build() -> dict:
    cfg = config()
    start = float(cfg["start_capital_eur"])
    curve = ledger.rows("SELECT * FROM equity ORDER BY ts")
    last = curve[-1] if curve else None
    closed = ledger.rows("SELECT * FROM positions WHERE status='closed' ORDER BY closed_at")
    open_ = ledger.open_positions()
    cash = ledger.rows("SELECT kind, ccy, SUM(amount) s FROM cash GROUP BY kind, ccy")
    shadows = ledger.rows("SELECT * FROM shadows WHERE status='resolved'")
    pending = ledger.rows("SELECT COUNT(*) n FROM shadows WHERE status='pending'")[0]["n"]
    scans = ledger.rows("SELECT id, started_at, status, equity_eur, n_book, n_opened, error FROM scans ORDER BY id")
    skipped = ledger.rows("SELECT reason, COUNT(*) n FROM skipped GROUP BY reason ORDER BY n DESC")
    for s in shadows:
        s["features"] = json.loads(s["features"] or "{}")
        s["regime"] = s["features"].get("regime")

    health = ledger.get_meta("health") or {}
    gaps = [(b["ts"] - a["ts"]) / 3600 for a, b in zip(curve, curve[1:])]
    return {
        "generated_at": time.time(),
        "health": {
            **health,
            "runtime": ledger.get_meta("runtime"),
            "hours_since_ok_tick": round((time.time() - health["last_ok"]) / 3600, 2) if health.get("last_ok") else None,
            "longest_gap_h": round(max(gaps), 2) if gaps else None,
            "scans_late": [{"id": x["id"], "started": _d(x["started_at"])} for x in scans
                           if x["status"] == "done"
                           and datetime.fromtimestamp(x["started_at"], timezone.utc).hour != int(cfg["scan_hour_utc"])],
        },
        "account": {
            "created_at": ledger.get_meta("created_at"),
            "start_capital_eur": start,
            "equity_eur": round(last["equity_eur"], 2) if last else start,
            "return_pct": round((last["equity_eur"] / start - 1) * 100, 2) if last else 0.0,
            "max_drawdown_pct": round(_drawdown(curve) * 100, 2),
            "last_mark": _d(last["ts"]) if last else None,
            "cash_flows": {f"{c['kind']}_{c['ccy']}": round(c["s"], 2) for c in cash},
            "config": cfg,
        },
        "scans": {"n": len(scans), "failed": sum(1 for s in scans if s["status"] == "failed"),
                  "last": scans[-1] if scans else None, "skipped_reasons": skipped},
        "open": [{k: p[k] for k in ("id", "symbol", "side", "opened_at", "qty", "leverage", "entry_px", "stop_px",
                                    "target_px", "liq_px", "deadline_ts", "funding_usd", "mae_pct", "mfe_pct")} for p in open_],
        "trades": {
            "all": _agg(closed, "r_multiple"),
            "net_pnl_eur": round(sum(p["net_pnl_eur"] or 0 for p in closed), 2),
            "by_side": _group(closed, lambda x: x["side"], "r_multiple"),
            "by_strategy": _group(closed, lambda x: x["strategy"], "r_multiple"),
            "by_tier": _group(closed, lambda x: x["tier"], "r_multiple"),
            "by_exit": _group(closed, lambda x: x["exit_reason"], "r_multiple"),
            "by_regime": _group(closed, lambda x: x["regime"], "r_multiple"),
            "by_asset_class": _group(closed, lambda x: json.loads(x["rec"] or "{}").get("effective_asset_class"), "r_multiple"),
        },
        "shadows": {
            "resolved": len(shadows), "pending": pending,
            "all_actionable": _agg([s for s in shadows if s["tier"] != "watch"], "r"),
            "by_tier": _group(shadows, lambda x: x["tier"], "r"),
            "in_book_vs_not": _group([s for s in shadows if s["tier"] != "watch"], lambda x: "book" if x["in_book"] else "not_in_book", "r"),
            "by_side": _group(shadows, lambda x: f"{x['tier']}/{x['side']}", "r"),
            "by_strategy": _group(shadows, lambda x: x["strategy"], "r"),
            "by_asset_class": _group(shadows, lambda x: x["asset_class"], "r"),
            "by_regime": _group(shadows, lambda x: x["regime"], "r"),
            "by_p_win_bucket": _group(shadows, lambda x: f"{math.floor((x['p_win'] or 0) * 20) / 20:.2f}", "r"),
            "by_expected_r_bucket": _group(shadows, lambda x: f"{math.floor((x['expected_r'] or 0) * 10) / 10:+.1f}", "r"),
            "by_ai_side": _group(shadows, lambda x: x["features"].get("ai_side") or "no_ai", "r"),
        },
    }


def trade_detail(pid: int) -> dict | None:
    r = ledger.rows("SELECT * FROM positions WHERE id=?", (pid,))
    if not r:
        return None
    p = r[0]
    p["plan"] = json.loads(p["plan"] or "{}")
    p["rec"] = json.loads(p["rec"] or "{}")
    p["cash"] = ledger.rows("SELECT ts, kind, ccy, amount, note FROM cash WHERE position_id=? ORDER BY ts", (pid,))
    return p


def losers(n: int = 10) -> list[dict]:
    out = []
    for p in ledger.rows("SELECT * FROM positions WHERE status='closed' AND net_pnl_usd < 0 ORDER BY net_pnl_usd LIMIT ?", (n,)):
        rec = json.loads(p["rec"] or "{}")
        plan = json.loads(p["plan"] or "{}")
        out.append({
            "id": p["id"], "symbol": p["symbol"], "side": p["side"], "opened": _d(p["opened_at"]), "closed": _d(p["closed_at"]),
            "exit": p["exit_reason"], "net_pnl_eur": round(p["net_pnl_eur"], 2), "r": round(p["r_multiple"] or 0, 2),
            "mae_pct": p["mae_pct"], "mfe_pct": p["mfe_pct"], "funding_usd": round(p["funding_usd"] or 0, 3),
            "tier": p["tier"], "strategy": p["strategy"], "archetype": rec.get("archetype"), "regime": p["regime"],
            "score": p["score"], "p_win": p["p_win"], "expected_r": p["expected_r"],
            "stop_pct": plan.get("stop_pct"), "rr": plan.get("rr"), "leverage": p["leverage"],
            "pillars": {k: v.get("score") for k, v in (rec.get("pillars") or {}).items()},
            "flags": rec.get("flags"), "tier_reason": rec.get("tier_reason"),
            "ai": {k: (rec.get("ai") or {}).get(k) for k in ("preferred_side", "event_risk", "headline")} if rec.get("ai") else None,
        })
    return out


def text() -> str:
    b = build()
    a, t, s = b["account"], b["trades"], b["shadows"]
    h = b["health"]
    L = [
        f"Paper account (since {_d(a['created_at'])}, last mark {a['last_mark']})",
        f"  ticks: last ok {_d(h.get('last_ok'))} UTC ({h.get('hours_since_ok_tick')}h ago), "
        f"{h.get('failed_since_ok', 0)} failed/offline since; last failure {_d(h.get('last_failure'))}"
        f" {(h.get('last_failure_note') or '')[:80]}; longest snapshot gap {h.get('longest_gap_h')}h; "
        f"code {((h.get('runtime') or {}).get('rev') or '?')}",
        f"  equity {a['equity_eur']:.2f} EUR from {a['start_capital_eur']:.2f}  ({a['return_pct']:+.2f}%)   max drawdown {a['max_drawdown_pct']:.1f}%",
        f"  cash flows: {a['cash_flows']}",
        f"  scans {b['scans']['n']} ({b['scans']['failed']} failed)   skipped book entries: "
        + ", ".join(f"{x['reason']} x{x['n']}" for x in b["scans"]["skipped_reasons"][:5]),
        "",
        f"Open positions ({len(b['open'])}):",
    ]
    for p in b["open"]:
        L.append(f"  #{p['id']} {p['symbol']} {p['side']} {p['leverage']}x qty {p['qty']} @ {p['entry_px']:.6g}  "
                 f"SL {p['stop_px']:g} TP {p['target_px']:g} liq {p['liq_px']:.6g}  until {_d(p['deadline_ts'])}  "
                 f"MAE {p['mae_pct']:.2f}% MFE {p['mfe_pct']:.2f}%")

    def fmt(name: str, g: dict) -> None:
        if not g.get("n"):
            L.append(f"  {name:<28} n=0")
            return
        L.append(f"  {name:<28} n={g['n']:<4} win {g['win_rate']:.0%} (pred {g['pred_p_win'] if g['pred_p_win'] is not None else '-'})"
                 f"  target {g['target_rate']:.0%}  avgR {g['avg_r']:+.2f} (pred {g['pred_r'] if g['pred_r'] is not None else '-'})"
                 f"  sumR {g['sum_r']:+.1f}  stop/time/liq {g['stops']}/{g['times']}/{g['liqs']}")

    L += ["", f"Closed trades: net {t['net_pnl_eur']:+.2f} EUR"]
    fmt("all", t["all"])
    for k in ("by_side", "by_strategy", "by_tier", "by_exit", "by_regime", "by_asset_class"):
        if t[k]:
            L.append(f" {k}:")
            for name, g in t[k].items():
                fmt(name, g)
    L += ["", f"Shadow book: every strong/tactical/watch rec, 1h replay ({s['resolved']} resolved, {s['pending']} pending)"]
    fmt("strong+tactical", s["all_actionable"])
    for k in ("by_tier", "in_book_vs_not", "by_side", "by_strategy", "by_asset_class", "by_regime", "by_p_win_bucket",
              "by_expected_r_bucket", "by_ai_side"):
        if s[k]:
            L.append(f" {k}:")
            for name, g in s[k].items():
                fmt(name, g)
    lz = losers(8)
    if lz:
        L += ["", "Worst trades (paper show <id> for full context):"]
        for x in lz:
            L.append(f"  #{x['id']} {x['symbol']} {x['side']} {x['exit']} {x['net_pnl_eur']:+.2f} EUR ({x['r']:+.2f}R) "
                     f"{x['strategy']} / {x['archetype']} / {x['regime']}  p_win {x['p_win']} E[R] {x['expected_r']}  "
                     f"MAE {x['mae_pct']}% MFE {x['mfe_pct']}%  flags: {'; '.join((x['flags'] or [])[:3])}")
    return "\n".join(L)
