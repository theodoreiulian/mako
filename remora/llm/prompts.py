"""Prompts, JSON schemas and decision-model questions."""

from __future__ import annotations

from . import decision as dq

SYSTEM = """You are the research desk of a small, aggressive crypto/derivatives trader who trades \
Kraken perpetual futures with 2x-10x leverage and about 200 EUR of capital. Their goal is to \
maximise return, which also means not losing the account.

You get a data dossier for ONE perpetual contract: multi-timeframe technicals, cross-exchange \
positioning (funding, open interest, long/short ratios), news and social chatter, fundamentals \
and market context. It also contains two pre-computed trade plans (LONG and SHORT) with fixed \
stop, target and maximum holding time, plus an empirical backtest of how often that exact plan \
reached its target before its stop on this contract's own recent history (shrunk toward the \
cross-market base rate).

Your job is to judge each plan and write the analysis.
Rules:
- Probabilities: start from the empirical P(target first) shown for each plan. Move away from it \
only for concrete reasons in the dossier (fresh catalyst, news flow, crowded positioning, event \
risk, regime). Typical adjustments are within +/-0.10; more than +/-0.20 needs an exceptional, \
specific reason. Be calibrated, not hopeful. With a 2:1 target/stop, about 0.33 is break-even.
- If there is no edge either way, set preferred_side to "none". "none" is a normal, frequent answer.
- News: judge materiality and whether it is already priced in (compare with the price move). \
Old or generic news (price recaps, "X price prediction" articles) carries little weight.
- Event risk: "high" only for ASSET-SPECIFIC events inside the holding window (hack/exploit, \
delisting, large token unlock, earnings, court ruling, governance vote). Market-wide macro releases \
(FOMC, CPI, jobs) affect everything equally: at most "medium", and only if inside the window.
- Position size, margin and leverage are computed afterwards by a deterministic risk engine from \
your probabilities. Never recommend or mention leverage, margin or position size.
- Write for a trader: specific, numeric, no filler. Cite the numbers you rely on.
"""

TICKER_SCHEMA = {
    "type": "object",
    "properties": {
        "preferred_side": {"type": "string", "enum": ["long", "short", "none"]},
        "p_long": {"type": "number", "description": "Probability (0-1) that the LONG plan hits its target before its stop within its max hold."},
        "p_short": {"type": "number", "description": "Probability (0-1) that the SHORT plan hits its target before its stop within its max hold."},
        "conviction": {"type": "integer", "description": "1 (weak) to 5 (very strong) for the preferred side."},
        "headline": {"type": "string", "description": "One-line verdict, max 110 characters."},
        "thesis": {"type": "string", "description": "3-5 sentences: the core reasoning for the preferred side (or why no trade)."},
        "bull_points": {"type": "array", "items": {"type": "string"}, "description": "Up to 4 concrete bullish factors."},
        "bear_points": {"type": "array", "items": {"type": "string"}, "description": "Up to 4 concrete bearish factors."},
        "news_bias": {"type": "string", "enum": ["bullish", "bearish", "neutral", "mixed", "none"]},
        "news_read": {"type": "string", "description": "2-3 sentences on what news/social flow says and whether it is priced in."},
        "catalysts": {"type": "array", "items": {"type": "string"}, "description": "Upcoming or ongoing catalysts with timing."},
        "event_risk": {"type": "string", "enum": ["none", "low", "medium", "high"]},
        "event_risk_note": {"type": "string"},
        "hold_hours": {"type": "integer", "description": "Suggested holding time in hours for the preferred side (<= the plan's max hold)."},
        "invalidation": {"type": "string", "description": "What would prove the thesis wrong before the stop is hit."},
        "justification": {"type": "string", "description": "2-4 sentences for the trader: why this side, this probability and this holding time, citing numbers. No leverage or sizing advice."},
    },
    "required": ["preferred_side", "p_long", "p_short", "conviction", "headline", "thesis", "bull_points",
                 "bear_points", "news_bias", "news_read", "catalysts", "event_risk", "event_risk_note",
                 "hold_hours", "invalidation", "justification"],
}

DEEP_SCHEMA = {
    "type": "object",
    "properties": {
        "fresh_findings": {"type": "array", "items": {"type": "string"},
                           "description": "New, dated facts from the search that matter for this trade."},
        "changes_view": {"type": "boolean"},
        "p_adjust": {"type": "number", "description": "Adjustment to P(target first) for the recommended side, between -0.15 and 0.15."},
        "event_risk": {"type": "string", "enum": ["none", "low", "medium", "high"]},
        "summary": {"type": "string", "description": "2-3 sentences: does the live web confirm or contradict the trade?"},
    },
    "required": ["fresh_findings", "changes_view", "p_adjust", "event_risk", "summary"],
}


def deep_prompt(asset: str, kind: str, rec: dict, analysis_headline: str) -> str:
    side = rec["side"].upper()
    return f"""You are the risk manager reviewing a trade idea before it is placed. Be skeptical: your job is \
to find what the existing analysis missed, especially reasons the trade could fail.

Trade idea: {side} {asset} ({kind}) perpetual. Entry {rec['entry']}, stop {rec['stop']}, target {rec['target']}, \
max hold {rec['max_hold_h']}h. Current estimate P(target before stop) = {rec['p_win']:.2f}.
The analysis so far says: {analysis_headline}

Search the web for news and discussion from the last 72 hours (today is the reference date) about {asset}: \
breaking news, exchange listings or delistings, hacks/exploits, token unlocks, legal or regulatory actions, \
earnings or macro events inside the holding window, large fund/whale flows, and sentiment shifts on \
X/Twitter or Reddit as reported by news sites.

p_adjust: 0 unless you found concrete, dated, fresh evidence the analysis did not already include. Negative \
when the evidence argues against the {side} trade, positive only when it clearly strengthens it. Evidence \
that the move has already happened or is widely known is NOT a reason to raise the probability."""


SENTIMENT_LEVELS = ["Strongly negative", "Negative", "Neutral", "Positive", "Strongly positive"]


def decision_questions(asset: str, n_headlines: int, n_posts: int, plans: dict) -> dict:
    q: dict = {}
    for i in range(1, n_headlines + 1):
        q[f"rel_{i}"] = dq.noul(f"Headline [N{i}] in `news` is mainly about {asset} itself, not a list, recap or passing mention.")
        q[f"imp_{i}"] = dq.score(f"Likely effect of headline [N{i}] in `news` on {asset}'s price over the next 1-3 days.", SENTIMENT_LEVELS)
    if n_posts:
        q["social_tone"] = dq.score(f"Overall tone of the posts in `social` toward {asset}.", SENTIMENT_LEVELS)
        q["hype"] = dq.noul(f"The posts in `social` show euphoric hype or FOMO about {asset}.")
    if n_headlines:
        q["major_negative"] = dq.noul(
            f"`news` reports a hack, exploit, delisting, lawsuit, insolvency or similar serious negative event for {asset} in the last 72 hours.")
        q["major_positive"] = dq.noul(
            f"`news` reports a major positive catalyst for {asset} (exchange listing, ETF approval, large partnership, strong earnings) in the last 72 hours.")
    for side in ("long", "short"):
        p = plans.get(side)
        if p:
            q[f"p_{side}"] = dq.noul(
                f"Given `market`, `technicals`, `positioning` and `news`, a {side.upper()} position on {asset} entered now at "
                f"{p['entry']} reaches {p['target']} before {p['stop']} within {p['max_hold_h']:.0f} hours.")
    return q
