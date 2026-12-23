"""Performance numbers shared by the dashboard, the CLI and the weekly review."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

from . import ledger


def agg(xs: list[dict]) -> dict:
    rs = [x["r"] for x in xs if x.get("r") is not None]
    n = len(xs)
    if not n:
        return {"n": 0}
    wins = [x for x in xs if (x.get("net_eur") if x.get("net_eur") is not None else x.get("r") or 0) > 0]
    out: dict[str, Any] = {"n": n, "win_rate": round(len(wins) / n, 3)}
    if rs:
        mean = sum(rs) / len(rs)
        sd = (sum((r - mean) ** 2 for r in rs) / (len(rs) - 1)) ** 0.5 if len(rs) > 1 else None
        out |= {"avg_r": round(mean, 3), "sum_r": round(sum(rs), 2), "se_r": round(sd / len(rs) ** 0.5, 3) if sd else None}
    er = [x["expected_r"] for x in xs if x.get("expected_r") is not None]
    if er:
        out["pred_r"] = round(sum(er) / len(er), 3)
    if any(x.get("net_eur") is not None for x in xs):
        out["net_eur"] = round(sum(x.get("net_eur") or 0 for x in xs), 2)
    out["exits"] = {k: sum(1 for x in xs if x.get("exit_reason") == k) for k in sorted({x.get("exit_reason") or "?" for x in xs})}
    return out


def group(xs: list[dict], key: str) -> dict:
    g: dict[str, list] = defaultdict(list)
    for x in xs:
        g[str(x.get(key) or "none")].append(x)
    return {k: agg(v) for k, v in sorted(g.items(), key=lambda kv: -len(kv[1]))}


def closed_trades(since: float = 0) -> list[dict]:
    return ledger.rows("SELECT * FROM trades WHERE status='closed' AND closed_at>=? ORDER BY closed_at DESC", (since,))


def max_drawdown() -> float:
    peak = dd = 0.0
    for r in ledger.rows("SELECT adj_eur FROM equity ORDER BY ts"):
        peak = max(peak, r["adj_eur"])
        dd = max(dd, 1 - r["adj_eur"] / peak if peak > 0 else 0)
    return dd


def change_since(ts: float, now_adj: float | None) -> float | None:
    r = ledger.rows("SELECT adj_eur FROM equity WHERE ts>=? ORDER BY ts LIMIT 1", (ts,))
    return now_adj - r[0]["adj_eur"] if r and now_adj is not None else None


def performance() -> dict:
    tr = closed_trades()
    sh = ledger.rows("SELECT kind, tier, side, strategy, asset_class, regime, traded, r, expected_r, exit_reason FROM shadows WHERE status='resolved'")
    fees = sum(t["fees_usd"] or 0 for t in tr)
    return {
        "trades": {"all": agg(tr), **{f"by_{k}": group(tr, k) for k in ("source", "side", "strategy", "exit_reason", "asset_class", "tier")}},
        "shadows": {"all": agg(sh), **{f"by_{k}": group(sh, k) for k in ("tier", "side", "strategy", "asset_class", "regime")}},
        "fees_usd": round(fees, 2), "funding_usd": round(sum(t["funding_usd"] or 0 for t in tr), 2),
        "max_drawdown": round(max_drawdown(), 4),
        "pending_shadows": ledger.rows("SELECT COUNT(*) n FROM shadows WHERE status='pending'")[0]["n"],
    }


def text() -> str:
    live, p = ledger.get_meta("live") or {}, performance()
    start = ledger.get_meta("start_equity_eur") or 0
    age = time.time() - (live.get("ts") or 0)
    out = [f"Remora bot ({live.get('mode')}, code {str(live.get('rev'))[:10]}), last cycle {age:.0f}s ago",
           f"equity {live.get('equity_eur', 0):.2f} EUR, trading result {live.get('adj_eur', start) - start:+.2f} EUR since start, max drawdown {p['max_drawdown']:.1%}"]
    for sec in ("trades", "shadows"):
        out.append(f"\n{sec.upper()}")
        for g, d in p[sec].items():
            for k, a in ({"": d} if g == "all" else d).items():
                if a.get("n"):
                    out.append(f"  {g:16s} {k:20s} n={a['n']:<4d} win {a['win_rate']:.0%}  avgR {a.get('avg_r', 0):+.2f} ± {a.get('se_r') or 0:.2f}"
                               f"  (predicted {a.get('pred_r') or 0:+.2f})  {a.get('exits')}" + (f"  net {a['net_eur']:+.2f} EUR" if "net_eur" in a else ""))
    return "\n".join(out)
