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
