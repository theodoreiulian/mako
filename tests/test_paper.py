import asyncio
import json
import math
import time
from datetime import datetime, timezone

import numpy as np
import pytest

from remora.config import Settings
from remora.paper import engine, ledger, market


def bars(rows, t0=1_000_020.0 * 60):
    a = np.array(rows, dtype=float)
    t = t0 + 60 * np.arange(len(a))
    return {"t": t, "o": a[:, 0], "h": a[:, 1], "l": a[:, 2], "c": a[:, 3]}


def test_walk_book_vwap_and_depth():
    asks = [[100.0, 1.0], [101.0, 2.0]]
    vwap, filled = engine.walk_book(asks, 2.0)
    assert filled == 2.0 and vwap == pytest.approx(100.5)
    _, filled = engine.walk_book(asks, 5.0)
    assert filled == 3.0


def test_liq_price_isolated():
    # 10x long, mm 2%: liq where margin + pnl = mm * notional
    lp = engine.liq_price("long", 100.0, 1.0, 10.0, 0.02)
    assert 10.0 + (lp - 100.0) == pytest.approx(0.02 * lp)
    sp = engine.liq_price("short", 100.0, 1.0, 10.0, 0.02)
    assert 10.0 + (100.0 - sp) == pytest.approx(0.02 * sp)
    assert lp < 100 < sp


def test_find_exit_long_stop_target_gap_liq():
    m = bars([[100, 101, 99.5, 100], [100, 103, 99.8, 102], [102, 106, 101, 105]])
    t0 = m["t"][0]
    ev = engine.find_exit("long", 98, 105, 90, m, t0, t0 + 1e6, 100)
    assert ev["reason"] == "target" and ev["trigger_px"] == 105 and ev["ts"] == m["t"][2]
    assert ev["mfe"] == pytest.approx(6.0)
    # both stop and target touched in one bar -> stop (conservative)
    m2 = bars([[100, 106, 97, 100]])
    assert engine.find_exit("long", 98, 105, 90, m2, m2["t"][0], 1e12, 100)["reason"] == "stop"
    # gap through stop at bar open -> fill at the open, not the stop
    m3 = bars([[100, 100, 99, 99], [96, 97, 95, 96]])
    ev3 = engine.find_exit("long", 98, 105, 90, m3, m3["t"][0], 1e12, 100)
    assert ev3["reason"] == "stop" and ev3["trigger_px"] == 96
    # gap through liquidation -> liquidated
    m4 = bars([[100, 100, 99, 99], [85, 86, 84, 85]])
    assert engine.find_exit("long", 98, 105, 90, m4, m4["t"][0], 1e12, 100)["reason"] == "liquidation"
    # deadline excludes later bars
    ev5 = engine.find_exit("long", 98, 105, 90, m, t0, m["t"][2], 100)
    assert ev5["reason"] is None and ev5["until"] == m["t"][1] + 60


def test_find_exit_short():
    m = bars([[100, 100.5, 99, 99.5], [99.5, 99.6, 94, 95]])
    ev = engine.find_exit("short", 102, 95, 110, m, m["t"][0], 1e12, 100)
    assert ev["reason"] == "target" and ev["trigger_px"] == 95
    m2 = bars([[100, 103, 99, 102]])
    assert engine.find_exit("short", 102, 95, 110, m2, m2["t"][0], 1e12, 100)["reason"] == "stop"


def test_settle_pnl_fees_funding_and_r():
    pos = {"side": "long", "qty": 2.0, "entry_px": 100.0, "stop_px": 95.0, "slip_frac": 0.001,
           "entry_fee_usd": 0.1, "funding_usd": -0.05, "margin_usd": 40.0}
    st = engine.settle(pos, "target", 110.0, 0.0005)
    exit_px = 110 * (1 - 0.001)
    assert st["exit_px"] == pytest.approx(exit_px)
    net = 2 * (exit_px - 100) - 0.1 - 0.0005 * 2 * exit_px - 0.05
    assert st["net_pnl_usd"] == pytest.approx(net)
    assert st["r_multiple"] == pytest.approx(net / 10.0)
    liq = engine.settle(pos, "liquidation", 81.0, 0.0005)
    assert liq["net_pnl_usd"] == pytest.approx(-40 - 0.1 - 0.05)


def test_shadow_outcome_matches_replay_rules():
    t = 3600.0 * np.arange(10)
    k = {"t": t, "o": np.full(10, 100.0), "h": np.full(10, 101.0), "l": np.full(10, 99.0), "c": np.full(10, 100.0)}
    k["l"][4] = 94.0
    out = engine.shadow_outcome("long", 100.0, 95.0, 110.0, k, 3600, 3600 * 9, 0.002, 0.0)
    assert out["exit_reason"] == "stop" and out["r"] == pytest.approx((-0.05 - 0.002) / 0.05, abs=1e-3)


@pytest.fixture
def paper_db(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "PAPER_DIR", tmp_path)
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "paper.sqlite3")
    engine.ensure_account()
    return tmp_path


def _scan_result(stop=95.0, target=110.0):
    plan = {"qty": 1.0, "leverage": 5.0, "stop": stop, "target": target, "max_hold_h": 2.0, "max_loss_eur": 5.0,
            "strategy": "mean_reversion", "p_win": 0.4, "expected_r": 0.1, "entry": 100.0}
    row = {"symbol": "PF_TESTUSD", "display": "TEST", "tier": "strong_trade", "recommended_side": "long",
           "best_side": "long", "plans": {"long": plan}, "tk": {"price": 100.0, "spread_frac": 0.001},
           "inst": {"maint_margin": 0.02}, "effective_asset_class": "crypto", "chart_4h": [1, 2]}
    card = {"symbol": "PF_TESTUSD", "display": "TEST", "side": "long", "tier": "strong_trade", "score": 70,
            **{k: plan[k] for k in ("stop", "target", "qty", "leverage")}}
    return {"summary": {"portfolio": {"positions": [card]}, "macro": {"perp_regime": {"sub_regime": "normal"}}},
            "results": [row]}


def test_open_then_stop_out_end_to_end(paper_db, monkeypatch):
    async def fake_tickers(_f):
        return {"PF_TESTUSD": {"markPrice": 100.0}}

    async def fake_book(_f, _s):
        return {"bids": [[99.9, 5.0]], "asks": [[100.1, 0.5], [100.2, 5.0]]}

    async def fake_funding(_f, _s):
        return []

    monkeypatch.setattr(engine.kraken_fut, "get_tickers", fake_tickers)
    monkeypatch.setattr(market, "order_book", fake_book)
    monkeypatch.setattr(market, "funding", fake_funding)
    s = Settings()
    ex = asyncio.run(engine.execute_book(None, 1, _scan_result(), s, 1.10))
    assert len(ex["opened"]) == 1
    pos = ledger.open_positions()[0]
    assert pos["entry_px"] == pytest.approx(100.15)  # walked two ask levels
    assert pos["margin_usd"] == pytest.approx(100.15 / 5)
    assert ledger.balances()["USD"] == pytest.approx(-0.0005 * 100.15)
    assert ledger.rows("SELECT COUNT(*) n FROM shadows")[0]["n"] == 1
    # second scan with the same book: already held -> skipped
    ex2 = asyncio.run(engine.execute_book(None, 2, _scan_result(), s, 1.10))
    assert ex2["skipped"][0]["reason"].startswith("already holding")

    start = (int(pos["opened_at"] // 60) + 1) * 60

    async def fake_1m(_f, _sym, frm, to, kind="mark"):
        m = bars([[100, 100.5, 99.5, 100], [99, 99.2, 94.0, 94.5]], t0=start)
        keep = (m["t"] >= frm) & (m["t"] < to)
        return {k: v[keep] for k, v in m.items()}

    monkeypatch.setattr(market, "candles_1m", fake_1m)
    closed = asyncio.run(engine.settle_open(None, start + 600, 0.0005, 1.10))
    assert len(closed) == 1 and closed[0]["exit_reason"] == "stop"
    p = ledger.rows("SELECT * FROM positions WHERE id=?", (pos["id"],))[0]
    slip = abs(100.15 / 100.0 - 1)
    assert p["exit_px"] == pytest.approx(95.0 * (1 - slip))
    assert p["status"] == "closed" and p["r_multiple"] < -1.0
    bal = ledger.balances()
    assert bal["USD"] == pytest.approx(p["net_pnl_usd"])
    assert bal["EUR"] == pytest.approx(200.0)


def test_bracket_rejected_when_mark_through_stop(paper_db, monkeypatch):
    async def fake_tickers(_f):
        return {"PF_TESTUSD": {"markPrice": 94.0}}

    async def fake_book(_f, _s):
        return {"bids": [[93.9, 5.0]], "asks": [[94.1, 5.0]]}

    monkeypatch.setattr(engine.kraken_fut, "get_tickers", fake_tickers)
    monkeypatch.setattr(market, "order_book", fake_book)
    ex = asyncio.run(engine.execute_book(None, 1, _scan_result(), Settings(), 1.10))
    assert not ex["opened"] and "reject the bracket" in ex["skipped"][0]["reason"]
    assert json.loads(ledger.rows("SELECT plan FROM skipped")[0]["plan"])["symbol"] == "PF_TESTUSD"


# ------------------------------------------------------------------ offline resilience


class _Down(Exception):
    pass


async def _down(*_a, **_k):
    raise _Down("network unreachable")


def _open_one(monkeypatch):
    async def fake_tickers(_f):
        return {"PF_TESTUSD": {"markPrice": 100.0}}

    async def fake_book(_f, _s):
        return {"bids": [[99.9, 5.0]], "asks": [[100.1, 5.0]]}

    monkeypatch.setattr(engine.kraken_fut, "get_tickers", fake_tickers)
    monkeypatch.setattr(market, "order_book", fake_book)
    asyncio.run(engine.execute_book(None, 1, _scan_result(), Settings(), 1.10))
    return ledger.open_positions()[0]


def _flat_1m(start, n, px=100.0):
    return bars([[px, px + 0.2, px - 0.2, px]] * n, t0=start)


def test_offline_fetch_failures_leave_position_untouched(paper_db, monkeypatch):
    pos = _open_one(monkeypatch)
    start = (int(pos["opened_at"] // 60) + 1) * 60
    # candles down -> nothing moves
    monkeypatch.setattr(market, "candles_1m", _down)
    assert asyncio.run(engine.settle_open(None, start + 3 * 3600, 0.0005, 1.10)) == []
    assert ledger.open_positions()[0]["checked_until"] == pos["checked_until"]
    # candles up but funding down -> still nothing moves (funding must never be skipped)

    async def fake_1m(_f, _sym, frm, to, kind="mark"):
        m = _flat_1m(start, 600)
        keep = (m["t"] >= frm) & (m["t"] < to)
        return {k: v[keep] for k, v in m.items()}

    monkeypatch.setattr(market, "candles_1m", fake_1m)
    monkeypatch.setattr(market, "funding", _down)
    asyncio.run(engine.settle_open(None, start + 3 * 3600, 0.0005, 1.10))
    p = ledger.open_positions()[0]
    assert p["checked_until"] == pos["checked_until"] and p["funding_until"] == pos["funding_until"]
    assert "funding" not in {r["kind"] for r in ledger.rows("SELECT kind FROM cash")}


def test_funding_cursor_waits_for_late_rates(paper_db, monkeypatch):
    pos = _open_one(monkeypatch)
    with ledger.conn() as c:  # keep the time stop out of the way
        c.execute("UPDATE positions SET deadline_ts=deadline_ts+86400")
    h0 = math.ceil(pos["opened_at"] / 3600) * 3600
    published = [(h0, 0.01)]

    async def fake_funding(_f, _s):
        return list(published)

    async def fake_1m(_f, _sym, frm, to, kind="mark"):
        m = _flat_1m(math.ceil(pos["opened_at"] / 60) * 60, 600)
        keep = (m["t"] >= frm) & (m["t"] < to)
        return {k: v[keep] for k, v in m.items()}

    monkeypatch.setattr(market, "funding", fake_funding)
    monkeypatch.setattr(market, "candles_1m", fake_1m)
    asyncio.run(engine.settle_open(None, h0 + 3600 + 300, 0.0005, 1.10))  # h0+1h rate not out yet
    assert ledger.open_positions()[0]["funding_until"] == h0
    published.append((h0 + 3600, 0.02))  # Kraken publishes it late
    asyncio.run(engine.settle_open(None, h0 + 3600 + 900, 0.0005, 1.10))
    fund = ledger.rows("SELECT ts, amount FROM cash WHERE kind='funding' ORDER BY ts")
    assert [r["ts"] for r in fund] == [h0, h0 + 3600]  # both booked, once each
    assert fund[1]["amount"] == pytest.approx(-1.0 * 0.02)


def test_time_stop_not_booked_without_a_price(paper_db, monkeypatch):
    pos = _open_one(monkeypatch)
    start = math.ceil(pos["opened_at"] / 60) * 60
    n = int((pos["deadline_ts"] - start) / 60) + 5

    async def fake_1m(_f, _sym, frm, to, kind="mark"):
        if kind == "trade":
            raise _Down("offline")
        m = _flat_1m(start, n)
        keep = (m["t"] >= frm) & (m["t"] < to)
        return {k: v[keep] for k, v in m.items()}

    async def no_funding(_f, _s):
        return []

    monkeypatch.setattr(market, "candles_1m", fake_1m)
    monkeypatch.setattr(market, "funding", no_funding)
    assert asyncio.run(engine.settle_open(None, pos["deadline_ts"] + 3 * 3600, 0.0005, 1.10)) == []
    assert ledger.open_positions()[0]["checked_until"] == pos["checked_until"]


def test_order_book_outage_opens_nothing(paper_db, monkeypatch):
    async def fake_tickers(_f):
        return {"PF_TESTUSD": {"markPrice": 100.0}}

    monkeypatch.setattr(engine.kraken_fut, "get_tickers", fake_tickers)
    monkeypatch.setattr(market, "order_book", _down)
    with pytest.raises(engine.Offline):
        asyncio.run(engine.execute_book(None, 1, _scan_result(), Settings(), 1.10))
    assert not ledger.open_positions() and not ledger.rows("SELECT * FROM skipped")


def test_shadow_left_pending_when_offline(paper_db, monkeypatch):
    _open_one(monkeypatch)
    with ledger.conn() as c:
        c.execute("UPDATE shadows SET deadline_ts=?", (time.time() - 7200,))
    monkeypatch.setattr(market, "candles", _down)
    assert asyncio.run(engine.resolve_shadows(None, time.time(), 0.0005)) == 0
    assert ledger.rows("SELECT status FROM shadows")[0]["status"] == "pending"


def test_scan_slot_catch_up(paper_db):
    day = datetime(2026, 11, 25, tzinfo=timezone.utc).timestamp()
    h = 3600
    assert not engine.scan_due(day + 15 * h)  # before 16:00, yesterday's slot is > 12h old
    assert engine.scan_due(day + 16 * h + 60)
    assert engine.scan_due(day + 24 * h + 3 * h)  # offline over midnight: caught up at 03:00
    assert not engine.scan_due(day + 24 * h + 5 * h)  # 13h late: skip, next slot is closer
    with ledger.conn() as c:
        c.execute("INSERT INTO scans(started_at, status) VALUES (?, 'done')", (day + 16 * h + 120,))
    assert not engine.scan_due(day + 20 * h)
    assert engine.scan_due(day + 40 * h)


def test_tick_offline_changes_nothing(paper_db, monkeypatch):
    monkeypatch.setattr(engine.kraken_fut, "get_eurusd", _down)
    monkeypatch.setattr(engine.kraken_fut, "get_tickers", _down)
    out = asyncio.run(engine.tick(online_wait=0))
    assert "offline" in out
    assert not ledger.rows("SELECT * FROM equity") and not ledger.rows("SELECT * FROM scans")
    h = ledger.get_meta("health")
    assert h["failed_since_ok"] == 1 and "offline" in h["last_failure_note"]
