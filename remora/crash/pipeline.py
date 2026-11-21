"""Top-down Crash Dip-Buying Scanner pipeline & standalone ANY-ticker Research Engine."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from typing import Any, Callable

import numpy as np

from .. import storage
from ..config import Settings, keys
from ..llm.gemini import Gemini
from ..net import Fetcher, safe
from ..sources import kraken as kraken_fut
from ..sources import market as market_src
from . import ai as crash_ai
from . import equity_data, macro as macro_mod, scoring, spot_plan, universe

log = logging.getLogger("remora.crash")

CRASH_STAGES = [
    ("macro", "Top-down macro, VIX, yields & 11 sectors"),
    ("universe", "Kraken xStocks spot universe & live quotes"),
    ("prices", "1Y equity history & technical capitulation"),
    ("fundamentals", "4Y financials, analyst targets & crash news"),
    ("score", "6-pillar dip scoring & bounce backtests"),
    ("ai", "AI synthesis on top dip candidates"),
    ("portfolio", "3-tranche spot plans & diversified basket"),
]

TIER_ORDER = {"strong_buy": 0, "accumulate": 1, "speculative": 2, "defensive": 3, "avoid": 4}


class CrashCancelled(Exception):
    pass


def _build_chart_series(ohlc: dict[str, np.ndarray], dates: list[str], max_bars: int = 252) -> list[list]:
    """Serialize daily OHLCV + SMA20/50/200 for compact SVG candlestick rendering."""
    c, o, h, l, v, t = ohlc["c"], ohlc["o"], ohlc["h"], ohlc["l"], ohlc["v"], ohlc["t"]
    n = len(c)
    if n == 0:
        return []
    start = max(0, n - max_bars)
    out = []
    for i in range(start, n):
        s20 = round(float(np.mean(c[i - 19 : i + 1])), 2) if i >= 19 else None
        s50 = round(float(np.mean(c[i - 49 : i + 1])), 2) if i >= 49 else None
        s200 = round(float(np.mean(c[i - 199 : i + 1])), 2) if i >= 199 else None
        d_str = dates[i] if i < len(dates) else ""
        out.append([
            int(t[i]),
            round(float(o[i]), 3),
            round(float(h[i]), 3),
            round(float(l[i]), 3),
            round(float(c[i]), 3),
            int(v[i]),
            d_str,
            s20,
            s50,
            s200,
        ])
    return out


def _sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf and numpy scalars so FastAPI/Starlette strict JSON never fails."""
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if np.isfinite(v) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    return obj


def _public_record(b: dict, include_full_chart: bool = False) -> dict:
    """Strip private numpy arrays and produce clean JSON-serializable ticker record."""
    ohlc = b.get("_ohlc") or {}
    dates = b.get("_dates") or []
    chart_bars = _build_chart_series(ohlc, dates, max_bars=252 if include_full_chart else 130)
    return _sanitize_json({
        "underlying": b["underlying"],
        "xstock": b.get("xstock"),
        "pair": b.get("pair"),
        "name": b.get("name") or b["underlying"],
        "inst": b.get("inst") or {},
        "price_source": b.get("price_source"),
        "underlying_close": b.get("underlying_close"),
        "weekend_basis_pct": b.get("weekend_basis_pct"),
        "summary": b.get("summary") or {},
        "financials": b.get("financials") or {},
        "analysts": b.get("analysts") or {},
        "tech": b.get("tech") or {"ok": False},
        "score": b.get("score", 0.0),
        "rank": b.get("rank"),
        "pillars": b.get("pillars") or {},
        "tier": b.get("tier", "avoid"),
        "tier_reason": b.get("tier_reason", ""),
        "archetype": b.get("archetype", ""),
        "catalysts": b.get("catalysts") or {},
        "dip_backtest": b.get("dip_backtest") or {},
        "valuation_metrics": b.get("valuation_metrics") or {},
        "upcoming_earnings": b.get("upcoming_earnings"),
        "narrative": b.get("narrative") or {},
        "ai": b.get("ai"),
        "deep_web": b.get("deep_web"),
        "spot_plan": b.get("spot_plan"),
        "news": (b.get("news") or [])[: (15 if include_full_chart else 8)],
        "chart": chart_bars,
        "errors": b.get("errors") or [],
    })


class CrashScanner:
    def __init__(self, settings: Settings, emit: Callable[[dict], None], scope: str | None = None):
        self.s = settings
        self.scope = scope if scope in ("core", "all") else settings.crash_scan_scope
        self.emit = emit
        self.f = Fetcher()
        self.k = keys()
        self.scan_id = storage.create_crash_scan(self.scope)
        self.cancelled = False
        self.t0 = time.time()
        self.stage_state = {k: {"label": lbl, "done": 0, "total": 0, "status": "pending"} for k, lbl in CRASH_STAGES}
        self.notes: list[str] = []

    def _send(self, kind: str, **kw):
        self.emit({"type": kind, "scan_id": self.scan_id, "elapsed": round(time.time() - self.t0, 1), **kw})

    def stage(self, key: str, total: int = 0, status: str = "running"):
        st = self.stage_state[key]
        st.update(total=total, done=0 if status == "running" else st["done"], status=status)
        self._send("stage", stage=key, **st)

    def tick(self, key: str, msg: str | None = None):
        st = self.stage_state[key]
        st["done"] += 1
        if msg or st["done"] == st["total"] or st["done"] % 4 == 0:
            self._send("progress", stage=key, done=st["done"], total=st["total"], msg=msg)

    def note(self, msg: str, level: str = "info"):
        self.notes.append(msg)
        self._send("log", level=level, msg=msg)
        if self.cancelled:
            raise CrashCancelled()

    async def run(self) -> dict:
        try:
            res = await self._run()
            storage.finish_crash_scan(self.scan_id, "done", res["summary"], res["results"])
            self._send("done", summary=res["summary"])
            return res
        except CrashCancelled:
            storage.finish_crash_scan(self.scan_id, "cancelled", {}, [])
            self._send("error", msg="Crash scan cancelled")
            raise
        except Exception as exc:
            log.exception("crash scan failed")
            storage.finish_crash_scan(self.scan_id, "failed", {"error": str(exc)}, [])
            self._send("error", msg=f"Crash scan failed: {exc}", trace=traceback.format_exc()[-1500:])
            raise
        finally:
            await self.f.close()

    async def _run(self) -> dict:
        s = self.s

        # 1. Top-down Macro & Crash Regime
        self.stage("macro", 2)
        macro_data, eurusd = await asyncio.gather(
            macro_mod.analyze_macro(self.f),
            safe(kraken_fut.get_eurusd(self.f), 1.08, "eurusd"),
        )
        eurusd = eurusd or 1.08
        self.tick("macro", macro_data["diagnosis"]["headline"])
        self.tick("macro", f"Phase: {macro_data['diagnosis']['phase']} (Severity {macro_data['diagnosis']['severity_score']}/100)")
        self.stage("macro", 2, "done")
        if self.cancelled:
            raise CrashCancelled()

        # 2. Kraken Spot xStocks Universe
        self.stage("universe", 2)
        all_spot, convert_catalog = await universe.fetch_kraken_xstocks(self.f)
        self.tick("universe", f"{len(all_spot)} Kraken Spot xStocks pairs · {len(convert_catalog)} total Convert xStocks")
        selected = universe.select_scope(all_spot, self.scope)
        self.tick("universe", f"Selected {len(selected)} xStocks ({self.scope} scope)")
        self.stage("universe", 2, "done")
        if self.cancelled:
            raise CrashCancelled()

        # Fetch upcoming earnings calendar once for the whole batch
        underlyings_set = {i.underlying for i in selected if not i.is_etf and not i.is_pre_ipo}
        earnings_task = asyncio.create_task(safe(market_src.earnings(self.f, underlyings_set, days=21), {}, "crash earnings"))

        # 3 & 4. Per-ticker prices + fundamentals + analysts + news
        self.stage("prices", len(selected))
        self.stage("fundamentals", len(selected))
        sem = asyncio.Semaphore(4)
        bundles: list[dict] = []

        async def load_one(inst: universe.XStockInstrument):
            async with sem:
                if self.cancelled:
                    raise CrashCancelled()
                b = await equity_data.gather_ticker_bundle(self.f, inst, deep=False, fetch_news=True)
                self.tick("prices", f"{inst.underlying}: {len(b['_ohlc']['c'])} daily bars")
                self.tick("fundamentals", f"{inst.underlying}: {len(b['news'])} news · {b['summary'].get('sector') or ('ETF' if inst.is_etf else 'n/a')}")
                bundles.append(b)

        await asyncio.gather(*(load_one(i) for i in selected))
        self.stage("prices", len(selected), "done")
        self.stage("fundamentals", len(selected), "done")
        earnings_cal = await earnings_task

        # 5. Quantitative 6-Pillar Scoring & Empirical Dip-Bounce Backtest
        self.stage("score", len(bundles) * 2)
        spy_closes = macro_data.get("_spy_closes")
        raw_bts = []
        for b in bundles:
            b["tech"] = scoring.compute_technicals(b["_ohlc"], spy_closes)
            b["_dip_bt"] = scoring.backtest_dip_bounces(b["_ohlc"])
            raw_bts.append(b["_dip_bt"])
            self.tick("score")
        pooled_bt = scoring.pool_dip_backtests(raw_bts)

        for b in bundles:
            sc = scoring.score_ticker(b, macro_data, pooled_bt, earnings_cal=earnings_cal)
            b.update(sc)
            b["spot_plan"] = spot_plan.build_spot_plan(
                b, sc, macro_data, s.spot_capital_eur, s.spot_fee_pct, eurusd
            )
            self.tick("score")
        self.stage("score", len(bundles) * 2, "done")

        # Initial ranking
        bundles.sort(key=lambda x: (TIER_ORDER.get(x["tier"], 4), -x["score"]))

        # 6. Optional Gemini AI Synthesis on Top 10 Dip Candidates
        month = storage.month_usage()
        budget_left_usd = s.monthly_budget_eur * eurusd - month["cost_usd"]
        gem = Gemini(self.f, self.k.gemini, self.scan_id) if (s.llm_enabled and self.k.gemini and budget_left_usd > 0.25) else None
        if gem:
            top_ai = [b for b in bundles if b["tier"] in ("strong_buy", "accumulate", "speculative")][:10]
            self.stage("ai", len(top_ai))
            ai_sem = asyncio.Semaphore(5)

            async def run_ai(b):
                async with ai_sem:
                    if gem.spent_usd > budget_left_usd:
                        self.tick("ai")
                        return
                    try:
                        out = await crash_ai.synthesize_candidate(gem, s.gemini_model, s.gemini_thinking, b, macro_data)
                        if out:
                            b["ai"] = out
                            adj = float(np.clip(float(out.get("score_adjust") or 0.0), -12.0, 10.0))
                            b["score"] = round(float(np.clip(b["score"] + adj * 0.5, 0.0, 100.0)), 1)
                            # Blend AI narrative into display narrative while keeping quant fallback
                            b["narrative"]["headline"] = out.get("headline") or b["narrative"]["headline"]
                            b["narrative"]["thesis"] = out.get("thesis") or b["narrative"]["thesis"]
                            b["narrative"]["crash_cause"] = out.get("crash_cause")
                            b["narrative"]["entry_strategy"] = out.get("entry_strategy")
                            b["narrative"]["catalysts"] = out.get("catalysts") or []
                            if out.get("bull_points"):
                                b["narrative"]["bull_points"] = out["bull_points"]
                            if out.get("bear_points"):
                                b["narrative"]["bear_points"] = out["bear_points"]
                    except Exception as exc:  # noqa: BLE001
                        b["errors"].append(f"ai: {str(exc)[:120]}")
                    self.tick("ai", f"AI analyzed {b['underlying']}")

            await asyncio.gather(*(run_ai(b) for b in top_ai))
            self.stage("ai", len(top_ai), "done")
        else:
            self.stage("ai", 0, "skipped")
            if s.llm_enabled and not self.k.gemini:
                self.note("Running in Quant + Fundamental mode (no GEMINI_API_KEY set; all 6 pillars & financial statements active)")

        # 7. Final Ranking & Diversified Spot Portfolio
        self.stage("portfolio", 1)
        bundles.sort(key=lambda x: (TIER_ORDER.get(x["tier"], 4), -x["score"]))
        for idx, b in enumerate(bundles, 1):
            b["rank"] = idx

        portfolio = spot_plan.build_spot_portfolio(bundles, macro_data, s.spot_capital_eur)
        self.tick("portfolio", f"Built {len(portfolio['positions'])}-stock spot basket ({portfolio['deployed_eur']:.0f} € deployed, {portfolio['cash_reserve_eur']:.0f} € cash reserve)")
        self.stage("portfolio", 1, "done")

        # Clean macro object (remove private numpy array before JSON)
        macro_public = {k: v for k, v in macro_data.items() if not k.startswith("_")}
        counts = {
            "strong_buy": sum(1 for b in bundles if b["tier"] == "strong_buy"),
            "accumulate": sum(1 for b in bundles if b["tier"] == "accumulate"),
            "speculative": sum(1 for b in bundles if b["tier"] == "speculative"),
            "defensive": sum(1 for b in bundles if b["tier"] == "defensive"),
            "avoid": sum(1 for b in bundles if b["tier"] == "avoid"),
            "online_24_7": sum(1 for b in bundles if b["inst"].get("tradability") == "online_24_7"),
        }
        summary = {
            "scan_id": self.scan_id,
            "scope": self.scope,
            "finished_at": time.time(),
            "duration_s": round(time.time() - self.t0, 1),
            "eurusd": eurusd,
            "spot_capital_eur": s.spot_capital_eur,
            "spot_fee_pct": s.spot_fee_pct,
            "coverage": {
                "scanned": len(bundles),
                "kraken_spot_pairs": len(all_spot),
                "kraken_convert_catalog": len(convert_catalog),
                "with_price_history": sum(1 for b in bundles if (b.get("tech") or {}).get("ok")),
                "with_financials": sum(1 for b in bundles if bool(b.get("financials"))),
            },
            "counts": counts,
            "pooled_dip_backtest": pooled_bt,
            "macro": macro_public,
            "portfolio": portfolio,
            "ai": {
                "enabled": bool(gem),
                "model": s.gemini_model if gem else None,
                "calls": gem.calls if gem else 0,
                "cost_eur": round((gem.spent_usd / eurusd) if gem else 0.0, 4),
            },
            "notes": self.notes,
        }
        results = [_public_record(b, include_full_chart=False) for b in bundles]
        return {"summary": _sanitize_json(summary), "results": results}


_MACRO_MEM: tuple[float, dict] | None = None
_XSTOCKS_MEM: tuple[float, tuple[list[universe.XStockInstrument], dict[str, dict]]] | None = None
_EARN_MEM: tuple[float, dict[str, dict]] | None = None


async def _cached_xstocks(f: Fetcher) -> tuple[list[universe.XStockInstrument], dict[str, dict]]:
    global _XSTOCKS_MEM
    now = time.time()
    if _XSTOCKS_MEM and now - _XSTOCKS_MEM[0] < 120:
        return _XSTOCKS_MEM[1]
    res = await universe.fetch_kraken_xstocks(f)
    if res[0] or res[1]:
        _XSTOCKS_MEM = (now, res)
    return res


async def _cached_macro(f: Fetcher) -> dict:
    global _MACRO_MEM
    now = time.time()
    if _MACRO_MEM and now - _MACRO_MEM[0] < 600:
        return _MACRO_MEM[1]
    res = await macro_mod.analyze_macro(f)
    _MACRO_MEM = (now, res)
    return res


async def _cached_earnings_all(f: Fetcher, target_sym: str) -> dict:
    """Reuse 14-day Nasdaq earnings calendar across research queries (cached 1h)."""
    global _EARN_MEM
    now = time.time()
    if _EARN_MEM and now - _EARN_MEM[0] < 3600:
        return {target_sym: _EARN_MEM[1][target_sym]} if target_sym in _EARN_MEM[1] else {}
    # Fetch once for all tickers by passing a broad sentinel or calling Nasdaq directly
    from datetime import datetime, timedelta, timezone

    out: dict[str, dict] = {}
    today = datetime.now(timezone.utc).date()

    async def one_day(offset: int):
        d = (today + timedelta(days=offset)).isoformat()
        js = await safe(
            f.get_json(
                "https://api.nasdaq.com/api/calendar/earnings",
                params={"date": d},
                headers={"Accept": "application/json"},
                ttl=3600,
            ),
            {},
            f"earn {d}",
        )
        for r in ((js or {}).get("data") or {}).get("rows") or []:
            sym = (r.get("symbol") or "").upper()
            if sym and sym not in out:
                out[sym] = {"date": d, "days_away": offset, "time": r.get("time", "")}

    await asyncio.gather(*(one_day(k) for k in range(14)))
    if out:
        _EARN_MEM = (now, out)
    return {target_sym: out[target_sym]} if target_sym in out else {}


async def research_ticker(
    raw_ticker: str,
    settings: Settings,
    *,
    force_refresh: bool = False,
    run_ai_deep: bool = False,
) -> dict[str, Any]:
    """On-demand deep institutional research dossier for ANY stock, ETF, or Kraken xStock."""
    underlying, x_hint = universe.normalize_user_ticker(raw_ticker)
    if not underlying:
        raise ValueError("Empty ticker symbol")

    cache_key = f"{underlying}:ai={int(run_ai_deep)}"
    if not force_refresh and not run_ai_deep:
        cached = storage.get_research_cache(cache_key, max_age_s=900)
        if cached:
            cached["from_cache"] = True
            return cached

    f = Fetcher()
    try:
        latest = storage.get_crash_scan()
        pooled_bt = None
        eurusd = 1.08
        if latest and latest.get("summary") and (time.time() - (latest.get("finished_at") or 0) < 3600):
            pooled_bt = latest["summary"].get("pooled_dip_backtest")
            eurusd = latest["summary"].get("eurusd") or 1.08

        (all_spot, convert_catalog), macro_data = await asyncio.gather(
            _cached_xstocks(f),
            _cached_macro(f),
        )
        spy_closes = macro_data.get("_spy_closes")
        macro_public = {k: v for k, v in macro_data.items() if not k.startswith("_")}

        # Resolve Kraken xStock availability
        spot_by_u = {i.underlying: i for i in all_spot}
        if underlying in spot_by_u:
            inst = spot_by_u[underlying]
        elif underlying in convert_catalog:
            cat_e = convert_catalog[underlying]
            is_etf = underlying in universe.KNOWN_ETFS
            inst = universe.XStockInstrument(
                pair="",
                altname="",
                base=cat_e["base"],
                underlying=underlying,
                nasdaq_symbol=universe.underlying_to_nasdaq(underlying),
                status="convert_only",
                tradability="convert_only",
                is_etf=is_etf,
                is_leveraged=underlying in universe.LEVERAGED_ETFS,
                is_pre_ipo=underlying in universe.PRE_IPO_OR_FOREIGN,
                cohorts=universe.classify_cohort(underlying, is_etf),
            )
        else:
            is_etf = underlying in universe.KNOWN_ETFS
            inst = universe.XStockInstrument(
                pair="",
                altname="",
                base=x_hint or f"{underlying}x",
                underlying=underlying,
                nasdaq_symbol=universe.underlying_to_nasdaq(underlying),
                status="not_on_kraken",
                tradability="not_on_kraken",
                is_etf=is_etf,
                is_leveraged=underlying in universe.LEVERAGED_ETFS,
                is_pre_ipo=underlying in universe.PRE_IPO_OR_FOREIGN,
                cohorts=universe.classify_cohort(underlying, is_etf),
            )

        bundle, earn_cal = await asyncio.gather(
            equity_data.gather_ticker_bundle(f, inst, deep=True, fetch_news=True),
            _cached_earnings_all(f, underlying),
        )

        bundle["tech"] = scoring.compute_technicals(bundle["_ohlc"], spy_closes)
        bundle["_dip_bt"] = scoring.backtest_dip_bounces(bundle["_ohlc"])
        pooled_bt = pooled_bt or scoring.pool_dip_backtests([bundle["_dip_bt"]])
        sc = scoring.score_ticker(bundle, macro_public, pooled_bt, earnings_cal=earn_cal)
        bundle.update(sc)
        bundle["spot_plan"] = spot_plan.build_spot_plan(
            bundle, sc, macro_public, settings.spot_capital_eur, settings.spot_fee_pct, eurusd
        )

        # Optional on-demand Gemini + live Google Search deep dive
        if run_ai_deep:
            k = keys()
            if k.gemini:
                gem = Gemini(f, k.gemini, None)
                syn, web = await asyncio.gather(
                    safe(crash_ai.synthesize_candidate(gem, settings.gemini_model, settings.gemini_thinking, bundle, macro_public), None, "research ai"),
                    safe(crash_ai.deep_research_web(gem, settings.deep_model, bundle), None, "research web"),
                )
                if syn:
                    bundle["ai"] = syn
                if web:
                    bundle["deep_web"] = web

        out = _public_record(bundle, include_full_chart=True)
        out["macro_snapshot"] = {
            "diagnosis": macro_public.get("diagnosis"),
            "vix": macro_public.get("vix"),
            "treasury": macro_public.get("treasury"),
            "sector_etf": (macro_public.get("sector_map") or {}).get((bundle.get("summary") or {}).get("sector_etf") or ""),
            "spy": (macro_public.get("benchmarks") or {}).get("SPY"),
            "qqq": (macro_public.get("benchmarks") or {}).get("QQQ"),
        }
        out["fetched_at"] = time.time()
        out["from_cache"] = False
        storage.save_research_cache(cache_key, out)
        return out
    finally:
        await f.close()
