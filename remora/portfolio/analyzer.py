"""Two-speed Portfolio Manager analyzer: fast live Kraken Pro sync & 6-stage deep portfolio audit."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from .. import storage
from ..config import Settings, keys, kraken_credentials, kraken_credentials_status
from ..crash import macro as crash_macro
from ..crash import perp_scoring, scoring
from ..crash.perp_pipeline import _cached_perps, research_perp
from ..crash.pipeline import _build_chart_series, _cached_macro, _sanitize_json, research_ticker
from ..llm.gemini import Gemini
from ..net import Fetcher, safe
from ..sources import kraken as kraken_fut
from ..sources import kraken_account as ka
from ..sources import market as market_src
from . import health as pf_health

log = logging.getLogger("remora.portfolio")

PORTFOLIO_STAGES = [
    ("sync", "Kraken Pro live accounts & positions"),
    ("macro", "Macro regime, VIX & Crypto F&G"),
    ("analyze_spot", "Deep analysis on Spot holdings"),
    ("analyze_derivs", "Deep analysis on Derivatives positions"),
    ("health", "Health audit & Crash Dips replacements"),
    ("ai", "AI portfolio strategist review"),
]

PORTFOLIO_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_verdict": {"type": "string", "enum": ["healthy", "rebalance", "defensive", "urgent_action"]},
        "headline": {"type": "string", "description": "One-sentence executive diagnosis of the portfolio, max 120 chars."},
        "executive_summary": {"type": "string", "description": "3-5 concise sentences synthesizing spot holdings, leveraged positions, macro regime fit, and key vulnerabilities."},
        "top_actions": {"type": "array", "items": {"type": "string"}, "description": "3-5 concrete, prioritized actions referencing exact tickers, stops, or Crash Dips swaps."},
        "macro_risk_note": {"type": "string", "description": "1-2 sentences on how current VIX/yields/F&G affect this portfolio."},
    },
    "required": ["overall_verdict", "headline", "executive_summary", "top_actions", "macro_risk_note"],
}


class PortfolioCancelled(Exception):
    pass


def _spot_asset_to_perp_symbol(asset: str, insts: list[kraken_fut.Instrument]) -> str | None:
    u = asset.upper()
    if u == "BTC":
        u = "XBT"
    for inst in insts:
        if inst.base.upper() == u and inst.symbol.startswith("PF_"):
            return inst.symbol
    for inst in insts:
        if inst.base.upper() == u:
            return inst.symbol
    return None


async def _analyze_spot_crypto_only(
    f: Fetcher,
    pos: dict[str, Any],
    macro_data: dict[str, Any],
    cg_mkts: dict[str, Any],
    dl_map: dict[str, Any],
) -> dict[str, Any]:
    """Analyze a Spot crypto holding that has no Kraken perpetual contract using Spot OHLC + CoinGecko + DeFiLlama."""
    asset = pos["asset"].upper()
    pair = pos.get("pair") or f"{asset}USD"
    pair_clean = pair.replace("/", "")
    js = await safe(
        f.get_json(f"{ka.SPOT_BASE}/0/public/OHLC", params={"pair": pair_clean, "interval": 1440}, ttl=180),
        {},
        f"spot ohlc {pair_clean}",
    )
    res = (js or {}).get("result") or {}
    rows = next((v for k, v in res.items() if k != "last" and isinstance(v, list)), [])
    if rows:
        arr = np.array(
            [[float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[6])] for r in rows],
            dtype=float,
        )
        ohlc = {"t": arr[:, 0], "o": arr[:, 1], "h": arr[:, 2], "l": arr[:, 3], "c": arr[:, 4], "v": arr[:, 5]}
        dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%m/%d/%Y") for t in ohlc["t"]]
    else:
        ohlc = {k: np.array([], dtype=float) for k in ("t", "o", "h", "l", "c", "v")}
        dates = []

    tech = scoring.compute_technicals(ohlc)
    bt = scoring.backtest_dip_bounces(ohlc)
    cg = market_src.coingecko_for(cg_mkts, asset)
    dl = dl_map.get(asset)
    cat = perp_scoring.detect_perp_catalysts({"base": asset}, [], cg=cg, dl=dl)

    score = 52.0
    if tech.get("ok"):
        r1w = tech.get("ret_1w") or 0.0
        rsi = tech.get("rsi14") or 50.0
        dd = tech.get("dd_52w") or 0.0
        if dd <= -15.0 and rsi <= 38.0:
            score += 14.0
        elif rsi >= 70.0:
            score -= 8.0
        if r1w < -5.0 and dd > -50.0:
            score += 6.0
    if cg:
        rk = cg.get("rank") or 999
        if rk <= 15:
            score += 12.0
        elif rk <= 50:
            score += 6.0
        elif rk > 200:
            score -= 10.0
    score -= float(cat.get("long_penalty") or 0.0) * 0.5
    score += float(cat.get("long_bonus") or 0.0) * 0.5
    score = round(float(np.clip(score, 0.0, 100.0)), 1)

    tier = "strong_buy" if score >= 70 else "accumulate" if score >= 58 else "speculative" if score >= 45 else "avoid"
    name = (cg or {}).get("name") or asset
    return {
        "underlying": asset,
        "name": name,
        "score": score,
        "tier": tier,
        "tier_reason": f"Spot crypto evaluation via Kraken Spot OHLC and CoinGecko/DeFiLlama ({tier.replace('_', ' ')}).",
        "archetype": "Spot Crypto Asset",
        "tech": tech,
        "dip_backtest": bt,
        "cg": cg,
        "dl": dl,
        "catalysts": cat,
        "pillars": {
            "dislocation": round(float(np.clip(50.0 - (tech.get("dd_52w") or 0) * 0.6, 0, 100)), 1),
            "quality": 70.0 if (cg and (cg.get("rank") or 999) <= 25) else 50.0,
            "valuation": 55.0,
            "technical": round(float(np.clip(65.0 - ((tech.get("rsi14") or 50) - 40) * 0.6, 0, 100)), 1),
            "safety": round(float(np.clip(80.0 - float(cat.get("long_penalty") or 0), 0, 100)), 1),
            "execution": 75.0,
        },
        "narrative": {
            "headline": f"{name} ({asset}) Spot Crypto Assessment",
            "thesis": (
                f"{asset} trades at ${pos.get('price_usd') or '–'}"
                + (f" ({tech.get('dd_52w'):.1f}% off 52w peak, RSI-14 {tech.get('rsi14')})" if tech.get("ok") else "")
                + f". Score {score}/100."
            ),
            "bull_points": [f"CoinGecko Rank #{cg['rank']}" if (cg and cg.get("rank")) else "Spot ownership (no funding/liq drag)"],
            "bear_points": [rf["label"] for rf in cat.get("red_flags", [])[:3]] or ["Elevated crypto crash volatility"],
        },
        "chart": _build_chart_series(ohlc, dates, max_bars=180),
        "errors": [],
    }


def _extract_lookup(spot_data: dict | None, deriv_data: dict | None) -> dict[str, Any]:
    """Build lightweight symbol maps for cross-app integration (Crash Dips & Sunday Trades)."""
    spot_by_underlying: dict[str, dict] = {}
    spot_by_asset: dict[str, dict] = {}
    for p in (spot_data or {}).get("positions") or []:
        h = p.get("health") or {}
        compact = {
            "asset": p.get("asset"),
            "underlying": p.get("underlying"),
            "xstock": p.get("xstock"),
            "asset_type": p.get("asset_type"),
            "qty": p.get("qty"),
            "value_eur": p.get("value_eur"),
            "value_usd": p.get("value_usd"),
            "weight_pct": p.get("weight_pct"),
            "avg_entry_usd": p.get("avg_entry_usd"),
            "price_usd": p.get("price_usd"),
            "unrealized_pnl_eur": p.get("unrealized_pnl_eur"),
            "unrealized_pnl_pct": p.get("unrealized_pnl_pct"),
            "health_score": h.get("health_score"),
            "health_status": h.get("health_status"),
            "action": h.get("action"),
            "action_label": h.get("action_label"),
        }
        spot_by_asset[str(p.get("asset") or "").upper()] = compact
        if p.get("underlying"):
            spot_by_underlying[str(p["underlying"]).upper()] = compact

    deriv_by_symbol: dict[str, dict] = {}
    for p in (deriv_data or {}).get("positions") or []:
        h = p.get("health") or {}
        deriv_by_symbol[str(p.get("symbol") or "").upper()] = {
            "symbol": p.get("symbol"),
            "display": p.get("display"),
            "side": p.get("side"),
            "size": p.get("size"),
            "leverage": p.get("leverage"),
            "margin_mode": p.get("margin_mode"),
            "entry_price": p.get("entry_price"),
            "mark_price": p.get("mark_price"),
            "notional_eur": p.get("notional_eur"),
            "unrealized_pnl_eur": p.get("unrealized_pnl_eur"),
            "roe_pct": p.get("roe_pct"),
            "has_stop_loss": p.get("has_stop_loss"),
            "stop_loss_price": p.get("stop_loss_price"),
            "dist_to_liq_pct": p.get("dist_to_liq_pct"),
            "health_score": h.get("health_score"),
            "health_status": h.get("health_status"),
            "action": h.get("action"),
            "action_label": h.get("action_label"),
            "flip_opportunity": h.get("flip_opportunity"),
        }

    return {
        "spot_by_underlying": spot_by_underlying,
        "spot_by_asset": spot_by_asset,
        "deriv_by_symbol": deriv_by_symbol,
    }


def _enrich_portfolio(
    *,
    spot_data: dict[str, Any] | None,
    deriv_data: dict[str, Any] | None,
    macro_data: dict[str, Any] | None,
    spot_analyses: dict[str, dict[str, Any]],
    deriv_analyses: dict[str, dict[str, Any]],
    spot_scan: dict[str, Any] | None,
    perp_scan: dict[str, Any] | None,
    eurusd: float,
    ai_brief: dict[str, Any] | None = None,
    venue_errors: dict[str, str] | None = None,
    kind: str = "sync",
) -> dict[str, Any]:
    """Attach analyses, health scores, Crash Dips replacements, and combined KPIs."""
    spot_results = (spot_scan or {}).get("results") or []
    perp_results = (perp_scan or {}).get("results") or []
    macro_pub = {k: v for k, v in (macro_data or {}).items() if not k.startswith("_")}

    spot_pos = (spot_data or {}).get("positions") or []
    spot_sum = (spot_data or {}).get("summary") or {}
    deriv_pos = (deriv_data or {}).get("positions") or []
    deriv_acct = (deriv_data or {}).get("account") or {}

    # Compute sector weights across Spot positions
    sector_weights: dict[str, float] = {}
    for p in spot_pos:
        key = str(p.get("asset") or "").upper()
        an = spot_analyses.get(key) or spot_analyses.get(str(p.get("underlying") or "").upper())
        if an:
            sec = (an.get("summary") or {}).get("sector") or an.get("group") or "Other"
            sector_weights[sec] = sector_weights.get(sec, 0.0) + float(p.get("weight_pct") or 0.0)

    spot_ctx = {
        "cash_pct": spot_sum.get("cash_pct") or 0.0,
        "sector_weights": sector_weights,
    }

    held_underlyings = {
        str(p.get("underlying") or p.get("asset") or "").upper()
        for p in spot_pos
        if p.get("asset_type") not in ("fiat", "stablecoin")
    }
    open_perp_syms = {str(p.get("symbol") or "").upper() for p in deriv_pos}
    net_exp_eur = float(deriv_acct.get("net_exposure_eur") or 0.0)

    for p in spot_pos:
        asset_k = str(p.get("asset") or "").upper()
        under_k = str(p.get("underlying") or "").upper()
        an = spot_analyses.get(asset_k) or spot_analyses.get(under_k)
        p["analysis"] = an
        p["analysis_depth"] = "full" if an else "basic"
        # Fill price from Nasdaq/analysis if Kraken Spot Convert-only lacked a live ticker
        if p.get("price_usd") is None and an:
            px_fb = (an.get("tech") or {}).get("price") or an.get("underlying_close")
            if px_fb:
                p["price_usd"] = round(float(px_fb), 6)
                p["price_eur"] = round(float(px_fb) / eurusd, 6)
                p["value_usd"] = round(float(px_fb) * float(p.get("qty") or 0), 2)
                p["value_eur"] = round(p["value_usd"] / eurusd, 2)
        p["health"] = pf_health.evaluate_spot_position(p, an, macro_pub, spot_ctx)
        p["replacements"] = pf_health.find_spot_replacements(
            p, held_underlyings, spot_results, perp_results, sector_weights, limit=3
        )

    for p in deriv_pos:
        sym = str(p.get("symbol") or "").upper()
        an = deriv_analyses.get(sym)
        p["analysis"] = an
        p["analysis_depth"] = "full" if an else "basic"
        p["health"] = pf_health.evaluate_deriv_position(p, an, macro_pub, {})
        p["replacements"] = pf_health.find_deriv_replacements(
            p, open_perp_syms, perp_results, net_exp_eur, limit=3
        )

    audit = pf_health.summarize_portfolio_health(spot_data, deriv_data, macro_pub, spot_results, perp_results)

    spot_val_eur = float(spot_sum.get("total_value_eur") or 0.0) if (spot_data or {}).get("connected") else 0.0
    spot_val_usd = float(spot_sum.get("total_value_usd") or 0.0) if (spot_data or {}).get("connected") else 0.0
    deriv_eq_eur = float(deriv_acct.get("margin_equity_eur") or 0.0) if (deriv_data or {}).get("connected") else 0.0
    deriv_eq_usd = float(deriv_acct.get("margin_equity_usd") or 0.0) if (deriv_data or {}).get("connected") else 0.0

    spot_pnl_eur = float(spot_sum.get("unrealized_pnl_eur") or 0.0) if (spot_data or {}).get("connected") else 0.0
    deriv_pnl_eur = float(deriv_acct.get("unrealized_pnl_eur") or 0.0) if (deriv_data or {}).get("connected") else 0.0
    tot_val_eur = round(spot_val_eur + deriv_eq_eur, 2)
    tot_val_usd = round(spot_val_usd + deriv_eq_usd, 2)
    tot_pnl_eur = round(spot_pnl_eur + deriv_pnl_eur, 2)
    tot_cost_base = tot_val_eur - tot_pnl_eur
    tot_pnl_pct = round(tot_pnl_eur / tot_cost_base * 100.0, 2) if tot_cost_base > 1.0 else None

    now = time.time()
    combined = {
        "total_value_eur": tot_val_eur,
        "total_value_usd": tot_val_usd,
        "spot_value_eur": round(spot_val_eur, 2),
        "deriv_equity_eur": round(deriv_eq_eur, 2),
        "total_unrealized_pnl_eur": tot_pnl_eur,
        "total_unrealized_pnl_pct": tot_pnl_pct,
        "eurusd": round(eurusd, 5),
        "spot_connected": bool((spot_data or {}).get("connected")),
        "futures_connected": bool((deriv_data or {}).get("connected")),
        "overall_health_score": audit["overall_health_score"],
        "overall_health_status": audit["overall_health_status"],
        "spot_health_score": audit["spot_health_score"],
        "deriv_health_score": audit["deriv_health_score"],
        "synced_at": now,
        "analyzed_at": now if kind == "deep" else None,
        "kind": kind,
    }

    payload = {
        "connected": bool(combined["spot_connected"] or combined["futures_connected"]),
        "credentials": kraken_credentials_status(),
        "combined": combined,
        "spot": spot_data or {"connected": False, "summary": {}, "positions": [], "dust_positions": []},
        "derivatives": deriv_data or {"connected": False, "account": {}, "positions": []},
        "audit": audit,
        "macro": macro_pub,
        "ai_brief": ai_brief,
        "venue_errors": venue_errors or {},
        "crash_scans": {
            "spot_scan_id": (spot_scan or {}).get("id"),
            "spot_finished_at": (spot_scan or {}).get("finished_at"),
            "spot_count": len(spot_results),
            "perp_scan_id": (perp_scan or {}).get("id"),
            "perp_finished_at": (perp_scan or {}).get("finished_at"),
            "perp_count": len(perp_results),
        },
        "lookup": _extract_lookup(spot_data, deriv_data),
    }
    return _sanitize_json(payload)


def _seed_analyses_from_scans_and_cache(
    spot_data: dict | None,
    deriv_data: dict | None,
    spot_scan: dict | None,
    perp_scan: dict | None,
    prev_snap: dict | None,
    region: str,
) -> tuple[dict[str, dict], dict[str, dict], dict | None]:
    """Pull matching records from latest Crash Dips scans, research cache, and recent portfolio snapshots."""
    now = time.time()
    spot_by_u = {
        str(r.get("underlying") or "").upper(): r
        for r in ((spot_scan or {}).get("results") or [])
        if r.get("underlying")
    }
    perp_by_sym = {
        str(r.get("symbol") or "").upper(): r
        for r in ((perp_scan or {}).get("results") or [])
        if r.get("symbol")
    }
    perp_by_disp: dict[str, dict] = {}
    for r in (perp_scan or {}).get("results") or []:
        disp = str(r.get("display") or "").upper()
        if disp and disp not in perp_by_disp:
            perp_by_disp[disp] = r

    # Preserve recent deep analyses (< 2h) from previous snapshot across fast syncs
    prev_payload = (prev_snap or {}).get("payload") or {}
    prev_fresh = bool(prev_snap and (now - (prev_snap.get("created_at") or 0) < 7200))
    prev_spot_an: dict[str, dict] = {}
    prev_deriv_an: dict[str, dict] = {}
    if prev_fresh:
        for p in (prev_payload.get("spot") or {}).get("positions") or []:
            if p.get("analysis"):
                prev_spot_an[str(p.get("asset") or "").upper()] = p["analysis"]
        for p in (prev_payload.get("derivatives") or {}).get("positions") or []:
            if p.get("analysis"):
                prev_deriv_an[str(p.get("symbol") or "").upper()] = p["analysis"]

    spot_analyses: dict[str, dict] = {}
    for p in (spot_data or {}).get("positions") or []:
        if p.get("asset_type") in ("fiat", "stablecoin"):
            continue
        asset_k = str(p.get("asset") or "").upper()
        under_k = str(p.get("underlying") or "").upper()
        if p.get("asset_type") == "xstock":
            rec = (
                spot_by_u.get(under_k)
                or storage.get_research_cache(f"{under_k}:ai=1", max_age_s=3600)
                or storage.get_research_cache(f"{under_k}:ai=0", max_age_s=3600)
                or prev_spot_an.get(asset_k)
            )
            if rec:
                spot_analyses[asset_k] = rec
        else:
            rec = perp_by_disp.get(asset_k) or prev_spot_an.get(asset_k)
            if rec:
                spot_analyses[asset_k] = rec

    deriv_analyses: dict[str, dict] = {}
    for p in (deriv_data or {}).get("positions") or []:
        sym = str(p.get("symbol") or "").upper()
        rec = (
            perp_by_sym.get(sym)
            or storage.get_research_cache(f"PERP:{sym}:r={region}:ai=1", max_age_s=3600)
            or storage.get_research_cache(f"PERP:{sym}:r={region}:ai=0", max_age_s=3600)
            or prev_deriv_an.get(sym)
        )
        if rec:
            deriv_analyses[sym] = rec

    prev_ai = prev_payload.get("ai_brief") if prev_fresh else None
    return spot_analyses, deriv_analyses, prev_ai


async def sync_portfolio_fast(settings: Settings) -> dict[str, Any]:
    """Fast live sync: fetch Kraken Spot + Derivatives, enrich with cached/scan Crash Dips analyses, compute health."""
    creds = kraken_credentials()
    spot_ok = bool(creds["spot_key"] and creds["spot_secret"])
    fut_ok = bool(creds["futures_key"] and creds["futures_secret"])
    if not spot_ok and not fut_ok:
        return {
            "connected": False,
            "credentials": kraken_credentials_status(),
            "combined": {"spot_connected": False, "futures_connected": False, "total_value_eur": 0.0, "overall_health_score": 0.0},
            "spot": {"connected": False, "summary": {}, "positions": [], "dust_positions": []},
            "derivatives": {"connected": False, "account": {}, "positions": []},
            "audit": {"overall_health_score": 0.0, "alerts": [], "top_swaps": [], "idle_cash_ideas": []},
            "lookup": {"spot_by_underlying": {}, "spot_by_asset": {}, "deriv_by_symbol": {}},
        }

    f = Fetcher()
    try:
        eurusd = await safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") or 1.08
        venue_errors: dict[str, str] = {}

        async def load_spot():
            if not spot_ok:
                return None
            try:
                return await ka.fetch_spot_portfolio(f, creds["spot_key"], creds["spot_secret"], eurusd=eurusd)
            except ka.KrakenAuthError as exc:
                venue_errors["spot"] = str(exc)
                return None
            except Exception as exc:  # noqa: BLE001
                venue_errors["spot"] = f"Spot sync error: {exc}"
                return None

        async def load_deriv():
            if not fut_ok:
                return None
            try:
                return await ka.fetch_derivatives_portfolio(
                    f, creds["futures_key"], creds["futures_secret"], region=settings.region, eurusd=eurusd
                )
            except ka.KrakenAuthError as exc:
                venue_errors["derivatives"] = str(exc)
                return None
            except Exception as exc:  # noqa: BLE001
                venue_errors["derivatives"] = f"Derivatives sync error: {exc}"
                return None

        spot_data, deriv_data = await asyncio.gather(load_spot(), load_deriv())
        spot_scan = storage.get_crash_scan(mode="spot")
        perp_scan = storage.get_crash_scan(mode="perps")
        prev_snap = storage.get_latest_portfolio_snapshot()

        macro_data = (perp_scan or {}).get("summary", {}).get("macro") or (spot_scan or {}).get("summary", {}).get("macro")
        if not macro_data:
            macro_data = await safe(crash_macro.analyze_perp_macro(f), {}, "pf macro")

        spot_an, deriv_an, prev_ai = _seed_analyses_from_scans_and_cache(
            spot_data, deriv_data, spot_scan, perp_scan, prev_snap, settings.region
        )
        # Preserve previous analyzed_at timestamp if available
        payload = _enrich_portfolio(
            spot_data=spot_data,
            deriv_data=deriv_data,
            macro_data=macro_data,
            spot_analyses=spot_an,
            deriv_analyses=deriv_an,
            spot_scan=spot_scan,
            perp_scan=perp_scan,
            eurusd=eurusd,
            ai_brief=prev_ai,
            venue_errors=venue_errors,
            kind="sync",
        )
        prev_an_ts = ((prev_snap or {}).get("summary") or {}).get("analyzed_at")
        if prev_an_ts:
            payload["combined"]["analyzed_at"] = prev_an_ts

        if payload["connected"]:
            storage.save_portfolio_snapshot("sync", payload["combined"], payload)
        return payload
    finally:
        await f.close()


class PortfolioAnalyzer:
    """6-stage streamed deep analysis across user's live Kraken Spot + Derivatives portfolio."""

    def __init__(self, settings: Settings, emit: Callable[[dict], None]):
        self.s = settings
        self.emit = emit
        self.f = Fetcher()
        self.k = keys()
        self.cancelled = False
        self.t0 = time.time()
        self.scan_id = int(self.t0 * 1000)
        self.stage_state = {
            k: {"label": lbl, "done": 0, "total": 0, "status": "pending"}
            for k, lbl in PORTFOLIO_STAGES
        }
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
        self._send("progress", stage=key, done=st["done"], total=st["total"], msg=msg)

    def note(self, msg: str, level: str = "info"):
        self.notes.append(msg)
        self._send("log", level=level, msg=msg)
        if self.cancelled:
            raise PortfolioCancelled()

    async def run(self) -> dict[str, Any]:
        try:
            res = await self._run()
            self._send("done", summary=res.get("combined"))
            return res
        except PortfolioCancelled:
            self._send("error", msg="Portfolio analysis cancelled")
            raise
        except Exception as exc:
            log.exception("portfolio analysis failed")
            self._send("error", msg=f"Portfolio analysis failed: {exc}", trace=traceback.format_exc()[-1500:])
            raise
        finally:
            await self.f.close()

    async def _run(self) -> dict[str, Any]:
        s = self.s
        creds = kraken_credentials()
        spot_ok = bool(creds["spot_key"] and creds["spot_secret"])
        fut_ok = bool(creds["futures_key"] and creds["futures_secret"])
        if not spot_ok and not fut_ok:
            raise RuntimeError("No Kraken Pro read-only API keys configured.")

        # 1. Live Kraken Pro sync
        self.stage("sync", 2)
        eurusd = await safe(kraken_fut.get_eurusd(self.f), 1.08, "eurusd") or 1.08
        venue_errors: dict[str, str] = {}

        async def load_spot():
            if not spot_ok:
                return None
            try:
                return await ka.fetch_spot_portfolio(self.f, creds["spot_key"], creds["spot_secret"], eurusd=eurusd)
            except Exception as exc:  # noqa: BLE001
                venue_errors["spot"] = str(exc)
                return None

        async def load_deriv():
            if not fut_ok:
                return None
            try:
                return await ka.fetch_derivatives_portfolio(
                    self.f, creds["futures_key"], creds["futures_secret"], region=s.region, eurusd=eurusd
                )
            except Exception as exc:  # noqa: BLE001
                venue_errors["derivatives"] = str(exc)
                return None

        spot_data, deriv_data = await asyncio.gather(load_spot(), load_deriv())
        self.tick("sync", f"Synced Spot ({len((spot_data or {}).get('positions') or [])} assets) & Derivatives ({len((deriv_data or {}).get('positions') or [])} positions)")
        self.tick("sync")
        self.stage("sync", 2, "done")
        if self.cancelled:
            raise PortfolioCancelled()

        # 2. Macro + Latest Crash Dips Scans
        self.stage("macro", 2)
        spot_scan = storage.get_crash_scan(mode="spot")
        perp_scan = storage.get_crash_scan(mode="perps")
        macro_data, perp_insts = await asyncio.gather(
            crash_macro.analyze_perp_macro(self.f),
            safe(_cached_perps(self.f, s.region), [], "cached perps"),
        )
        self.tick("macro", macro_data["diagnosis"]["headline"])
        self.tick("macro", (macro_data.get("perp_regime") or {}).get("label", ""))
        self.stage("macro", 2, "done")
        if self.cancelled:
            raise PortfolioCancelled()

        # Index fresh (< 30m) Crash Dips scan hits
        now = time.time()
        spot_scan_fresh = bool(spot_scan and now - (spot_scan.get("finished_at") or 0) < 1800)
        perp_scan_fresh = bool(perp_scan and now - (perp_scan.get("finished_at") or 0) < 1800)
        spot_by_u = {str(r.get("underlying") or "").upper(): r for r in ((spot_scan or {}).get("results") or [])}
        perp_by_sym = {str(r.get("symbol") or "").upper(): r for r in ((perp_scan or {}).get("results") or [])}

        # 3. Deep Analysis on Spot Holdings
        spot_invested = [
            p for p in ((spot_data or {}).get("positions") or [])
            if p.get("asset_type") not in ("fiat", "stablecoin")
        ]
        spot_analyses: dict[str, dict] = {}
        if spot_invested:
            self.stage("analyze_spot", len(spot_invested))
            need_cg_dl = any(p.get("asset_type") != "xstock" for p in spot_invested)
            cg_mkts, dl_map = (
                await asyncio.gather(
                    safe(market_src.coingecko_markets(self.f, pages=2), {}, "pf cg"),
                    safe(market_src.defillama(self.f), {}, "pf dl"),
                )
                if need_cg_dl
                else ({}, {})
            )
            sem_s = asyncio.Semaphore(3)

            async def analyze_one_spot(p: dict):
                async with sem_s:
                    if self.cancelled:
                        raise PortfolioCancelled()
                    asset_k = str(p.get("asset") or "").upper()
                    under_k = str(p.get("underlying") or "").upper()
                    try:
                        if p.get("asset_type") == "xstock":
                            if spot_scan_fresh and under_k in spot_by_u:
                                spot_analyses[asset_k] = spot_by_u[under_k]
                            else:
                                spot_analyses[asset_k] = await research_ticker(under_k, s, force_refresh=False)
                        else:
                            perp_sym = _spot_asset_to_perp_symbol(asset_k, perp_insts or [])
                            if perp_sym and perp_scan_fresh and perp_sym in perp_by_sym:
                                spot_analyses[asset_k] = perp_by_sym[perp_sym]
                            elif perp_sym:
                                spot_analyses[asset_k] = await research_perp(perp_sym, s, force_refresh=False)
                            else:
                                spot_analyses[asset_k] = await _analyze_spot_crypto_only(
                                    self.f, p, macro_data, cg_mkts, dl_map
                                )
                    except Exception as exc:  # noqa: BLE001
                        log.warning("spot analysis failed for %s: %s", asset_k, exc)
                    self.tick("analyze_spot", f"Analyzed Spot {p['display']}")

            await asyncio.gather(*(analyze_one_spot(p) for p in spot_invested))
            self.stage("analyze_spot", len(spot_invested), "done")
        else:
            self.stage("analyze_spot", 0, "skipped")

        if self.cancelled:
            raise PortfolioCancelled()

        # 4. Deep Analysis on Derivatives Open Positions
        deriv_pos = (deriv_data or {}).get("positions") or []
        deriv_analyses: dict[str, dict] = {}
        if deriv_pos:
            self.stage("analyze_derivs", len(deriv_pos))
            sem_d = asyncio.Semaphore(3)

            async def analyze_one_deriv(p: dict):
                async with sem_d:
                    if self.cancelled:
                        raise PortfolioCancelled()
                    sym = str(p.get("symbol") or "").upper()
                    try:
                        if perp_scan_fresh and sym in perp_by_sym:
                            deriv_analyses[sym] = perp_by_sym[sym]
                        else:
                            deriv_analyses[sym] = await research_perp(sym, s, force_refresh=False)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("deriv analysis failed for %s: %s", sym, exc)
                    self.tick("analyze_derivs", f"Analyzed Perp {p['display']} ({p['side'].upper()})")

            await asyncio.gather(*(analyze_one_deriv(p) for p in deriv_pos))
            self.stage("analyze_derivs", len(deriv_pos), "done")
        else:
            self.stage("analyze_derivs", 0, "skipped")

        if self.cancelled:
            raise PortfolioCancelled()

        # 5. Health Audit & Crash Dips Replacements
        self.stage("health", 1)
        payload = _enrich_portfolio(
            spot_data=spot_data,
            deriv_data=deriv_data,
            macro_data=macro_data,
            spot_analyses=spot_analyses,
            deriv_analyses=deriv_analyses,
            spot_scan=spot_scan,
            perp_scan=perp_scan,
            eurusd=eurusd,
            venue_errors=venue_errors,
            kind="deep",
        )
        self.tick("health", f"Portfolio health {payload['combined']['overall_health_score']}/100 · {len(payload['audit']['top_swaps'])} replacement swap(s)")
        self.stage("health", 1, "done")

        # 6. Optional Gemini AI Portfolio Strategist Review
        month = storage.month_usage()
        budget_left_usd = s.monthly_budget_eur * eurusd - month["cost_usd"]
        gem = Gemini(self.f, self.k.gemini, None) if (s.llm_enabled and self.k.gemini and budget_left_usd > 0.25) else None
        if gem and (spot_invested or deriv_pos):
            self.stage("ai", 1)
            try:
                ai_out = await _generate_portfolio_ai_brief(gem, s.gemini_model, payload)
                if ai_out:
                    payload["ai_brief"] = ai_out
            except Exception as exc:  # noqa: BLE001
                self.note(f"AI briefing skipped: {str(exc)[:100]}", "warn")
            self.tick("ai", "AI portfolio strategist briefing ready")
            self.stage("ai", 1, "done")
        else:
            self.stage("ai", 0, "skipped")

        storage.save_portfolio_snapshot("deep", payload["combined"], payload)
        return _sanitize_json(payload)


async def _generate_portfolio_ai_brief(gem: Gemini, model: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    comb = payload["combined"]
    audit = payload["audit"]
    diag = (payload.get("macro") or {}).get("diagnosis") or {}
    lines = [
        f"PORTFOLIO SUMMARY: Total {comb['total_value_eur']} EUR (Spot {comb['spot_value_eur']} EUR, Derivs {comb['deriv_equity_eur']} EUR) | P&L {comb['total_unrealized_pnl_eur']:+.2f} EUR | Health {comb['overall_health_score']}/100",
        f"MACRO: {diag.get('phase')} | {diag.get('headline')}",
        "SPOT HOLDINGS:",
    ]
    for p in (payload.get("spot") or {}).get("positions") or []:
        h = p.get("health") or {}
        an = p.get("analysis") or {}
        lines.append(
            f"  - {p['display']} ({p['asset_type']}): {p['value_eur']}€ ({p['weight_pct']}%), P&L {p.get('unrealized_pnl_pct')}%, CrashScore {an.get('score')}, Health {h.get('health_score')}/100, Action={h.get('action_label')}"
        )
    lines.append("OPEN DERIVATIVES:")
    for p in (payload.get("derivatives") or {}).get("positions") or []:
        h = p.get("health") or {}
        lines.append(
            f"  - {p['display']} {p['side'].upper()} {p['leverage']}x: Notional {p['notional_eur']}€, ROE {p['roe_pct']}%, Stop={p.get('has_stop_loss')}, LiqDist={p.get('dist_to_liq_pct')}%, Health {h.get('health_score')}/100, Action={h.get('action_label')}"
        )
    if audit.get("top_swaps"):
        lines.append("TOP CRASH DIPS SWAPS:")
        for sw in audit["top_swaps"][:3]:
            rep = sw["replacement"]
            lines.append(f"  - Replace {sw['current_display']} ({sw['current_action']}) -> {rep.get('underlying') or rep.get('display')} (Score {rep['score']})")
    prompt = "\n".join(lines)
    system = (
        "You are a senior portfolio risk manager reviewing a Kraken Pro Spot + Derivatives portfolio "
        "during a high-volatility market regime. Be concise, concrete, and strictly grounded in the numbers provided."
    )
    out, _ = await gem.generate(model, prompt, system=system, schema=PORTFOLIO_AI_SCHEMA, thinking="low", max_output=1200)
    return out if isinstance(out, dict) else None
