"""Unit & integration tests for the Remora Crash Dips & Spot xStocks Research Tool."""

from __future__ import annotations

import numpy as np
import pytest
from fastapi.testclient import TestClient

from remora import storage
from remora.config import Settings, update_settings
from remora.crash import macro, scoring, spot_plan, universe
from remora.server import app


def _synth_ohlc(n: int = 240, crash_last_5: float = -0.14, seed: int = 7) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    c = np.zeros(n, dtype=float)
    c[0] = 100.0
    for i in range(1, n):
        # Create periodic 5-day dips followed by recoveries so dip-bounce backtest sees signals
        if i in (55, 115, 175):
            r = -0.06
        elif i in (56, 116, 176):
            r = -0.04
        elif i in (57, 58, 59, 60, 117, 118, 119, 120, 177, 178, 179, 180):
            r = 0.025
        elif i >= n - 5:
            r = crash_last_5 / 5.0
        else:
            r = float(rng.normal(0.0012, 0.012))
        c[i] = max(5.0, c[i - 1] * (1.0 + r))
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) * 1.012
    l = np.minimum(o, c) * 0.988
    v = np.full(n, 1_000_000.0)
    v[-1] = 2_400_000.0  # capitulation volume spike
    t = np.arange(n, dtype=float) * 86400.0 + 1_700_000_000.0
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def _sample_macro(vix_close: float = 35.89, spy_1w: float = -8.6) -> dict:
    bm = {
        "SPY": {"price": 691.0, "ret_1w": spy_1w, "dd_from_peak": -11.6},
        "QQQ": {"price": 550.0, "ret_1w": -10.0, "dd_from_peak": -16.5},
        "SMH": {"price": 240.0, "ret_1w": -14.2, "dd_from_peak": -28.0},
        "HYG": {"price": 78.0, "ret_1w": -1.4, "dd_from_peak": -2.5},
        "TLT": {"price": 86.0, "ret_1w": -0.8, "dd_from_peak": -8.0},
    }
    sectors = [
        {"symbol": "XLK", "label": "Technology", "ret_1w": -12.2, "dd_from_peak": -18.0, "role": "Epicenter / Forced Liquidation"},
        {"symbol": "XLP", "label": "Consumer Staples", "ret_1w": 1.4, "dd_from_peak": -1.2, "role": "Defensive Rotation (Green)"},
    ]
    vix = {"close": vix_close, "high": 40.03, "chg_5d_pct": 85.0}
    treasury = {"y2": 4.63, "y10": 4.92, "y30": 5.31, "spread_2s10s_bps": 29.0}
    credit = {"hyg_1w": -1.4, "tlt_1w": -0.8, "hyg_dd": -2.5, "hyg_vs_tlt_1w_pct": -0.6}
    diag = macro._diagnose_crash(bm, sectors, vix, treasury, credit)
    return {
        "benchmarks": bm,
        "sectors": sectors,
        "sector_map": {s["symbol"]: s for s in sectors},
        "vix": vix,
        "treasury": treasury,
        "credit": credit,
        "diagnosis": diag,
    }


def _make_bundle(
    underlying: str,
    *,
    sector: str = "Technology",
    sector_etf: str = "XLK",
    tradability: str = "online_24_7",
    is_etf: bool = False,
    is_leveraged: bool = False,
    crash_last_5: float = -0.15,
    news: list[dict] | None = None,
    mcap: float = 1_500e9,
    pe_trailing: float | None = 22.0,
    pe_forward: float | None = 17.5,
    net_cash: float = 50e9,
    gross_margin: float = 65.0,
    op_margin: float = 44.0,
    fcf_margin: float = 28.0,
    target_mean: float = 145.0,
    target_low: float = 115.0,
) -> dict:
    ohlc = _synth_ohlc(crash_last_5=crash_last_5)
    px = float(ohlc["c"][-1])
    tech = scoring.compute_technicals(ohlc)
    bt = scoring.backtest_dip_bounces(ohlc)
    return {
        "underlying": underlying,
        "xstock": f"{underlying}x",
        "pair": f"{underlying}x/USD" if tradability in ("online_24_7", "spot_market_hours") else "",
        "name": f"{underlying} Corp",
        "inst": {
            "underlying": underlying,
            "base": f"{underlying}x",
            "tradability": tradability,
            "is_etf": is_etf,
            "is_leveraged": is_leveraged,
            "is_pre_ipo": False,
            "cohorts": universe.classify_cohort(underlying, is_etf),
            "kraken_mid": px,
            "kraken_spread_pct": 0.12,
            "kraken_vol_24h_usd": 500_000.0,
        },
        "price_source": "nasdaq",
        "underlying_close": px,
        "weekend_basis_pct": 0.25,
        "_ohlc": ohlc,
        "_dates": [],
        "tech": tech,
        "_dip_bt": bt,
        "summary": {
            "name": f"{underlying} Corp",
            "sector": sector,
            "sector_etf": sector_etf,
            "market_cap": mcap,
            "pe_trailing": pe_trailing,
            "pe_forward": pe_forward,
        },
        "financials": {
            "latest_revenue": 100e9,
            "latest_net_income": 35e9,
            "latest_fcf": 28e9,
            "rev_growth_yoy_pct": 24.0,
            "gross_margin_pct": gross_margin,
            "op_margin_pct": op_margin,
            "fcf_margin_pct": fcf_margin,
            "net_cash": net_cash,
            "current_ratio": 2.1,
            "debt_to_equity": 0.3,
        },
        "analysts": {
            "targets": {
                "mean": target_mean,
                "low": target_low,
                "high": target_mean * 1.25,
                "buy": 30,
                "hold": 4,
                "sell": 1,
                "total": 35,
                "buy_pct": 86.0,
            },
            "peg": {"peg": 1.1, "pe_trailing": pe_trailing, "pe_forward": pe_forward},
            "earnings": {"beats_4q": 4, "misses_4q": 0, "avg_surprise_pct": 7.5},
        },
        "news": news or [],
        "errors": [],
    }


def test_ticker_normalization():
    assert universe.normalize_user_ticker("NVDAx/USD") == ("NVDA", "NVDAx")
    assert universe.normalize_user_ticker("nvda") == ("NVDA", None)
    assert universe.normalize_user_ticker("BRK.Bx") == ("BRK.B", "BRK.Bx")
    assert universe.normalize_user_ticker("brk-b") == ("BRK.B", None)
    assert universe.normalize_user_ticker("ANTx") == ("ANT", "ANTx")
    assert universe.normalize_user_ticker("MSFtx") == ("MSFT", "MSFTx")
    assert universe.underlying_to_nasdaq("BRK.B") == "BRK/B"
    assert "Hyperscaler" in universe.classify_cohort("MSFT", False)
    assert "Semiconductors" in universe.classify_cohort("TSM", False)
    assert "Leveraged ETF" in universe.classify_cohort("TQQQ", True)


def test_macro_crash_diagnosis_phases():
    m_crash = _sample_macro(vix_close=35.89, spy_1w=-8.6)
    diag = m_crash["diagnosis"]
    assert diag["severity_score"] >= 70
    assert "Capitulation" in diag["phase"]
    assert diag["cash_reserve_pct"] == 0.25
    assert diag["tranche_weights"] == [0.35, 0.35, 0.30]
    assert "valuation reset" in diag["credit_verdict"].lower()

    m_calm = _sample_macro(vix_close=16.0, spy_1w=0.5)
    m_calm["benchmarks"]["SPY"]["dd_from_peak"] = -1.5
    diag_calm = macro._diagnose_crash(
        m_calm["benchmarks"], m_calm["sectors"], m_calm["vix"], m_calm["treasury"], m_calm["credit"]
    )
    assert diag_calm["cash_reserve_pct"] == 0.05


def test_scoring_clean_compounder_vs_impaired_nvda_and_leveraged_etf():
    m = _sample_macro()
    pooled = {"n": 80, "win_5d": 0.55, "med_5d_pct": 1.5, "win_10d": 0.60, "med_10d_pct": 3.0, "win_20d": 0.65, "med_20d_pct": 5.2, "mae_20d_pct": -5.0}

    # Clean fortress compounder (MSFT) with P/E computed via fallback
    b_msft = _make_bundle("MSFT", pe_trailing=None, pe_forward=None)
    sc_msft = scoring.score_ticker(b_msft, m, pooled)
    assert sc_msft["tier"] == "strong_buy"
    assert sc_msft["score"] >= 72.0
    assert sc_msft["valuation_metrics"]["pe_trailing"] == round(1500e9 / 35e9, 1)

    # Structurally impaired NVDA with duplicate SEC/CEO headlines -> flags deduplicated, demoted & score capped < 68
    b_nvda = _make_bundle(
        "NVDA",
        news=[
            {"title": "Reuters: SEC probe investigates Nvidia accounting practices", "summary": "", "lex": -0.7},
            {"title": "Nvidia CEO resigns amid leadership crisis", "summary": "", "lex": -0.8},
        ],
    )
    sc_nvda = scoring.score_ticker(b_nvda, m, pooled)
    labels = [f["label"] for f in sc_nvda["catalysts"]["red_flags"]]
    assert labels.count("SEC / Accounting Probe") == 1
    assert labels.count("CEO Exit / Governance Crisis") == 1
    assert sc_nvda["catalysts"]["has_structural_impairment"] is True
    assert sc_nvda["tier"] == "speculative"
    assert sc_nvda["score"] <= 67.9
    assert sc_nvda["score"] < sc_msft["score"]

    # Leveraged ETF always avoided
    b_tqqq = _make_bundle("TQQQ", is_etf=True, is_leveraged=True)
    sc_tqqq = scoring.score_ticker(b_tqqq, m, pooled)
    assert sc_tqqq["tier"] == "avoid"


def test_scoring_short_history_new_listing_has_no_1w_return():
    # A freshly listed ticker with exactly 5 bars passes compute_technicals but has ret_1w=None
    # while dd_52w is still set; the narrative must not try to format the missing 1w return.
    m = _sample_macro()
    pooled = {"n": 80, "win_5d": 0.55, "med_5d_pct": 1.5, "win_10d": 0.60, "med_10d_pct": 3.0, "win_20d": 0.65, "med_20d_pct": 5.2, "mae_20d_pct": -5.0}
    b = _make_bundle("NEWCO")
    c = np.array([10.0, 9.5, 9.0, 8.5, 8.0])
    ohlc = {"c": c, "o": c, "h": c * 1.01, "l": c * 0.99, "v": np.full(5, 1e6)}
    b["_ohlc"] = ohlc
    b["tech"] = scoring.compute_technicals(ohlc)
    b["_dip_bt"] = {"n": 0}
    assert b["tech"]["ret_1w"] is None and b["tech"]["dd_52w"] <= -12
    sc = scoring.score_ticker(b, m, pooled)
    assert any("off 52-week peak" in p for p in sc["narrative"]["bull_points"])


def test_spot_plan_and_sector_capped_portfolio():
    m = _sample_macro(vix_close=35.89, spy_1w=-8.6)
    pooled = {"n": 50, "win_20d": 0.65, "med_20d_pct": 5.0}

    # Create 4 strong_buy stocks: 3 in Technology, 1 in Health Care, plus 1 not_on_kraken
    items = []
    for sym, sec, etf, trad in [
        ("MSFT", "Technology", "XLK", "online_24_7"),
        ("AVGO", "Technology", "XLK", "spot_market_hours"),
        ("TSM", "Technology", "XLK", "spot_market_hours"),
        ("LLY", "Health Care", "XLV", "spot_market_hours"),
        ("INTU", "Technology", "XLK", "not_on_kraken"),
    ]:
        b = _make_bundle(sym, sector=sec, sector_etf=etf, tradability=trad)
        sc = scoring.score_ticker(b, m, pooled)
        b.update(sc)
        plan = spot_plan.build_spot_plan(b, sc, m, spot_capital_eur=1000.0, spot_fee_pct=0.0026, eurusd=1.08)
        assert plan is not None
        assert len(plan["tranches"]) == 3
        assert sum(t["pct"] for t in plan["tranches"]) == 100
        assert plan["tranches"][0]["price"] > plan["tranches"][1]["price"] > plan["tranches"][2]["price"] > plan["invalidation"]
        assert plan["target"] > plan["avg_entry"]
        b["spot_plan"] = plan
        items.append(b)

    pf = spot_plan.build_spot_portfolio(items, m, spot_capital_eur=1000.0)
    # Cash reserve must be at least target 25% (€250) when VIX=35.89
    assert pf["cash_reserve_eur"] >= 249.0
    assert pf["deployed_eur"] <= 750.01
    # Sector cap: Technology <= 40% of deployable (€300)
    tech_alloc = sum(p["alloc_eur"] for p in pf["positions"] if p["sector"] == "Technology")
    assert tech_alloc <= 300.01
    # INTU (not_on_kraken) excluded
    assert all(p["underlying"] != "INTU" for p in pf["positions"])
    # Tranche 1 now + resting limits == deployed
    assert pytest.approx(pf["tranche1_now_eur"] + pf["resting_limits_eur"], abs=0.1) == pf["deployed_eur"]


def test_storage_crash_tables_and_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_crash.db")
    storage.init()

    sid = storage.create_crash_scan("core")
    storage.finish_crash_scan(sid, "done", {"scope": "core", "counts": {"strong_buy": 2}}, [{"underlying": "MSFT", "score": 84.1}])
    got = storage.get_crash_scan(sid)
    assert got is not None
    assert got["status"] == "done"
    assert got["results"][0]["underlying"] == "MSFT"
    assert len(storage.list_crash_scans()) == 1

    storage.save_research_cache("TSM:ai=0", {"underlying": "TSM", "score": 91.2})
    cached = storage.get_research_cache("TSM:ai=0", max_age_s=600)
    assert cached is not None and cached["score"] == 91.2
    assert storage.get_research_cache("TSM:ai=0", max_age_s=-1) is None

    s = update_settings(Settings(), {"spot_capital_eur": 2500, "spot_fee_pct": 0.0016, "crash_scan_scope": "all"}, persist=False)
    assert s.spot_capital_eur == 2500.0
    assert s.spot_fee_pct == 0.0016
    assert s.crash_scan_scope == "all"


def test_server_crash_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_api.db")
    storage.init()
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert 'data-view="crash"' in r_home.text
    assert 'id="crashView"' in r_home.text

    r_js = client.get("/static/crash.js")
    assert r_js.status_code == 200
    assert "initCrash" in r_js.text

    r_st = client.get("/api/crash/status")
    assert r_st.status_code == 200
    js = r_st.json()
    assert js["running"] is False
    assert "macro" in js["stage_order"]
    assert "spot_capital_eur" in js["settings"]

    r_lat = client.get("/api/crash/latest")
    assert r_lat.status_code == 200
    assert r_lat.json()["scan"] is None
