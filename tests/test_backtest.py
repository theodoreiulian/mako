from types import SimpleNamespace

import numpy as np
import pytest

from remora.analysis import edge as E
from remora.backtest import brackets, loop, replay
from remora.config import Settings


def _mk(bars: list[tuple], t0: float = 0.0, funding: list[tuple] | None = None):
    """A fake Market with one contract's 15m bars: (o, h, l, c)."""
    arr = np.array(bars, float)
    t = t0 + np.arange(len(arr)) * 900.0
    mk = replay.Market.__new__(replay.Market)
    mk.candles = {"X": {"15m": {"t": t, "o": arr[:, 0], "h": arr[:, 1], "l": arr[:, 2], "c": arr[:, 3],
                                "v": np.ones(len(arr))}}}
    mk.funding = {}
    if funding:
        mk.funding["X"] = {"t": np.array([f[0] for f in funding], float), "r": np.array([f[1] for f in funding], float)}
    mk.spread = {"X": 0.0}
    mk.instruments = {"X": {}}
    return mk


def _plan(side="long", entry=100.0, stop=98.0, target=104.0, hold_h=2.0):
    return {"side": side, "entry": entry, "stop": stop, "target": target, "max_hold_h": hold_h, "leverage": 5.0,
            "stop_pct": abs(entry - stop) / entry * 100, "_spread": 0.0, "_mm": 0.01}


def test_score_plan_target_first():
    mk = _mk([(100, 101, 99.5, 100.5), (100.5, 104.5, 100, 104)] + [(104, 104, 104, 104)] * 10)
    out = replay.score_plan(mk, "X", _plan(), 0.0, Settings(taker_fee=0.0))
    assert out["status"] == "target" and out["win"]
    assert out["r"] == pytest.approx(2.0)


def test_score_plan_same_bar_counts_as_stop():
    mk = _mk([(100, 105, 97, 100)] + [(100, 100, 100, 100)] * 10)
    out = replay.score_plan(mk, "X", _plan(), 0.0, Settings(taker_fee=0.0))
    assert out["status"] == "stopped" and not out["win"]


def test_score_plan_gap_fills_at_open_and_liquidation_caps_loss():
    # Opens far below the stop and below the 5x liquidation level (-20%).
    mk = _mk([(100, 100, 99, 99.5), (70, 71, 69, 70)] + [(70, 70, 70, 70)] * 10)
    out = replay.score_plan(mk, "X", _plan(), 0.0, Settings(taker_fee=0.0))
    assert out["status"] == "liquidated"
    assert out["ret_gross"] == pytest.approx(-0.2)


def test_score_plan_charges_funding_while_held():
    mk = _mk([(100, 100.5, 99.5, 100)] * 12, funding=[(1800.0, 0.001), (5400.0, 0.001), (99999.0, 0.5)])
    out = replay.score_plan(mk, "X", _plan(hold_h=2.0), 0.0, Settings(taker_fee=0.0))
    assert out["status"] == "timeout"
    assert out["funding_paid"] == pytest.approx(0.002)  # the 0.5 rate is after the exit


def test_rescore_matches_score_plan():
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, 3000)))
    bars = [(c[i - 1] if i else c[0], max(c[i - 1] if i else c[0], c[i]) * 1.001, min(c[i - 1] if i else c[0], c[i]) * 0.999, c[i])
            for i in range(len(c))]
    mk = _mk(bars)
    s = Settings(taker_fee=0.0005)
    rows, ref = [], []
    for k in range(40):
        T = float(k * 60 * 900)
        i = k * 60
        entry = bars[i - 1][3] if i else bars[0][0]
        atr = entry * 0.006
        side = "long" if k % 2 else "short"
        sg = 1 if side == "long" else -1
        p = _plan(side, entry, entry - sg * 1.5 * atr, entry + sg * 3 * atr, 6.0)
        p["leverage"] = 1.0
        rows.append({"symbol": "X", "T": T, "side": side, "entry": entry, "stop_pct": p["stop_pct"], "ks": 1.5})
        ref.append(replay.score_plan(mk, "X", p, T, s))
    out = brackets.rescore(mk, rows, 1.5, 3.0, 6.0, taker=0.0005)
    for r_new, w_new, r_old in zip(out["r"], out["win"], ref):
        assert r_new == pytest.approx(r_old["r"], abs=1e-6)
        assert bool(w_new) == r_old["win"]


def test_logistic_fit_recovers_signal():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(5000, 2))
    p = 1 / (1 + np.exp(-(0.3 + 1.2 * X[:, 0])))
    y = (rng.random(5000) < p).astype(float)
    m = E.fit(X, y, l2=0.1)
    beta = np.array(m["beta"]) / np.r_[1, np.array(m["sd"])]  # back to raw scale (approximately)
    assert beta[1] == pytest.approx(1.2, abs=0.15)
    assert abs(beta[2]) < 0.1


def test_walk_forward_edge_never_sees_the_future():
    rows = []
    for i in range(6000):
        T = i * 3600.0
        rows.append({"T": T, "hold_h": 10.0, "side": "long", "setup": "breakout", "tf": "1h", "stop_pct": 1.0, "rr": 2.0,
                     "p_emp_win": 0.33, "out": "target" if i % 3 == 0 else "stopped", "win": i % 3 == 0, "r": 0.0})
    wf = loop.WalkForwardEdge(rows, first=3000 * 3600.0, last=6000 * 3600.0, step=500 * 3600.0, min_rows=100)
    for t_start, m in wf.models:
        assert m["n"] <= sum(1 for r in rows if r["T"] + r["hold_h"] * 3600 < t_start)
    wf.set_time(2000 * 3600.0)
    assert wf.p_win(rows[0]) is None  # nothing fitted that early


def test_features_are_side_symmetric():
    row = {"side": "long", "trend": 0.6, "momentum": 0.2, "funding_8h": 0.02, "setup": "momentum"}
    a = E.features(row)
    b = E.features({**row, "side": "short"})
    assert a["d_trend"] == -b["d_trend"] and a["d_funding"] == -b["d_funding"]
    assert a["setup_momentum"] == b["setup_momentum"] == 1.0
    _ = SimpleNamespace  # keep import used


def test_promote_picks_prefers_positive_expectancy_and_never_returns_empty():
    from remora import model

    def fake(sym, er, tier="no_edge"):
        plan = {"side": "long", "expected_r": er, "ev_eur": er, "risk_pct_of_capital": 1.0, "flags": []}
        return {"symbol": sym, "final": {"tier": tier, "ev_eur": er, "plan": plan, "flags": []},
                "_pick": {"plan": plan, "penalty": 1.0, "flags": []}}

    s = Settings(max_positions=3)
    # Only positive-expectancy plans become picks, best first.
    ranked = model.rank([fake("A", 0.05), fake("B", -0.01), fake("C", 0.20), fake("D", 0.02)], s)
    assert [t["symbol"] for t in ranked if t["final"]["tier"] == "pick"] == ["C", "A", "D"]
    # Nothing positive: still one position (the least bad), never an empty screen.
    ranked = model.rank([fake("A", -0.05), fake("B", -0.01), fake("C", -0.20)], s)
    picks = [t for t in ranked if t["final"]["tier"] == "pick"]
    assert [t["symbol"] for t in picks] == ["B"] and "Skipping it" in picks[0]["final"]["flags"][0]
    # Trade calls count toward the book.
    T = [fake("A", 0.05), fake("B", 0.01), fake("C", 0.3, "trade"), fake("D", 0.02)]
    T[2].pop("_pick")
    ranked = model.rank(T, s)
    assert [t["final"]["tier"] for t in ranked[:3]] == ["trade", "pick", "pick"]


def test_weekend_window_and_signal():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from remora.analysis import weekend as W

    NY = ZoneInfo("America/New_York")
    sun = datetime(2026, 11, 15, 14, 0, tzinfo=NY).timestamp()  # Sunday 14:00 New York
    w = W.window(sun)
    assert w and datetime.fromtimestamp(w["exit"], NY).strftime("%a %H:%M") == "Mon 10:30"
    assert W.window(datetime(2026, 11, 15, 18, 0, tzinfo=NY).timestamp()) is None  # futures already open
    assert W.window(datetime(2026, 11, 14, 14, 0, tzinfo=NY).timestamp()) is None  # Saturday
    fri_close = w["fri_close"]
    k1h = {"t": np.array([fri_close - 7200, fri_close - 3600]), "c": np.array([99.0, 100.0])}
    t = {"inst": {"asset_class": "stock"}, "_candles": {"1h": k1h}, "tk": {"price": 103.0}}
    sig = W.signal(t, sun)
    assert sig["side"] == "short" and abs(sig["move"] - 0.03) < 1e-9
    t["tk"]["price"] = 100.5  # under 1%: no trade
    assert W.signal(t, sun) is None
