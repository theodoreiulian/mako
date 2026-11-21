from types import SimpleNamespace

import numpy as np
import pytest

from remora.analysis import indicators as ind
from remora.analysis import risk, setups
from remora.config import Settings
from remora.sources import kraken, news


def inst(**kw):
    base = dict(maint_margin=0.05, max_leverage=10.0, min_qty=0.0001, tick_size=0.01)
    base.update(kw)
    return SimpleNamespace(**base)


# ---------------- indicators ----------------

def test_rsi_extremes():
    up = np.arange(1, 60, dtype=float)
    assert ind.rsi(up)[-1] == pytest.approx(100.0)
    down = up[::-1].copy()
    assert ind.rsi(down)[-1] == pytest.approx(0.0, abs=1e-9)


def test_ema_matches_sma_seed_and_converges():
    x = np.full(100, 5.0)
    e = ind.ema(x, 20)
    assert np.isnan(e[:19]).all()
    assert e[-1] == pytest.approx(5.0)


def test_atr_constant_range():
    n = 50
    c = np.full(n, 100.0)
    h, l = c + 1, c - 1
    assert ind.atr(h, l, c, 14)[-1] == pytest.approx(2.0)


# ---------------- backtest ----------------

def _trend(n=400, step=0.002, noise=0.004, seed=1):
    rng = np.random.default_rng(seed)
    r = step + rng.normal(0, noise, n)
    c = 100 * np.exp(np.cumsum(r))
    h = c * (1 + abs(rng.normal(0, noise, n)))
    l = c * (1 - abs(rng.normal(0, noise, n)))
    return {"t": np.arange(n) * 3600.0, "o": c, "h": h, "l": l, "c": c, "v": np.ones(n)}


def test_simulate_uptrend_favours_longs():
    k = _trend()
    atr = ind.atr(k["h"], k["l"], k["c"], 14)
    sig = ~np.isnan(atr)
    lo = setups.simulate(k, atr, sig, "long", 1.5, 3.0, 24, 0.001)
    sh = setups.simulate(k, atr, sig, "short", 1.5, 3.0, 24, 0.001)
    assert lo["n"] > 10 and sh["n"] > 10
    assert lo["win_rate"] > sh["win_rate"]
    assert lo["expectancy_r"] > sh["expectancy_r"]


def test_simulate_ignores_tiny_volatility():
    n = 300
    c = np.full(n, 1.0)
    k = {"t": np.arange(n) * 3600.0, "o": c, "h": c * 1.00001, "l": c * 0.99999, "c": c, "v": np.ones(n)}
    atr = ind.atr(k["h"], k["l"], k["c"], 14)
    out = setups.simulate(k, atr, ~np.isnan(atr), "long", 1.5, 3.0, 24, 0.001)
    assert out["n"] == 0


def test_shrinkage_pulls_small_samples_to_pool():
    pooled = {"n": 1000, "win_rate": 0.30, "loss_rate": 0.65, "timeout_rate": 0.05, "expectancy_r": -0.1, "avg_r_timeout": 0}
    tiny = {"n": 3, "win_rate": 1.0, "loss_rate": 0.0, "timeout_rate": 0.0, "expectancy_r": 2.0, "avg_r_timeout": 0}
    s = setups.shrunk(tiny, pooled)
    assert s["win_rate"] < 0.45


# ---------------- risk ----------------

def _plan(**kw):
    args = dict(side="long", entry=100.0, atr=2.0, ks=1.5, kt=3.0, max_hold_h=24, exp_hold_h=12,
                probs={"win": 0.45, "loss": 0.5, "timeout": 0.05, "r_timeout": 0.0}, inst=inst(),
                spread_frac=0.0005, funding_hourly=0.0, settings=Settings(), eurusd=1.0)
    args.update(kw)
    return risk.plan(**args)


def test_plan_respects_user_limits():
    p = _plan()
    s = Settings()
    assert s.margin_min_eur - 0.01 <= p["margin_eur"] <= s.margin_max_eur + 0.01
    assert s.leverage_min <= p["leverage"] <= s.leverage_max
    assert p["stop"] < p["entry"] < p["target"]
    assert p["liquidation"] < p["stop"], "liquidation must sit beyond the stop"
    assert p["max_loss_eur"] <= Settings().capital_eur * 0.10 + 0.5


def test_short_plan_levels():
    p = _plan(side="short")
    assert p["target"] < p["entry"] < p["stop"] < p["liquidation"]


def test_no_edge_uses_minimum_size():
    p = _plan(probs={"win": 0.2, "loss": 0.75, "timeout": 0.05, "r_timeout": 0.0})
    assert p["expected_r"] < 0
    assert p["margin_eur"] == pytest.approx(Settings().margin_min_eur, abs=0.5)


def test_wide_stop_lowers_leverage():
    tight = _plan(atr=0.5)
    wide = _plan(atr=6.0)
    assert wide["leverage"] < tight["leverage"]


def test_favourable_funding_credit_is_capped():
    big_credit = risk.funding_drag(1, -0.005, 48)  # longs receive 0.5%/h
    assert big_credit >= -0.003
    big_cost = risk.funding_drag(1, 0.005, 48)
    assert big_cost == pytest.approx(0.02)


def test_instrument_max_leverage_respected():
    p = _plan(inst=inst(max_leverage=4.0), atr=0.5)
    assert p["leverage"] <= 4.0


# ---------------- sources ----------------

def test_parse_instrument_eu_schedule():
    raw = {
        "symbol": "PF_ABCUSD", "base": "ABC", "category": "DeFi", "tickSize": 0.001,
        "contractValueTradePrecision": 1, "platformsPermitted": ["europa", "mtf"],
        "marginLevels": [{"numNonContractUnits": 0, "initialMargin": 0.02, "maintenanceMargin": 0.01}],
        "retailMarginLevels": [{"numNonContractUnits": 0, "initialMargin": 0.02, "maintenanceMargin": 0.01}],
        "marginSchedules": {"europa": {"retail": [{"numNonContractUnits": 0, "initialMargin": 0.1, "maintenanceMargin": 0.05}]}},
    }
    eu = kraken.parse_instrument(raw, "eu")
    assert eu.max_leverage == 10 and eu.region_ok and eu.min_qty == pytest.approx(0.1)
    intl = kraken.parse_instrument(raw, "intl")
    assert intl.max_leverage == 50


def test_region_restriction():
    raw = {"symbol": "PF_EURUSD", "base": "EUR", "category": "Forex", "tradfi": True,
           "platformsPermitted": ["payward_digital_solutions"],
           "retailMarginLevels": [{"numNonContractUnits": 0, "initialMargin": 0.02, "maintenanceMargin": 0.01}]}
    assert not kraken.parse_instrument(raw, "eu").region_ok
    assert kraken.parse_instrument(raw, "intl").region_ok


def test_matcher_ambiguous_symbols():
    i = SimpleNamespace(base="OP", asset_class="crypto", name_hint="OP")
    m = news.Matcher(i, "Optimism")
    assert not m.hits("OP-ED: markets are open")
    assert m.hits("Optimism upgrade goes live")
    assert m.hits("Traders pile into $OP")
    sol = news.Matcher(SimpleNamespace(base="SOL", asset_class="crypto", name_hint="SOL"), "Solana")
    assert sol.hits("SOL breaks $200") and sol.hits("Solana ETF filing")
    assert not sol.hits("the solution is near")


def test_closed_bars_drops_forming_candle():
    now = 10_000.0
    k = {"t": np.array([0.0, 3600.0, 7200.0, 9000.0]), "c": np.arange(4.0)}
    out = kraken.closed_bars({"1h": k}, now)
    assert len(out["1h"]["t"]) == 3  # 9000 + 3600 > now: still forming
    out = kraken.closed_bars({"1h": k}, 9000.0 + 3600.0)
    assert len(out["1h"]["t"]) == 4
