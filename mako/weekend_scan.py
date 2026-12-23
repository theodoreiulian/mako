"""The Sunday strategy, run on its own: weekend reversal on stock and index perpetuals.

This is the whole live app: it looks at the ~29 stock/index perps, needs only prices
(no AI, no news), and finishes in seconds. The rule and its evidence live in
analysis/weekend.py and docs/backtest-results.md (revision 3).
"""

from __future__ import annotations

import asyncio
import json
import time

from .analysis import weekend as W
from .config import DATA_DIR, Settings
from .net import Fetcher, safe
from .sources import kraken

LATEST = DATA_DIR / "weekend_latest.json"


async def run(settings: Settings, now: float | None = None) -> dict:
    now = now or time.time()
    sched = W.schedule(now)
    f = Fetcher()
    try:
        insts, _ = await kraken.get_perpetuals(f, settings.region)
        insts = [i for i in insts if i.asset_class in ("stock", "index")]
        tickers = await kraken.get_tickers(f)
        eurusd = await safe(kraken.get_eurusd(f), None) or 1.08
        sem = asyncio.Semaphore(8)

        async def candles(inst):
            async with sem:
                k = await safe(kraken.get_candles(f, inst.symbol, "1h", 120), None)
            return inst, (kraken.closed_bars({"1h": k}, now)["1h"] if k is not None and len(k["c"]) else None)

        got = await asyncio.gather(*(candles(i) for i in insts))
    finally:
        await f.close()

    rows, plans = [], []
    actionable = sched["status"] == "open"
    for inst, k1h in got:
        tk = tickers.get(inst.symbol, {})
        bid, ask = float(tk.get("bid") or 0), float(tk.get("ask") or 0)
        price = (bid + ask) / 2 if bid and ask else float(tk.get("markPrice") or tk.get("last") or 0)
        t = {"symbol": inst.symbol, "inst": inst.to_dict(), "_inst": inst, "_candles": {"1h": k1h},
             "tk": {"price": price, "spread_frac": (ask - bid) / price if bid and ask and price else 0.002,
                    "volume_usd": float(tk.get("volumeQuote") or 0), "suspended": bool(tk.get("suspended"))},
             "pos": {"kraken_funding_hourly": float(tk["relativeFundingRate"]) if tk.get("relativeFundingRate") is not None else None}}
        ref = W.friday_close(k1h, sched["fri_close"]) if k1h is not None and now >= sched["fri_close"] else None
        move = price / ref - 1 if ref and price else None
        row = {"symbol": inst.symbol, "display": inst.base.upper().rstrip("X") if inst.base.upper().endswith("X") else inst.base.upper(),
               "name": inst.name_hint, "asset_class": inst.asset_class, "price": price, "fri_close": ref, "move": move,
               "region_ok": inst.region_ok, "volume_usd": t["tk"]["volume_usd"], "spread_pct": t["tk"]["spread_frac"] * 100,
               "signal": None, "plan": None, "reason": None}
        if move is None:
            row["reason"] = "Friday's close not available yet" if now < sched["fri_close"] else "no price data"
        elif abs(move) <= W.MIN_MOVE:
            row["reason"] = f"moved {move * 100:+.2f}%: under the {W.MIN_MOVE * 100:.0f}% threshold"
        elif not inst.region_ok or t["tk"]["suspended"]:
            row["reason"] = "not tradeable on your Kraken platform" if not inst.region_ok else "market suspended"
        else:
            side = "short" if move > 0 else "long"
            plan = W.build_plan(t, side, abs(move), sched["exit"], max(now, sched["window_open"]) if not actionable else now,
                                settings, eurusd)
            if plan and not plan["liquid"]:
                row["reason"] = f"too illiquid for this size (24h volume ${t['tk']['volume_usd']:,.0f})"
            elif plan:
                row["signal"] = side
                row["plan"] = plan
                plans.append(row)
        rows.append(row)

    # The book: largest moves first, within the margin budget and the 30% combined stop-loss cap.
    budget = settings.capital_eur * settings.max_portfolio_margin_pct
    used = risk_sum = 0.0
    book = []
    for r in sorted(plans, key=lambda r: -abs(r["move"])):
        p = r["plan"]
        if used + p["margin_eur"] > budget or risk_sum + p["max_loss_eur"] > 0.30 * settings.capital_eur:
            r["reason"] = "skipped: margin budget or combined-loss cap reached"
            continue
        used += p["margin_eur"]
        risk_sum += p["max_loss_eur"]
        r["in_book"] = True
        book.append(r["symbol"])
    out = {"scanned_at": now, "schedule": sched, "actionable": actionable, "rows": sorted(rows, key=lambda r: -abs(r["move"] or 0)),
           "book": {"symbols": book, "margin_eur": round(used, 2), "max_loss_eur": round(risk_sum, 2),
                    "ev_eur": round(sum(r["plan"]["ev_eur"] for r in plans if r.get("in_book")), 2),
                    "capital_eur": settings.capital_eur},
           "evidence": {"trades": 193, "net_per_trade_pct": 1.4, "green_rate": 0.57, "worst_pct": -11,
                        "train_net_pct": 0.25, "holdout_net_pct": 2.29}}
    LATEST.parent.mkdir(parents=True, exist_ok=True)
    LATEST.write_text(json.dumps(out, default=str))
    return out


def latest() -> dict | None:
    return json.loads(LATEST.read_text()) if LATEST.exists() else None
