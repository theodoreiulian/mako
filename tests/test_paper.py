import asyncio
import json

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
