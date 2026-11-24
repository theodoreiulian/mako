"""Unit & integration tests for Crash Dips Perpetual Contracts mode."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from remora import model, storage
from remora.analysis import calibration as cal_mod
from remora.analysis import edge as edge_mod
from remora.analysis import positioning, risk, setups, technical
from remora.config import Settings, update_settings
from remora.crash import macro, perp_scoring, scoring
from remora.server import app
from remora.sources import derivs, kraken


def _synth_candles(
    n_4h: int = 240,
    n_1d: int = 120,
    *,
    pattern: str = "dip_near_lows",
    base_px: float = 100.0,
    seed: int = 11,
) -> dict[str, dict]:
    rng = np.random.default_rng(seed)
    c4 = np.zeros(n_4h, dtype=float)
    c4[0] = base_px
    for i in range(1, n_4h):
        if pattern == "dip_near_lows":
            if i in (60, 120, 180):
                r = -0.045
            elif i in (62, 63, 122, 123, 182, 183):
                r = 0.03
            elif i >= n_4h - 14:
                r = -0.018
            else:
                r = float(rng.normal(0.0008, 0.012))
        elif pattern == "relief_fade":
            # Broader downtrend, then sharp +22% dead-cat snapback into resistance
            if i < n_4h - 10:
                r = -0.0025 + float(rng.normal(0.0, 0.011))
            else:
                r = 0.022
        elif pattern == "orderly_relief_fade":
            # Steady downtrend (~-28% peak DD, -12% below 50d SMA), then orderly +7% relief bounce stalling below EMA resistance
            if i < n_4h - 60:
                r = -0.0005 + float(rng.normal(0.0, 0.008))
            elif i < n_4h - 6:
                r = -0.0055 + float(rng.normal(0.0, 0.008))
            elif i < n_4h - 2:
                r = 0.015
            else:
                r = -0.003
        elif pattern == "uptrend":
            # Constructive steady uptrend with shallow pullback
            if i < n_4h - 4:
                r = 0.0022 + float(rng.normal(0.0, 0.008))
            else:
                r = -0.004
        elif pattern == "blowoff_top":
            # Parabolic +65% 7-day blow-off pump
            if i < n_4h - 28:
                r = 0.001 + float(rng.normal(0.0, 0.008))
            else:
                r = 0.020
        else:
            r = float(rng.normal(0.0004, 0.01))
        c4[i] = max(0.5, c4[i - 1] * (1.0 + r))
    o4 = np.roll(c4, 1)
    o4[0] = c4[0]
    h4 = np.maximum(o4, c4) * 1.011
    l4 = np.minimum(o4, c4) * 0.989
    v4 = np.full(n_4h, 250_000.0)
    v4[-2:] = 520_000.0
    t4 = np.arange(n_4h, dtype=float) * 14400.0 + 1_700_000_000.0

    # Downsample roughly into 1d bars
    c1d = c4[::2][-min(n_1d, n_4h // 2):]
    if pattern == "dip_near_lows":
        c1d[-1] = c4[-1]
    elif pattern == "relief_fade":
        c1d[-1] = c4[-1]
    o1d = np.roll(c1d, 1)
    o1d[0] = c1d[0]
    h1d = np.maximum(o1d, c1d) * 1.015
    l1d = np.minimum(o1d, c1d) * 0.985
    v1d = np.full(len(c1d), 1_500_000.0)
    t1d = np.arange(len(c1d), dtype=float) * 86400.0 + 1_700_000_000.0

    c1h = np.repeat(c4[-42:], 4)[:168]
    o1h = c1h * 0.999
    h1h = c1h * 1.005
    l1h = c1h * 0.995
    v1h = np.full(len(c1h), 60_000.0)
    t1h = np.arange(len(c1h), dtype=float) * 3600.0 + 1_700_000_000.0

    return {
        "4h": {"t": t4, "o": o4, "h": h4, "l": l4, "c": c4, "v": v4},
        "1d": {"t": t1d, "o": o1d, "h": h1d, "l": l1d, "c": c1d, "v": v1d},
        "1h": {"t": t1h, "o": o1h, "h": h1h, "l": l1h, "c": c1h, "v": v1h},
    }


def _sample_perp_macro(sub_regime: str = "active_capitulation") -> dict:
    bm = {
        "SPY": {"price": 689.8, "ret_1d": -3.6, "ret_1w": -8.6, "dd_from_peak": -11.8},
        "QQQ": {"price": 608.5, "ret_1d": -5.7, "ret_1w": -10.5, "dd_from_peak": -20.2},
        "SMH": {"price": 400.1, "ret_1d": -10.6, "ret_1w": -17.8, "dd_from_peak": -40.5},
        "HYG": {"price": 76.3, "ret_1d": -0.3, "ret_1w": -0.8, "dd_from_peak": -6.0},
        "TLT": {"price": 81.5, "ret_1d": 1.4, "ret_1w": 2.6, "dd_from_peak": -10.4},
    }
    vix = {"close": 35.89, "high": 40.03}
    treasury = {"y2": 4.63, "y10": 4.92, "y30": 5.31}
    credit = {"hyg_vs_tlt_1w_pct": -3.4}
    diag = macro._diagnose_crash(bm, [], vix, treasury, credit)
    fng = {"value": 11, "label": "Extreme Fear", "avg_7d": 12.0, "avg_30d": 28.0}
    pulse = {
        "contracts": {
            "PF_SPYXUSD": {"chg_24h_pct": 3.2 if sub_regime == "relief_snapback" else -2.1},
            "PF_QQQXUSD": {"chg_24h_pct": 4.1 if sub_regime == "relief_snapback" else -3.5},
            "PF_XBTUSD": {"chg_24h_pct": 4.5 if sub_regime == "relief_snapback" else -4.0},
        }
    }
    base = {"benchmarks": bm, "vix": vix, "treasury": treasury, "credit": credit, "diagnosis": diag, "fng": fng, "perp_pulse": pulse}
    base["perp_regime"] = macro.classify_perp_sub_regime(base, fng, pulse, btc_7d_pct=-12.0)
    return base


def _make_perp_bundle(
    symbol: str,
    base: str,
    *,
    asset_class: str = "crypto",
    category: str = "Layer 1",
    pattern: str = "dip_near_lows",
    funding_hourly: float = -0.00008,
    vol_usd: float = 5_000_000.0,
    region_ok: bool = True,
    eq_quality: float | None = None,
    eq_val: float | None = None,
    cg: dict | None = None,
    news: list[dict] | None = None,
    seed: int = 11,
) -> dict:
    cnds = _synth_candles(pattern=pattern, seed=seed)
    px = float(cnds["4h"]["c"][-1])
    inst = {
        "symbol": symbol,
        "base": base,
        "category": category,
        "asset_class": asset_class,
        "description": base,
        "name_hint": base,
        "max_leverage": 10.0,
        "initial_margin": 0.1,
        "maint_margin": 0.05,
        "min_qty": 0.001,
        "tick_size": 0.01,
        "region_ok": region_ok,
        "platforms": ["europa"],
        "opening_date": "2024-01-01",
        "equity_ticker": base if asset_class == "stock" else None,
    }
    tk = {
        "price": px,
        "spread_frac": 0.001,
        "volume_usd": vol_usd,
        "change24h": float((cnds["4h"]["c"][-1] / cnds["4h"]["c"][-7] - 1.0) * 100.0),
        "suspended": False,
    }
    raw_tk = {
        "markPrice": px,
        "indexPrice": px * 0.9995,
        "relativeFundingRate": funding_hourly,
        "relativeFundingRatePrediction": funding_hourly,
        "openInterest": vol_usd * 0.4 / px,
    }
    pos = positioning.analyze(raw_tk, {"venues": ["binance"]}, tk["change24h"])
    cm = perp_scoring.compute_perp_crash_metrics(cnds, tk, inst, None)
    tech = technical.analyze(cnds)
    crash_bt = perp_scoring.backtest_crash_perp(cnds, 0.002)
    std_bt = setups.evaluate(cnds, 0.002)
    b = {
        "symbol": symbol,
        "display": base,
        "name": base,
        "group": perp_scoring.perp_group_name(inst),
        "effective_asset_class": perp_scoring.effective_asset_class(inst),
        "inst": inst,
        "tk": tk,
        "_candles": cnds,
        "crash_metrics": cm,
        "tech": tech,
        "pos": pos,
        "cg": cg,
        "dl": None,
        "_crash_bt": crash_bt,
        "_bt": std_bt,
        "news": news or [],
        "errors": [],
    }
    if eq_quality is not None:
        b["equity_score"] = {
            "score": round((eq_quality + (eq_val or eq_quality)) / 2, 1),
            "pillars": {"quality": eq_quality, "valuation": eq_val or eq_quality},
        }
    return b


def test_derivs_symbol_normalization():
    assert derivs._norm("1000PEPE") == "PEPE"
    assert derivs._norm("kPEPE") == "PEPE"
    assert derivs._norm("1MBABYDOGE") == "BABYDOGE"
    assert derivs._alias("XBT") == "BTC"
    mp = derivs._build_map(["1000SHIBUSDT", "SHIBUSDT", "1000PEPEUSDT"], "USDT")
    assert mp["SHIB"] == "SHIBUSDT"
    assert mp["PEPE"] == "1000PEPEUSDT"


def test_resolve_perp_instrument_btc_xbt_and_aliases():
    from remora.crash.perp_pipeline import _resolve_perp_instrument

    def mk(symbol, base, ac="crypto"):
        return kraken.Instrument(
            symbol=symbol, base=base, category="x", asset_class=ac, description="", name_hint="",
            max_leverage=10.0, initial_margin=0.1, maint_margin=0.05, min_qty=0.001, tick_size=0.5, region_ok=True,
        )

    # Kraken currently lists bitcoin as base BTC under the PF_XBTUSD symbol; older data used XBT.
    for btc_base in ("BTC", "XBT"):
        insts = [mk("PF_ETHUSD", "ETH"), mk("PF_XBTUSD", btc_base), mk("PF_XAUUSD", "XAU", "commodity"), mk("PF_NVDAXUSD", "NVDAx", "stock")]
        for q in ("BTC", "btc", "XBT", "$BTC", "PF_XBTUSD"):
            got = _resolve_perp_instrument(q, insts)
            assert got is not None and got.symbol == "PF_XBTUSD", (btc_base, q)
        assert _resolve_perp_instrument("gold", insts).symbol == "PF_XAUUSD"
        assert _resolve_perp_instrument("NVDA", insts).symbol == "PF_NVDAXUSD"
        assert _resolve_perp_instrument("NOPE", insts) is None


def test_risk_plan_crash_liq_buffer_and_overrides():
    inst = kraken.Instrument(
        symbol="PF_XBTUSD", base="XBT", category="Layer 1", asset_class="crypto",
        description="Bitcoin", name_hint="Bitcoin", max_leverage=10.0, initial_margin=0.1,
        maint_margin=0.05, min_qty=0.001, tick_size=0.5, region_ok=True,
    )
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=250.0, leverage_min=2.0, leverage_max=10.0)
    p_long = risk.plan(
        side="long", entry=60000.0, atr=1200.0, ks=2.0, kt=5.0, max_hold_h=120.0, exp_hold_h=48.0,
        probs={"win": 0.30, "loss": 0.48, "timeout": 0.22, "r_timeout": 0.65},
        inst=inst, spread_frac=0.0005, funding_hourly=-0.00005, settings=s, eurusd=1.08,
        liq_buffer=2.1, max_leverage_override=6.0,
    )
    assert p_long["leverage"] <= 6.0
    assert p_long["liquidation"] < p_long["stop"] < p_long["entry"] < p_long["target"]
    assert p_long["liq_buffer_ratio"] >= 1.9
    assert p_long["expected_roi_pct"] == pytest.approx(p_long["ev_eur"] / p_long["margin_eur"] * 100, abs=0.2)

    p_short = risk.plan(
        side="short", entry=60000.0, atr=1200.0, ks=2.0, kt=5.0, max_hold_h=120.0, exp_hold_h=48.0,
        probs={"win": 0.30, "loss": 0.48, "timeout": 0.22, "r_timeout": 0.65},
        inst=inst, spread_frac=0.0005, funding_hourly=0.00005, settings=s, eurusd=1.08,
        liq_buffer=2.1, max_leverage_override=6.0,
    )
    assert p_short["target"] < p_short["entry"] < p_short["stop"] < p_short["liquidation"]


def test_macro_perp_sub_regimes():
    m_snap = _sample_perp_macro("relief_snapback")
    assert m_snap["perp_regime"]["sub_regime"] == "relief_snapback"
    assert m_snap["perp_regime"]["short_fade_bonus"] is True
    assert m_snap["perp_regime"]["liq_buffer"] >= 2.0

    m_cap = _sample_perp_macro("active_capitulation")
    assert m_cap["perp_regime"]["sub_regime"] == "active_capitulation"

    calm_base = {
        "benchmarks": {"SPY": {"ret_1d": 0.3}, "QQQ": {"ret_1d": 0.4, "dd_from_peak": -2.0}},
        "vix": {"close": 16.0},
        "diagnosis": {"severity_score": 15},
    }
    cw = macro.classify_perp_sub_regime(calm_base, {"value": 18}, {"contracts": {}}, btc_7d_pct=-12.0)
    assert cw["sub_regime"] == "crypto_washout"

    norm = macro.classify_perp_sub_regime(calm_base, {"value": 55}, {"contracts": {}}, btc_7d_pct=2.0)
    assert norm["sub_regime"] == "normal"


def test_perp_scoring_long_short_stablecoin_and_nvda_ceo_return():
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0, leverage_min=2.0, leverage_max=10.0)
    cal = cal_mod.Calibration()
    rk = edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")
    m_cap = _sample_perp_macro("active_capitulation")

    # 1. Capitulated blue-chip asset with extreme negative funding -> recommends LONG
    b_long = _make_perp_bundle(
        "PF_SOLUSD", "SOL", pattern="dip_near_lows", funding_hourly=-0.00018,
        cg={"rank": 5, "market_cap": 45e9, "fdv": 52e9, "circulating_ratio": 0.86},
    )
    # 2. Weak altcoin with orderly stalled relief bounce in downtrend & positive funding -> recommends SHORT
    b_short = _make_perp_bundle(
        "PF_WEAKUSD", "WEAK", pattern="orderly_relief_fade", funding_hourly=0.00018,
        cg={"rank": 120, "market_cap": 800e6, "fdv": 1.2e9, "circulating_ratio": 0.67},
    )
    # 3. Fiat stablecoin -> no_edge, Gold token -> commodity (NOT fiat_stablecoin)
    b_usdc = _make_perp_bundle("PF_USDCUSD", "USDC", asset_class="stablecoin", category="Stablecoin")
    b_paxg = _make_perp_bundle("PF_PAXGUSD", "PAXG", asset_class="stablecoin", category="Stablecoin", pattern="uptrend", funding_hourly=-0.00005)
    assert b_usdc["effective_asset_class"] == "fiat_stablecoin"
    assert b_paxg["effective_asset_class"] == "commodity"

    bundles = [b_long, b_short, b_usdc, b_paxg]
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([b["_crash_bt"] for b in bundles])
    pooled_setups = setups.pool([b["_bt"] for b in bundles])
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 11)

    b_long["catalysts"] = perp_scoring.detect_perp_catalysts(b_long["inst"], [], cg=b_long["cg"])
    sc_long = perp_scoring.score_and_plan_perp(b_long, m_cap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_long["best_side"] == "long"
    assert sc_long["recommended_side"] == "long"
    pl = sc_long["recommended_plan"]
    assert pl["liquidation"] < pl["stop"] < pl["entry"] < pl["target"]
    assert pl["margin_eur"] >= s.margin_min_eur - 0.5
    assert s.leverage_min <= pl["leverage"] <= s.leverage_max
    assert pl["est_gain_eur"] > 0 and pl["est_loss_eur"] > 0 and pl["est_return_eur"] > 0

    b_short["catalysts"] = perp_scoring.detect_perp_catalysts(b_short["inst"], [], cg=b_short["cg"])
    sc_short = perp_scoring.score_and_plan_perp(b_short, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_short["best_side"] == "short"
    assert sc_short["recommended_side"] == "short"
    ps = sc_short["recommended_plan"]
    assert ps["target"] < ps["entry"] < ps["stop"] < ps["liquidation"]
    assert ps["est_gain_eur"] > 0 and ps["est_loss_eur"] > 0 and ps["est_return_eur"] > 0

    sc_usdc = perp_scoring.score_and_plan_perp(b_usdc, m_cap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_usdc["tier"] == "no_edge" and sc_usdc["recommended_side"] == "none"

    sc_paxg = perp_scoring.score_and_plan_perp(b_paxg, m_cap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_paxg["archetype"] != "Fiat Stablecoin"

    # 4. NVDA live CEO return clears stale CEO exit flag while keeping active SEC probe flag
    eq_cat = scoring.detect_crash_catalysts("NVDA", [], {"is_leveraged": False, "cohorts": ["Semiconductors"]})
    perp_cat = perp_scoring.detect_perp_catalysts(
        {"base": "NVDAx"},
        [{"title": "Nvidia skyrockets 30% as Jensen Huang returns as CEO", "summary": "", "ts": 1_900_000_000.0}],
        equity_cat=eq_cat,
    )
    labels = [rf["label"] for rf in perp_cat["red_flags"]]
    assert "SEC / Accounting Probe" in labels
    assert not any("CEO Exit" in l for l in labels)
    assert perp_cat["ceo_reinstated"] is True


def test_perp_portfolio_correlation_and_caps():
    s = Settings(capital_eur=200.0, margin_min_eur=20.0, margin_max_eur=100.0, max_positions=4, max_portfolio_margin_pct=0.8)
    # Create 2 identical-return LONGS (correlated > 0.99), 1 opposite-side SHORT on same series (allowed hedge!), and 1 uncorrelated LONG
    cnds_a = _synth_candles(seed=1)
    cnds_b = _synth_candles(seed=1)  # identical return series -> corr = 1.0
    cnds_c = _synth_candles(seed=99)

    def mk(sym, disp, side, margin, loss, ev, cnds):
        return {
            "symbol": sym, "display": disp, "name": disp, "group": "Crypto L1 / L2",
            "inst": {"symbol": sym, "base": disp, "asset_class": "crypto", "category": "Layer 1"},
            "_candles": cnds,
            "tier": "strong_trade", "archetype": "Test", "score": 75.0,
            "recommended_side": side,
            "recommended_plan": {
                "entry": 100.0, "stop": 95.0 if side == "long" else 105.0,
                "target": 112.5 if side == "long" else 87.5, "liquidation": 88.0 if side == "long" else 112.0,
                "margin_eur": margin, "leverage": 4.0, "notional_eur": margin * 4.0, "qty": 1.0,
                "profit_at_target_eur": ev * 4.0, "roi_at_target_pct": 40.0,
                "max_loss_eur": loss, "loss_at_stop_pct_of_margin": 40.0,
                "ev_eur": ev, "expected_roi_pct": 10.0, "expected_r": 0.25,
                "p_win": 0.35, "p_green": 0.48, "rr": 2.5, "max_hold_h": 120.0, "strategy_label": "Test",
            },
        }

    ranked = [
        mk("PF_AUSD", "AAA", "long", 50.0, 20.0, 5.0, cnds_a),
        mk("PF_BUSD", "BBB", "long", 50.0, 20.0, 4.5, cnds_b),   # skipped: correlated same-side with AAA
        mk("PF_HEDGEUSD", "HDG", "short", 40.0, 15.0, 4.0, cnds_b),  # allowed: opposite side!
        mk("PF_CUSD", "CCC", "long", 50.0, 15.0, 3.5, cnds_c),
        mk("PF_OVERCAP", "OVR", "long", 40.0, 20.0, 2.0, cnds_c),  # skipped: 30% loss cap (20+15+15=50, +20 > 60)
    ]
    pf = perp_scoring.build_perp_portfolio(ranked, s)
    chosen_syms = [p["symbol"] for p in pf["positions"]]
    assert "PF_AUSD" in chosen_syms
    assert "PF_BUSD" not in chosen_syms
    assert "PF_HEDGEUSD" in chosen_syms
    assert "PF_CUSD" in chosen_syms
    assert pf["long_count"] == 2 and pf["short_count"] == 1
    assert pf["total_est_loss_eur"] <= 60.01
    assert pf["margin_used_eur"] <= 160.01


def test_storage_and_server_perp_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_perp.db")
    storage.init()

    # A legacy spot xStocks scan saved by an older version must never surface.
    sid_spot = storage.create_crash_scan("core", mode="spot")
    storage.finish_crash_scan(sid_spot, "done", {"mode": "spot"}, [{"underlying": "MSFT", "score": 82.0}])

    sid_perp = storage.create_crash_scan("all", mode="perps")
    storage.finish_crash_scan(sid_perp, "done", {"mode": "perps", "portfolio": {"positions": []}}, [{"symbol": "PF_XBTUSD", "score": 74.0}])

    sid_spot_newer = storage.create_crash_scan("core", mode="spot")
    storage.finish_crash_scan(sid_spot_newer, "done", {"mode": "spot"}, [{"underlying": "NVDA", "score": 70.0}])

    got_perp = storage.get_crash_scan()
    assert got_perp is not None and got_perp["id"] == sid_perp and got_perp["mode"] == "perps"

    s = update_settings(Settings(), {"max_positions": 6}, persist=False)
    assert s.max_positions == 6

    client = TestClient(app)
    assert client.get("/static/crash_perps.js").status_code == 200
    st = client.get("/api/crash/status").json()
    assert st["mode"] == "perps"
    assert "positioning" in st["stage_order"]

    for q in ("", "?mode=perps", "?mode=spot"):
        lat = client.get(f"/api/crash/latest{q}").json()
        assert lat["mode"] == "perps"
        assert lat["scan"]["id"] == sid_perp


def test_toxic_hacked_squeeze_contract_is_capped_at_watch():
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0, leverage_min=2.0, leverage_max=10.0)
    cal = cal_mod.Calibration()
    rk = edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")

    # Normal reference bundle for pooling/mctx plus toxic hacked low-liquidity short-squeeze trap
    ref_b = _make_perp_bundle("PF_SOLUSD", "SOL", pattern="dip_near_lows", funding_hourly=-0.0001)
    b = _make_perp_bundle(
        "PF_ACEUSD", "ACE", pattern="relief_fade", funding_hourly=0.0042, vol_usd=350_000.0,
        news=[
            {"title": "Fusionist Bridge Exploit Mints Trillions of ACE, Drains $3.7M in Reserves", "summary": "", "ts": 1_900_000_000.0},
            {"title": "Bithumb halts ACE trading amid security breach", "summary": "", "ts": 1_900_000_000.0},
        ],
    )
    # Inject extreme volatility (>12% 4h ATR), wide spread (0.99%), thin Kraken OI ($72k vs $9.5M global),
    # oversold 4h stretch, and strongly negative global cross-venue funding (-0.87%/8h).
    b["tk"]["spread_frac"] = 0.0099
    b["crash_metrics"]["atr_4h_pct"] = 19.9
    b["crash_metrics"]["ann_vol_30d"] = 185.0
    b["crash_metrics"]["rsi_4h"] = 23.0
    b["crash_metrics"]["vs_ema20_4h_atr"] = -3.2
    raw_tk = {
        "markPrice": b["tk"]["price"],
        "indexPrice": b["tk"]["price"] * 0.99,
        "relativeFundingRate": 0.0042,
        "relativeFundingRatePrediction": 0.0040,
        "openInterest": 72_000.0 / b["tk"]["price"],
    }
    derivs_payload = {
        "venues": ["binance", "bybit", "hyperliquid"],
        "binance": {"funding_hourly": -0.00108, "oi_usd": 5_000_000.0, "oi_change_24h_pct": 140.0, "ls_ratio_accounts": 0.69, "long_accounts_pct": 40.8},
        "bybit": {"funding_hourly": -0.00110, "oi_usd": 3_000_000.0},
        "hyperliquid": {"funding_hourly": -0.00105, "oi_usd": 1_400_000.0},
    }
    b["pos"] = positioning.analyze(raw_tk, derivs_payload, 24.9)

    bundles = [ref_b, b]
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles])
    pooled_setups = setups.pool([x["_bt"] for x in bundles])
    mctx = model.market_ctx(bundles, 11)

    b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], b["news"])
    assert b["catalysts"]["has_tail_event"] is True
    assert b["catalysts"]["directional_bias"] >= -0.45

    scored = perp_scoring.score_and_plan_perp(b, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert scored["tier"] in ("watch", "no_edge")
    assert scored["recommended_side"] == "none"
    assert scored["score"] <= 60.0
    assert any("exploit" in fl.lower() or "volatility" in fl.lower() or "spread" in fl.lower() for fl in scored["flags"])


def test_mon_style_oversold_thin_oi_squeeze_trap_is_blocked():
    """Exact Nov 23 MON profile: deep -42% below SMA50, oversold floor, thin Kraken OI + high-FDV -> MUST block SHORT."""
    s = Settings(capital_eur=200.0, margin_min_eur=20.0, margin_max_eur=140.0, leverage_min=2.0, leverage_max=10.0)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")

    ref_b = _make_perp_bundle("PF_WEAKUSD", "WEAK", pattern="orderly_relief_fade", funding_hourly=0.00018, vol_usd=3_000_000.0)
    b = _make_perp_bundle(
        "PF_MONUSD", "MON", category="DeFi", pattern="dip_near_lows", funding_hourly=0.0001288,
        vol_usd=199_285.0, cg={"rank": 180, "market_cap": 150e6, "fdv": 1.275e9, "circulating_ratio": 0.117},
    )
    b["crash_metrics"].update({
        "dd_from_peak": -67.8,
        "vs_sma50_1d_pct": -42.0,
        "rsi_1d": 26.7,
        "rsi_4h": 39.5,
        "pos_in_range": -2.0,
        "rebound_from_low_7d_pct": 1.3,
        "vs_ema20_4h_atr": -2.1,
        "atr_4h_pct": 4.93,
        "ann_vol_30d": 109.0,
    })
    raw_tk = {
        "markPrice": b["tk"]["price"],
        "indexPrice": b["tk"]["price"] * 0.999,
        "relativeFundingRate": 0.0001288,
        "relativeFundingRatePrediction": 0.0000846,
        "openInterest": 166_036.0 / b["tk"]["price"],
    }
    derivs_payload = {
        "venues": ["binance", "bybit", "hyperliquid"],
        "binance": {"funding_hourly": 0.0000125, "oi_usd": 25_000_000.0, "oi_change_24h_pct": -5.8, "ls_ratio_accounts": 1.2, "ls_ratio_top_positions": 1.82},
        "bybit": {"funding_hourly": 0.0000125, "oi_usd": 12_000_000.0},
        "hyperliquid": {"funding_hourly": 0.0000125, "oi_usd": 5_400_000.0},
    }
    b["pos"] = positioning.analyze(raw_tk, derivs_payload, -8.2)
    assert b["pos"]["score"] >= 0.25

    bundles = [ref_b, b]
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles])
    pooled_setups = setups.pool([x["_bt"] for x in bundles])
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 11)
    b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], [], cg=b["cg"])
    assert b["catalysts"]["low_float_squeeze_risk"] is True

    scored = perp_scoring.score_and_plan_perp(b, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert scored["tier"] in ("watch", "no_edge")
    assert scored["recommended_side"] == "none"
    assert scored["score"] <= 60.0
    assert any("exhaust" in fl.lower() or "low-float" in fl.lower() or "global positioning" in fl.lower() for fl in scored["flags"])


def test_active_parabolic_squeeze_short_is_blocked():
    """Vertically squeezing contract (+14% 24h / >= 2 ATR above 4h EMA) MUST NOT recommend SHORT."""
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")

    ref_b = _make_perp_bundle("PF_SOLUSD", "SOL", pattern="uptrend", funding_hourly=-0.0001)
    b = _make_perp_bundle("PF_SQZUSD", "SQZ", pattern="relief_fade", funding_hourly=0.0002, vol_usd=4_000_000.0)
    b["crash_metrics"].update({"ret_24h": 14.5, "vs_ema20_4h_atr": 2.6, "crash_retrace_pct": 80.0})
    b["tech"]["trend_score"] = -0.35

    bundles = [ref_b, b]
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 11)
    b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], [])
    scored = perp_scoring.score_and_plan_perp(
        b, m_snap, mctx, perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles]),
        setups.pool([x["_bt"] for x in bundles]), cal, rk, s, 1.08,
    )
    assert scored["recommended_side"] != "short"
    if scored["best_side"] == "short":
        assert scored["tier"] in ("watch", "no_edge")
        assert scored["recommended_side"] == "none"


def test_falling_knife_and_blowoff_top_long_are_blocked():
    """Mid-cap falling knife without extreme neg funding AND +50% 7d blow-off pump MUST NOT recommend LONG."""
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    m_cap = _sample_perp_macro("active_capitulation")

    b_knife = _make_perp_bundle(
        "PF_KNIFEUSD", "KNIFE", pattern="dip_near_lows", funding_hourly=-0.00001,
        cg={"rank": 120, "market_cap": 400e6, "fdv": 500e6, "circulating_ratio": 0.8},
    )
    b_top = _make_perp_bundle(
        "PF_PUMPUSD", "PUMP", pattern="blowoff_top", funding_hourly=-0.0001,
        cg={"rank": 40, "market_cap": 2e9, "fdv": 2.5e9, "circulating_ratio": 0.8},
    )
    b_top["crash_metrics"].update({"ret_7d": 52.0, "z_5d": 4.3})

    bundles = [b_knife, b_top]
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 20)
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles])
    pooled_setups = setups.pool([x["_bt"] for x in bundles])

    for b in bundles:
        b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], [], cg=b["cg"])
        sc = perp_scoring.score_and_plan_perp(b, m_cap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
        assert sc["recommended_side"] != "long"


def test_strong_trade_requires_liquidity_volatility_and_pillar_consensus():
    """Thin volume ($250k) or elevated ATR (5.5%) or weak pillar consensus (< 40) MUST cap below strong_trade."""
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")

    b_thin = _make_perp_bundle("PF_THINUSD", "THIN", pattern="orderly_relief_fade", funding_hourly=0.00025, vol_usd=250_000.0)
    b_hiatr = _make_perp_bundle("PF_VOLUSD", "VOLX", pattern="orderly_relief_fade", funding_hourly=0.00025, vol_usd=4_000_000.0)
    b_hiatr["crash_metrics"]["atr_4h_pct"] = 5.5
    b_disagree = _make_perp_bundle("PF_DISUSD", "DIS", pattern="uptrend", funding_hourly=0.00030, vol_usd=5_000_000.0)

    bundles = [b_thin, b_hiatr, b_disagree]
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 15)
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles])
    pooled_setups = setups.pool([x["_bt"] for x in bundles])

    for b in bundles:
        b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], [])
        sc = perp_scoring.score_and_plan_perp(b, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
        assert sc["tier"] != "strong_trade"


def test_portfolio_tighter_correlation_and_group_cap():
    """Portfolio caps same-side correlation at 0.65 and limits each (group, side) to max 2 positions."""
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=100.0, max_positions=5, max_portfolio_margin_pct=0.9)
    rng = np.random.default_rng(7)
    base_rets = rng.normal(0.0, 0.015, 167)

    def mk_from_rets(sym, disp, grp, r_vec, ev):
        c1h = 100.0 * np.exp(np.concatenate([[0.0], np.cumsum(r_vec)]))
        cnds = {"1h": {"t": np.arange(len(c1h)) * 3600.0, "o": c1h, "h": c1h * 1.002, "l": c1h * 0.998, "c": c1h, "v": np.full(len(c1h), 1000.0)}}
        return {
            "symbol": sym, "display": disp, "name": disp, "group": grp,
            "inst": {"symbol": sym, "base": disp, "asset_class": "crypto", "category": "DeFi"},
            "_candles": cnds, "tier": "strong_trade", "archetype": "Test", "score": 70.0, "recommended_side": "short",
            "recommended_plan": {
                "entry": 100.0, "stop": 106.0, "target": 88.0, "liquidation": 115.0,
                "margin_eur": 30.0, "leverage": 3.0, "notional_eur": 90.0, "qty": 1.0,
                "profit_at_target_eur": 10.0, "roi_at_target_pct": 33.0, "max_loss_eur": 5.0,
                "loss_at_stop_pct_of_margin": 16.7, "ev_eur": ev, "expected_roi_pct": 8.0,
                "expected_r": 0.15, "p_win": 0.35, "p_green": 0.45, "rr": 2.0, "max_hold_h": 108.0, "strategy_label": "Test",
            },
        }

    # r_72 has ~0.72 correlation with base_rets (caught by 0.65 cap, would have passed old 0.78 cap!)
    r_72 = 0.72 * base_rets + np.sqrt(1 - 0.72**2) * rng.normal(0.0, 0.015, 167)
    r_ind1 = rng.normal(0.0, 0.015, 167)
    r_ind2 = rng.normal(0.0, 0.015, 167)
    r_ind3 = rng.normal(0.0, 0.015, 167)

    ranked = [
        mk_from_rets("PF_AUSD", "AAA", "DeFi & RWA", base_rets, 5.0),
        mk_from_rets("PF_B72USD", "B72", "Crypto L1 / L2", r_72, 4.5),     # skipped: corr ~0.72 > 0.65
        mk_from_rets("PF_CUSD", "CCC", "DeFi & RWA", r_ind1, 4.0),         # allowed (2nd in DeFi & RWA)
        mk_from_rets("PF_DUSD", "DDD", "DeFi & RWA", r_ind2, 3.5),         # skipped: 3rd short in DeFi & RWA
        mk_from_rets("PF_EUSD", "EEE", "AI & Infra", r_ind3, 3.0),         # allowed (different group, uncorrelated)
    ]
    pf = perp_scoring.build_perp_portfolio(ranked, s)
    chosen = [p["symbol"] for p in pf["positions"]]
    assert chosen == ["PF_AUSD", "PF_CUSD", "PF_EUSD"]


def test_crypto_long_requires_negative_funding_and_tradfi_min_stop_floor():
    """Weak-funding crypto LONGs are blocked and TradFi/commodity stops respect the 2.2% weekend/overnight gap floor."""
    s = Settings(capital_eur=500.0, margin_min_eur=20.0, margin_max_eur=200.0)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    m_snap = _sample_perp_macro("relief_snapback")

    b_weak_f = _make_perp_bundle(
        "PF_WEAKFUSD", "WEAKF", pattern="uptrend", funding_hourly=-0.00000625,
        vol_usd=4_000_000.0, cg={"rank": 25, "market_cap": 6e9, "fdv": 7e9, "circulating_ratio": 0.85},
    )
    b_gld = _make_perp_bundle(
        "PF_GLDXUSD", "GLDX", asset_class="commodity", category="Commodity",
        pattern="uptrend", funding_hourly=0.0, vol_usd=3_000_000.0,
    )
    b_gld["crash_metrics"]["atr_4h"] = b_gld["tk"]["price"] * 0.006
    b_gld["crash_metrics"]["atr_4h_pct"] = 0.6

    bundles = [b_weak_f, b_gld]
    mctx = perp_scoring.compute_perp_market_ctx(bundles, 35)
    pooled_cbt = perp_scoring.pool_crash_perp_backtests([x["_crash_bt"] for x in bundles])
    pooled_setups = setups.pool([x["_bt"] for x in bundles])

    b_weak_f["catalysts"] = perp_scoring.detect_perp_catalysts(b_weak_f["inst"], [], cg=b_weak_f["cg"])
    sc_weak = perp_scoring.score_and_plan_perp(b_weak_f, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_weak["recommended_side"] != "long"
    if sc_weak["best_side"] == "long":
        assert sc_weak["recommended_side"] == "none"
        assert any("funding" in fl.lower() for fl in sc_weak["flags"])

    b_gld["catalysts"] = perp_scoring.detect_perp_catalysts(b_gld["inst"], [])
    sc_gld = perp_scoring.score_and_plan_perp(b_gld, m_snap, mctx, pooled_cbt, pooled_setups, cal, rk, s, 1.08)
    assert sc_gld["plans"]["long"]["stop_pct"] >= 2.19
    assert sc_gld["plans"]["short"]["stop_pct"] >= 2.19
