"""Optional Gemini equity research & live Google Search deep-dive for Crash Dips.

Strictly respects Remora's monthly AI budget and degrades cleanly when no GEMINI_API_KEY is set.
"""

from __future__ import annotations

import json
from typing import Any

from ..llm.gemini import Gemini

CRASH_SYSTEM = """You are an institutional equity research strategist advising a retail investor \
buying the dip on SPOT tokenized stocks (Kraken xStocks, zero leverage, 30-90 day swing/position horizon) \
during the November 2026 tech-led stock market crash.

Your job is to evaluate ONE crashed stock or ETF using the provided top-down macro context, \
fundamentals, valuation, technicals, empirical dip-bounce history, and news.
Key discipline:
- Separate clean sympathy / CTA / multiple-compression dislocations on fortress balance sheets \
  from structurally impaired falling knives (SEC probes, CEO exits, guidance cuts, negative-FCF debt traps).
- Never recommend leverage, futures, or options — this is 100% spot equity accumulation via staggered tranches.
- Cite specific numbers from the dossier. Be concise, calibrated, and skeptical.
"""

CRASH_TICKER_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["strong_buy", "accumulate", "speculative", "defensive", "avoid"]},
        "score_adjust": {"type": "number", "description": "Adjustment to quantitative dip score, between -12 and +10."},
        "headline": {"type": "string", "description": "One-line investment verdict, max 110 characters."},
        "thesis": {"type": "string", "description": "3-5 sentences explaining why this dip is or is not worth buying on spot right now."},
        "crash_cause": {"type": "string", "description": "1-2 sentences: why specifically did this ticker fall during the Nov 2026 crash (sympathy/CTA vs company-specific)?"},
        "bull_points": {"type": "array", "items": {"type": "string"}, "description": "3-4 concrete bullish facts."},
        "bear_points": {"type": "array", "items": {"type": "string"}, "description": "3-4 concrete risks / bear points."},
        "entry_strategy": {"type": "string", "description": "1-2 sentences on how to stage spot tranches around upcoming catalysts (CTA selling, Dec 8-9 FOMC, earnings)."},
        "catalysts": {"type": "array", "items": {"type": "string"}, "description": "Upcoming dated catalysts or milestones."},
    },
    "required": [
        "verdict", "score_adjust", "headline", "thesis", "crash_cause",
        "bull_points", "bear_points", "entry_strategy", "catalysts",
    ],
}

RESEARCH_DEEP_SCHEMA = {
    "type": "object",
    "properties": {
        "fresh_findings": {"type": "array", "items": {"type": "string"}, "description": "4-6 dated recent developments from live search relevant to buying the dip."},
        "structural_risk": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "dip_verdict": {"type": "string", "description": "3-4 sentences synthesizing the live web evidence with the stock's crash dislocation and fundamentals."},
        "key_levels_or_events": {"type": "array", "items": {"type": "string"}, "description": "Key upcoming dates (earnings, FOMC, regulatory hearings) to watch."},
    },
    "required": ["fresh_findings", "structural_risk", "dip_verdict", "key_levels_or_events"],
}


def build_ticker_dossier(item: dict, macro: dict) -> str:
    """Compact structured text dossier for Gemini equity dip synthesis."""
    t = item.get("tech") or {}
    s = item.get("summary") or {}
    f = item.get("financials") or {}
    a = item.get("analysts") or {}
    p = item.get("spot_plan") or {}
    bt = item.get("dip_backtest") or {}
    cat = item.get("catalysts") or {}
    diag = (macro.get("diagnosis") or {})

    lines = [
        f"TICKER: {item['underlying']} ({item['name']}) | Kraken xStock: {item.get('xstock')} ({item.get('inst', {}).get('tradability')})",
        f"SECTOR: {s.get('sector')} / {s.get('industry')} | Market Cap: ${((s.get('market_cap') or 0)/1e9):.1f}B | Archetype: {item.get('archetype')}",
        f"MACRO REGIME: {diag.get('phase')} | {diag.get('headline')}",
        "",
        f"CRASH & TECHNICALS: Price ${t.get('price')} | 1d {t.get('ret_1d')}% | 1w {t.get('ret_1w')}% | 1m {t.get('ret_1m')}% | DD from 52w high {t.get('dd_52w')}% | RSI14 {t.get('rsi14')} | vs SMA50 {t.get('vs_sma50')}% | vs SMA200 {t.get('vs_sma200')}% | Vol ratio {t.get('vol_ratio')}x",
        f"VALUATION: Trailing P/E {s.get('pe_trailing')} | Fwd P/E {s.get('pe_forward')} | PEG {(a.get('peg') or {}).get('peg')} | Street Target mean ${(a.get('targets') or {}).get('mean')} (low ${(a.get('targets') or {}).get('low')}, high ${(a.get('targets') or {}).get('high')}) | Buys {(a.get('targets') or {}).get('buy')}/{(a.get('targets') or {}).get('total')}",
        f"FUNDAMENTALS: Rev growth YoY {f.get('rev_growth_yoy_pct')}% | Gross margin {f.get('gross_margin_pct')}% | Op margin {f.get('op_margin_pct')}% | FCF margin {f.get('fcf_margin_pct')}% | Net cash ${((f.get('net_cash') or 0)/1e9):.1f}B | Current ratio {f.get('current_ratio')} | EPS beats 4Q {(a.get('earnings') or {}).get('beats_4q')}/4",
        f"QUANT SCORE: {item.get('score')}/100 | Pillars: {json.dumps(item.get('pillars'))} | Quant Tier: {item.get('tier')}",
        f"EMPIRICAL DIP BACKTEST: n={bt.get('n')} | 20d win rate {round((bt.get('win_20d') or 0)*100)}% | 20d median {bt.get('med_20d_pct')}% | 20d MAE {bt.get('mae_20d_pct')}%",
        f"SPOT PLAN: Avg entry ${p.get('avg_entry')} | Target ${p.get('target')} (+{p.get('upside_pct')}%) | Stop ref ${p.get('invalidation')} (-{p.get('downside_to_stop_pct')}%) | R:R {p.get('rr')}:1",
        f"DETECTED RED FLAGS: {'; '.join(r['label'] + ': ' + r['detail'] for r in cat.get('red_flags', [])) or 'None'}",
        "RECENT NEWS:",
    ]
    for n in (item.get("news") or [])[:8]:
        lines.append(f"  - [{n.get('source')}] {n.get('title')}")
    return "\n".join(lines)


async def synthesize_candidate(gem: Gemini, model: str, thinking: str, item: dict, macro: dict) -> dict | None:
    prompt = build_ticker_dossier(item, macro)
    out, _meta = await gem.generate(
        model,
        prompt,
        system=CRASH_SYSTEM,
        schema=CRASH_TICKER_SCHEMA,
        thinking=thinking,
        max_output=2200,
    )
    return out if isinstance(out, dict) else None


async def deep_research_web(gem: Gemini, model: str, item: dict) -> dict | None:
    u = item["underlying"]
    name = item["name"]
    t = item.get("tech") or {}
    prompt = (
        f"You are an institutional equity analyst researching whether to BUY THE DIP on spot shares of "
        f"{name} ({u}) right now following the November 2026 stock market crash.\n"
        f"Current price: ${t.get('price')}, 1w change: {t.get('ret_1w')}%, drawdown from 52w high: {t.get('dd_52w')}%.\n"
        f"Quant Dip Score: {item.get('score')}/100 ({item.get('tier')} — {item.get('archetype')}).\n\n"
        f"Search the web for the latest news (past 10 days) on {name} ({u}): earnings results & guidance, "
        f"SEC/DOJ/regulatory inquiries, leadership changes, Wall Street analyst upgrades/downgrades or price target changes, "
        f"data-center/AI capex impact, and whether analysts view the selloff as an oversold buying opportunity or structural impairment."
    )
    out, meta = await gem.search_json(model, prompt, RESEARCH_DEEP_SCHEMA, thinking="low")
    if isinstance(out, dict):
        out["sources"] = (meta.get("sources") or [])[:8]
        out["queries"] = meta.get("queries") or []
        return out
    return None


PERP_CRASH_SYSTEM = """You are a senior quantitative derivatives strategist advising a disciplined trader \
on Kraken Perpetual Futures (both LONG and SHORT, isolated margin, 2x-10x leverage) during an active \
market crash and relief-bounce volatility regime.

Your job is to evaluate ONE perpetual contract using the top-down macro/crash sub-regime, cross-exchange \
positioning (funding, OI, L/S ratios, taker flow), multi-timeframe technicals, fundamentals/tokenomics, \
empirical crash backtests, and live news.
Key discipline:
- Evaluate BOTH LONG and SHORT plans critically. Explicitly flag and downgrade (via negative `score_adjust`, \
`preferred_side: "none"`, or `event_risk: "high"`) any of these high-risk traps:
  1. Oversold bottom-short traps (`vs_sma50 <= -30%`, `1d RSI < 30`, `pos_in_range < 10%`), where selling is exhausted and violent snapbacks occur.
  2. Thin Kraken OI vs global OI funding spikes (`oi_usd_kraken` tiny relative to `oi_usd_total` while Kraken funding diverges from cross-venue funding).
  3. Low-float / high-FDV altcoin short-squeeze traps (`FDV/MCap >= 3x`, low circulating supply) — never treat low float as a safe short catalyst.
  4. Active parabolic squeezes (`+12%` 24h / extended far above 4h EMA) or blow-off tops / falling-knife longs without negative-funding squeeze fuel.
- Position size, margin, and leverage are computed deterministically by the risk engine. Never propose \
different leverage or margin numbers; adjust conviction honestly via `score_adjust` in [-8, +8].
- Cite concrete numbers from the dossier. Be concise, skeptical, and actionable."""

PERP_CRASH_SCHEMA = {
    "type": "object",
    "properties": {
        "preferred_side": {"type": "string", "enum": ["long", "short", "none"]},
        "score_adjust": {"type": "number", "description": "Adjustment to quantitative conviction score, between -8 and +8."},
        "headline": {"type": "string", "description": "One-line perpetual verdict, max 110 characters."},
        "thesis": {"type": "string", "description": "3-5 sentences on why LONG, SHORT, or NO TRADE fits current crash dynamics."},
        "crash_cause": {"type": "string", "description": "1-2 sentences on the specific crash/rebound driver and funding/OI dynamic."},
        "bull_points": {"type": "array", "items": {"type": "string"}, "description": "2-4 concrete bullish/long factors."},
        "bear_points": {"type": "array", "items": {"type": "string"}, "description": "2-4 concrete bearish/short or risk factors."},
        "entry_strategy": {"type": "string", "description": "1-2 sentences on trigger, invalidation, and catalyst timing."},
        "catalysts": {"type": "array", "items": {"type": "string"}, "description": "Key upcoming dated catalysts or risks."},
        "event_risk": {"type": "string", "enum": ["none", "low", "medium", "high"]},
    },
    "required": [
        "preferred_side", "score_adjust", "headline", "thesis", "crash_cause",
        "bull_points", "bear_points", "entry_strategy", "catalysts", "event_risk",
    ],
}


def build_perp_dossier(item: dict, macro: dict) -> str:
    """Compact structured text dossier for Gemini perpetual crash synthesis."""
    inst = item.get("inst") or {}
    cm = item.get("crash_metrics") or {}
    tech = item.get("tech") or {}
    pos = item.get("pos") or {}
    plans = item.get("plans") or {}
    cat = item.get("catalysts") or {}
    reg = macro.get("perp_regime") or {}
    diag = macro.get("diagnosis") or {}
    cg = item.get("cg") or {}
    eq = item.get("equity_score") or {}

    lines = [
        f"PERP CONTRACT: {item.get('display')} ({item.get('symbol')}) | {item.get('name')} | class={inst.get('asset_class')} / {inst.get('category')} | group={item.get('group')}",
        f"MACRO & REGIME: {reg.get('label') or diag.get('phase')} | {diag.get('headline')} | F&G {(macro.get('fng') or {}).get('value')}",
        (
            f"PRICE & CRASH: Price {cm.get('price')} | 24h {cm.get('ret_24h')}% | 7d {cm.get('ret_7d')}% | DD from peak {cm.get('dd_from_peak')}% | "
            f"PosInRange {cm.get('pos_in_range')}% | Rebound from 7d low {cm.get('rebound_from_low_7d_pct')}% | "
            f"vs SMA50_1d {cm.get('vs_sma50_1d_pct')}% | vs EMA20_4h {cm.get('vs_ema20_4h_atr')} ATR | "
            f"4h RSI {cm.get('rsi_4h')} | 1d RSI {cm.get('rsi_1d')} | 4h ATR {cm.get('atr_4h_pct')}% | AnnVol30d {cm.get('ann_vol_30d')}% | "
            f"48h Tail95 up/dn +{cm.get('tail_up_48h_pct')}% / -{cm.get('tail_dn_48h_pct')}%"
        ),
        f"TECHNICALS: Trend {tech.get('trend_score')} | Mom {tech.get('momentum_score')} | Support {(cm.get('support') or [])[:2]} | Resistance {(cm.get('resistance') or [])[:2]}",
        f"POSITIONING: Kraken 8h fund {pos.get('kraken_funding_8h_pct')}% | Cross fund {pos.get('cross_funding_8h_pct')}% | Kraken OI ${((pos.get('oi_usd_kraken') or 0)/1e6):.2f}M / Total OI ${((pos.get('oi_usd_total') or 0)/1e6):.1f}M | OI 24h {pos.get('oi_change_24h_pct')}% | L/S {pos.get('ls_ratio_accounts')} | Taker 6h {pos.get('taker_buy_sell_6h')} | PosScore {pos.get('score')}",
    ]
    if cg:
        lines.append(f"CRYPTO DATA: Rank #{cg.get('rank')} | MCap ${((cg.get('market_cap') or 0)/1e9):.2f}B | FDV ${((cg.get('fdv') or 0)/1e9):.2f}B | Circ {(cg.get('circulating_ratio') or 0)*100:.0f}%")
    if eq:
        lines.append(f"EQUITY FUNDAMENTALS: DipScore {eq.get('score')} ({eq.get('tier')}) | Pillars {json.dumps(eq.get('pillars'))}")
    for sd in ("long", "short"):
        p = plans.get(sd)
        if p:
            lines.append(
                f"PLAN {sd.upper()} [{p.get('strategy_label')}]: entry {p.get('entry')}, stop {p.get('stop')} (-{p.get('stop_pct')}%), "
                f"target {p.get('target')} (+{p.get('target_pct')}%), liq {p.get('liquidation')} | P(win) {p.get('p_win')}, "
                f"E[R] {p.get('expected_r'):+.2f}R, Margin {p.get('margin_eur')}€ @ {p.get('leverage')}x, "
                f"EV {p.get('ev_eur'):+.2f}€, Gain {p.get('profit_at_target_eur')}€, Loss {p.get('max_loss_eur')}€"
            )
    lines.append(f"QUANT RECOMMENDATION: {item.get('recommended_side')} ({item.get('tier')}) | Score {item.get('score')}/100 | Archetype {item.get('archetype')}")
    lines.append(f"QUANT FLAGS: {'; '.join(item.get('flags') or []) or 'None'}")
    lines.append(f"RED FLAGS: {'; '.join(r['label'] for r in cat.get('red_flags', [])) or 'None'} | BULL CUES: {'; '.join(c['label'] for c in cat.get('bull_cues', [])) or 'None'}")
    lines.append("RECENT NEWS:")
    for n in (item.get("news") or [])[:8]:
        lines.append(f"  - [{n.get('source')}] {n.get('title')}")
    return "\n".join(lines)


async def synthesize_perp_candidate(gem: Gemini, model: str, thinking: str, item: dict, macro: dict) -> dict | None:
    prompt = build_perp_dossier(item, macro)
    out, _meta = await gem.generate(
        model,
        prompt,
        system=PERP_CRASH_SYSTEM,
        schema=PERP_CRASH_SCHEMA,
        thinking=thinking,
        max_output=2200,
    )
    return out if isinstance(out, dict) else None


async def deep_research_perp_web(gem: Gemini, model: str, item: dict) -> dict | None:
    disp = item.get("display") or item.get("symbol")
    name = item.get("name") or disp
    cm = item.get("crash_metrics") or {}
    rec_side = item.get("best_side") or "long"
    prompt = (
        f"You are a derivatives risk strategist reviewing a {rec_side.upper()} perpetual futures setup on "
        f"{name} ({disp} / {item.get('symbol')}) during today's market crash/rebound volatility.\n"
        f"Price: {cm.get('price')}, 24h: {cm.get('ret_24h')}%, 7d: {cm.get('ret_7d')}%, Peak DD: {cm.get('dd_from_peak')}%.\n"
        f"Quant Score: {item.get('score')}/100 ({item.get('tier')} — {item.get('archetype')}).\n\n"
        f"Search the web for breaking developments in the last 72 hours (news, hacks/exploits, exchange listings/delistings, "
        f"token unlocks, SEC/regulatory news, CEO/earnings updates, institutional ETF flows, or macro shocks) that could "
        f"invalidate or accelerate a {rec_side.upper()} perpetual position over the next 1–5 days."
    )
    out, meta = await gem.search_json(model, prompt, RESEARCH_DEEP_SCHEMA, thinking="low")
    if isinstance(out, dict):
        out["sources"] = (meta.get("sources") or [])[:8]
        out["queries"] = meta.get("queries") or []
        out["verdict"] = out.get("structural_risk") or "checked"
        out["summary"] = out.get("dip_verdict") or ""
        out["fresh_catalysts"] = out.get("fresh_findings") or []
        return out
    return None
