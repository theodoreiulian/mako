"""The scan: every Kraken perpetual -> data -> quant -> AI -> sizing -> ranking."""

from __future__ import annotations

import asyncio
import logging
import math
import time
import traceback
from typing import Callable

import numpy as np

from . import dossier, storage, tracker
from .analysis import positioning, risk, sentiment, setups, technical
from .config import Settings, keys
from .llm import prompts
from .llm.decision import Decision
from .llm.gemini import Gemini
from .net import Fetcher, safe
from .sources import derivs as derivs_src
from .sources import kraken, market, news, social

log = logging.getLogger("remora.pipeline")

STAGES = [
    ("universe", "Loading every Kraken perpetual"),
    ("context", "Market context, news feeds, exchange announcements"),
    ("data", "Per-ticker data: candles, positioning, news, social"),
    ("quant", "Technicals, setups, backtests"),
    ("decision", "Decision model: headline and probability scoring"),
    ("synthesis", "Gemini analysis of every ticker"),
    ("deep", "Live web deep-dive on the top candidates"),
    ("rank", "Sizing, ranking, portfolio"),
]

CANDLE_SPECS = {"15m": 672, "1h": 1900, "4h": 1200, "1d": 400}
LLM_EST_USD_PER_TICKER = 0.0035  # flash-lite with low thinking, ~6k in / ~1.2k out


class Cancelled(Exception):
    pass


class Scanner:
    def __init__(self, settings: Settings, emit: Callable[[dict], None]):
        self.s = settings
        self.emit = emit
        self.f = Fetcher()
        self.k = keys()
        self.scan_id = storage.create_scan()
        self.cancelled = False
        self.t0 = time.time()
        self.stage_state = {k: {"label": lbl, "done": 0, "total": 0, "status": "pending"} for k, lbl in STAGES}
        self.notes: list[str] = []
        self.source_health: dict[str, dict] = {}

    # ---------- progress ----------
    def _send(self, kind: str, **kw):
        self.emit({"type": kind, "scan_id": self.scan_id, "elapsed": round(time.time() - self.t0, 1), **kw})

    def stage(self, key: str, total: int = 0, status: str = "running"):
        st = self.stage_state[key]
        st.update(total=total, done=0 if status == "running" else st["done"], status=status)
        self._send("stage", stage=key, **st)

    def tick(self, key: str, msg: str | None = None):
        st = self.stage_state[key]
        st["done"] += 1
        if msg or st["done"] == st["total"] or st["done"] % 5 == 0:
            self._send("progress", stage=key, done=st["done"], total=st["total"], msg=msg)

    def note(self, msg: str, level: str = "info"):
        self.notes.append(msg)
        self._send("log", level=level, msg=msg)
        if self.cancelled:
            raise Cancelled()

    def health(self, name: str, ok: bool, detail: str = ""):
        self.source_health[name] = {"ok": ok, "detail": detail}

    # ---------- run ----------
    async def run(self) -> dict:
        try:
            result = await self._run()
            storage.finish_scan(self.scan_id, "done", result["summary"], result["results"])
            self._send("done", summary=result["summary"])
            return result
        except Cancelled:
            storage.finish_scan(self.scan_id, "cancelled", {}, [])
            self._send("error", msg="Scan cancelled")
            raise
        except Exception as exc:
            log.exception("scan failed")
            storage.finish_scan(self.scan_id, "failed", {"error": str(exc)}, [])
            self._send("error", msg=f"Scan failed: {exc}", trace=traceback.format_exc()[-1500:])
            raise
        finally:
            await self.f.close()

    async def _run(self) -> dict:
        s = self.s
        # 1. Universe ------------------------------------------------------
        self.stage("universe", 3)
        insts, skipped = await kraken.get_perpetuals(self.f, s.region)
        self.tick("universe", f"{len(insts)} perpetual contracts listed on Kraken")
        tickers = await kraken.get_tickers(self.f)
        self.tick("universe")
        eurusd = await safe(kraken.get_eurusd(self.f), None)
        if not eurusd:
            eurusd = 1.08
            self.note("EUR/USD unavailable, assuming 1.08", "warn")
        self.tick("universe", f"EUR/USD {eurusd:.4f}")
        self.stage("universe", 3, "done")

        # Evaluate past recommendations while we're at it (cheap, keeps the journal fresh).
        asyncio.create_task(safe(tracker.evaluate_open(self.f), None, "tracker"))

        # 2. Context ------------------------------------------------------
        self.stage("context", 12)
        D = derivs_src.Derivs(self.f)

        async def step(name, coro, default):
            res = await safe(coro, default, name)
            ok = bool(res)
            self.health(name, ok, f"{len(res)} items" if isinstance(res, (list, dict)) and ok else "")
            self.tick("context", f"{name}: {'ok' if ok else 'unavailable'}")
            return res

        async def derivs_load():
            await D.load()
            return {"binance": len(D.binance["by_symbol"]), "bybit": len(D.bybit["by_symbol"]), "hyperliquid": len(D.hl["by_base"])}

        equity_tickers = {i.equity_ticker for i in insts if i.equity_ticker}
        (dv, cg, trend, glob, fng, llama, poly, macro, rss, tg, ann, biz) = await asyncio.gather(
            step("Exchange positioning (Binance/Bybit/Hyperliquid)", derivs_load(), {}),
            step("CoinGecko markets", market.coingecko_markets(self.f), {}),
            step("Trending (CoinGecko/CMC)", market.trending(self.f), {}),
            step("Global market stats", market.global_stats(self.f), {}),
            step("Fear & Greed", market.fear_greed(self.f), {}),
            step("DefiLlama TVL", market.defillama(self.f), {}),
            step("Polymarket odds", market.polymarket(self.f), []),
            step("Macro calendar", market.macro_calendar(self.f), []),
            step("Crypto news RSS (12 outlets)", news.fetch_rss(self.f), []),
            step("Telegram news channels", news.fetch_telegram(self.f), []),
            step("Exchange announcements (Binance/Upbit)", news.fetch_announcements(self.f), []),
            step("4chan /biz/", social.biz_catalog(self.f), []),
        )
        earnings = await safe(market.earnings(self.f, equity_tickers), {}, "earnings")
        self.health("Earnings calendar (Nasdaq)", bool(earnings) or not equity_tickers, f"{len(earnings)} upcoming")
        self.stage("context", 12, "done")
        global_items = rss + tg + ann
        self.note(f"Collected {len(rss)} news articles, {len(tg)} Telegram posts, {len(ann)} exchange announcements")

        # Build per-ticker records + matchers.
        T: list[dict] = []
        for inst in insts:
            tk = tickers.get(inst.symbol, {})
            cgd = market.coingecko_for(cg, inst.base) if inst.asset_class in ("crypto", "stablecoin") else None
            disp = inst.base.upper()
            if disp == "XBT":
                disp = "BTC"
            bid, ask = float(tk.get("bid") or 0), float(tk.get("ask") or 0)
            mid = (bid + ask) / 2 if bid and ask else float(tk.get("markPrice") or tk.get("last") or 0)
            T.append({
                "symbol": inst.symbol,
                "display": disp,
                "base": inst.base,
                "name": (cgd or {}).get("name") or inst.name_hint,
                "inst": inst.to_dict(),
                "_inst": inst,
                "cg": cgd,
                "tk": {
                    "price": mid,
                    "mark": float(tk.get("markPrice") or 0),
                    "last": float(tk.get("last") or 0),
                    "bid": bid,
                    "ask": ask,
                    "spread_frac": (ask - bid) / mid if bid and ask and mid else 0.002,
                    "volume_usd": float(tk.get("volumeQuote") or 0),
                    "change24h": float(tk.get("change24h") or 0),
                    "open_interest": float(tk.get("openInterest") or 0),
                    "suspended": bool(tk.get("suspended")),
                },
                "_ticker_raw": tk,
                "errors": [],
            })
            T[-1]["_matcher"] = news.Matcher(inst, (cgd or {}).get("name"))
        for item in global_items:
            text = item.title + " " + item.summary
            for t in T:
                if t["_matcher"].hits(text):
                    item.tickers.append(t["symbol"])
        by_sym = {t["symbol"]: t for t in T}

        # 3. Per-ticker data ---------------------------------------------
        self.stage("data", len(T))
        sem = asyncio.Semaphore(14)

        async def gather_one(t):
            t.setdefault("_candles", {})
            t.setdefault("_derivs", {"venues": []})
            t.setdefault("news", [])
            t.setdefault("social", {})
            t.setdefault("fundamentals", {})
            try:
                await gather_inner(t)
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                t["errors"].append(f"data: {str(exc)[:160]}")
            self.tick("data", f"{t['display']}: {len(t['_candles'])} timeframes, {len(t['news'])} headlines")

        async def gather_inner(t):
            inst = t["_inst"]
            async with sem:
                if self.cancelled:
                    raise Cancelled()
                cands = await asyncio.gather(
                    *(safe(kraken.get_candles(self.f, inst.symbol, tf, n), None, f"candles {tf}") for tf, n in CANDLE_SPECS.items())
                )
                t["_candles"] = {tf: c for tf, c in zip(CANDLE_SPECS, cands) if c is not None and len(c["c"])}
                if not t["_candles"]:
                    t["errors"].append("no price history from Kraken charts API")
                is_crypto = inst.asset_class in ("crypto", "stablecoin")
                q = news.search_query(inst, (t.get("cg") or {}).get("name"))
                bq = (t["cg"] or {}).get("name") or t["display"] if is_crypto else (
                    f"${inst.equity_ticker}" if inst.equity_ticker else inst.name_hint)
                d, srch, bs = await asyncio.gather(
                    safe(D.for_base(inst.base), {"venues": []}, "derivs") if is_crypto else asyncio.sleep(0, {"venues": []}),
                    safe(news.search_news(self.f, q), [], "search"),
                    safe(social.bluesky(self.f, bq, t["_matcher"]), {"ok": False}, "bluesky"),
                )
                t["_derivs"] = d
                items = [i for i in global_items if inst.symbol in i.tickers] + srch
                items = news.dedupe(items)[:30]
                t["news"] = []
                for it in items:
                    dd = it.to_dict()
                    text = it.title + " " + it.summary
                    dd["tags"] = sentiment.event_tags(text)
                    dd["lex"] = round(sentiment.headline_score(text), 2)
                    t["news"].append(dd)
                t["social"] = {"bluesky": bs, "biz": social.biz_mentions(biz, t["_matcher"])}
                fund = {}
                if is_crypto:
                    sym = t["display"]
                    if sym in llama:
                        fund["defillama"] = llama[sym]
                    if sym in trend:
                        fund["trending"] = trend[sym]
                if inst.equity_ticker and inst.equity_ticker in earnings:
                    fund["earnings"] = earnings[inst.equity_ticker]
                t["fundamentals"] = fund

        await asyncio.gather(*(gather_one(t) for t in T))
        self.stage("data", len(T), "done")
        self.health("Google/Bing news search", any(any(n["kind"] == "search" for n in t["news"]) for t in T))
        self.health("Bluesky", sum(1 for t in T if t["social"]["bluesky"].get("ok")) > len(T) // 3,
                    f"{sum(1 for t in T if t['social']['bluesky'].get('ok'))}/{len(T)} queries ok")

        # 4. Quant -------------------------------------------------------
        self.stage("quant", len(T) * 2)
        all_bt = []
        for t in T:
            try:
                t["tech"] = technical.analyze(t["_candles"])
                cost_frac = 2 * s.taker_fee + t["tk"]["spread_frac"]
                t["_bt"] = setups.evaluate(t["_candles"], cost_frac)
                all_bt.append(t["_bt"])
                t["pos"] = positioning.analyze(t["_ticker_raw"], t["_derivs"], t["tk"]["change24h"])
                agg = sentiment.aggregate(t["news"])
                t["news_score_lex"] = agg["score"]
            except Exception as exc:  # noqa: BLE001
                t["errors"].append(f"quant: {exc}")
                t.setdefault("tech", {"ok": False})
                t.setdefault("_bt", {})
                t.setdefault("pos", {})
            self.tick("quant")
        pooled = setups.pool(all_bt)
        for t in T:
            try:
                self._build_plans(t, pooled, eurusd)
            except Exception as exc:  # noqa: BLE001
                t["errors"].append(f"plans: {exc}")
                t["plans"] = {}
            self.tick("quant")
        self.stage("quant", len(T) * 2, "done")

        # Market context (shared by all prompts and the UI).
        ctx = self._market_context(by_sym, fng, glob, macro, poly)
        market_txt = ctx["text"]

        # 5-6. AI ----------------------------------------------------------
        ai_ok = s.llm_enabled
        month = storage.month_usage()
        budget_left_usd = s.monthly_budget_eur * eurusd - month["cost_usd"]
        est = LLM_EST_USD_PER_TICKER * len(T) + 0.01 * s.deep_dive_count
        gem = Gemini(self.f, self.k.gemini, self.scan_id) if (ai_ok and self.k.gemini) else None
        dec = self._decision_client()
        self.budget_left_usd = budget_left_usd
        if gem and budget_left_usd < est:
            self.note(f"Monthly AI budget nearly used ({month['cost_usd'] / eurusd:.2f} EUR of {s.monthly_budget_eur:.0f} EUR): skipping Gemini this scan", "warn")
            gem = None
        if ai_ok and not self.k.gemini:
            self.note("No GEMINI_API_KEY set: running without Gemini synthesis (quant + scraped data only)", "warn")

        if dec:
            self.stage("decision", len(T))
            await self._run_decision(dec, T, market_txt)
            self.stage("decision", len(T), "done")
        else:
            self.stage("decision", 0, "skipped")
        if gem:
            self.stage("synthesis", len(T))
            await self._run_synthesis(gem, T, market_txt)
            self.stage("synthesis", len(T), "done")
        else:
            self.stage("synthesis", 0, "skipped")

        # 7. Combine + size + rank ------------------------------------------
        for t in T:
            self._finalize(t, eurusd)
        ranked = self._rank(T)

        # 8. Deep dive on the top candidates (Google Search grounding).
        if gem and s.deep_dive_count > 0:
            top = [t for t in ranked if t["final"]["tier"] in ("trade", "watch")][: s.deep_dive_count]
            self.stage("deep", len(top))
            await self._run_deep(gem, top, eurusd)
            self.stage("deep", len(top), "done")
            ranked = self._rank(T)
        else:
            self.stage("deep", 0, "skipped")

        self.stage("rank", 1)
        portfolio = self._portfolio(ranked)
        rec_rows = [
            {**t["final"]["plan"], "symbol": t["symbol"], "rank": t["final"]["rank"]}
            for t in ranked if t["final"]["actionable"]
        ][:15]
        storage.save_recs(self.scan_id, rec_rows)
        self.tick("rank")
        self.stage("rank", 1, "done")

        usage = storage.scan_usage(self.scan_id)
        ok = [t for t in T if t.get("tech", {}).get("ok")]
        summary = {
            "scan_id": self.scan_id,
            "finished_at": time.time(),
            "duration_s": round(time.time() - self.t0, 1),
            "eurusd": eurusd,
            "settings": s.to_dict(),
            "coverage": {
                "kraken_perpetuals": len(insts),
                "analysed": len(ok),
                "partial_or_failed": [
                    {"symbol": t["symbol"], "errors": t["errors"]} for t in T if t["errors"] or not t.get("tech", {}).get("ok")
                ],
                "skipped_non_perp": skipped,
                "region_restricted": [t["symbol"] for t in T if not t["inst"]["region_ok"]],
            },
            "market": ctx["data"],
            "portfolio": portfolio,
            "ai": {
                "gemini": bool(gem),
                "gemini_model": s.gemini_model if gem else None,
                "decision": dec.label if dec else None,
                "cost_usd": round(usage.get("usd") or 0, 4),
                "cost_eur": round((usage.get("usd") or 0) / eurusd, 4),
                "calls": usage.get("n") or 0,
                "searches": usage.get("s") or 0,
            },
            "sources": self.source_health,
            "notes": self.notes,
            "counts": {
                "trade": sum(1 for t in T if t["final"].get("tier") == "trade"),
                "watch": sum(1 for t in T if t["final"].get("tier") == "watch"),
                "actionable": sum(1 for t in T if t["final"]["actionable"]),
                "long": sum(1 for t in T if t["final"]["actionable"] and t["final"]["side"] == "long"),
                "short": sum(1 for t in T if t["final"]["actionable"] and t["final"]["side"] == "short"),
            },
            "pooled_base_rates": {
                tf: {k: {"n": v["n"], "win_rate": round(v["win_rate"], 3), "expectancy_r": round(v["expectancy_r"], 3)}
                     for k, v in d.items()} for tf, d in pooled.items()
            },
        }
        results = [self._public(t) for t in ranked]
        return {"summary": summary, "results": results}

    # ---------- helpers ----------
    def _decision_client(self) -> Decision | None:
        s, k = self.s, self.k
        if not s.llm_enabled or s.decision_provider == "off":
            return None
        if s.decision_provider in ("auto", "jev") and k.typesafe:
            return Decision(self.f, "jev", k.typesafe, s.jev_model, self.scan_id)
        if s.decision_provider in ("auto", "gemini") and k.gemini:
            return Decision(self.f, "gemini", k.gemini, "gemini-decision-1", self.scan_id)
        return None

    def _build_plans(self, t: dict, pooled: dict, eurusd: float) -> None:
        bt = t.get("_bt") or {}
        inst = t["_inst"]
        price = t["tk"]["price"] or (t.get("tech") or {}).get("price")
        t["plans"], t["active_setups"] = {}, []
        if not price:
            t["errors"].append("no live price")
            return
        for tf, d in bt.items():
            for spec in setups.SETUPS:
                if spec.name == "baseline":
                    continue
                for side in ("long", "short"):
                    st = d.get(f"{spec.name}:{side}") or {}
                    if st.get("active"):
                        sh = setups.shrunk(st, pooled.get(tf, {}).get(f"{spec.name}:{side}"))
                        t["active_setups"].append({"tf": tf, "setup": spec.name, "label": spec.label, "side": side,
                                                   "n": st.get("n", 0), "win_rate": sh["win_rate"], "expectancy_r": sh["expectancy_r"]})
        pos_score = (t.get("pos") or {}).get("score") or 0.0
        news_score = t.get("news_score_lex") or 0.0
        for side in ("long", "short"):
            best = None
            for tf, d in bt.items():
                if d.get("_atr") is None:
                    continue
                for spec in setups.SETUPS:
                    st = d.get(f"{spec.name}:{side}") or {}
                    if spec.name != "baseline" and not st.get("active"):
                        continue
                    sh = setups.shrunk(st, pooled.get(tf, {}).get(f"{spec.name}:{side}"),
                                       "baseline" if spec.name == "baseline" else "setup")
                    cand = (sh["expectancy_r"], tf, spec, sh)
                    if best is None or cand[0] > best[0]:
                        best = cand
            if best is None:
                # Too little 1h/4h history: fall back to the 15m/1d ATR and the pooled 1h base rate.
                snaps = (t.get("tech") or {}).get("timeframes") or {}
                snap = snaps.get("1h") or snaps.get("15m") or snaps.get("4h") or snaps.get("1d")
                if not snap or not snap.get("atr"):
                    continue
                scale = {"15m": 2.0, "1h": 1.0, "4h": 0.5, "1d": 0.2}
                tf_used = next(k for k in ("1h", "15m", "4h", "1d") if k in snaps)
                atr = snap["atr"] * scale[tf_used]
                spec = setups.SPEC["baseline"]
                sh = setups.shrunk({"n": 0}, pooled.get("1h", {}).get(f"baseline:{side}"), "baseline")
                tf = "1h"
                t["errors"].append("short price history: plan uses market-wide base rates")
            else:
                _, tf, spec, sh = best
                atr = bt[tf]["_atr"]
            hold = spec.hold[tf]
            h_per_bar = setups.TF_HOURS[tf]
            exp_bars = sh.get("median_bars_win") or sh.get("median_bars") or hold / 2
            sgn = 1 if side == "long" else -1
            tilt = float(np.clip(0.03 * pos_score * sgn + 0.03 * news_score * sgn, -0.06, 0.06))
            p_emp = {"win": sh["win_rate"], "loss": sh["loss_rate"], "timeout": sh["timeout_rate"], "r_timeout": sh["avg_r_timeout"]}
            p_quant = _reweight(p_emp, sh["win_rate"] + tilt)
            plan = risk.plan(
                side=side, entry=price, atr=atr, ks=spec.ks, kt=spec.kt,
                max_hold_h=hold * h_per_bar, exp_hold_h=min(hold, exp_bars) * h_per_bar,
                probs=p_quant, inst=inst, spread_frac=t["tk"]["spread_frac"],
                funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"),
                settings=self.s, eurusd=eurusd,
            )
            plan.update({
                "tf": tf, "setup": spec.name, "setup_label": spec.label, "atr": atr, "ks": spec.ks, "kt": spec.kt,
                "hold_bars": hold, "bt_n": sh["n"], "bt_weight_own": sh["weight_own"],
                "p_emp_win": round(sh["win_rate"], 3), "p_emp_loss": round(sh["loss_rate"], 3),
                "p_emp_timeout": round(sh["timeout_rate"], 3), "r_timeout": sh["avg_r_timeout"],
                "e_emp_r": round(sh["expectancy_r"], 3), "p_quant_win": round(p_quant["win"], 3),
                "quant_tilt": round(tilt, 3),
            })
            t["plans"][side] = plan

    def _market_context(self, by_sym, fng, glob, macro, poly) -> dict:
        def tsum(sym):
            t = by_sym.get(sym) or {}
            tech = t.get("tech") or {}
            if not tech.get("ok"):
                return None
            return {"price": t["tk"]["price"], "trend": tech["trend_score"], "momentum": tech["momentum_score"],
                    "chg_24h": t["tk"]["change24h"], "ret_7d": tech.get("returns", {}).get("7d"),
                    "funding_8h_pct": (t.get("pos") or {}).get("kraken_funding_8h_pct")}

        btc, eth = tsum("PF_XBTUSD"), tsum("PF_ETHUSD")
        regime = "unknown"
        if btc:
            tr = btc["trend"]
            regime = "uptrend (risk-on)" if tr > 0.35 else "downtrend (risk-off)" if tr < -0.35 else "range / chop"
        events = [m for m in macro if m["hours_from_now"] <= 96][:8]
        pm = [e for e in poly if e["tag"] == "crypto"][:6] + [e for e in poly if e["tag"] == "economy"][:3]
        data = {"btc": btc, "eth": eth, "regime": regime, "fear_greed": fng, "global": glob,
                "macro_events": events, "polymarket": pm}
        lines = ["MARKET CONTEXT"]
        if btc:
            lines.append(f"  BTC {btc['price']:.0f}, 24h {btc['chg_24h']:+.2f}%, 7d {btc['ret_7d']}%, trend {btc['trend']:+.2f}, regime {regime}")
        if eth:
            lines.append(f"  ETH {eth['price']:.0f}, 24h {eth['chg_24h']:+.2f}%, trend {eth['trend']:+.2f}")
        if fng:
            lines.append(f"  Fear & Greed {fng['value']} ({fng['label']}), 7d avg {fng['avg_7d']:.0f}")
        if glob.get("btc_dominance"):
            lines.append(f"  BTC dominance {glob['btc_dominance']:.1f}%, total crypto mcap 24h {glob.get('total_mcap_change_24h') or 0:+.2f}%")
        for e in events:
            lines.append(f"  Macro: {e['title']} ({e['country']}) in {e['hours_from_now']:.0f}h, forecast {e['forecast']}, previous {e['previous']}")
        for e in pm[:5]:
            mk = "; ".join(f"{m['q']} {m['p_yes'] * 100:.0f}%" for m in e["markets"][:3])
            lines.append(f"  Polymarket: {e['title']}: {mk}")
        return {"data": data, "text": "\n".join(lines)}

    async def _run_decision(self, dec: Decision, T: list[dict], market_txt: str) -> None:
        sem = asyncio.Semaphore(self.s.llm_concurrency)
        failures = 0

        async def one(t):
            nonlocal failures
            if not t.get("plans"):
                self.tick("decision")
                return
            nl = dossier.news_lines(t, 12)
            sl = dossier.social_lines(t, 8)
            state = {
                "asset": f"{t['display']} ({t['name']}), Kraken perpetual {t['symbol']}",
                "market": market_txt,
                "technicals": dossier.technicals(t) + "\n" + dossier.setups_text(t),
                "positioning": dossier.positioning(t),
                "news": "\n".join(nl) or "none",
                "social": "\n".join(sl) or "none",
            }
            qs = prompts.decision_questions(t["display"], len(nl), len(sl), t["plans"])
            async with sem:
                try:
                    ans = await dec.ask(state, qs)
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    t["errors"].append(f"decision model: {str(exc)[:160]}")
                    self.tick("decision")
                    return
            t["decision"] = _digest_decision(ans, t, len(nl))
            self.tick("decision", f"{t['display']}: news {t['decision'].get('news_score', 0):+.2f}")

        await asyncio.gather(*(one(t) for t in T))
        if failures:
            self.note(f"Decision model failed on {failures} tickers", "warn")

    async def _run_synthesis(self, gem: Gemini, T: list[dict], market_txt: str) -> None:
        sem = asyncio.Semaphore(self.s.llm_concurrency)
        failures = 0
        budget_usd = self.budget_left_usd

        async def one(t):
            nonlocal failures
            if not t.get("plans"):
                self.tick("synthesis")
                return
            d = t.get("decision") or {}
            dnote = ""
            if d:
                dnote = (f"DECISION MODEL READINGS: news impact score {d.get('news_score', 0):+.2f} (-1..+1), "
                         f"social tone {d.get('social_score')}, hype prob {d.get('hype')}, serious-negative-event prob "
                         f"{d.get('major_negative')}, major-positive-catalyst prob {d.get('major_positive')}, "
                         f"P(long target first) {d.get('p_long')}, P(short target first) {d.get('p_short')}")
            prompt = dossier.full(t, market_txt, dnote)
            async with sem:
                if gem.spent_usd > budget_usd:
                    self.tick("synthesis")
                    return
                try:
                    out, meta = await gem.generate(
                        self.s.gemini_model, prompt, system=prompts.SYSTEM, schema=prompts.TICKER_SCHEMA,
                        thinking=self.s.gemini_thinking, max_output=3000,
                    )
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    t["errors"].append(f"gemini: {str(exc)[:160]}")
                    self.tick("synthesis")
                    return
            if isinstance(out, dict):
                t["llm"] = out
            self.tick("synthesis", f"{t['display']}: {(out or {}).get('preferred_side', '?')} - {(out or {}).get('headline', '')[:70]}")

        await asyncio.gather(*(one(t) for t in T))
        if failures:
            self.note(f"Gemini failed on {failures} tickers (they keep their quant-only analysis)", "warn")
        self.note(f"Gemini: {gem.calls} calls, ${gem.spent_usd:.3f} this scan")

    async def _run_deep(self, gem: Gemini, top: list[dict], eurusd: float) -> None:
        sem = asyncio.Semaphore(4)

        async def one(t):
            rec = t["final"]["plan"]
            prompt = prompts.deep_prompt(f"{t['display']} ({t['name']})", t["inst"]["asset_class"], rec,
                                         (t.get("llm") or {}).get("headline", ""))
            async with sem:
                try:
                    out, meta = await gem.search_json(self.s.deep_model, prompt, prompts.DEEP_SCHEMA, thinking="low")
                except Exception as exc:  # noqa: BLE001
                    t["errors"].append(f"deep dive: {str(exc)[:160]}")
                    self.tick("deep")
                    return
            if isinstance(out, dict):
                out["sources"] = meta.get("sources", [])[:8]
                out["queries"] = meta.get("queries", [])
                # The same model family already weighed in, so upgrades are halved and capped;
                # downgrades (risk the analysis missed) count in full.
                raw = float(out.get("p_adjust") or 0.0)
                adj = float(np.clip(raw * 0.5, 0.0, 0.05)) if raw > 0 else float(np.clip(raw, -0.15, 0.0))
                out["p_adjust_raw"] = raw
                out["p_adjust"] = adj
                t["deep"] = out
                self._finalize(t, eurusd)
            self.tick("deep", f"{t['display']}: {'view changed' if (out or {}).get('changes_view') else 'confirmed'}")

        await asyncio.gather(*(one(t) for t in top))

    def _finalize(self, t: dict, eurusd: float) -> None:
        """Blend probabilities, size both sides, pick the side with the higher expected value."""
        inst = t["_inst"]
        plans = t.get("plans") or {}
        llm = t.get("llm") or {}
        dec = t.get("decision") or {}
        deep = t.get("deep") or {}
        sized = {}
        for side, p in plans.items():
            p_emp = p["p_emp_win"]
            p_llm = llm.get(f"p_{side}")
            p_dec = dec.get(f"p_{side}")
            parts = [(p_emp, 0.5)]
            if isinstance(p_llm, (int, float)):
                parts.append((float(np.clip(p_llm, 0.03, 0.92)), 0.3))
            if isinstance(p_dec, (int, float)):
                parts.append((float(np.clip(p_dec, 0.03, 0.92)), 0.2))
            if len(parts) == 1:
                p_win = p["p_quant_win"]
            else:
                wsum = sum(w for _, w in parts)
                p_win = sum(v * w for v, w in parts) / wsum
                p_win = float(np.clip(p_win, p_emp - 0.2, p_emp + 0.2))
            if deep and t.get("final", {}).get("side") == side:
                p_win = float(np.clip(p_win + deep.get("p_adjust", 0.0), 0.02, 0.95))
            probs = _reweight({"win": p["p_emp_win"], "loss": p["p_emp_loss"], "timeout": p["p_emp_timeout"],
                               "r_timeout": p["r_timeout"]}, p_win)
            hold_h = p["exp_hold_h"]
            if llm.get("preferred_side") == side and isinstance(llm.get("hold_hours"), (int, float)) and llm["hold_hours"] > 0:
                hold_h = float(min(p["max_hold_h"], max(1.0, llm["hold_hours"])))
            sp = risk.plan(
                side=side, entry=p["entry"], atr=p["atr"], ks=p["ks"], kt=p["kt"], max_hold_h=p["max_hold_h"],
                exp_hold_h=hold_h, probs=probs, inst=inst, spread_frac=t["tk"]["spread_frac"],
                funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"), settings=self.s, eurusd=eurusd,
            )
            sp.update({k: p[k] for k in ("tf", "setup", "setup_label", "p_emp_win", "bt_n", "bt_weight_own", "e_emp_r", "quant_tilt")})
            sp["p_llm"] = p_llm
            sp["p_decision"] = p_dec
            sized[side] = sp
        t["sized"] = sized
        flags: list[str] = []
        if not sized:
            t["final"] = {"tier": "no_edge", "side": "none", "actionable": False, "plan": None, "ev_eur": -1e9, "score": 0,
                          "reasons": ["Analysis incomplete: " + "; ".join(t["errors"][:2])], "flags": []}
            return
        best_side = max(sized, key=lambda k: sized[k]["ev_eur"])
        plan = sized[best_side]
        ev = plan["ev_eur"]
        penalty = 1.0
        if deep.get("event_risk") == "high":
            penalty *= 0.5
            flags.append("Live web check: high event risk inside the holding window")
        elif llm.get("event_risk") == "high":
            penalty *= 0.75
            flags.append("High asset-specific event risk inside the holding window")
        if dec.get("major_negative", 0) and dec["major_negative"] > 0.6 and best_side == "long":
            penalty *= 0.6
            flags.append("Decision model flags a serious negative event")
        vol = t["tk"]["volume_usd"]
        illiquid = vol < self.s.min_volume_usd or plan["notional_usd"] > 0.02 * vol
        if illiquid:
            flags.append(f"Too illiquid for this size: 24h volume ${vol:,.0f}")
        if inst.asset_class == "stablecoin":
            penalty *= 0.2
            flags.append("Stablecoin: tiny moves, low edge")
        earn = (t.get("fundamentals") or {}).get("earnings")
        if earn and earn["days_away"] * 24 <= plan["max_hold_h"] + 24:
            flags.append(f"Earnings on {earn['date']}: inside or close to the holding window")
        if inst.asset_class in ("stock", "index") and plan["max_hold_h"] > 24:
            flags.append("Underlying stock market closes nights/weekends: gap risk on reopen")
        if not inst.region_ok:
            flags.append("Not tradeable on your Kraken platform/region")
        if t["tk"].get("suspended"):
            flags.append("Market suspended")
        if not (t.get("tech") or {}).get("ok"):
            flags.append("Insufficient price history")
        llm_side = llm.get("preferred_side")
        adj_ev = ev * penalty if ev > 0 else ev
        actionable = (
            adj_ev > 0.05
            and plan["expected_r"] > 0.03
            and inst.region_ok
            and not illiquid
            and not t["tk"].get("suspended")
            and (t.get("tech") or {}).get("ok", False)
            and not (llm_side == "none" and plan["expected_r"] < 0.12)
        )
        tier = "no_edge"
        if actionable:
            strong = plan["expected_r"] >= 0.08 and adj_ev >= 0.002 * self.s.capital_eur
            tier = "trade" if strong else "watch"
        elif adj_ev > 0 and plan["expected_r"] > 0.03 and inst.region_ok and not illiquid:
            tier = "watch"
        if llm_side and llm_side != "none" and llm_side != best_side:
            flags.append(f"AI preferred {llm_side.upper()}, but the {best_side.upper()} plan has the higher expected value")
        t["final"] = {
            "tier": tier,
            "side": best_side if actionable else "none",
            "best_side": best_side,
            "actionable": bool(actionable),
            "plan": plan,
            "ev_eur": round(adj_ev, 2),
            "penalty": round(penalty, 2),
            "flags": flags + plan["flags"],
            "score": _attractiveness(adj_ev, self.s.capital_eur, plan["expected_r"]),
        }

    def _rank(self, T: list[dict]) -> list[dict]:
        order = {"trade": 0, "watch": 1, "no_edge": 2}

        def key(t):
            f = t["final"]
            return (order.get(f.get("tier", "no_edge"), 2), -f["ev_eur"], -(f["plan"] or {}).get("expected_r", -9))

        ranked = sorted(T, key=key)
        for i, t in enumerate(ranked, 1):
            t["final"]["rank"] = i
        return ranked

    def _portfolio(self, ranked: list[dict]) -> dict:
        s = self.s
        budget = s.capital_eur * s.max_portfolio_margin_pct
        max_total_risk = s.capital_eur * 0.30
        chosen, used, risk_sum, skipped = [], 0.0, 0.0, []
        rets = {}
        for t in ranked:
            k = (t.get("_candles") or {}).get("1h")
            if k is not None and len(k["c"]) > 170:
                rets[t["symbol"]] = np.diff(np.log(k["c"][-169:]))
        for t in ranked:
            f = t["final"]
            if f.get("tier") != "trade":
                continue
            if len(chosen) >= s.max_positions:
                break
            p = f["plan"]
            if used + p["margin_eur"] > budget + 1e-6:
                skipped.append({"symbol": t["symbol"], "reason": "not enough free margin"})
                continue
            if risk_sum + p["max_loss_eur"] > max_total_risk:
                skipped.append({"symbol": t["symbol"], "reason": "portfolio loss cap (30% of capital) reached"})
                continue
            corr_with = None
            for c in chosen:
                a, b = rets.get(t["symbol"]), rets.get(c["symbol"])
                if a is not None and b is not None and len(a) == len(b):
                    r = float(np.corrcoef(a, b)[0, 1])
                    same_dir = c["side"] == p["side"]
                    if same_dir and r > 0.8:
                        corr_with = (c["symbol"], r)
                        break
            if corr_with:
                skipped.append({"symbol": t["symbol"], "reason": f"{corr_with[1]:.2f} correlated with {corr_with[0]} (same bet)"})
                continue
            chosen.append({"symbol": t["symbol"], "display": t["display"], "side": p["side"], "margin_eur": p["margin_eur"],
                           "leverage": p["leverage"], "max_loss_eur": p["max_loss_eur"], "ev_eur": f["ev_eur"]})
            used += p["margin_eur"]
            risk_sum += p["max_loss_eur"]
        return {
            "positions": chosen,
            "margin_used_eur": round(used, 2),
            "margin_budget_eur": round(budget, 2),
            "total_max_loss_eur": round(risk_sum, 2),
            "total_ev_eur": round(sum(c["ev_eur"] for c in chosen), 2),
            "skipped": skipped[:8],
        }

    def _public(self, t: dict) -> dict:
        """What gets stored and sent to the UI (no raw arrays, no private objects)."""
        chart = {}
        for tf, n in (("4h", 150), ("1h", 120)):
            k = (t.get("_candles") or {}).get(tf)
            if k is not None and len(k["c"]):
                chart[tf] = [[int(k["t"][i]), *(float(f"{k[x][i]:.8g}") for x in ("o", "h", "l", "c"))]
                             for i in range(max(0, len(k["c"]) - n), len(k["c"]))]
        bt = {}
        for tf, d in (t.get("_bt") or {}).items():
            bt[tf] = {k: {kk: (round(vv, 3) if isinstance(vv, float) else vv) for kk, vv in v.items()}
                      for k, v in d.items() if not k.startswith("_") and v.get("n")}
        return {
            "symbol": t["symbol"],
            "display": t["display"],
            "name": t["name"],
            "inst": t["inst"],
            "ticker": t["tk"],
            "cg": t.get("cg"),
            "tech": t.get("tech"),
            "pos": t.get("pos"),
            "news": t.get("news", []),
            "news_score_lex": t.get("news_score_lex"),
            "social": t.get("social"),
            "fundamentals": t.get("fundamentals"),
            "active_setups": t.get("active_setups", []),
            "plans": t.get("sized", {}),
            "backtest": bt,
            "decision": t.get("decision"),
            "llm": t.get("llm"),
            "deep": t.get("deep"),
            "final": t.get("final"),
            "errors": t.get("errors", []),
            "chart": chart,
        }


def _reweight(p: dict, p_win: float) -> dict:
    """Set P(win) and spread the remainder over loss/timeout in their original proportion."""
    p_win = float(np.clip(p_win, 0.01, 0.97))
    rest = p.get("loss", 0) + p.get("timeout", 0)
    share_loss = p["loss"] / rest if rest > 0 else 1.0
    remaining = 1 - p_win
    return {"win": p_win, "loss": remaining * share_loss, "timeout": remaining * (1 - share_loss),
            "r_timeout": p.get("r_timeout", 0.0)}


def _digest_decision(ans: dict, t: dict, n_news: int) -> dict:
    out: dict = {}
    scores, weights, per = [], [], []
    for i in range(1, n_news + 1):
        rel = (ans.get(f"rel_{i}") or {}).get("p")
        imp = ans.get(f"imp_{i}") or {}
        if rel is None or "score" not in imp:
            continue
        val = (imp["score"] - 2) / 2  # 0..4 -> -1..+1
        scores.append(val)
        weights.append(rel)
        per.append({"i": i, "relevance": round(rel, 2), "impact": round(val, 2)})
    news = t.get("news") or []
    for p in per:
        if p["i"] - 1 < len(news):
            news[p["i"] - 1]["ai_relevance"] = p["relevance"]
            news[p["i"] - 1]["ai_impact"] = p["impact"]
    if scores:
        items = news[: n_news]
        agg = sentiment.aggregate([items[p["i"] - 1] for p in per], scores=scores, weights=weights)
        out["news_score"] = agg["score"]
    if "social_tone" in ans:
        out["social_score"] = round((ans["social_tone"]["score"] - 2) / 2, 2)
    for k in ("hype", "major_negative", "major_positive", "p_long", "p_short"):
        if k in ans and "p" in ans[k]:
            out[k] = round(ans[k]["p"], 3)
    return out


def _attractiveness(ev_eur: float, capital: float, e_r: float) -> int:
    x = ev_eur / (0.02 * capital)
    return int(round(max(0.0, min(100.0, 50 + 50 * math.tanh(x)))))
