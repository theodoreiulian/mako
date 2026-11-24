"""Two-speed Portfolio Manager analyzer: fast live Kraken Futures sync & 5-stage deep account audit."""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from typing import Any, Callable

from .. import storage
from ..config import Settings, keys, kraken_credentials, kraken_credentials_status
from ..crash import macro as crash_macro
from ..crash.perp_pipeline import research_perp
from ..crash.util import sanitize_json
from ..llm.gemini import Gemini
from ..net import Fetcher, safe
from ..sources import kraken as kraken_fut
from ..sources import kraken_account as ka
from . import health as pf_health

log = logging.getLogger("remora.portfolio")

PORTFOLIO_STAGES = [
    ("sync", "Kraken Futures account & positions"),
    ("macro", "Macro regime, VIX & Crypto F&G"),
    ("analyze_derivs", "Deep analysis on open perps"),
    ("health", "Health audit & Perpetuals-scan replacements"),
    ("ai", "AI portfolio strategist review"),
]

PORTFOLIO_AI_SCHEMA = {
    "type": "object",
    "properties": {
        "overall_verdict": {"type": "string", "enum": ["healthy", "rebalance", "defensive", "urgent_action"]},
        "headline": {"type": "string", "description": "One-sentence executive diagnosis of the portfolio, max 120 chars."},
        "executive_summary": {"type": "string", "description": "3-5 concise sentences synthesizing the open perp positions, margin use, macro regime fit, and key vulnerabilities."},
        "top_actions": {"type": "array", "items": {"type": "string"}, "description": "3-5 concrete, prioritized actions referencing exact contracts, stops, or Perpetuals-scan swaps."},
        "macro_risk_note": {"type": "string", "description": "1-2 sentences on how current VIX/yields/F&G affect this portfolio."},
    },
    "required": ["overall_verdict", "headline", "executive_summary", "top_actions", "macro_risk_note"],
}


class PortfolioCancelled(Exception):
    pass


def _empty_payload() -> dict[str, Any]:
    return {
        "connected": False,
        "credentials": kraken_credentials_status(),
        "combined": {"futures_connected": False, "total_value_eur": 0.0, "overall_health_score": 0.0},
        "derivatives": {"connected": False, "account": {}, "positions": []},
        "audit": {"overall_health_score": 0.0, "alerts": [], "top_swaps": []},
        "lookup": {"deriv_by_symbol": {}},
    }


def _extract_lookup(deriv_data: dict | None) -> dict[str, Any]:
    """Build a lightweight symbol map for cross-app integration (Perpetuals scan & Sunday trades)."""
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
    return {"deriv_by_symbol": deriv_by_symbol}


def _enrich_portfolio(
    *,
    deriv_data: dict[str, Any] | None,
    macro_data: dict[str, Any] | None,
    deriv_analyses: dict[str, dict[str, Any]],
    perp_scan: dict[str, Any] | None,
    eurusd: float,
    ai_brief: dict[str, Any] | None = None,
    venue_errors: dict[str, str] | None = None,
    kind: str = "sync",
) -> dict[str, Any]:
    """Attach analyses, health scores, Perpetuals-scan replacements, and account KPIs."""
    perp_results = (perp_scan or {}).get("results") or []
    macro_pub = {k: v for k, v in (macro_data or {}).items() if not k.startswith("_")}

    connected = bool((deriv_data or {}).get("connected"))
    deriv_pos = (deriv_data or {}).get("positions") or []
    deriv_acct = (deriv_data or {}).get("account") or {}
    open_perp_syms = {str(p.get("symbol") or "").upper() for p in deriv_pos}
    net_exp_eur = float(deriv_acct.get("net_exposure_eur") or 0.0)

    for p in deriv_pos:
        sym = str(p.get("symbol") or "").upper()
        an = deriv_analyses.get(sym)
        p["analysis"] = an
        p["analysis_depth"] = "full" if an else "basic"
        p["health"] = pf_health.evaluate_deriv_position(p, an, macro_pub, {})
        p["replacements"] = pf_health.find_deriv_replacements(
            p, open_perp_syms, perp_results, net_exp_eur, limit=3
        )

    audit = pf_health.summarize_portfolio_health(deriv_data, macro_pub, perp_results)

    eq_eur = float(deriv_acct.get("margin_equity_eur") or 0.0) if connected else 0.0
    eq_usd = float(deriv_acct.get("margin_equity_usd") or 0.0) if connected else 0.0
    pnl_eur = float(deriv_acct.get("unrealized_pnl_eur") or 0.0) if connected else 0.0
    cost_base = eq_eur - pnl_eur
    pnl_pct = round(pnl_eur / cost_base * 100.0, 2) if cost_base > 1.0 else None

    now = time.time()
    combined = {
        "total_value_eur": round(eq_eur, 2),
        "total_value_usd": round(eq_usd, 2),
        "deriv_equity_eur": round(eq_eur, 2),
        "total_unrealized_pnl_eur": round(pnl_eur, 2),
        "total_unrealized_pnl_pct": pnl_pct,
        "eurusd": round(eurusd, 5),
        "futures_connected": connected,
        "overall_health_score": audit["overall_health_score"],
        "overall_health_status": audit["overall_health_status"],
        "deriv_health_score": audit["deriv_health_score"],
        "synced_at": now,
        "analyzed_at": now if kind == "deep" else None,
        "kind": kind,
    }

    payload = {
        "connected": connected,
        "credentials": kraken_credentials_status(),
        "combined": combined,
        "derivatives": deriv_data or {"connected": False, "account": {}, "positions": []},
        "audit": audit,
        "macro": macro_pub,
        "ai_brief": ai_brief,
        "venue_errors": venue_errors or {},
        "crash_scans": {
            "perp_scan_id": (perp_scan or {}).get("id"),
            "perp_finished_at": (perp_scan or {}).get("finished_at"),
            "perp_count": len(perp_results),
        },
        "lookup": _extract_lookup(deriv_data),
    }
    return sanitize_json(payload)


def _seed_analyses_from_scans_and_cache(
    deriv_data: dict | None,
    perp_scan: dict | None,
    prev_snap: dict | None,
    region: str,
) -> tuple[dict[str, dict], dict | None]:
    """Pull matching records from the latest Perpetuals scan, research cache, and recent portfolio snapshots."""
    now = time.time()
    perp_by_sym = {
        str(r.get("symbol") or "").upper(): r
        for r in ((perp_scan or {}).get("results") or [])
        if r.get("symbol")
    }

    # Preserve recent deep analyses (< 2h) from previous snapshot across fast syncs
    prev_payload = (prev_snap or {}).get("payload") or {}
    prev_fresh = bool(prev_snap and (now - (prev_snap.get("created_at") or 0) < 7200))
    prev_deriv_an: dict[str, dict] = {}
    if prev_fresh:
        for p in (prev_payload.get("derivatives") or {}).get("positions") or []:
            if p.get("analysis"):
                prev_deriv_an[str(p.get("symbol") or "").upper()] = p["analysis"]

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
    return deriv_analyses, prev_ai


async def sync_portfolio_fast(settings: Settings) -> dict[str, Any]:
    """Fast live sync: fetch the Kraken Futures account, enrich with cached/scan analyses, compute health."""
    creds = kraken_credentials()
    if not (creds["futures_key"] and creds["futures_secret"]):
        return _empty_payload()

    f = Fetcher()
    try:
        eurusd = await safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") or 1.08
        venue_errors: dict[str, str] = {}
        try:
            deriv_data = await ka.fetch_derivatives_portfolio(
                f, creds["futures_key"], creds["futures_secret"], region=settings.region, eurusd=eurusd
            )
        except ka.KrakenAuthError as exc:
            venue_errors["derivatives"] = str(exc)
            deriv_data = None
        except Exception as exc:  # noqa: BLE001
            venue_errors["derivatives"] = f"Derivatives sync error: {exc}"
            deriv_data = None

        perp_scan = storage.get_crash_scan(mode="perps")
        prev_snap = storage.get_latest_portfolio_snapshot()

        macro_data = (perp_scan or {}).get("summary", {}).get("macro")
        if not macro_data:
            macro_data = await safe(crash_macro.analyze_perp_macro(f), {}, "pf macro")

        deriv_an, prev_ai = _seed_analyses_from_scans_and_cache(deriv_data, perp_scan, prev_snap, settings.region)
        payload = _enrich_portfolio(
            deriv_data=deriv_data,
            macro_data=macro_data,
            deriv_analyses=deriv_an,
            perp_scan=perp_scan,
            eurusd=eurusd,
            ai_brief=prev_ai,
            venue_errors=venue_errors,
            kind="sync",
        )
        # Preserve previous analyzed_at timestamp if available
        prev_an_ts = ((prev_snap or {}).get("summary") or {}).get("analyzed_at")
        if prev_an_ts:
            payload["combined"]["analyzed_at"] = prev_an_ts

        if payload["connected"]:
            storage.save_portfolio_snapshot("sync", payload["combined"], payload)
        return payload
    finally:
        await f.close()


class PortfolioAnalyzer:
    """5-stage streamed deep analysis of the user's live Kraken Futures account."""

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
        if not (creds["futures_key"] and creds["futures_secret"]):
            raise RuntimeError("No Kraken Futures API key configured.")

        # 1. Live Kraken Futures sync
        self.stage("sync", 1)
        eurusd = await safe(kraken_fut.get_eurusd(self.f), 1.08, "eurusd") or 1.08
        venue_errors: dict[str, str] = {}
        try:
            deriv_data = await ka.fetch_derivatives_portfolio(
                self.f, creds["futures_key"], creds["futures_secret"], region=s.region, eurusd=eurusd
            )
        except Exception as exc:  # noqa: BLE001
            venue_errors["derivatives"] = str(exc)
            deriv_data = None
        self.tick("sync", f"Synced Kraken Futures ({len((deriv_data or {}).get('positions') or [])} positions)")
        self.stage("sync", 1, "done")
        if self.cancelled:
            raise PortfolioCancelled()

        # 2. Macro + latest Perpetuals scan
        self.stage("macro", 2)
        perp_scan = storage.get_crash_scan(mode="perps")
        macro_data = await crash_macro.analyze_perp_macro(self.f)
        self.tick("macro", macro_data["diagnosis"]["headline"])
        self.tick("macro", (macro_data.get("perp_regime") or {}).get("label", ""))
        self.stage("macro", 2, "done")
        if self.cancelled:
            raise PortfolioCancelled()

        # Reuse fresh (< 30m) scan records instead of re-researching
        perp_scan_fresh = bool(perp_scan and time.time() - (perp_scan.get("finished_at") or 0) < 1800)
        perp_by_sym = {str(r.get("symbol") or "").upper(): r for r in ((perp_scan or {}).get("results") or [])}

        # 3. Deep analysis on open perps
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

        # 4. Health audit & replacements
        self.stage("health", 1)
        payload = _enrich_portfolio(
            deriv_data=deriv_data,
            macro_data=macro_data,
            deriv_analyses=deriv_analyses,
            perp_scan=perp_scan,
            eurusd=eurusd,
            venue_errors=venue_errors,
            kind="deep",
        )
        self.tick("health", f"Portfolio health {payload['combined']['overall_health_score']}/100 · {len(payload['audit']['top_swaps'])} replacement swap(s)")
        self.stage("health", 1, "done")

        # 5. Optional Gemini AI portfolio strategist review
        month = storage.month_usage()
        budget_left_usd = s.monthly_budget_eur * eurusd - month["cost_usd"]
        gem = Gemini(self.f, self.k.gemini, None) if (s.llm_enabled and self.k.gemini and budget_left_usd > 0.25) else None
        if gem and deriv_pos:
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
        return sanitize_json(payload)


async def _generate_portfolio_ai_brief(gem: Gemini, model: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    comb = payload["combined"]
    audit = payload["audit"]
    diag = (payload.get("macro") or {}).get("diagnosis") or {}
    lines = [
        f"ACCOUNT SUMMARY: Kraken Futures equity {comb['deriv_equity_eur']} EUR | P&L {comb['total_unrealized_pnl_eur']:+.2f} EUR | Health {comb['overall_health_score']}/100",
        f"MACRO: {diag.get('phase')} | {diag.get('headline')}",
        "OPEN PERPETUALS:",
    ]
    for p in (payload.get("derivatives") or {}).get("positions") or []:
        h = p.get("health") or {}
        lines.append(
            f"  - {p['display']} {p['side'].upper()} {p['leverage']}x: Notional {p['notional_eur']}€, ROE {p['roe_pct']}%, Stop={p.get('has_stop_loss')}, LiqDist={p.get('dist_to_liq_pct')}%, Health {h.get('health_score')}/100, Action={h.get('action_label')}"
        )
    if audit.get("top_swaps"):
        lines.append("TOP PERPETUALS-SCAN SWAPS:")
        for sw in audit["top_swaps"][:3]:
            rep = sw["replacement"]
            lines.append(f"  - Replace {sw['current_display']} ({sw['current_action']}) -> {rep.get('display')} {str(rep.get('side') or '').upper()} (Score {rep['score']})")
    prompt = "\n".join(lines)
    system = (
        "You are a senior portfolio risk manager reviewing a Kraken Futures perpetuals account "
        "during a high-volatility market regime. Be concise, concrete, and strictly grounded in the numbers provided."
    )
    out, _ = await gem.generate(model, prompt, system=system, schema=PORTFOLIO_AI_SCHEMA, thinking="low", max_output=1200)
    return out if isinstance(out, dict) else None
