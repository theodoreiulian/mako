"""The bot's main loop. Every cycle, in this order:

 1. read the account (equity, positions, resting orders) and Kraken's account log
 2. reconcile the ledger with it: Kraken is always right. Unknown positions are adopted, vanished
    ones are booked from the account log (exact fills, fees and funding)
 3. protect: every position must have a stop-loss resting at Kraken, for its full size
 4. exit: deadlines, Sunday exits, reversed signals, "close all" requests
 5. scan when a slot is due (in a subprocess, so a slow or broken scan never delays 1-4) and
    open what the policy picks

If the process or the server dies, stops and targets keep working: they rest at Kraken.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from ..analysis import weekend as W
from ..net import Fetcher
from . import guardrails, ledger, market, policy
from .broker import TAKER, BrokerError, LiveBroker, OrderUnknown, State, pause

log = logging.getLogger("remora.bot")

CYCLE_S = 20
LOG_SYNC_S = 180
SNAPSHOT_S = 300
SCAN_TIMEOUT_S = 25 * 60
SCAN_RETRY_S = 600
GONE_CONFIRM_S = 30  # a position must be missing this long before it is booked as closed
GONE_GIVE_UP_S = 1800
CLOSE_RETRY_S = 45
ADOPTED_HOLD_H = 108.0
FLOW_INFOS = ("transfer", "deposit", "withdrawal")


def code_rev() -> str:
    p = Path(__file__).resolve().parents[2] / "REVISION"
    return p.read_text().strip() if p.exists() else "dev"


def is_flow(info: str) -> bool:
    return any(k in info.lower() for k in FLOW_INFOS)


class Engine:
    def __init__(self, broker: LiveBroker, strategy: dict | None = None):
        self.b = broker
        self.s = strategy or guardrails.load_strategy()
        self.rev = code_rev()
        self.scan: dict[str, Any] | None = None
        self.shadow_proc: asyncio.subprocess.Process | None = None
        self.last_log_sync = 0.0
        self.last_snapshot = 0.0
        self.st: State | None = None
        self.scan_failed_at: dict[str, float] = {}

    # ------------------------------------------------------------ small helpers

    def trades(self) -> list[dict]:
        return ledger.active_trades(self.b.mode)

    async def _sync(self) -> State:
        self.st = await self.b.sync()
        return self.st

    async def sync_log(self) -> None:
        """Copy new account-log entries into the ledger, tracking deposits and withdrawals."""
        while True:
            batch = await self.b.log_since(ledger.last_log_id())
            self.last_log_sync = time.time()
            if not batch:
                return
            with ledger.conn() as c:
                c.executemany(
                    "INSERT OR IGNORE INTO account_log(id, ts, info, asset, contract, delta, new_balance, realized_pnl, fee, funding, trade_px)"
                    " VALUES (:id,:ts,:info,:asset,:contract,:delta,:new_balance,:realized_pnl,:fee,:funding,:trade_px)", batch)
            if len(batch) < 500:
                return

    def flows_eur(self, eurusd: float) -> float:
        """Deposits minus withdrawals since the bot started, in EUR."""
        start = int(ledger.get_meta("start_log_id") or 0)
        total = 0.0
        for r in ledger.rows("SELECT info, asset, delta FROM account_log WHERE id>? AND contract=''", (start,)):
            if is_flow(r["info"]):
                total += r["delta"] if r["asset"] == "eur" else r["delta"] / eurusd if r["asset"] == "usd" else 0.0
        return total

    # ------------------------------------------------------------ start

    async def start(self) -> None:
        ledger.init()
        if ledger.get_meta("mode") not in (None, self.b.mode):
            raise RuntimeError("this ledger does not belong to the live account; use another REMORA_BOT_DIR")
        await self.sync_log()
        st = await self._sync()
        if ledger.get_meta("started_at") is None:
            ledger.set_meta("mode", self.b.mode)
            ledger.set_meta("started_at", time.time())
            ledger.set_meta("start_equity_eur", st.equity_eur)
            ledger.set_meta("start_log_id", ledger.last_log_id())
            ledger.event("start", f"Bot started with {st.equity_eur:.2f} EUR")
        with ledger.conn() as c:  # scans cannot survive a restart
            c.execute("UPDATE scans SET status='failed', error='interrupted by a restart', finished_at=? WHERE status='running'", (time.time(),))
        prev = ledger.get_meta("code_rev")
        if prev != self.rev:
            ledger.set_meta("code_rev", self.rev)
            if prev:
                ledger.event("deploy", f"Running new code {self.rev[:10]} (was {prev[:10]})")

    # ------------------------------------------------------------ 2. reconcile

    def _adopt(self, sym: str, p: dict, st: State) -> None:
        orders = [o for o in st.orders.get(sym, []) if o["reduce_only"]]
        stop = next((o["stop_px"] for o in orders if o["kind"] == "stop" and o["stop_px"]), None)
        target = next((o["stop_px"] for o in orders if o["kind"] == "target" and o["stop_px"]), None)
        now = time.time()
        tid = ledger.insert(
            "trades", mode=self.b.mode, source="adopted", status="open", symbol=sym, display=sym.replace("PF_", "").replace("USD", ""),
            side=p["side"], requested_at=now, opened_at=now, qty=p["size"], leverage=p["leverage"], entry_px=p["entry"],
            stop_px=stop, target_px=target, risk_usd=abs(p["entry"] - stop) * p["size"] if stop else None,
            deadline_ts=now + ADOPTED_HOLD_H * 3600, max_hold_h=ADOPTED_HOLD_H, log_from=ledger.last_log_id(), code_rev=self.rev,
            note="Opened outside the bot; managed by it since adoption")
        ledger.event("adopt", f"Took over {p['side']} {p['size']:g} {sym} opened outside the bot", trade_id=tid)

    async def reconcile(self, st: State) -> None:
        seen = set()
        for t in self.trades():
            sym = t["symbol"]
            p = st.positions.get(sym)
            if p and p["side"] == t["side"]:
                seen.add(sym)
                sgn = 1 if t["side"] == "long" else -1
                mark = st.mark(sym) or p["entry"]
                exc = sgn * (mark / p["entry"] - 1) * 100
                upd = {"mark_px": mark, "upnl_usd": p["upnl_usd"], "missing_since": None, "leverage": p["leverage"],
                       "mae_pct": max(t["mae_pct"] or 0, -exc), "mfe_pct": max(t["mfe_pct"] or 0, exc)}
                if t["status"] == "opening":
                    upd |= {"status": "open", "opened_at": t["opened_at"] or time.time()}
                if abs(p["size"] - (t["qty"] or 0)) > 1e-9 or abs(p["entry"] - (t["entry_px"] or 0)) > 1e-12:
                    upd |= {"qty": p["size"], "entry_px": p["entry"]}
                    if t["status"] == "opening" and t["stop_px"]:
                        upd["risk_usd"] = abs(p["entry"] - t["stop_px"]) * p["size"]
                ledger.update("trades", t["id"], **upd)
                continue
            # Not at Kraken (or flipped to the other side): closed, or an entry that never filled.
            if t["status"] == "opening":
                if st.ts - t["requested_at"] > 90:
                    await self.sync_log()
                    fills = ledger.rows("SELECT * FROM account_log WHERE contract=? AND id>? ORDER BY id", (sym, t["log_from"] or 0))
                    if self._closing_row(t, fills):  # filled and stopped out before we ever saw it
                        ledger.update("trades", t["id"], status="open", opened_at=t["requested_at"], missing_since=st.ts)
                        continue
                    ledger.update("trades", t["id"], status="failed", closed_at=time.time(), note="entry was not filled")
                    ledger.event("entry_failed", f"{t['symbol']}: entry was not filled", "warn", t["id"])
                continue
            if not t["missing_since"]:
                ledger.update("trades", t["id"], missing_since=st.ts)
                continue
            if st.ts - t["missing_since"] >= GONE_CONFIRM_S:
                await self._book_close(t, st)
        still = {t["symbol"] for t in self.trades()}
        for sym, p in st.positions.items():
            if sym not in seen and sym not in still:
                self._adopt(sym, p, st)

    async def _book_close(self, t: dict, st: State) -> None:
        """Book a closed trade from the account log. Waits for Kraken to publish the closing fill."""
        await self.sync_log()
        rows = ledger.rows("SELECT * FROM account_log WHERE contract=? AND id>? ORDER BY id", (t["symbol"], t["log_from"] or 0))
        end = self._closing_row(t, rows)
        if not end and st.ts - t["missing_since"] < GONE_GIVE_UP_S:
            return
        if end:
            rows = [r for r in rows if r["ts"] <= end["ts"] + 1]
        cash = [r for r in rows if r["asset"] != t["symbol"].lower()]
        pnl, fees, funding = (sum(r[k] for r in cash) for k in ("realized_pnl", "fee", "funding"))
        exits = [r for r in cash if r["trade_px"] and r["realized_pnl"]]
        exit_px = exits[-1]["trade_px"] if exits else (end or {}).get("trade_px") or t["mark_px"]
        net = pnl - fees + funding
        if any("liquidation" in r["info"] for r in rows):
            reason = "liquidation"
        elif t["close_reason"]:
            reason = t["close_reason"]
        else:
            reason = self._infer_exit(t, exit_px)
        r_mult = net / t["risk_usd"] if t["risk_usd"] else None
        ledger.update("trades", t["id"], status="closed", closed_at=(end or {}).get("ts") or st.ts, exit_px=exit_px, exit_reason=reason,
                      pnl_usd=pnl, fees_usd=fees, funding_usd=funding, net_usd=net, net_eur=net / st.eurusd, r=r_mult,
                      eurusd=st.eurusd, upnl_usd=0, note=None if end else "closing fill not found in the account log")
        level = "error" if reason == "liquidation" else "info"
        ledger.event("close", f"Closed {t['side']} {t['display']}: {reason.replace('_', ' ')}, net {net / st.eurusd:+.2f} EUR"
                     + (f" ({r_mult:+.2f}R)" if r_mult is not None else ""), level, t["id"])
        if t["symbol"] not in st.positions:
            for o in st.orders.get(t["symbol"], []):
                if o["reduce_only"]:
                    await self._try(self.b.cancel(o["id"]), f"cancel leftover order on {t['symbol']}")

    @staticmethod
    def _closing_row(t: dict, rows: list[dict]) -> dict | None:
        """The log line where the signed position balance reached zero (or flipped sign)."""
        sgn = 1 if t["side"] == "long" else -1
        return next((r for r in rows if r["asset"] == t["symbol"].lower() and sgn * r["new_balance"] < 1e-12
                     and r["ts"] >= t["requested_at"] - 5), None)

    @staticmethod
    def _infer_exit(t: dict, px: float | None) -> str:
        if not px:
            return "external"
        ref = abs((t["entry_px"] or px) - (t["stop_px"] or px)) or px * 0.05
        near = {k: abs(px - v) for k, v in (("stop", t["stop_px"]), ("target", t["target_px"])) if v}
        if near:
            k = min(near, key=near.get)
            sgn = 1 if t["side"] == "long" else -1
            beyond = sgn * (px - (t["stop_px"] if k == "stop" else t["target_px"])) * (-1 if k == "stop" else 1) >= 0
            if beyond or near[k] <= 0.3 * ref:
                return k
        return "external"

    async def _try(self, coro, what: str) -> bool:
        try:
            await coro
            return True
        except BrokerError as exc:
            log.warning("%s: %s", what, exc)
            ledger.event("order_error", f"{what}: {exc}", "warn")
            return False

    # ------------------------------------------------------------ 3. protect

    async def protect(self, st: State) -> None:
        insts = await self.b.instruments()
        for t in self.trades():
            p = st.positions.get(t["symbol"])
            if t["status"] != "open" or not p or p["side"] != t["side"]:
                continue
            inst = insts.get(t["symbol"])
            tick = inst.tick_size if inst else 0.0
            close_side = "sell" if t["side"] == "long" else "buy"
            sgn = 1 if t["side"] == "long" else -1
            mark = st.mark(t["symbol"]) or p["entry"]
            mine = [o for o in st.orders.get(t["symbol"], []) if o["reduce_only"] and o["side"] == close_side]
            stops = [o for o in mine if o["kind"] == "stop" and o["stop_px"]]
            full = [o for o in stops if o["size"] >= p["size"] * 0.999]
            stop = t["stop_px"]
            if full:
                # Someone moved the stop on Kraken: that is now the stop.
                keep = min(full, key=lambda o: abs(o["stop_px"] - (stop or o["stop_px"])))
                if not stop or abs(keep["stop_px"] - stop) > max(tick, stop * 1e-6) * 1.5:
                    ledger.update("trades", t["id"], stop_px=keep["stop_px"])
                for o in stops:
                    if o is not keep:
                        await self._try(self.b.cancel(o["id"]), f"cancel duplicate stop on {t['symbol']}")
            else:
                if not stop:
                    lev, mm = p["leverage"], inst.maint_margin if inst else 0.05
                    stop = mark * (1 - sgn * min(0.08, 0.6 * max(0.01, 1 / lev - mm)))
                stop = kt_round(stop, tick)
                if sgn * (mark - stop) <= 0:
                    ledger.event("stop_breached", f"{t['symbol']} is through its stop with no stop order resting: closing", "error", t["id"])
                    await self.close(t, st, "stop")
                    continue
                try:
                    await self.b.place_trigger(t["symbol"], t["side"], p["size"], stop, "stop")
                    ledger.update("trades", t["id"], stop_px=stop, risk_usd=t["risk_usd"] or abs(p["entry"] - stop) * p["size"])
                    ledger.event("stop_set", f"Stop-loss for {t['display']} set at {stop:g} on Kraken", trade_id=t["id"])
                except BrokerError as exc:
                    ledger.event("stop_failed", f"{t['symbol']}: could not place the stop-loss ({exc})", "error", t["id"])
                    if t["source"] != "adopted" and time.time() - (t["opened_at"] or 0) < 600:
                        await self.close(t, st, "unprotected")
                    continue
                for o in stops:  # partial-size leftovers, only once the full one rests
                    await self._try(self.b.cancel(o["id"]), f"cancel undersized stop on {t['symbol']}")
            targets = [o for o in mine if o["kind"] == "target" and o["stop_px"]]
            if t["target_px"]:
                good = [o for o in targets if o["size"] >= p["size"] * 0.999]
                if not good and sgn * (t["target_px"] - mark) > 0:
                    if await self._try(self.b.place_trigger(t["symbol"], t["side"], p["size"], kt_round(t["target_px"], tick), "target"),
                                       f"take-profit on {t['symbol']}"):
                        for o in targets:
                            await self._try(self.b.cancel(o["id"]), f"cancel undersized take-profit on {t['symbol']}")

    # ------------------------------------------------------------ 4. exits

    async def close(self, t: dict, st: State, reason: str) -> None:
        p = st.positions.get(t["symbol"])
        if not p:
            return
        now = time.time()
        if t["close_requested_at"] and now - t["close_requested_at"] < CLOSE_RETRY_S:
            return
        ledger.update("trades", t["id"], status="closing", close_reason=t["close_reason"] or reason, close_requested_at=now)
        try:
            await self.b.close_market(t["symbol"], t["side"], p["size"])
            log.info("closing %s %s: %s", t["side"], t["symbol"], reason)
        except OrderUnknown as exc:  # the next sync shows whether it went through
            ledger.event("order_unknown", f"{t['symbol']}: close request lost on the network ({exc}); checking", "warn", t["id"])
        except BrokerError as exc:
            ledger.event("close_failed", f"{t['symbol']}: Kraken refused to close ({exc}); retrying", "error", t["id"])

    async def exits(self, st: State) -> None:
        close_all = ledger.get_meta("close_all")
        now = time.time()
        trades = self.trades()
        for t in trades:
            if t["status"] == "closing":
                await self.close(t, st, t["close_reason"] or "exit")
            elif t["status"] == "open" and close_all:
                await self.close(t, st, "close_all")
            elif t["status"] == "open" and t["deadline_ts"] and now >= t["deadline_ts"]:
                await self.close(t, st, "sunday_exit" if t["source"] == "sunday" else "time")
        if close_all and not trades:
            ledger.set_meta("close_all", None)
            ledger.event("control", "All positions closed on request; the bot stays paused")

    # ------------------------------------------------------------ entries

    def entries_blocked(self) -> str | None:
        ctl = ledger.get_meta("control") or {}
        if ctl.get("paused"):
            return ctl.get("reason") or "paused"
        return (ledger.get_meta("halt") or {}).get("reason")

    # ------------------------------------------------------------ margin floor

    def margin_gap_usd(self, st: State) -> float:
        return self.s["deploy"]["target_margin_pct"] * st.equity_usd - st.margin_used_usd

    def under_target(self) -> bool:
        """Worth another entry: the target is missed by more than rounding (3% of equity)."""
        return self.st is not None and self.margin_gap_usd(self.st) > 0.03 * self.st.equity_usd

    def under_floor(self, st: State) -> bool:
        return st.margin_used_usd < self.s["deploy"]["min_margin_pct"] * st.equity_usd

    def cooling(self) -> set[str]:
        since = time.time() - self.s["deploy"]["stopped_cooldown_h"] * 3600
        return {r["symbol"] for r in ledger.rows(
            "SELECT DISTINCT symbol FROM trades WHERE status='closed' AND exit_reason IN ('stop','liquidation') AND closed_at>?", (since,))}

    def open_risk_usd(self, st: State) -> float:
        total = 0.0
        for t in self.trades():
            p = st.positions.get(t["symbol"])
            if p and t["stop_px"]:
                mark = st.mark(t["symbol"]) or p["entry"]
                total += max(0.0, (mark - t["stop_px"]) * (1 if t["side"] == "long" else -1)) * p["size"]
        return total

    async def open_trade(self, d: dict, source: str, scan: dict, regime: str | None,
                         fill_slots: int = 0) -> tuple[int | None, str]:
        """Execute one policy pick. fill_slots > 0: size it to bring the account up to its margin target,
        shared with that many entries in total. Returns (trade id or None, reason)."""
        row, plan, side, sym = d["row"], d["plan"], d["side"], d["symbol"]
        st = await self._sync()
        if sym in st.positions:
            return None, "a position in this contract is already open"
        inst = (await self.b.instruments()).get(sym)
        if not inst or not inst.region_ok:
            return None, "not tradeable right now"
        ob = await self.b.order_book(sym)
        if not ob["bids"] or not ob["asks"]:
            return None, "empty order book"
        bid, ask = ob["bids"][0][0], ob["asks"][0][0]
        mid, best = (bid + ask) / 2, ask if side == "long" else bid
        target = float(plan["target"]) if source == "weekly" else None  # Sunday trades have no take-profit
        lev = min(float(plan["leverage"]), inst.max_leverage, self.s["risk"]["leverage_max"])
        ex = self.s["execution"]
        gap = self.margin_gap_usd(st)
        share = min(gap / fill_slots, self.s["deploy"]["max_trade_margin_pct"] * st.equity_usd) if fill_slots and gap > 0 else None
        qty, lev, why = guardrails.size_entry(
            side=side, plan={**plan, "leverage": lev, "target": target}, best_px=best, equity_usd=st.equity_usd,
            margin_used_usd=st.margin_used_usd, open_risk_usd=self.open_risk_usd(st), risk=self.s["risk"], execution=ex,
            spread_frac=(ask - bid) / mid, min_qty=inst.min_qty, fill_margin_usd=share, risk_slots=fill_slots or 1)
        if not qty:
            return None, why
        try:
            await self.b.set_leverage(sym, lev)
        except BrokerError as exc:
            return None, f"could not set isolated {lev:g}x leverage: {exc}"
        now = time.time()
        sgn = 1 if side == "long" else -1
        limit = kt_round(best * (1 + sgn * ex["max_slippage_pct"] / 100), inst.tick_size)
        hold_h = float(plan["max_hold_h"]) * (self.s["weekly"]["hold_scale"] if source == "weekly" else 1.0)
        deadline = float(plan["exit_at"]) if source == "sunday" else now + hold_h * 3600
        cli = f"rb-{uuid.uuid4().hex[:20]}"
        stop = kt_round(float(plan["stop"]), inst.tick_size)
        slim = {k: v for k, v in row.items() if k not in ("chart_4h", "chart_1d", "news", "equity_financials", "deep_web")}
        # Recorded before the order is sent, so a crash in between can never lose track of it.
        tid = ledger.insert(
            "trades", mode=self.b.mode, source=source, status="opening", symbol=sym, display=row.get("display") or sym, side=side,
            asset_class=row.get("effective_asset_class") or row.get("asset_class"), grp=row.get("group"), scan_id=scan["id"],
            tier=row.get("tier") or source, strategy=plan.get("strategy") or plan.get("setup"), regime=regime,
            score=row.get("score"), p_win=plan.get("p_win"), expected_r=plan.get("expected_r"), requested_at=now, qty=qty, leverage=lev,
            plan_entry_px=plan["entry"], stop_px=stop, target_px=target, risk_usd=abs(best - stop) * qty, deadline_ts=deadline,
            max_hold_h=hold_h, cli_id=cli, log_from=ledger.last_log_id(), plan=json.dumps(plan, default=str),
            rec=json.dumps(slim, default=str), code_rev=self.rev)
        try:
            await self.b.open_ioc(sym, side, qty, limit, cli)
        except OrderUnknown as exc:
            ledger.event("order_unknown", f"{sym}: entry request lost on the network ({exc}); checking the account", "warn", tid)
        except BrokerError as exc:
            ledger.update("trades", tid, status="failed", closed_at=time.time(), note=str(exc)[:300])
            return None, f"order refused: {exc}"
        for _ in range(6):  # wait for the fill, then protect it at once
            await pause(1.0)
            try:
                st = await self._sync()
            except BrokerError:
                continue
            if sym in st.positions:
                break
        await self.reconcile(st)
        await self.protect(st)
        t = ledger.rows("SELECT * FROM trades WHERE id=?", (tid,))[0]
        if t["status"] == "opening":
            return tid, "entry sent, waiting for the fill"
        slip = sgn * (t["entry_px"] / plan["entry"] - 1) * 100
        ledger.event("open", f"Opened {side} {t['display']} ({source}): {t['qty']:g} at {t['entry_px']:g}, {lev:g}x, stop {stop:g}"
                     + (f", target {target:g}" if target else "") + f" (slippage {slip:+.2f}%)", trade_id=tid)
        return tid, d["reason"]

    async def execute(self, pick: Callable[[list[dict], set[str]], list[dict]], source: str, scan: dict, regime: str | None,
                      block: str | None) -> set[str]:
        """Open the policy's picks one at a time. After a refused entry the policy is asked again,
        so the next-best candidate can take the free slot. Records a decision for every candidate."""
        done: dict[str, tuple[int | None, dict]] = {}
        while not block:
            failed = {s for s, (tid, _) in done.items() if tid is None}
            picks = pick(self.trades(), failed)
            d = next((x for x in picks if x["action"] == "open" and x["symbol"] not in done), None)
            if not d:
                break
            tid = None
            try:
                slots = sum(1 for x in picks if x["action"] == "open" and x["symbol"] not in done) if source == "weekly" and self.under_target() else 0
                tid, d["reason"] = await self.open_trade(d, source, scan, regime, slots)
            except Exception as exc:  # noqa: BLE001 - one bad contract must not cost the others
                log.exception("entry failed for %s", d["symbol"])
                d["reason"] = f"error: {exc}"
            if tid is None:
                d["action"] = "skip"
            done[d["symbol"]] = (tid, d)
        rest = {d["symbol"]: d for d in pick(self.trades(), set())}
        for sym in [*done, *(s for s in rest if s not in done)]:
            tid, d = done.get(sym, (None, rest.get(sym)))
            if tid is None and sym not in done and (d["row"].get("tier") == "watch"):
                continue  # watch-list ideas that were not needed are already listed with the scan
            if block and d["action"] == "open":
                d["action"], d["reason"] = "skip", block
            self._decide(scan["id"], d, tid)
        return {s for s, (tid, _) in done.items() if tid is not None}

    @staticmethod
    def _decide(scan_id: int, d: dict, tid: int | None) -> None:
        r, p = d.get("row") or {}, d.get("plan") or {}
        ledger.insert("decisions", scan_id=scan_id, ts=time.time(), symbol=d["symbol"], display=r.get("display") or d["symbol"], side=d["side"],
                      tier=r.get("tier"), score=r.get("score"), expected_r=p.get("expected_r"), action=d["action"],
                      reason=(d["reason"] or "")[:400], trade_id=tid)

    # ------------------------------------------------------------ 5. scans

    async def _spawn(self, *args: str) -> asyncio.subprocess.Process:
        env = {k: v for k, v in os.environ.items() if not k.startswith("KRAKEN")}  # scans never see the keys
        return await asyncio.create_subprocess_exec(sys.executable, "-m", "remora.bot", *args, env=env,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)

    async def start_scan(self, kind: str, slot: str, st: State) -> None:
        sid = ledger.insert("scans", kind=kind, slot=slot, started_at=time.time(), status="running", equity_eur=st.equity_eur, code_rev=self.rev)
        out = ledger.BOT_DIR / f"scan-{sid}.json.gz"
        proc = await self._spawn("scan-worker", kind, "--equity", f"{st.equity_eur:.2f}", "--held", str(len(self.trades())), "--out", str(out))
        self.scan = {"id": sid, "kind": kind, "slot": slot, "proc": proc, "out": out, "t0": time.time(),
                     "wait": asyncio.create_task(proc.communicate())}
        ledger.event("scan", f"{kind.capitalize()} scan started")

    async def poll_scan(self, st: State) -> None:
        sc = self.scan
        if not sc:
            return
        if not sc["wait"].done():
            if time.time() - sc["t0"] > SCAN_TIMEOUT_S:
                sc["proc"].kill()
            return
        self.scan = None
        _, err = sc["wait"].result()
        try:
            if sc["proc"].returncode != 0 or not sc["out"].exists():
                raise RuntimeError((err or b"").decode(errors="replace")[-600:].strip() or f"exit code {sc['proc'].returncode}")
            res = ledger.ungz(sc["out"].read_bytes())
        except Exception as exc:  # noqa: BLE001
            ledger.update("scans", sc["id"], status="failed", finished_at=time.time(), error=str(exc)[:1000])
            ledger.event("scan_failed", f"{sc['kind'].capitalize()} scan failed: {str(exc)[-200:]}", "error")
            self.scan_failed_at[sc["slot"]] = time.time()
            return
        finally:
            sc["out"].unlink(missing_ok=True)
        if sc["kind"] == "weekly":
            await self.apply_weekly(sc, res)
        else:
            await self.apply_sunday(sc, res)

    async def apply_weekly(self, sc: dict, res: dict) -> None:
        summary, results = res["summary"], res["results"]
        regime = ((summary.get("macro") or {}).get("perp_regime") or {}).get("sub_regime")
        w = self.s["weekly"]
        st = await self._sync()
        now = time.time()
        for h in policy.review_held(self.trades(), results, w):
            t = h["trade"]
            if h["action"] == "extend":
                hold = float(((h["row"].get("recommended_plan") or {}).get("max_hold_h") or t["max_hold_h"])) * w["hold_scale"]
                if now + hold * 3600 > (t["deadline_ts"] or 0):
                    ledger.update("trades", t["id"], deadline_ts=now + hold * 3600, extensions=(t["extensions"] or 0) + 1)
                    ledger.event("extend", f"Holding {t['display']} longer: the scan recommends it again", trade_id=t["id"])
            elif h["action"] == "close":
                await self.close(t, st, "signal_flip")
            self._decide(sc["id"], h, t["id"])
        block = self.entries_blocked()
        if not w["enabled"]:
            block = "weekly trading is switched off"
        elif not policy.can_enter_weekly(sc["t0"], w["entry_weekdays"]) and not self.under_floor(st):
            block = "margin is deployed and new trades wait for a weekday"
        feed = bool(summary.get("equity_feed_ok"))
        traded = await self.execute(lambda held, ex: policy.pick_weekly(results, held, w, equity_feed_ok=feed, exclude=ex,
                                                                           fill=self.under_target(), cooling=self.cooling()),
                                    "weekly", sc, regime, block)
        if sc["slot"].startswith("weekly:"):  # extra scans would count the same signals many times over
            self._shadows(sc["id"], results, traded, regime)
        slim = [{k: v for k, v in r.items() if k not in ("chart_1d", "equity_financials", "deep_web")} for r in results
                if r.get("tier") != "no_edge"]
        summary.pop("portfolio", None)
        ledger.update("scans", sc["id"], status="done", finished_at=time.time(), summary_gz=ledger.gz(summary), results_gz=ledger.gz(slim))
        c = summary.get("counts") or {}
        ledger.event("scan", f"Weekly scan done: {c.get('strong_trade', 0)} strong and {c.get('tactical_trade', 0)} tactical signals, {len(traded)} opened"
                     + (f" ({block})" if block else ""))
        st = await self._sync()
        if self.under_floor(st) and not block:
            ledger.event("under_floor", f"Margin is at {st.margin_used_usd / st.equity_usd:.0%}, under the {self.s['deploy']['min_margin_pct']:.0%} floor: "
                         "nothing else passed the safety checks. Trying again within the hour.", "warn")
        await self.start_shadows()

    async def apply_sunday(self, sc: dict, res: dict) -> None:
        await self._sync()
        rows = res["rows"] if res["actionable"] else []
        traded = await self.execute(lambda held, ex: policy.pick_sunday(rows, held, self.s["sunday"], exclude=ex),
                                    "sunday", sc, None, self.entries_blocked())
        now = time.time()
        for i, r in enumerate(x for x in res["rows"] if x.get("plan")):
            p = r["plan"]
            ledger.insert("shadows", scan_id=sc["id"], ts=now, kind="sunday", symbol=r["symbol"], side=r["signal"], tier="sunday", rank=i + 1,
                          traded=int(r["symbol"] in traded), strategy="weekend_reversal", asset_class=r["asset_class"], entry_px=p["entry"],
                          stop_px=p["stop"], target_px=p["target"], deadline_ts=p["exit_at"], spread_frac=(r.get("spread_pct") or 0.2) / 100,
                          p_win=p["p_win"], expected_r=p["expected_r"], features=json.dumps({"move": r["move"]}))
        ledger.update("scans", sc["id"], status="done", finished_at=now, summary_gz=ledger.gz({"schedule": res["schedule"], "actionable": res["actionable"]}),
                      results_gz=ledger.gz(res["rows"]))
        ledger.event("scan", f"Sunday scan done: {sum(1 for r in res['rows'] if r.get('plan'))} moves over 1%, {len(traded)} opened")

    @staticmethod
    def _shadows(scan_id: int, results: list[dict], traded: set[str], regime: str | None) -> None:
        """Every tradeable or watch-list recommendation is followed to its outcome, traded or not.
        This is the weekly review's main evidence: a small account trades too rarely to learn from."""
        now = time.time()
        for r in results:
            if r.get("tier") not in ("strong_trade", "tactical_trade", "watch"):
                continue
            side = r.get("recommended_side") if r.get("recommended_side") in ("long", "short") else r.get("best_side")
            p = (r.get("plans") or {}).get(side)
            if not p or not (r.get("tk") or {}).get("price"):
                continue
            feats = {"pillars": {k: v.get("score") for k, v in (r.get("pillars") or {}).items()},
                     "cm": {k: (r.get("crash_metrics") or {}).get(k) for k in ("ret_24h", "ret_7d", "z_5d", "rsi_4h", "atr_4h_pct", "rel_7d_bench")},
                     "flags": r.get("flags"), "volume_usd": r["tk"].get("volume_usd")}
            ledger.insert("shadows", scan_id=scan_id, ts=now, kind="weekly", symbol=r["symbol"], side=side, tier=r["tier"], score=r.get("score"),
                          rank=r.get("rank"), traded=int(r["symbol"] in traded), strategy=p.get("strategy"),
                          asset_class=r.get("effective_asset_class"), regime=regime, entry_px=float(r["tk"]["price"]), stop_px=float(p["stop"]),
                          target_px=float(p["target"]), deadline_ts=now + float(p["max_hold_h"]) * 3600, spread_frac=r["tk"].get("spread_frac") or 0.002,
                          p_win=p.get("p_win"), expected_r=p.get("expected_r"), features=json.dumps(feats, default=str))

    async def start_shadows(self) -> None:
        if self.shadow_proc is None or self.shadow_proc.returncode is not None:
            self.shadow_proc = await self._spawn("resolve-shadows")
            asyncio.create_task(self.shadow_proc.communicate())

    def _slot_open(self, slot: str) -> bool:
        if ledger.rows("SELECT 1 FROM scans WHERE slot=? AND status='done'", (slot,)):
            return False
        return time.time() - self.scan_failed_at.get(slot, 0) > SCAN_RETRY_S

    async def schedule(self, st: State) -> None:
        if self.scan or ledger.get_meta("close_all"):
            return
        now = time.time()
        sun, sched = self.s["sunday"], W.schedule(now)
        if sun["enabled"] and sched["status"] == "open" and now >= policy.sunday_entry_at(sched, sun["entry_offset_min"]):
            slot = f"sunday:{int(sched['window_open'])}"
            if self._slot_open(slot):
                await self.start_scan("sunday", slot, st)
                return
        due = policy.weekly_slot(now, self.s["weekly"]["scan_hours_utc"])
        # Sunday positions are closed before the Monday scan, so weekly trades get the freed margin first.
        busy = any(t["source"] == "sunday" and t["deadline_ts"] <= now for t in self.trades())
        if due and not busy and self._slot_open(due[0]):
            await self.start_scan("weekly", due[0], st)
            return
        if self.should_fill(st, now):
            await self.start_scan("weekly", f"fill:{int(now)}", st)

    def should_fill(self, st: State, now: float) -> bool:
        """Under the margin floor: scan now, unless blocked, about to scan anyway, or the last scan already
        came up short (then wait rescan_min). A position closing after that scan ends the wait."""
        if not self.s["weekly"]["enabled"] or not self.under_floor(st) or self.entries_blocked():
            return False
        if any(t["status"] in ("opening", "closing") or t["missing_since"] for t in self.trades()):
            return False
        if policy.next_weekly_slot(now, self.s["weekly"]["scan_hours_utc"]) - now < 600:
            return False
        last = (ledger.rows("SELECT MAX(COALESCE(finished_at, started_at)) t FROM scans WHERE kind='weekly'")[0]["t"]) or 0
        if now - last < 300:
            return False
        closed = (ledger.rows("SELECT MAX(closed_at) t FROM trades WHERE status='closed'")[0]["t"]) or 0
        return closed > last or now - last >= self.s["deploy"]["rescan_min"] * 60

    # ------------------------------------------------------------ breakers + snapshots

    async def breakers(self, st: State) -> float:
        """Track equity net of transfers and stop new entries after large losses."""
        adj = st.equity_eur - self.flows_eur(st.eurusd)
        peak = max(float(ledger.get_meta("peak_adj_eur") or 0), 0.0) or adj
        day = ledger.rows("SELECT adj_eur FROM equity WHERE ts<=? AND ts>? ORDER BY ts DESC LIMIT 1", (st.ts - 86400, st.ts - 2 * 86400))
        day_adj = day[0]["adj_eur"] if day else None
        hit = guardrails.halt_reason(adj, peak, day_adj, self.s["risk"])
        if hit and time.time() - self.last_log_sync > 30:  # a withdrawal looks like a loss until it is booked
            await self.sync_log()
            adj = st.equity_eur - self.flows_eur(st.eurusd)
            hit = guardrails.halt_reason(adj, peak, day_adj, self.s["risk"])
        if adj > peak or ledger.get_meta("peak_adj_eur") is None:
            ledger.set_meta("peak_adj_eur", max(adj, peak))
        cur = ledger.get_meta("halt")
        if hit and (not cur or cur["kind"] != hit[0]) and not (cur and cur["kind"] == "drawdown"):
            ledger.set_meta("halt", {"kind": hit[0], "reason": hit[1], "since": st.ts})
            ledger.event("halt", f"No new trades: {hit[1]}. Open positions keep their stops and exits.", "error")
        elif not hit and cur and cur["kind"] == "daily":  # a drawdown halt needs a person to resume
            ledger.set_meta("halt", None)
            ledger.event("halt", "Daily-loss halt lifted")
        return adj

    def snapshot(self, st: State, adj: float) -> None:
        trades = self.trades()
        live = {
            "ts": st.ts, "mode": self.b.mode, "rev": self.rev, "equity_eur": st.equity_eur, "adj_eur": adj, "eurusd": st.eurusd,
            "margin_eur": st.margin_used_usd / st.eurusd, "available_eur": st.available_usd / st.eurusd,
            "open_risk_eur": self.open_risk_usd(st) / st.eurusd,
            "scan": {"kind": self.scan["kind"], "started_at": self.scan["t0"]} if self.scan else None,
            "stops": {t["symbol"]: any(o["kind"] == "stop" and o["reduce_only"] for o in st.orders.get(t["symbol"], [])) for t in trades},
        }
        ledger.set_meta("live", live)
        if st.ts - self.last_snapshot >= SNAPSHOT_S:
            self.last_snapshot = st.ts
            ledger.insert("equity", ts=st.ts, equity_eur=st.equity_eur, adj_eur=adj, margin_eur=st.margin_used_usd / st.eurusd,
                          upnl_eur=sum(p["upnl_usd"] for p in st.positions.values()) / st.eurusd, open_n=len(st.positions), eurusd=st.eurusd)

    # ------------------------------------------------------------ loop

    async def cycle(self) -> None:
        st = await self._sync()
        if time.time() - self.last_log_sync > LOG_SYNC_S:
            await self.sync_log()
        await self.reconcile(st)
        await self.protect(st)
        await self.exits(st)
        adj = await self.breakers(st)
        self.snapshot(st, adj)
        await self.poll_scan(st)
        await self.schedule(st)

    async def run(self) -> None:
        fails = 0
        while True:
            try:
                await self.start()
                break
            except BrokerError as exc:
                log.warning("cannot start yet: %s", exc)
                await asyncio.sleep(30)
        while True:
            t0 = time.time()
            try:
                await self.cycle()
                if fails >= 5:
                    ledger.event("online", f"Kraken reachable again after {fails} failed cycles")
                fails = 0
            except BrokerError as exc:
                fails += 1
                log.warning("cycle skipped: %s", exc)
                if fails == 5:
                    ledger.event("offline", f"Kraken unreachable: {str(exc)[:200]}", "error")
            except Exception as exc:  # noqa: BLE001 - keep managing positions whatever happens
                fails += 1
                log.exception("cycle failed")
                if fails in (1, 10, 100):
                    ledger.event("error", f"{type(exc).__name__}: {str(exc)[:300]}", "error")
            await asyncio.sleep(max(2.0, min(CYCLE_S * max(1, min(fails, 6)), 120) - (time.time() - t0)))


def kt_round(px: float, tick: float) -> float:
    from ..sources.kraken_trade import round_tick
    return round_tick(px, tick) if tick else px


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


async def resolve_shadows() -> int:
    """Follow every recommendation past its deadline on 1h candles (same rules as backtest/perp_replay.py)."""
    f, n, fund = Fetcher(), 0, {}
    now = time.time()
    try:
        for s in ledger.rows("SELECT * FROM shadows WHERE status='pending' AND deadline_ts<? ORDER BY id", (now - 3600,)):
            try:
                k = await market.candles(f, s["symbol"], "1h", s["ts"] - 7200, s["deadline_ts"] + 7200)
                if s["symbol"] not in fund:
                    fund[s["symbol"]] = await market.funding(f, s["symbol"])
            except Exception as exc:  # noqa: BLE001
                log.warning("shadow %s postponed: %s", s["symbol"], exc)
                continue
            sgn = 1 if s["side"] == "long" else -1
            carry = sum(-sgn * r / s["entry_px"] for ts, r in fund[s["symbol"]] if s["ts"] < ts <= s["deadline_ts"])
            o = shadow_outcome(s["side"], s["entry_px"], s["stop_px"], s["target_px"], k, s["ts"], s["deadline_ts"],
                               2 * TAKER + (s["spread_frac"] or 0.002), carry)
            if o:
                ledger.update("shadows", s["id"], status="resolved", exit_reason=o["exit_reason"], r=o["r"], pnl_pct=o["pnl_pct"],
                              mae_pct=o["mae_pct"], mfe_pct=o["mfe_pct"], resolved_at=now)
                n += 1
            elif now - s["deadline_ts"] > 7 * 86400:
                ledger.update("shadows", s["id"], status="no_data", resolved_at=now)
    finally:
        await f.close()
    return n


async def scan_worker(kind: str, equity: float, held: int, out: Path) -> None:
    from .. import storage, weekend_scan
    from ..crash.perp_pipeline import PerpCrashScanner

    s = guardrails.load_strategy()
    if kind == "sunday":
        res = await weekend_scan.run(guardrails.scan_settings(s, equity))
    else:
        storage.init()
        scanner = PerpCrashScanner(guardrails.scan_settings(s, equity, s["weekly"]["max_positions"] + held), emit=lambda _e: None, persist=False)
        res = await scanner.run()
    tmp = out.with_suffix(".tmp")
    tmp.write_bytes(ledger.gz(res))
    tmp.rename(out)
