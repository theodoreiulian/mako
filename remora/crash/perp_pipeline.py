"""Full-universe Kraken Perpetual Contracts Crash Analysis & Position Recommendation Pipeline."""

from __future__ import annotations

import asyncio
import logging
import math
import time
import traceback
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from .. import model as core_model
from .. import storage
from ..analysis import calibration as cal_mod
from ..analysis import edge as edge_mod
from ..analysis import positioning, sentiment, setups, technical
from ..config import Settings, keys
from ..llm.gemini import Gemini
from ..net import Fetcher, safe
from ..sources import derivs as derivs_src
from ..sources import kraken as kraken_fut
from ..sources import market as market_src
from ..sources import news as news_src
from . import ai as crash_ai
from . import equity_data, macro as macro_mod, perp_scoring, scoring, universe
from .util import sanitize_json

log = logging.getLogger("remora.crash.perps")

PERP_CRASH_STAGES = [
    ("macro", "Macro, VIX, Crypto F&G & regime"),
    ("universe", "All Kraken perpetuals & tickers"),
    ("candles", "1d / 4h / 1h candles"),
    ("positioning", "Funding, OI & L/S crowding"),
    ("fundamentals", "Financials, CoinGecko, TVL & news"),
    ("score", "7-pillar L/S scoring & sizing"),
    ("ai", "AI synthesis on top trades"),
    ("portfolio", "Correlation-guarded L/S book"),
]


class PerpCrashCancelled(Exception):
    pass


def _px_decimals(px: float) -> int:
    a = abs(px)
    if a >= 1000:
        return 2
    if a >= 100:
        return 3
    if a >= 1:
        return 4
    if a >= 0.01:
        return 6
    return 8


def _round_px(v: float | None, dec: int) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return round(float(v), dec)


def _build_perp_chart_series(ohlc: dict[str, np.ndarray], max_bars: int = 120) -> list[list]:
    """Serialize OHLCV + SMA20/50/200 for compact SVG candlestick rendering (preserving crypto decimals)."""
    if not ohlc or len(ohlc.get("c", [])) == 0:
        return []
    c, o, h, l, v, t = ohlc["c"], ohlc["o"], ohlc["h"], ohlc["l"], ohlc["v"], ohlc["t"]
    n = len(c)
    dec = _px_decimals(float(c[-1]))
    start = max(0, n - max_bars)
    out = []
    for i in range(start, n):
        s20 = _round_px(float(np.mean(c[i - 19 : i + 1])), dec) if i >= 19 else None
        s50 = _round_px(float(np.mean(c[i - 49 : i + 1])), dec) if i >= 49 else None
        s200 = _round_px(float(np.mean(c[i - 199 : i + 1])), dec) if i >= 199 else None
        d_str = datetime.fromtimestamp(float(t[i]), timezone.utc).strftime("%Y-%m-%d %H:%M")
        out.append([
            int(t[i]),
            _round_px(float(o[i]), dec),
            _round_px(float(h[i]), dec),
            _round_px(float(l[i]), dec),
            _round_px(float(c[i]), dec),
            round(float(v[i]), 2),
            d_str,
            s20,
            s50,
            s200,
        ])
    return out


def _display_symbol(inst: kraken_fut.Instrument) -> str:
    b = inst.base
    if inst.asset_class == "stock" and b.upper().endswith("X"):
        return b[:-1].upper() + "x"
    return b.upper()


def _public_perp_record(b: dict, include_full_chart: bool = False) -> dict:
    """Strip private numpy arrays and serialize clean JSON-safe record for UI/storage."""
    cnds = b.get("_candles") or {}
    lim = 200 if include_full_chart else 110
    chart_4h = _build_perp_chart_series(cnds.get("4h") or {}, max_bars=lim)
    chart_1d = _build_perp_chart_series(cnds.get("1d") or {}, max_bars=lim)
    rec_plan = b.get("recommended_plan")
    return sanitize_json({
        "symbol": b["symbol"],
        "display": b["display"],
        "name": b["name"],
        "group": b["group"],
        "effective_asset_class": b["effective_asset_class"],
        "inst": b["inst"],
        "tk": b["tk"],
        "crash_metrics": b.get("crash_metrics") or {"ok": False},
        "tech": {
            k: v for k, v in (b.get("tech") or {"ok": False}).items()
        },
        "pos": b.get("pos") or {},
        "cg": b.get("cg"),
        "dl": b.get("dl"),
        "trending": b.get("trending"),
        "equity_summary": b.get("equity_summary"),
        "equity_financials": b.get("equity_financials"),
        "equity_analysts": b.get("equity_analysts"),
        "equity_score": b.get("equity_score"),
        "upcoming_earnings": b.get("upcoming_earnings"),
        "catalysts": b.get("catalysts") or {},
        "crash_backtest": b.get("_crash_bt_summary") or {},
        "score": b.get("score", 0.0),
        "rank": b.get("rank"),
        "tier": b.get("tier", "no_edge"),
        "tier_reason": b.get("tier_reason", ""),
        "risk_blockers": b.get("risk_blockers") or [],
        "recommended_side": b.get("recommended_side", "none"),
        "best_side": b.get("best_side", "none"),
        "archetype": b.get("archetype", ""),
        "pillars": b.get("pillars") or {},
        "plans": b.get("plans") or {},
        "recommended_plan": rec_plan,
        "narrative": b.get("narrative") or {},
        "ai": b.get("ai"),
        "deep_web": b.get("deep_web"),
        "flags": b.get("flags") or [],
        "news": (b.get("news") or [])[: (15 if include_full_chart else 8)],
        "chart_4h": chart_4h,
        "chart_1d": chart_1d,
        "errors": b.get("errors") or [],
    })


def _compact_crash_bt(bt: dict) -> dict:
    """Extract clean summary counts/win-rates from raw setup backtests for frontend display."""
    out: dict[str, dict] = {}
    for k, s in (bt or {}).items():
        if not s or not s.get("n"):
            continue
        out[k] = {
            "n": s["n"],
            "win_rate": round(float(s["win_rate"]), 3),
            "expectancy_r": round(float(s["expectancy_r"]), 3),
            "active": bool(s.get("active")),
        }
    return out


class PerpCrashScanner:
    """Full-universe Kraken Perpetuals crash analysis & dual-side position recommendation scanner."""

    def __init__(self, settings: Settings, emit: Callable[[dict], None], persist: bool = True):
        """persist=False runs the scan without recording it in the app's scan history
        (used by the bot, which keeps its own ledger)."""
        self.s = settings
        self.persist = persist
        self.mode = "perps"
        self.scope = "all"
        self.emit = emit
        self.f = Fetcher()
        self.k = keys()
        self.scan_id = storage.create_crash_scan("all", mode="perps") if persist else None
        self.cancelled = False
        self.t0 = time.time()
        self.stage_state = {
            k: {"label": lbl, "done": 0, "total": 0, "status": "pending"}
            for k, lbl in PERP_CRASH_STAGES
        }
        self.notes: list[str] = []

    def _send(self, kind: str, **kw):
        self.emit({
            "type": kind,
            "mode": "perps",
            "scan_id": self.scan_id,
            "elapsed": round(time.time() - self.t0, 1),
            **kw,
        })

    def stage(self, key: str, total: int = 0, status: str = "running"):
        st = self.stage_state[key]
        st.update(total=total, done=0 if status == "running" else st["done"], status=status)
        self._send("stage", stage=key, **st)

    def tick(self, key: str, msg: str | None = None):
        st = self.stage_state[key]
        st["done"] += 1
        if msg or st["done"] == st["total"] or st["done"] % 10 == 0:
            self._send("progress", stage=key, done=st["done"], total=st["total"], msg=msg)

    def note(self, msg: str, level: str = "info"):
        self.notes.append(msg)
        self._send("log", level=level, msg=msg)
        if self.cancelled:
            raise PerpCrashCancelled()

    async def run(self) -> dict:
        try:
            res = await self._run()
            if self.persist:
                storage.finish_crash_scan(self.scan_id, "done", res["summary"], res["results"])
            self._send("done", summary=res["summary"])
            return res
        except PerpCrashCancelled:
            if self.persist:
                storage.finish_crash_scan(self.scan_id, "cancelled", {}, [])
            self._send("error", msg="Perpetuals crash scan cancelled")
            raise
        except Exception as exc:
            log.exception("perp crash scan failed")
            if self.persist:
                storage.finish_crash_scan(self.scan_id, "failed", {"error": str(exc)}, [])
            self._send("error", msg=f"Perpetuals crash scan failed: {exc}", trace=traceback.format_exc()[-1500:])
            raise
        finally:
            await self.f.close()

    async def _run(self) -> dict:
        s = self.s
        now = time.time()

        # 1 & 2. Universe, Live Tickers, Macro Regime & Bulk Market Data
        self.stage("universe", 2)
        self.stage("macro", 4)

        insts_res, tickers_res, eurusd_res = await asyncio.gather(
            kraken_fut.get_perpetuals(self.f, s.region),
            kraken_fut.get_tickers(self.f),
            safe(kraken_fut.get_eurusd(self.f), 1.08, "eurusd"),
        )
        insts, skipped_insts = insts_res
        tickers = tickers_res or {}
        eurusd = eurusd_res or 1.08
        self.tick("universe", f"Discovered {len(insts)} Kraken perpetual contracts ({sum(1 for i in insts if i.region_ok)} tradeable in {s.region.upper()})")
        self.tick("universe")
        self.stage("universe", 2, "done")
        if self.cancelled:
            raise PerpCrashCancelled()

        derivs = derivs_src.Derivs(self.f)
        macro_data, cg_markets, dl_map, trending_map, _, rss_items, tg_items, ann_items = await asyncio.gather(
            macro_mod.analyze_perp_macro(self.f, kraken_tickers=tickers),
            safe(market_src.coingecko_markets(self.f, pages=3), {}, "cg markets"),
            safe(market_src.defillama(self.f), {}, "defillama"),
            safe(market_src.trending(self.f), {}, "trending"),
            derivs.load(),
            safe(news_src.fetch_rss(self.f), [], "rss"),
            safe(news_src.fetch_telegram(self.f), [], "telegram"),
            safe(news_src.fetch_announcements(self.f), [], "announcements"),
        )
        self.tick("macro", macro_data["diagnosis"]["headline"])
        self.tick("macro", (macro_data.get("perp_regime") or {}).get("label", ""))
        self.tick("macro", f"CoinGecko {len(cg_markets)} coins · DeFiLlama {len(dl_map)} protocols")
        self.tick("macro", f"Bulk news pool: {len(rss_items) + len(tg_items) + len(ann_items)} headlines")
        self.stage("macro", 4, "done")
        if self.cancelled:
            raise PerpCrashCancelled()

        bulk_news = news_src.dedupe((rss_items or []) + (tg_items or []) + (ann_items or []))

        # 3. Fetch Candles for EVERY Kraken perpetual contract
        self.stage("candles", len(insts))
        c_sem = asyncio.Semaphore(8)
        candles_by_sym: dict[str, dict[str, dict]] = {}

        async def load_candles(inst: kraken_fut.Instrument):
            tk = tickers.get(inst.symbol) or {}
            vol_usd = float(tk.get("volumeQuote") or 0.0)
            fetch_1h = vol_usd >= 25_000 or inst.asset_class != "crypto"
            async with c_sem:
                if self.cancelled:
                    raise PerpCrashCancelled()
                coros = [
                    safe(kraken_fut.get_candles(self.f, inst.symbol, "4h", 300), {}),
                    safe(kraken_fut.get_candles(self.f, inst.symbol, "1d", 200), {}),
                ]
                if fetch_1h:
                    coros.append(safe(kraken_fut.get_candles(self.f, inst.symbol, "1h", 168), {}))
                res = await asyncio.gather(*coros)
            raw_c = {"4h": res[0] or {}, "1d": res[1] or {}}
            if fetch_1h and len(res) > 2:
                raw_c["1h"] = res[2] or {}
            candles_by_sym[inst.symbol] = kraken_fut.closed_bars(raw_c, now)
            self.tick("candles", f"{inst.symbol} candles loaded")

        await asyncio.gather(*(load_candles(i) for i in insts))
        self.stage("candles", len(insts), "done")
        if self.cancelled:
            raise PerpCrashCancelled()

        # Re-classify sub-regime using actual BTC 7d return if available
        btc_k1d = (candles_by_sym.get("PF_XBTUSD") or {}).get("1d") or {}
        btc_c1d = btc_k1d.get("c")
        btc_7d_actual = (
            round((float(btc_c1d[-1]) / float(btc_c1d[-8]) - 1.0) * 100.0, 2)
            if btc_c1d is not None and len(btc_c1d) > 7
            else None
        )
        macro_data["perp_regime"] = macro_mod.classify_perp_sub_regime(
            macro_data,
            macro_data.get("fng") or {},
            macro_data.get("perp_pulse") or {},
            btc_7d_pct=btc_7d_actual,
        )

        # 4. Cross-Exchange Positioning (bulk for all, detailed OI/L-S/taker for top 70 liquid perps)
        self.stage("positioning", len(insts))
        pos_by_sym: dict[str, dict] = {}
        # Sort by Kraken volume to allocate detailed Binance/Bybit calls to most liquid contracts
        by_vol = sorted(
            insts,
            key=lambda i: -float((tickers.get(i.symbol) or {}).get("volumeQuote") or 0.0),
        )
        detail_syms = {
            i.symbol
            for i in by_vol
            if i.asset_class == "crypto" and float((tickers.get(i.symbol) or {}).get("volumeQuote") or 0.0) >= 50_000
        }
        top_detail_syms = set([i.symbol for i in by_vol if i.symbol in detail_syms][:70])
        p_sem = asyncio.Semaphore(6)

        async def load_pos(inst: kraken_fut.Instrument):
            tk = tickers.get(inst.symbol) or {}
            chg24 = float(tk["change24h"]) if tk.get("change24h") is not None else None
            if inst.symbol in top_detail_syms:
                async with p_sem:
                    if self.cancelled:
                        raise PerpCrashCancelled()
                    d_data = await safe(derivs.for_base(inst.base, fetch_detail=True), {"venues": []}, f"derivs {inst.base}")
            else:
                d_data = derivs.bulk_for_base(inst.base) if inst.asset_class == "crypto" else {"venues": []}
            pos_by_sym[inst.symbol] = positioning.analyze(tk, d_data, chg24)
            self.tick("positioning")

        await asyncio.gather(*(load_pos(i) for i in insts))
        self.stage("positioning", len(insts), "done")
        if self.cancelled:
            raise PerpCrashCancelled()

        # 5. Fundamentals (Nasdaq 4Y for equity perps, CoinGecko/DeFiLlama for crypto) + Targeted News
        self.stage("fundamentals", len(insts))
        eq_tickers = {i.equity_ticker for i in insts if i.equity_ticker}
        earnings_task = asyncio.create_task(
            safe(market_src.earnings(self.f, eq_tickers, days=21), {}, "perp earnings")
        )
        screener_task = asyncio.create_task(
            safe(equity_data.fetch_nasdaq_screener_map(self.f), {}, "perp screener")
        )

        # Pick top 25 crypto perps by volume/crash move for targeted Google News search
        crypto_ranked = sorted(
            [i for i in insts if i.asset_class == "crypto"],
            key=lambda i: (
                -float((tickers.get(i.symbol) or {}).get("volumeQuote") or 0.0)
                * (1.0 + abs(float((tickers.get(i.symbol) or {}).get("change24h") or 0.0)) / 10.0)
            ),
        )
        search_news_syms = {i.symbol for i in crypto_ranked[:25]} | {
            i.symbol for i in insts if i.asset_class in ("commodity", "index", "pre_ipo")
        }

        eq_sem = asyncio.Semaphore(3)
        news_sem = asyncio.Semaphore(5)
        fund_by_sym: dict[str, dict] = {}

        async def load_fundamentals(inst: kraken_fut.Instrument):
            cg = market_src.coingecko_for(cg_markets, inst.base) if inst.asset_class == "crypto" else None
            dl = dl_map.get(inst.base.upper()) if inst.asset_class == "crypto" else None
            tr = trending_map.get(inst.base.upper())

            eq_summary: dict = {}
            eq_fin: dict = {}
            eq_an: dict = {}
            eq_ohlc: dict = {}
            eq_news: list[dict] = []

            if inst.equity_ticker:
                async with eq_sem:
                    if self.cancelled:
                        raise PerpCrashCancelled()
                    is_etf = inst.equity_ticker in universe.KNOWN_ETFS
                    nas_sym = universe.underlying_to_nasdaq(inst.equity_ticker)
                    (eq_ohlc, _dates, ac), eq_news = await asyncio.gather(
                        equity_data.fetch_nasdaq_history(self.f, nas_sym, is_etf, days=380),
                        equity_data.fetch_equity_news(self.f, inst.equity_ticker, inst.name_hint, limit=8),
                    )
                    eq_summary = await equity_data.fetch_nasdaq_summary(self.f, nas_sym, ac)
                    if ac != "etf":
                        eq_fin, eq_an = await asyncio.gather(
                            equity_data.fetch_nasdaq_financials(self.f, nas_sym),
                            equity_data.fetch_nasdaq_analysts(self.f, nas_sym, deep=False),
                        )

            # Match bulk RSS/TG/Announcements
            matcher = news_src.Matcher(inst, (cg or {}).get("name") or inst.name_hint)
            matched = [it for it in bulk_news if matcher.hits(it.title + " " + it.summary)]

            extra_news: list[news_src.Item] = []
            if not eq_news and inst.symbol in search_news_syms:
                async with news_sem:
                    q = news_src.search_query(inst, (cg or {}).get("name"))
                    extra_news = await safe(news_src.search_news(self.f, q), [], f"news {inst.symbol}")

            combined_news_items = news_src.dedupe(matched + extra_news)[:10]
            formatted_news = list(eq_news)
            for it in combined_news_items:
                d = it.to_dict()
                txt = it.title + " " + it.summary
                d["lex"] = round(sentiment.headline_score(txt), 2)
                d["tags"] = sentiment.event_tags(txt)
                formatted_news.append(d)

            # Deduplicate combined dicts by normalized title
            seen_t: set[str] = set()
            deduped_news: list[dict] = []
            for n in formatted_news:
                k_t = "".join(ch for ch in (n.get("title") or "").lower() if ch.isalnum())[:60]
                if k_t and k_t not in seen_t:
                    seen_t.add(k_t)
                    deduped_news.append(n)

            fund_by_sym[inst.symbol] = {
                "cg": cg,
                "dl": dl,
                "trending": tr,
                "eq_summary": eq_summary,
                "eq_fin": eq_fin,
                "eq_an": eq_an,
                "eq_ohlc": eq_ohlc,
                "news": deduped_news[:10],
            }
            self.tick("fundamentals")

        await asyncio.gather(*(load_fundamentals(i) for i in insts))
        earnings_cal = await earnings_task
        screener_map = await screener_task
        self.stage("fundamentals", len(insts), "done")
        if self.cancelled:
            raise PerpCrashCancelled()

        # Enrich equity summary with screener fallback (market_cap, sector, sector_etf)
        for inst in insts:
            if inst.equity_ticker and screener_map:
                fd = fund_by_sym[inst.symbol]
                scr = screener_map.get(inst.equity_ticker.upper())
                sm_d = fd["eq_summary"]
                if scr:
                    if not sm_d.get("market_cap") and scr.get("market_cap"):
                        sm_d["market_cap"] = scr["market_cap"]
                    if not sm_d.get("sector") and scr.get("sector"):
                        sm_d["sector"] = scr["sector"]
                        sm_d["sector_etf"] = macro_mod.SECTOR_NAME_TO_ETF.get(scr["sector"])

        # 6. Quantitative 7-Pillar Scoring, Dual-Side Plans & Optimal Sizing
        self.stage("score", len(insts) * 2)
        spy_closes = macro_data.get("_spy_closes")
        if spy_closes is None or len(spy_closes) < 10:  # Nasdaq unreachable: use Kraken's own SPY perp
            spy_closes = ((candles_by_sym.get("PF_SPYXUSD") or {}).get("1d") or {}).get("c", np.array([]))
        btc_closes = btc_c1d

        bundles: list[dict] = []
        raw_crash_bts: list[dict] = []
        raw_std_bts: list[dict] = []
        raw_eq_bts: list[dict] = []

        for inst in insts:
            tk_raw = tickers.get(inst.symbol) or {}
            bid, ask = float(tk_raw.get("bid") or 0), float(tk_raw.get("ask") or 0)
            price = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else float(tk_raw.get("markPrice") or tk_raw.get("last") or 0)
            spread_frac = (ask - bid) / price if (bid > 0 and ask > 0 and price > 0) else 0.0025
            vol_usd = float(tk_raw.get("volumeQuote") or 0.0)
            tk_clean = {
                "price": price,
                "bid": bid or None,
                "ask": ask or None,
                "mark": float(tk_raw.get("markPrice") or 0) or None,
                "index": float(tk_raw.get("indexPrice") or 0) or None,
                "spread_frac": round(spread_frac, 5),
                "volume_usd": round(vol_usd, 2),
                "change24h": float(tk_raw["change24h"]) if tk_raw.get("change24h") is not None else None,
                "suspended": bool(tk_raw.get("suspended")),
            }

            cnds = candles_by_sym.get(inst.symbol) or {}
            inst_d = inst.to_dict()
            eac = perp_scoring.effective_asset_class(inst_d)
            bench = spy_closes if eac in ("stock", "index") else btc_closes

            cm = perp_scoring.compute_perp_crash_metrics(cnds, tk_clean, inst_d, bench)
            tech = technical.analyze(cnds)
            cost_est = 2.0 * s.taker_fee + spread_frac
            crash_bt = perp_scoring.backtest_crash_perp(cnds, cost_est)
            std_bt = setups.evaluate(cnds, cost_est)

            fd = fund_by_sym.get(inst.symbol) or {}
            eq_ohlc = fd.get("eq_ohlc") or {}
            eq_bt = scoring.backtest_dip_bounces(eq_ohlc) if len(eq_ohlc.get("c", [])) >= 60 else {"n": 0}

            raw_crash_bts.append(crash_bt)
            raw_std_bts.append(std_bt)
            if eq_bt.get("n"):
                raw_eq_bts.append(eq_bt)

            bundles.append({
                "symbol": inst.symbol,
                "display": _display_symbol(inst),
                "name": (fd.get("eq_summary") or {}).get("name") or (fd.get("cg") or {}).get("name") or inst.name_hint,
                "group": perp_scoring.perp_group_name(inst_d),
                "effective_asset_class": eac,
                "inst": inst_d,
                "tk": tk_clean,
                "_candles": cnds,
                "crash_metrics": cm,
                "tech": tech,
                "pos": pos_by_sym.get(inst.symbol) or {},
                "cg": fd.get("cg"),
                "dl": fd.get("dl"),
                "trending": fd.get("trending"),
                "equity_summary": fd.get("eq_summary") or {},
                "equity_financials": fd.get("eq_fin") or {},
                "equity_analysts": fd.get("eq_an") or {},
                "_eq_ohlc": eq_ohlc,
                "_eq_bt": eq_bt,
                "_crash_bt": crash_bt,
                "_crash_bt_summary": _compact_crash_bt(crash_bt),
                "_bt": std_bt,
                "news": fd.get("news") or [],
                "upcoming_earnings": earnings_cal.get(inst.equity_ticker) if inst.equity_ticker else None,
                "errors": [],
            })
            self.tick("score")

        pooled_crash_bt = perp_scoring.pool_crash_perp_backtests(raw_crash_bts)
        pooled_setups = setups.pool(raw_std_bts)
        pooled_eq_bt = scoring.pool_dip_backtests(raw_eq_bts)
        mctx = perp_scoring.compute_perp_market_ctx(bundles, (macro_data.get("fng") or {}).get("value"))

        cal = cal_mod.Calibration()
        rk = edge_mod.Ranker()

        broken: set[str] = set()
        for b in bundles:
            try:
                inst_d = b["inst"]
                # Run the equity scorer for equity/ETF perps to reuse its quality/valuation/catalyst pillars
                eq_cat = None
                if inst_d.get("equity_ticker"):
                    eq_tick = inst_d["equity_ticker"]
                    eq_ohlc = b.get("_eq_ohlc") if len((b.get("_eq_ohlc") or {}).get("c", [])) >= 5 else (b["_candles"].get("1d") or {"t": np.array([]), "o": np.array([]), "h": np.array([]), "l": np.array([]), "c": np.array([]), "v": np.array([])})
                    eq_bundle = {
                        "underlying": eq_tick,
                        "name": b["name"],
                        "inst": {
                            "tradability": "online_24_7",
                            "is_etf": eq_tick in universe.KNOWN_ETFS,
                            "is_leveraged": eq_tick in universe.LEVERAGED_ETFS,
                            "is_pre_ipo": False,
                            "cohorts": universe.classify_cohort(eq_tick, eq_tick in universe.KNOWN_ETFS),
                            "kraken_mid": b["tk"]["price"],
                            "kraken_spread_pct": b["tk"]["spread_frac"] * 100.0,
                            "kraken_vol_24h_usd": b["tk"]["volume_usd"],
                        },
                        "tech": scoring.compute_technicals(eq_ohlc, spy_closes) if len(eq_ohlc.get("c", [])) >= 5 else {"ok": False},
                        "summary": b["equity_summary"],
                        "financials": b["equity_financials"],
                        "analysts": b["equity_analysts"],
                        "_dip_bt": b["_eq_bt"],
                        "news": b["news"],
                    }
                    eq_sc = scoring.score_ticker(eq_bundle, macro_data, pooled_eq_bt, earnings_cal=earnings_cal)
                    b["equity_score"] = {
                        "score": eq_sc["score"],
                        "tier": eq_sc["tier"],
                        "pillars": eq_sc["pillars"],
                        "valuation_metrics": eq_sc["valuation_metrics"],
                        "archetype": eq_sc["archetype"],
                    }
                    eq_cat = eq_sc["catalysts"]

                b["catalysts"] = perp_scoring.detect_perp_catalysts(
                    inst_d,
                    b["news"],
                    cg=b.get("cg"),
                    dl=b.get("dl"),
                    equity_cat=eq_cat,
                    upcoming_earn=b.get("upcoming_earnings"),
                )
                scored = perp_scoring.score_and_plan_perp(
                    b, macro_data, mctx, pooled_crash_bt, pooled_setups, cal, rk, s, eurusd
                )
                b.update(scored)
                self.tick("score")
            except Exception as exc:  # noqa: BLE001 - one odd contract must not cost the whole scan
                log.exception("scoring %s failed; contract left out", b["symbol"])
                broken.add(b["symbol"])
                self.notes.append(f"{b['symbol']} left out: {exc}")
        if len(broken) > len(bundles) // 4:
            raise RuntimeError(f"scoring failed for {len(broken)} of {len(bundles)} contracts")
        bundles = [b for b in bundles if b["symbol"] not in broken]

        self.stage("score", len(insts) * 2, "done")

        bundles.sort(key=perp_scoring.perp_sort_key)

        # 7. Optional Gemini AI Synthesis on Top Perpetual Trade Candidates
        month = storage.month_usage()
        budget_left_usd = s.monthly_budget_eur * eurusd - month["cost_usd"]
        gem = (
            Gemini(self.f, self.k.gemini, self.scan_id)
            if (s.llm_enabled and self.k.gemini and budget_left_usd > 0.25)
            else None
        )
        if gem:
            top_ai = [b for b in bundles if b["tier"] in ("strong_trade", "tactical_trade", "watch")][:10]
            self.stage("ai", len(top_ai))
            ai_sem = asyncio.Semaphore(4)

            async def run_ai(b):
                async with ai_sem:
                    if gem.spent_usd > budget_left_usd:
                        self.tick("ai")
                        return
                    try:
                        out = await crash_ai.synthesize_perp_candidate(gem, s.gemini_model, s.gemini_thinking, b, macro_data)
                        if out:
                            b["ai"] = out
                            adj = float(np.clip(float(out.get("score_adjust") or 0.0), -6.0, 3.0))
                            if adj > 0 and b.get("tier") not in ("strong_trade", "tactical_trade"):
                                adj = 0.0
                            b["score"] = round(float(np.clip(b["score"] + adj * 0.5, 0.0, 100.0)), 1)

                            ai_pref = (out.get("preferred_side") or "").lower()
                            ai_erisk = (out.get("event_risk") or "").lower()
                            quant_erisk = ((b.get("catalysts") or {}).get("event_risk") or "none").lower()
                            rec_side = b.get("recommended_side", "none")
                            opposes = ai_pref == "none" or (rec_side in ("long", "short") and ai_pref in ("long", "short") and ai_pref != rec_side)
                            new_high_risk = ai_erisk == "high" and quant_erisk != "high"
                            if opposes and rec_side in ("long", "short"):
                                b["flags"].append(f"AI risk veto: model prefers {ai_pref.upper()} rather than quant {rec_side.upper()}")
                                if b.get("tier") == "strong_trade":
                                    b["tier"] = "tactical_trade"
                                    b["tier_reason"] = f"Downgraded from Strong due to AI opposing preference ({ai_pref.upper()})"
                                elif b.get("tier") == "tactical_trade":
                                    b["tier"] = "watch"
                                    b["recommended_side"] = "none"
                                    b["tier_reason"] = f"Capped at Watch due to AI opposing preference ({ai_pref.upper()})"
                            elif new_high_risk and rec_side in ("long", "short"):
                                b["flags"].append("AI flagged elevated high event risk inside swing window")
                                if b.get("tier") == "strong_trade":
                                    b["tier"] = "tactical_trade"
                                    b["tier_reason"] = "Downgraded from Strong due to AI high event risk warning"

                            b["narrative"]["headline"] = out.get("headline") or b["narrative"]["headline"]
                            b["narrative"]["thesis"] = out.get("thesis") or b["narrative"]["thesis"]
                            b["narrative"]["crash_angle"] = out.get("crash_cause") or b["narrative"]["crash_angle"]
                            b["narrative"]["entry_strategy"] = out.get("entry_strategy") or b["narrative"]["entry_strategy"]
                            if out.get("bull_points"):
                                b["narrative"]["bull_points"] = out["bull_points"]
                            if out.get("bear_points"):
                                b["narrative"]["bear_points"] = out["bear_points"]
                    except Exception as exc:  # noqa: BLE001
                        b["errors"].append(f"ai: {str(exc)[:120]}")
                    self.tick("ai", f"AI analyzed {b['display']}")

            await asyncio.gather(*(run_ai(b) for b in top_ai))
            self.stage("ai", len(top_ai), "done")
        else:
            self.stage("ai", 0, "skipped")
            if s.llm_enabled and not self.k.gemini:
                self.note("Running full Quant + Derivatives + Fundamental perpetuals suite (no GEMINI_API_KEY configured)")

        # 8. Final Ranking & Correlation-Guarded L/S Portfolio Book
        self.stage("portfolio", 1)
        bundles.sort(key=perp_scoring.perp_sort_key)
        for idx, b in enumerate(bundles, 1):
            b["rank"] = idx

        portfolio = perp_scoring.build_perp_portfolio(bundles, s)
        group_dispersion = perp_scoring.build_perp_group_dispersion(bundles)
        self.tick(
            "portfolio",
            f"Built {len(portfolio['positions'])}-position L/S book "
            f"({portfolio['long_count']}L/{portfolio['short_count']}S · margin {portfolio['margin_used_eur']:.0f} € · EV {portfolio['total_ev_eur']:+.2f} €)",
        )
        self.stage("portfolio", 1, "done")

        macro_public = {k: v for k, v in macro_data.items() if not k.startswith("_")}
        macro_public["perp_groups"] = group_dispersion

        counts = {
            "strong_trade": sum(1 for b in bundles if b["tier"] == "strong_trade"),
            "tactical_trade": sum(1 for b in bundles if b["tier"] == "tactical_trade"),
            "watch": sum(1 for b in bundles if b["tier"] == "watch"),
            "no_edge": sum(1 for b in bundles if b["tier"] == "no_edge"),
            "longs": sum(1 for b in bundles if b["recommended_side"] == "long"),
            "shorts": sum(1 for b in bundles if b["recommended_side"] == "short"),
        }
        summary = {
            "scan_id": self.scan_id,
            "mode": "perps",
            "finished_at": time.time(),
            "duration_s": round(time.time() - self.t0, 1),
            "eurusd": eurusd,
            "capital_eur": s.capital_eur,
            "margin_min_eur": s.margin_min_eur,
            "margin_max_eur": s.margin_max_eur,
            "leverage_min": s.leverage_min,
            "leverage_max": s.leverage_max,
            "risk_profile": s.risk_profile,
            "max_positions": s.max_positions,
            "region": s.region,
            "coverage": {
                "scanned": len(bundles),
                "skipped_instruments": len(skipped_insts),
                "region_ok": sum(1 for b in bundles if b["inst"].get("region_ok")),
                "with_candles": sum(1 for b in bundles if (b.get("crash_metrics") or {}).get("ok")),
                "with_cross_derivs": sum(1 for b in bundles if (b.get("pos") or {}).get("venues")),
                "with_equity_financials": sum(1 for b in bundles if bool(b.get("equity_financials"))),
            },
            "counts": counts,
            "pooled_crash_backtest": {
                k: {
                    "n": v["n"],
                    "win_rate": round(v["win_rate"], 3),
                    "expectancy_r": round(v["expectancy_r"], 3),
                }
                for k, v in pooled_crash_bt.items()
            },
            "mkt_prior": mctx.get("mkt_prior", 0.0),
            # False when Nasdaq is unreachable: no earnings calendar, so earnings risk is unknown.
            "equity_feed_ok": bool(screener_map) and not self.f.host_down("api.nasdaq.com"),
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
        results = [_public_perp_record(b, include_full_chart=False) for b in bundles]
        return {"summary": sanitize_json(summary), "results": results}


_PERP_LIST_MEM: tuple[float, list[kraken_fut.Instrument]] | None = None


async def _cached_perps(f: Fetcher, region: str) -> list[kraken_fut.Instrument]:
    global _PERP_LIST_MEM
    now = time.time()
    if _PERP_LIST_MEM and now - _PERP_LIST_MEM[0] < 180:
        return _PERP_LIST_MEM[1]
    insts, _ = await kraken_fut.get_perpetuals(f, region)
    if insts:
        _PERP_LIST_MEM = (now, insts)
    return insts


def _resolve_perp_instrument(raw: str, insts: list[kraken_fut.Instrument]) -> kraken_fut.Instrument | None:
    q = (raw or "").strip().upper().lstrip("$")
    if not q:
        return None
    alias_map = {"GOLD": "XAU", "SILVER": "XAG", "COPPER": "XCU", "OIL": "WTIOIL", "WTI": "WTIOIL", "BRENT": "BRENTOIL", "NASDAQ": "US100"}
    q = alias_map.get(q, q)
    # Kraken names bitcoin XBT in symbols (PF_XBTUSD) but currently lists its base as BTC.
    names = {"BTC", "XBT"} if q in ("BTC", "XBT") else {q}

    for inst in insts:
        if inst.symbol.upper() == q:
            return inst
    for inst in insts:
        if inst.base.upper() in names or (inst.equity_ticker and inst.equity_ticker.upper() == q):
            return inst
    # Try stripping/adding trailing X (e.g. NVDA -> NVDAx, ANTx -> ANT)
    q_nox = q[:-1] if q.endswith("X") else q
    for inst in insts:
        b_u = inst.base.upper()
        if b_u == q + "X" or b_u.rstrip("X") == q_nox:
            return inst
    return None


async def research_perp(
    raw_symbol: str,
    settings: Settings,
    *,
    force_refresh: bool = False,
    run_ai_deep: bool = False,
) -> dict[str, Any]:
    """On-demand comprehensive perpetual contract dossier for ANY Kraken perpetual."""
    q_clean = (raw_symbol or "").strip().upper()
    if not q_clean:
        raise ValueError("Empty perpetual contract symbol")

    f = Fetcher()
    try:
        insts = await _cached_perps(f, settings.region)
        inst = _resolve_perp_instrument(q_clean, insts)
        if not inst:
            raise ValueError(f"Unknown Kraken perpetual contract: {raw_symbol}")

        cache_key = f"PERP:{inst.symbol}:r={settings.region}:ai={int(run_ai_deep)}"
        if not force_refresh and not run_ai_deep:
            cached = storage.get_research_cache(cache_key, max_age_s=600)
            if cached:
                cached["from_cache"] = True
                return cached

        now = time.time()
        latest_perp = storage.get_crash_scan(mode="perps")
        eurusd_task = safe(kraken_fut.get_eurusd(f), 1.08, "eurusd")
        tickers_task = safe(kraken_fut.get_tickers(f), {}, "tickers")

        derivs = derivs_src.Derivs(f)
        c_tasks = [
            safe(kraken_fut.get_candles(f, inst.symbol, "4h", 300), {}),
            safe(kraken_fut.get_candles(f, inst.symbol, "1d", 200), {}),
            safe(kraken_fut.get_candles(f, inst.symbol, "1h", 168), {}),
            safe(kraken_fut.get_candles(f, "PF_XBTUSD", "1d", 200), {}),
        ]

        tickers, eurusd, c4h, c1d, c1h, btc_1d, _, cg_mkts, dl_map = await asyncio.gather(
            tickers_task,
            eurusd_task,
            *c_tasks,
            derivs.load(),
            safe(market_src.coingecko_markets(f, pages=2), {}, "cg"),
            safe(market_src.defillama(f), {}, "dl"),
        )
        eurusd = eurusd or 1.08
        tickers = tickers or {}
        macro_data = await macro_mod.analyze_perp_macro(f, kraken_tickers=tickers)

        candles = kraken_fut.closed_bars({"4h": c4h or {}, "1d": c1d or {}, "1h": c1h or {}}, now)
        tk_raw = tickers.get(inst.symbol) or {}
        bid, ask = float(tk_raw.get("bid") or 0), float(tk_raw.get("ask") or 0)
        price = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else float(tk_raw.get("markPrice") or tk_raw.get("last") or 0)
        spread_frac = (ask - bid) / price if (bid > 0 and ask > 0 and price > 0) else 0.0025
        tk_clean = {
            "price": price,
            "bid": bid or None,
            "ask": ask or None,
            "mark": float(tk_raw.get("markPrice") or 0) or None,
            "index": float(tk_raw.get("indexPrice") or 0) or None,
            "spread_frac": round(spread_frac, 5),
            "volume_usd": round(float(tk_raw.get("volumeQuote") or 0.0), 2),
            "change24h": float(tk_raw["change24h"]) if tk_raw.get("change24h") is not None else None,
            "suspended": bool(tk_raw.get("suspended")),
        }

        d_data = await safe(derivs.for_base(inst.base, fetch_detail=True), {"venues": []}, "derivs detail")
        pos = positioning.analyze(tk_raw, d_data, tk_clean["change24h"])

        cg = market_src.coingecko_for(cg_mkts, inst.base) if inst.asset_class == "crypto" else None
        dl = dl_map.get(inst.base.upper()) if inst.asset_class == "crypto" else None

        eq_summary: dict = {}
        eq_fin: dict = {}
        eq_an: dict = {}
        eq_ohlc: dict = {}
        eq_news: list[dict] = []
        earn_cal: dict = {}
        if inst.equity_ticker:
            is_etf = inst.equity_ticker in universe.KNOWN_ETFS
            nas_sym = universe.underlying_to_nasdaq(inst.equity_ticker)
            (eq_ohlc, _, ac), eq_news, earn_cal = await asyncio.gather(
                equity_data.fetch_nasdaq_history(f, nas_sym, is_etf, days=380),
                equity_data.fetch_equity_news(f, inst.equity_ticker, inst.name_hint, limit=12),
                safe(market_src.earnings(f, {inst.equity_ticker}, days=21), {}, "earn"),
            )
            eq_summary = await equity_data.fetch_nasdaq_summary(f, nas_sym, ac)
            if ac != "etf":
                eq_fin, eq_an = await asyncio.gather(
                    equity_data.fetch_nasdaq_financials(f, nas_sym),
                    equity_data.fetch_nasdaq_analysts(f, nas_sym, deep=True),
                )

        q_news = news_src.search_query(inst, (cg or {}).get("name"))
        search_items = await safe(news_src.search_news(f, q_news), [], "perp search news") if not eq_news else []
        news_dicts = list(eq_news)
        for it in news_src.dedupe(search_items)[:12]:
            d = it.to_dict()
            txt = it.title + " " + it.summary
            d["lex"] = round(sentiment.headline_score(txt), 2)
            d["tags"] = sentiment.event_tags(txt)
            news_dicts.append(d)

        inst_d = inst.to_dict()
        eac = perp_scoring.effective_asset_class(inst_d)
        spy_closes = macro_data.get("_spy_closes")
        btc_closes = (btc_1d or {}).get("c")
        bench = spy_closes if eac in ("stock", "index") else btc_closes

        cm = perp_scoring.compute_perp_crash_metrics(candles, tk_clean, inst_d, bench)
        tech = technical.analyze(candles)
        cost_est = 2.0 * settings.taker_fee + spread_frac
        crash_bt = perp_scoring.backtest_crash_perp(candles, cost_est)
        std_bt = setups.evaluate(candles, cost_est)
        eq_bt = scoring.backtest_dip_bounces(eq_ohlc) if len(eq_ohlc.get("c", [])) >= 60 else {"n": 0}

        pooled_crash_bt = (
            (latest_perp.get("summary") or {}).get("pooled_crash_backtest")
            if latest_perp and (time.time() - (latest_perp.get("finished_at") or 0) < 7200)
            else None
        ) or perp_scoring.pool_crash_perp_backtests([crash_bt])
        pooled_setups = setups.pool([std_bt])
        pooled_eq_bt = scoring.pool_dip_backtests([eq_bt]) if eq_bt.get("n") else scoring.pool_dip_backtests([])

        # Build lightweight cross-market context from live tickers
        pseudo_list = []
        for sym_k, tk_v in tickers.items():
            fh = tk_v.get("relativeFundingRate")
            pseudo_list.append({
                "symbol": sym_k,
                "tk": {"volume_usd": float(tk_v.get("volumeQuote") or 0.0)},
                "tech": {"ok": sym_k == inst.symbol or sym_k == "PF_XBTUSD", "trend_score": tech.get("trend_score"), "momentum_score": tech.get("momentum_score"), "returns": tech.get("returns") or {}},
                "pos": {"kraken_funding_8h_pct": float(fh) * 8 * 100 if fh is not None else None},
            })
        mctx = perp_scoring.compute_perp_market_ctx(pseudo_list, (macro_data.get("fng") or {}).get("value"))
        if latest_perp and (time.time() - (latest_perp.get("finished_at") or 0) < 7200):
            fresh_prior = (latest_perp.get("summary") or {}).get("mkt_prior")
            if fresh_prior is not None:
                mctx["mkt_prior"] = float(fresh_prior)

        b = {
            "symbol": inst.symbol,
            "display": _display_symbol(inst),
            "name": eq_summary.get("name") or (cg or {}).get("name") or inst.name_hint,
            "group": perp_scoring.perp_group_name(inst_d),
            "effective_asset_class": eac,
            "inst": inst_d,
            "tk": tk_clean,
            "_candles": candles,
            "crash_metrics": cm,
            "tech": tech,
            "pos": pos,
            "cg": cg,
            "dl": dl,
            "trending": None,
            "equity_summary": eq_summary,
            "equity_financials": eq_fin,
            "equity_analysts": eq_an,
            "_crash_bt": crash_bt,
            "_crash_bt_summary": _compact_crash_bt(crash_bt),
            "_bt": std_bt,
            "news": news_dicts,
            "upcoming_earnings": earn_cal.get(inst.equity_ticker) if inst.equity_ticker else None,
            "errors": [],
        }

        eq_cat = None
        if inst.equity_ticker:
            eq_tick = inst.equity_ticker
            eq_bundle = {
                "underlying": eq_tick,
                "name": b["name"],
                "inst": {
                    "tradability": "online_24_7",
                    "is_etf": eq_tick in universe.KNOWN_ETFS,
                    "is_leveraged": eq_tick in universe.LEVERAGED_ETFS,
                    "is_pre_ipo": False,
                    "cohorts": universe.classify_cohort(eq_tick, eq_tick in universe.KNOWN_ETFS),
                    "kraken_mid": price,
                    "kraken_spread_pct": spread_frac * 100.0,
                    "kraken_vol_24h_usd": tk_clean["volume_usd"],
                },
                "tech": scoring.compute_technicals(eq_ohlc, spy_closes) if len(eq_ohlc.get("c", [])) >= 5 else {"ok": False},
                "summary": eq_summary,
                "financials": eq_fin,
                "analysts": eq_an,
                "_dip_bt": eq_bt,
                "news": news_dicts,
            }
            eq_sc = scoring.score_ticker(eq_bundle, macro_data, pooled_eq_bt, earnings_cal=earn_cal)
            b["equity_score"] = {
                "score": eq_sc["score"],
                "tier": eq_sc["tier"],
                "pillars": eq_sc["pillars"],
                "valuation_metrics": eq_sc["valuation_metrics"],
                "archetype": eq_sc["archetype"],
            }
            eq_cat = eq_sc["catalysts"]

        b["catalysts"] = perp_scoring.detect_perp_catalysts(
            inst_d,
            news_dicts,
            cg=cg,
            dl=dl,
            equity_cat=eq_cat,
            upcoming_earn=b.get("upcoming_earnings"),
        )
        scored = perp_scoring.score_and_plan_perp(
            b,
            macro_data,
            mctx,
            pooled_crash_bt,
            pooled_setups,
            cal_mod.Calibration(),
            edge_mod.Ranker(),
            settings,
            eurusd,
        )
        b.update(scored)

        if run_ai_deep:
            k = keys()
            if k.gemini:
                gem = Gemini(f, k.gemini, None)
                syn, web = await asyncio.gather(
                    safe(crash_ai.synthesize_perp_candidate(gem, settings.gemini_model, settings.gemini_thinking, b, macro_data), None, "perp ai"),
                    safe(crash_ai.deep_research_perp_web(gem, settings.deep_model, b), None, "perp web"),
                )
                if syn:
                    b["ai"] = syn
                if web:
                    b["deep_web"] = web

        out = _public_perp_record(b, include_full_chart=True)
        out["macro_snapshot"] = {
            "diagnosis": macro_data.get("diagnosis"),
            "perp_regime": macro_data.get("perp_regime"),
            "vix": macro_data.get("vix"),
            "fng": macro_data.get("fng"),
        }
        out["fetched_at"] = time.time()
        out["from_cache"] = False
        storage.save_research_cache(cache_key, out)
        return out
    finally:
        await f.close()
