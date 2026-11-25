"""Paper account engine: trades the Perpetuals scanner's book exactly as the Quick Open button
would on Kraken Futures, and marks it to the real market.

Entry (= web/crash_perps.js quickOpenPerpBySymbol -> kraken_trade.execute_deriv_open):
  market order for plan.qty, filled by walking the live Kraken order book (real VWAP, real
  spread and depth), isolated margin at plan.leverage, taker fee on the filled notional.
  The SL (stop-market) and TP (take_profit) are reduce-only, trigger on the MARK price, at the
  plan's absolute prices. If the mark is already through either level when the order goes in,
  Kraken would reject the bracket, so the trade is skipped (and logged) instead.

Exit, rebuilt minute by minute from Kraken's 1m MARK candles (what Kraken triggers on):
  - bar opens through liquidation -> liquidated, isolated margin lost;
  - bar opens through stop / target -> filled at that open (gap);
  - otherwise stop if the bar's range reaches it (stop first if both: the conservative call),
    else target;
  - no trigger by max_hold_h -> closed at market at the deadline (trade price), as the plan
    says. Turn off with config time_stop=false.
  Triggered fills pay the same slippage the entry paid against mid (same size, same book).
  Funding: Kraken's real hourly rates for every hour the position is open (longs pay when
  positive). Fees: taker on both legs. PnL, fees and funding settle in USD; the 200 EUR
  deposit stays EUR collateral, so equity in EUR also moves with EUR/USD, as on Kraken.

Because exits are rebuilt from history, the result does not depend on when `tick` runs.

Offline / asleep (the Mac is off the network several hours a day):
  - a tick first waits up to ONLINE_WAIT_S for Kraken to answer (launchd fires the missed tick
    the moment the lid opens, before Wi-Fi is back); if it never does, the tick records an
    offline heartbeat and exits cleanly, changing nothing;
  - any data fetch that fails mid-tick leaves that position / shadow untouched (no cursor moves)
    so the next tick redoes it from the same point. A failure is never booked as a fact
    (no "zero funding", no "book too thin", no time stop over unchecked minutes);
  - funding is booked up to the last hourly rate actually received, never up to "now";
  - a scan missed while offline is caught up at the first online tick within scan_catchup_h of
    its 16:00 UTC slot; a scan the machine slept through (> SCAN_STALE_S wall clock) is thrown
    away and redone, so a book is never executed on hours-old prices.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from .. import storage
from ..config import Settings
from ..net import Fetcher
from ..sources import kraken as kraken_fut
from . import ledger, market

log = logging.getLogger("remora.paper")

DEFAULT_CONFIG = {
    "start_capital_eur": 200.0,
    "scan_hour_utc": 16,  # one scan a day, from this UTC hour (the replay decided at 16:00 UTC)
    "scan_catchup_h": 12,  # a slot missed while offline still runs if the machine is back within this
    "time_stop": True,  # close at max_hold_h, as the plan prescribes
    "settings": {},  # overrides of remora.config.Settings for the paper scans
}
SHADOW_TIERS = ("strong_trade", "tactical_trade", "watch")
MIN_SLIP = 0.0001
ONLINE_WAIT_S = 120  # how long a tick waits for the network after wake before giving up
SCAN_STALE_S = 20 * 60  # wall clock a scan may take before its book is considered stale
FUNDING_LAG_S = 2 * 3600  # how long to hold a close while the last hour's funding rate is unpublished


class Offline(RuntimeError):
    """Kraken could not be reached; the tick changes nothing."""


# ------------------------------------------------------------------ pure pieces (tested)

def walk_book(levels: list[list[float]], qty: float) -> tuple[float | None, float]:
    """VWAP of a market order of `qty` against book levels [[price, size], ...] best first."""
    left, cost = qty, 0.0
    for px, sz in levels:
        take = min(left, sz)
        cost += take * px
        left -= take
        if left <= 1e-12:
            return cost / qty, qty
    filled = qty - left
    return (cost / filled if filled > 0 else None), filled


def liq_price(side: str, entry: float, qty: float, margin: float, mm: float) -> float:
    """Isolated-margin liquidation: mark where margin + unrealized = maintenance margin."""
    if side == "long":
        return max(0.0, (qty * entry - margin) / (qty * (1.0 - mm)))
    return (qty * entry + margin) / (qty * (1.0 + mm))


def find_exit(side: str, stop: float, target: float, liq: float, mark: dict, start: float, deadline: float,
              entry: float, mae: float = 0.0, mfe: float = 0.0) -> dict:
    """Walk 1m mark bars with open time in [start, deadline). Returns the first trigger (or None)
    and the running max adverse / favourable excursion in % of entry."""
    t, o, h, l = mark["t"], mark["o"], mark["h"], mark["l"]
    long = side == "long"
    last_end = start
    for j in range(len(t)):
        if t[j] < start or t[j] >= deadline:
            continue
        adv = (1 - l[j] / entry) if long else (h[j] / entry - 1)
        fav = (h[j] / entry - 1) if long else (1 - l[j] / entry)
        mae, mfe = max(mae, adv * 100), max(mfe, fav * 100)
        last_end = float(t[j]) + 60
        ev = None
        if long:
            if o[j] <= liq:
                ev = ("liquidation", liq)
            elif o[j] <= stop:
                ev = ("stop", o[j])
            elif o[j] >= target:
                ev = ("target", o[j])
            elif l[j] <= stop:
                ev = ("stop", stop)
            elif h[j] >= target:
                ev = ("target", target)
        else:
            if o[j] >= liq:
                ev = ("liquidation", liq)
            elif o[j] >= stop:
                ev = ("stop", o[j])
            elif o[j] <= target:
                ev = ("target", o[j])
            elif h[j] >= stop:
                ev = ("stop", stop)
            elif l[j] <= target:
                ev = ("target", target)
        if ev:
            return {"reason": ev[0], "ts": float(t[j]), "trigger_px": float(ev[1]),
                    "mae": round(mae, 3), "mfe": round(mfe, 3), "until": last_end}
    return {"reason": None, "mae": round(mae, 3), "mfe": round(mfe, 3), "until": last_end}


def settle(pos: dict, reason: str, trigger_px: float, taker_fee: float) -> dict:
    """Exit fill and PnL in USD. Liquidation loses the isolated margin."""
    sgn = 1 if pos["side"] == "long" else -1
    qty, entry = pos["qty"], pos["entry_px"]
    if reason == "liquidation":
        exit_px = trigger_px
        price_pnl = -pos["margin_usd"]
        fee = 0.0
    else:
        exit_px = trigger_px * (1 - sgn * max(MIN_SLIP, pos["slip_frac"]))
        price_pnl = sgn * qty * (exit_px - entry)
        fee = taker_fee * qty * exit_px
    net = price_pnl - pos["entry_fee_usd"] - fee + (pos.get("funding_usd") or 0.0)
    risk = qty * abs(entry - pos["stop_px"])
    return {
        "exit_px": exit_px,
        "exit_fee_usd": fee,
        "price_pnl_usd": price_pnl,
        "net_pnl_usd": net,
        "r_multiple": net / risk if risk > 0 else None,
    }


def shadow_outcome(side: str, entry: float, stop: float, target: float, k1h: dict, start: float,
                   deadline: float, cost_frac: float, funding_frac: float) -> dict | None:
    """1h-bar replay of a recommendation that was not traded (same rules as the backtest)."""
    t = k1h["t"]
    m = (t >= start - 3600) & (t < deadline)
    if not m.any():
        return None
    o, h, l, c = k1h["o"][m], k1h["h"][m], k1h["l"][m], k1h["c"][m]
    long = side == "long"
    sgn = 1 if long else -1
    status, px = "time", float(c[-1])
    mae = mfe = 0.0
    for j in range(len(o)):
        mae = max(mae, (1 - l[j] / entry) if long else (h[j] / entry - 1))
        mfe = max(mfe, (h[j] / entry - 1) if long else (1 - l[j] / entry))
        hit_s = l[j] <= stop if long else h[j] >= stop
        hit_t = h[j] >= target if long else l[j] <= target
        if hit_s:
            gap = o[j] <= stop if long else o[j] >= stop
            status, px = "stop", float(o[j] if gap else stop)
            break
        if hit_t:
            status, px = "target", float(target)
            break
    stop_frac = abs(stop / entry - 1)
    pnl = sgn * (px / entry - 1) - cost_frac + funding_frac
    return {"exit_reason": status, "exit_px": px, "pnl_pct": round(pnl * 100, 3),
            "r": round(pnl / stop_frac, 3) if stop_frac else None,
            "mae_pct": round(mae * 100, 2), "mfe_pct": round(mfe * 100, 2),
            "funding_pct": round(funding_frac * 100, 4)}


# ------------------------------------------------------------------ account state

def config() -> dict:
    return {**DEFAULT_CONFIG, **(ledger.get_meta("config") or {})}


def ensure_account(start_capital_eur: float | None = None) -> dict:
    ledger.init()
    if ledger.get_meta("created_at") is None:
        cfg = {**DEFAULT_CONFIG}
        if start_capital_eur:
            cfg["start_capital_eur"] = float(start_capital_eur)
        ledger.set_meta("config", cfg)
        ledger.set_meta("created_at", time.time())
        ledger.add_cash("deposit", "EUR", cfg["start_capital_eur"], note="starting capital")
        log.info("paper account created with %.2f EUR", cfg["start_capital_eur"])
    return config()


def paper_settings(equity_eur: float) -> Settings:
    s = Settings()
    for k, v in (config().get("settings") or {}).items():
        if hasattr(s, k):
            setattr(s, k, v)
    s.capital_eur = round(equity_eur, 2)  # = "Sync capital" from the Kraken margin equity
    return s


def valuation(tickers: dict, eurusd: float) -> dict:
    bal = ledger.balances()
    cash_eur, cash_usd = bal.get("EUR", 0.0), bal.get("USD", 0.0)
    unreal = used = 0.0
    missing = []
    open_pos = ledger.open_positions()
    for p in open_pos:
        tk = tickers.get(p["symbol"]) or {}
        if not (tk.get("markPrice") or tk.get("last")):
            missing.append(p["symbol"])
        mark = float(tk.get("markPrice") or tk.get("last") or p["entry_px"])
        sgn = 1 if p["side"] == "long" else -1
        unreal += sgn * p["qty"] * (mark - p["entry_px"])
        used += p["margin_usd"]
    eq = cash_eur + (cash_usd + unreal) / eurusd
    return {"equity_eur": eq, "cash_eur": cash_eur, "cash_usd": cash_usd, "unrealized_usd": unreal,
            "margin_used_usd": used, "open_n": len(open_pos), "eurusd": eurusd, "missing_marks": missing}


# ------------------------------------------------------------------ settle open positions

async def _fetch_funding(f: Fetcher, symbol: str) -> list[tuple[float, float]] | None:
    """Hourly funding history, or None if it could not be fetched (never [] on failure)."""
    try:
        return await market.funding(f, symbol)
    except Exception as exc:  # noqa: BLE001
        log.warning("funding %s unavailable (%s); retrying next tick", symbol, exc)
        return None


def _funding_lagging(pos: dict, rates: list[tuple[float, float]], until: float, now: float) -> bool:
    """True if the hourly rate for the last full hour before `until` should exist but has not been
    published yet. Closing now would drop that hour for good, so the close waits a tick."""
    boundary = math.floor(until / 3600) * 3600
    frm = pos["funding_until"] or pos["opened_at"]
    if boundary <= frm or now - boundary > FUNDING_LAG_S:
        return False
    return not any(ts >= boundary for ts, _ in rates)


def _book_funding(pos: dict, rates: list[tuple[float, float]], until: float, c) -> float:
    """Book every hourly rate in (funding_until, until]. The cursor moves to the last rate booked,
    not to `until`, so a rate Kraken publishes late is still booked next tick."""
    sgn = 1 if pos["side"] == "long" else -1
    frm = pos["funding_until"] or pos["opened_at"]
    cursor, paid = frm, 0.0
    for ts, rate in sorted(rates):
        if frm < ts <= until:
            amt = -sgn * pos["qty"] * rate
            paid += amt
            cursor = ts
            ledger.add_cash("funding", "USD", amt, pos["id"], f"{pos['symbol']} {rate:+.6g}", ts=ts, c=c)
    total = (pos["funding_usd"] or 0.0) + paid
    c.execute("UPDATE positions SET funding_usd=?, funding_until=? WHERE id=?", (total, cursor, pos["id"]))
    pos["funding_usd"], pos["funding_until"] = total, cursor
    return paid


async def _time_exit_px(f: Fetcher, symbol: str, deadline: float, mark: dict) -> float:
    """Trade price at the deadline minute; NaN (= retry next tick) if it cannot be fetched."""
    m0 = math.floor(deadline / 60) * 60
    try:
        tr = await market.candles_1m(f, symbol, m0, m0 + 600, kind="trade")
    except Exception as exc:  # noqa: BLE001
        log.warning("trade 1m %s unavailable (%s); time stop retried next tick", symbol, exc)
        return float("nan")
    if len(tr["t"]):
        return float(tr["o"][0])
    prior = mark["t"] < deadline
    if prior.any():
        return float(mark["c"][prior][-1])
    return float("nan")


async def settle_open(f: Fetcher, now: float, taker_fee: float, eurusd: float) -> list[dict]:
    """Walk every open position forward from where the last tick stopped. A position whose data
    cannot be fetched is left exactly as it was; the next tick picks it up from the same minute."""
    cfg = config()
    closed = []
    for pos in ledger.open_positions():
        start = pos["checked_until"] or (math.ceil(pos["opened_at"] / 60) * 60)
        horizon = min(now, pos["deadline_ts"]) if cfg["time_stop"] else now
        try:
            mark = await market.candles_1m(f, pos["symbol"], start, horizon, kind="mark")
            if not len(mark["t"]):  # genuinely no mark history: fall back to trades
                mark = await market.candles_1m(f, pos["symbol"], start, horizon, kind="trade")
        except Exception as exc:  # noqa: BLE001
            log.warning("#%s %s: 1m candles unavailable (%s); retrying next tick", pos["id"], pos["symbol"], exc)
            continue
        rates = await _fetch_funding(f, pos["symbol"])
        if rates is None:
            continue
        # only bars that have fully closed
        done = mark["t"] + 60 <= now
        mark = {k: v[done] for k, v in mark.items()}
        ev = find_exit(pos["side"], pos["stop_px"], pos["target_px"], pos["liq_px"], mark, start,
                       pos["deadline_ts"] if cfg["time_stop"] else float("inf"), pos["entry_px"],
                       pos["mae_pct"] or 0.0, pos["mfe_pct"] or 0.0)
        reason, trig, exit_ts = ev["reason"], ev.get("trigger_px"), ev.get("ts")
        # Time-stop only once every minute up to the deadline was checked, so a gap in the data can
        # never hide a stop-out (after a day, accept a gap in Kraken's own data: the fetch above
        # succeeded, so this is not a network failure).
        walked = max(start, ev["until"]) >= pos["deadline_ts"] - 120 or now > pos["deadline_ts"] + 86400
        if reason is None and cfg["time_stop"] and walked and now >= pos["deadline_ts"] + 60:
            reason, exit_ts = "time", pos["deadline_ts"]
            trig = await _time_exit_px(f, pos["symbol"], pos["deadline_ts"], mark)
            if not math.isfinite(trig):
                continue  # no price yet; leave the position untouched and retry next tick
        if reason and _funding_lagging(pos, rates, exit_ts, now):
            log.info("#%s %s: %s at %s, waiting for the last funding rate", pos["id"], pos["symbol"], reason, exit_ts)
            continue
        with ledger.conn() as c:
            _book_funding(pos, rates, exit_ts if reason else now, c)
            c.execute("UPDATE positions SET checked_until=?, mae_pct=?, mfe_pct=? WHERE id=?",
                      (max(start, ev["until"]), ev["mae"], ev["mfe"], pos["id"]))
            if reason:
                st = settle(pos, reason, trig, taker_fee)
                ledger.add_cash("realized_pnl", "USD", st["price_pnl_usd"], pos["id"], f"{pos['symbol']} {reason}", ts=exit_ts, c=c)
                if st["exit_fee_usd"]:
                    ledger.add_cash("fee", "USD", -st["exit_fee_usd"], pos["id"], f"{pos['symbol']} exit", ts=exit_ts, c=c)
                c.execute(
                    "UPDATE positions SET status='closed', closed_at=?, exit_reason=?, exit_trigger_px=?, exit_px=?,"
                    " exit_fee_usd=?, price_pnl_usd=?, net_pnl_usd=?, net_pnl_eur=?, r_multiple=?, eurusd_close=? WHERE id=?",
                    (exit_ts, reason, trig, st["exit_px"], st["exit_fee_usd"], st["price_pnl_usd"], st["net_pnl_usd"],
                     st["net_pnl_usd"] / eurusd, st["r_multiple"], eurusd, pos["id"]),
                )
                closed.append({**pos, **st, "exit_reason": reason})
                log.info("closed #%s %s %s: %s net %+.2f USD (%.2fR)", pos["id"], pos["symbol"], pos["side"], reason,
                         st["net_pnl_usd"], st["r_multiple"] or 0)
    return closed


# ------------------------------------------------------------------ shadows (every rec, traded or not)

async def resolve_shadows(f: Fetcher, now: float, taker_fee: float) -> int:
    pend = ledger.rows("SELECT * FROM shadows WHERE status='pending' AND deadline_ts < ?", (now - 3600,))
    n = 0
    fund_cache: dict[str, list] = {}
    for s in pend:
        try:
            k1h = await market.candles(f, s["symbol"], "1h", s["ts"] - 7200, s["deadline_ts"] + 7200)
            if s["symbol"] not in fund_cache:
                fund_cache[s["symbol"]] = await market.funding(f, s["symbol"])
        except Exception as exc:  # noqa: BLE001 - most likely offline: stop here, the rest waits too
            log.warning("shadow resolution paused (%s); %d left for the next tick", exc, len(pend) - n)
            break
        sgn = 1 if s["side"] == "long" else -1
        feats = json.loads(s["features"] or "{}")
        spread = float(feats.get("spread_frac") or 0.002)
        fund = sum(-sgn * r / s["entry_px"] for ts, r in fund_cache[s["symbol"]] if s["ts"] < ts <= s["deadline_ts"])
        out = shadow_outcome(s["side"], s["entry_px"], s["stop_px"], s["target_px"], k1h, s["ts"], s["deadline_ts"],
                             2 * taker_fee + spread, fund)
        with ledger.conn() as c:
            if out is None:
                if now - s["deadline_ts"] > 7 * 86400:
                    c.execute("UPDATE shadows SET status='no_data', resolved_at=? WHERE id=?", (now, s["id"]))
                continue
            c.execute(
                "UPDATE shadows SET status='resolved', exit_reason=?, exit_px=?, r=?, pnl_pct=?, mae_pct=?, mfe_pct=?,"
                " funding_pct=?, resolved_at=? WHERE id=?",
                (out["exit_reason"], out["exit_px"], out["r"], out["pnl_pct"], out["mae_pct"], out["mfe_pct"],
                 out["funding_pct"], now, s["id"]),
            )
        n += 1
    return n


# ------------------------------------------------------------------ scan + execute the book

def _compact_row(r: dict) -> dict:
    drop = ("chart_4h", "chart_1d", "news", "equity_financials", "deep_web")
    return {k: v for k, v in r.items() if k not in drop}


async def run_scan(equity_eur: float) -> dict:
    from ..crash.perp_pipeline import PerpCrashScanner

    storage.init()  # the scanner checks the shared Gemini budget in the app DB
    s = paper_settings(equity_eur)
    scanner = PerpCrashScanner(s, emit=lambda _e: None, persist=False)
    return await scanner.run()


async def execute_book(f: Fetcher, scan_id: int, res: dict, settings: Settings, eurusd: float) -> dict:
    summary, results = res["summary"], res["results"]
    by_sym = {r["symbol"]: r for r in results}
    book = (summary.get("portfolio") or {}).get("positions") or []
    regime = ((summary.get("macro") or {}).get("perp_regime") or {}).get("sub_regime")
    tickers = await kraken_fut.get_tickers(f)
    val = valuation(tickers, eurusd)
    eq_eur = val["equity_eur"]
    open_pos = ledger.open_positions()
    held = {p["symbol"] for p in open_pos}
    used_usd = val["margin_used_usd"]
    open_risk_eur = sum(json.loads(p["plan"]).get("max_loss_eur", 0.0) for p in open_pos)
    opened, skipped = [], []
    if val["missing_marks"]:
        raise Offline(f"no mark price for open {', '.join(val['missing_marks'])}: equity unknown")
    # Every order book up front: if the network drops here, nothing has been opened yet and the
    # whole scan is retried next tick instead of the trade being logged as "book too thin".
    syms = list(dict.fromkeys(c["symbol"] for c in book if c["symbol"] not in held))
    try:
        books = dict(zip(syms, await asyncio.gather(*(market.order_book(f, x) for x in syms))))
    except Exception as exc:  # noqa: BLE001
        raise Offline(f"order book unavailable: {exc}") from exc

    def skip(card, reason):
        skipped.append({"symbol": card["symbol"], "side": card["side"], "reason": reason})
        with ledger.conn() as c:
            c.execute("INSERT INTO skipped(scan_id, ts, symbol, side, reason, plan) VALUES (?,?,?,?,?,?)",
                      (scan_id, time.time(), card["symbol"], card["side"], reason, json.dumps(card)))

    for rank, card in enumerate(book, 1):
        sym, side = card["symbol"], card["side"]
        row = by_sym.get(sym) or {}
        plan = (row.get("plans") or {}).get(side) or card  # what Quick Open sends
        if sym in held:
            skip(card, "already holding this contract")
            continue
        if len(open_pos) + len(opened) >= settings.max_positions:
            skip(card, f"max {settings.max_positions} open positions")
            continue
        if open_risk_eur + plan["max_loss_eur"] > 0.30 * eq_eur + 1e-6:
            skip(card, "30% combined stop-loss cap (incl. open positions)")
            continue
        qty = float(plan["qty"])
        ob = books[sym]
        levels = ob["asks"] if side == "long" else ob["bids"]
        vwap, filled = walk_book(levels, qty)
        if not vwap or filled < qty * 0.999:
            skip(card, f"order book too thin for {qty} (filled {filled})")
            continue
        bid, ask = (ob["bids"][0][0] if ob["bids"] else vwap), (ob["asks"][0][0] if ob["asks"] else vwap)
        mid = (bid + ask) / 2
        tk = tickers.get(sym) or {}
        mark_px = float(tk.get("markPrice") or mid)
        stop, target = float(plan["stop"]), float(plan["target"])
        bad = (stop >= mark_px or target <= mark_px) if side == "long" else (stop <= mark_px or target >= mark_px)
        if bad:
            skip(card, f"mark {mark_px:g} already through stop {stop:g} / target {target:g}: Kraken would reject the bracket")
            continue
        lev = float(plan["leverage"])
        notional = qty * vwap
        margin = notional / lev
        fee = settings.taker_fee * notional
        free_usd = eq_eur * eurusd - used_usd
        if margin + fee > free_usd or used_usd + margin > settings.max_portfolio_margin_pct * eq_eur * eurusd + 1e-6:
            skip(card, f"insufficient free margin ({free_usd:.2f} USD free, needs {margin + fee:.2f})")
            continue
        mm = float((row.get("inst") or {}).get("maint_margin") or 0.05)
        now = time.time()
        liq = liq_price(side, vwap, qty, margin, mm)
        slip = abs(vwap / mid - 1) if mid > 0 else 0.0005
        with ledger.conn() as c:
            cur = c.execute(
                "INSERT INTO positions(scan_id, symbol, display, side, status, opened_at, qty, leverage, maint_margin,"
                " entry_px, entry_mid, entry_mark, slip_frac, entry_fee_usd, margin_usd, liq_px, stop_px, target_px,"
                " max_hold_h, deadline_ts, eurusd_open, book_rank, tier, strategy, score, p_win, expected_r, plan, rec,"
                " regime, checked_until, funding_until, funding_usd)"
                " VALUES (?,?,?,?, 'open', ?,?,?,?, ?,?,?,?,?, ?,?,?,?, ?,?,?,?, ?,?,?,?,?, ?,?,?, NULL, ?, 0)",
                (scan_id, sym, card.get("display") or sym, side, now, qty, lev, mm,
                 vwap, mid, mark_px, slip, fee, margin, liq, stop, target,
                 float(plan["max_hold_h"]), now + float(plan["max_hold_h"]) * 3600, eurusd, rank,
                 card.get("tier"), plan.get("strategy") or card.get("strategy_label"), card.get("score"),
                 plan.get("p_win"), plan.get("expected_r"), json.dumps(plan), json.dumps(_compact_row(row)),
                 regime, now),
            )
            pid = cur.lastrowid
            ledger.add_cash("fee", "USD", -fee, pid, f"{sym} entry", ts=now, c=c)
        used_usd += margin
        open_risk_eur += plan["max_loss_eur"]
        held.add(sym)
        opened.append({"id": pid, "symbol": sym, "side": side, "qty": qty, "entry": vwap, "leverage": lev})
        log.info("opened #%s %s %s qty=%s @ %.6g (mid %.6g) %sx, SL %g TP %g", pid, sym, side, qty, vwap, mid, lev, stop, target)

    # Shadow-track every actionable/watch recommendation, traded or not.
    book_syms = {c["symbol"] for c in book}
    now = time.time()
    with ledger.conn() as c:
        for r in results:
            if r.get("tier") not in SHADOW_TIERS:
                continue
            side = r.get("recommended_side") if r.get("recommended_side") in ("long", "short") else r.get("best_side")
            p = (r.get("plans") or {}).get(side)
            tk = r.get("tk") or {}
            px = tk.get("price")
            if not p or not px or not p.get("stop") or not p.get("target"):
                continue
            feats = {
                "spread_frac": tk.get("spread_frac"), "volume_usd": tk.get("volume_usd"),
                "pillars": {k: v.get("score") for k, v in (r.get("pillars") or {}).items()},
                "flags": r.get("flags"), "tier_reason": r.get("tier_reason"),
                "event_risk": (r.get("catalysts") or {}).get("event_risk"),
                "plan": {k: p.get(k) for k in ("rr", "stop_pct", "target_pct", "leverage", "p_win", "p_green", "expected_r",
                                               "align_score", "hazard_penalty", "rank_metric", "funding_cost_pct",
                                               "tail_adv_48h_pct", "setup_active", "strategy")},
                "cm": {k: (r.get("crash_metrics") or {}).get(k) for k in ("ret_24h", "ret_7d", "ret_30d", "dd_from_peak", "z_5d",
                                                                         "rsi_4h", "rsi_1d", "atr_4h_pct", "rel_7d_bench")},
                "regime": regime, "ai_side": (r.get("ai") or {}).get("preferred_side"),
            }
            c.execute(
                "INSERT INTO shadows(scan_id, ts, symbol, side, tier, score, rank, in_book, strategy, archetype, asset_class,"
                " entry_px, stop_px, target_px, max_hold_h, deadline_ts, p_win, expected_r, features)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scan_id, now, r["symbol"], side, r.get("tier"), r.get("score"), r.get("rank"), int(r["symbol"] in book_syms),
                 p.get("strategy"), r.get("archetype"), r.get("effective_asset_class"), float(px), float(p["stop"]),
                 float(p["target"]), float(p["max_hold_h"]), now + float(p["max_hold_h"]) * 3600, p.get("p_win"),
                 p.get("expected_r"), json.dumps(feats)),
            )
    return {"opened": opened, "skipped": skipped, "book": len(book)}


# ------------------------------------------------------------------ one tick

def scan_slot(now: float) -> float:
    """Start of the current daily scan slot: the latest scan_hour_utc at or before `now`."""
    d = datetime.fromtimestamp(now, timezone.utc)
    slot = d.replace(hour=int(config()["scan_hour_utc"]), minute=0, second=0, microsecond=0)
    if slot > d:
        slot -= timedelta(days=1)
    return slot.timestamp()


def scan_due(now: float) -> bool:
    """One scan per slot. A slot missed while the machine was offline or asleep runs at the first
    online tick, as long as that is within scan_catchup_h of the slot start; after that it is
    skipped (the next slot is closer than the missed one)."""
    slot = scan_slot(now)
    if now - slot > float(config()["scan_catchup_h"]) * 3600:
        return False
    last = ledger.last_scan()
    return not last or last["started_at"] < slot


async def wait_online(f: Fetcher, max_wait: float = ONLINE_WAIT_S) -> tuple[float, dict]:
    """EUR/USD and the Kraken Futures tickers, retrying for up to `max_wait` seconds (wall clock)
    so a tick fired the moment the Mac wakes survives Wi-Fi taking a while to come back."""
    t0, last_exc = time.time(), None
    while True:
        try:
            eurusd, tickers = await asyncio.gather(kraken_fut.get_eurusd(f), kraken_fut.get_tickers(f))
            if eurusd and tickers:
                return float(eurusd), tickers
            last_exc = RuntimeError("empty EUR/USD or tickers")
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        if time.time() - t0 >= max_wait:
            raise Offline(f"Kraken unreachable for {max_wait:.0f}s: {last_exc}")
        await asyncio.sleep(10)


def heartbeat(ok: bool, note: str = "") -> None:
    h = ledger.get_meta("health") or {}
    now = time.time()
    h["last_attempt"] = now
    if ok:
        h["last_ok"] = now
        h["failed_since_ok"] = 0
    else:
        h["failed_since_ok"] = int(h.get("failed_since_ok") or 0) + 1
        h["last_failure"] = now
        h["last_failure_note"] = note[:500]
    ledger.set_meta("health", h)


async def tick(force_scan: bool = False, no_scan: bool = False, online_wait: float = ONLINE_WAIT_S) -> dict:
    cfg = ensure_account()
    taker = float((cfg.get("settings") or {}).get("taker_fee") or Settings().taker_fee)
    f = Fetcher()
    out: dict[str, Any] = {}
    try:
        try:
            eurusd, _ = await wait_online(f, online_wait)
        except Offline as exc:
            log.info("offline, nothing changed: %s", exc)
            heartbeat(False, f"offline: {exc}")
            return {"offline": str(exc)}
        now = time.time()
        out["closed"] = await settle_open(f, now, taker, eurusd)
        out["shadows_resolved"] = await resolve_shadows(f, now, taker)

        # fresh clock: the machine may have slept during settlement
        if force_scan or (not no_scan and scan_due(time.time())):
            tickers = await kraken_fut.get_tickers(f)
            val = valuation(tickers, eurusd)
            with ledger.conn() as c:
                scan_id = c.execute("INSERT INTO scans(started_at, status, equity_eur, eurusd) VALUES (?,?,?,?)",
                                    (time.time(), "running", val["equity_eur"], eurusd)).lastrowid
            t0 = time.time()
            try:
                if val["missing_marks"]:
                    raise Offline(f"no mark price for open {', '.join(val['missing_marks'])}: equity unknown")
                res = await run_scan(val["equity_eur"])
                if time.time() - t0 > SCAN_STALE_S:  # wall clock: includes time asleep
                    raise Offline(f"scan took {(time.time() - t0) / 60:.0f} min (machine asleep or network stalled):"
                                  " book is stale, redoing next tick")
                s = paper_settings(val["equity_eur"])
                ex = await execute_book(f, scan_id, res, s, eurusd)
                with ledger.conn() as c:
                    c.execute("UPDATE scans SET finished_at=?, status='done', settings=?, summary_gz=?, results_gz=?,"
                              " n_book=?, n_opened=? WHERE id=?",
                              (time.time(), json.dumps(s.to_dict()), ledger.gz(res["summary"]),
                               ledger.gz([_compact_row(r) for r in res["results"]]), ex["book"], len(ex["opened"]), scan_id))
                out["scan"] = {"id": scan_id, **ex}
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, Offline):
                    log.warning("paper scan aborted, retried next tick: %s", exc)
                else:
                    log.exception("paper scan failed")
                with ledger.conn() as c:
                    c.execute("UPDATE scans SET finished_at=?, status='failed', error=? WHERE id=?",
                              (time.time(), str(exc)[:2000], scan_id))
                out["scan_error"] = str(exc)

        try:
            tickers = await kraken_fut.get_tickers(f)
        except Exception as exc:  # noqa: BLE001
            tickers = {}
            log.warning("tickers unavailable at the end of the tick (%s)", exc)
        val = valuation(tickers, eurusd)
        if tickers and not val["missing_marks"]:  # never snapshot an equity built on entry prices
            with ledger.conn() as c:
                c.execute("INSERT OR REPLACE INTO equity VALUES (?,?,?,?,?,?,?,?)",
                          (time.time(), val["equity_eur"], val["cash_eur"], val["cash_usd"], val["unrealized_usd"],
                           val["margin_used_usd"], val["open_n"], eurusd))
        out["valuation"] = val
        heartbeat(True)
        return out
    finally:
        await f.close()


def run_tick(**kw) -> dict:
    return asyncio.run(tick(**kw))
