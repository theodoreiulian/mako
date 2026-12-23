"""Compact text renderings of a ticker's data, used as LLM / decision-model input."""

from __future__ import annotations

import time


def _f(x, nd=2, pct=False, sign=False):
    if x is None:
        return "n/a"
    try:
        s = f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}"
    except (TypeError, ValueError):
        return str(x)
    return s + ("%" if pct else "")


def _usd(x):
    if not x:
        return "n/a"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(x) >= div:
            return f"${x / div:.1f}{suf}"
    return f"${x:.0f}"


def _age(ts):
    h = (time.time() - ts) / 3600
    return f"{h:.0f}h ago" if h >= 1 else f"{h * 60:.0f}m ago"


def header(t: dict) -> str:
    inst = t["inst"]
    cg = t.get("cg") or {}
    name = t.get("name") or inst["name_hint"]
    lines = [
        f"ASSET: {t['display']} ({name}) | contract {t['symbol']} | class {inst['asset_class']} / {inst['category']}",
        f"Kraken max leverage {inst['max_leverage']:g}x, maintenance margin {inst['maint_margin'] * 100:.1f}%, "
        f"listed since {inst['opening_date'][:10]}",
    ]
    tk = t.get("tk") or {}
    tech = t.get("tech") or {}
    ret = tech.get("returns", {})
    lines.append(
        f"PRICE {tk.get('price')} | 24h {_f(tk.get('change24h'), 2, True, True)} | 7d {_f(ret.get('7d'), 1, True, True)} | "
        f"30d {_f(ret.get('30d'), 1, True, True)} | 90d {_f(ret.get('90d'), 1, True, True)} | "
        f"realized vol 30d {_f(tech.get('realized_vol_30d'), 0)}% annualised"
    )
    lines.append(
        f"LIQUIDITY Kraken 24h volume {_usd(tk.get('volume_usd'))}, Kraken OI {_usd((t.get('pos') or {}).get('oi_usd_kraken'))}, "
        f"spread {_f((tk.get('spread_frac') or 0) * 100, 3)}%"
    )
    if cg:
        lines.append(
            f"COINGECKO rank #{cg.get('rank')}, mcap {_usd(cg.get('market_cap'))}, FDV {_usd(cg.get('fdv'))}, "
            f"circulating/total {_f((cg.get('circulating_ratio') or 0) * 100, 0)}%, {_f(cg.get('ath_change_pct'), 0)}% from ATH"
        )
    fund = t.get("fundamentals") or {}
    if fund.get("defillama"):
        d = fund["defillama"]
        lines.append(f"DEFI TVL {_usd(d['tvl'])} ({d['protocol']}), 1d {_f(d.get('tvl_change_1d'), 1, True, True)}, 7d {_f(d.get('tvl_change_7d'), 1, True, True)}")
    if fund.get("earnings"):
        e = fund["earnings"]
        lines.append(f"EARNINGS {e['date']} ({e['days_away']} days away, {e.get('time') or 'time n/a'})")
    if fund.get("trending"):
        lines.append("TRENDING " + "; ".join(fund["trending"]["sources"]))
    return "\n".join(lines)


def technicals(t: dict) -> str:
    tech = t.get("tech") or {}
    if not tech.get("ok"):
        return "TECHNICALS: insufficient price history"
    lines = [f"TECHNICALS (multi-timeframe trend {_f(tech['trend_score'], 2, sign=True)}, momentum "
             f"{_f(tech['momentum_score'], 2, sign=True)}, timeframe agreement {tech['tf_agreement'] * 100:.0f}%)"]
    for tf, s in tech["timeframes"].items():
        lines.append(
            f"  {tf}: trend {_f(s['trend_score'], 2, sign=True)} mom {_f(s['momentum_score'], 2, sign=True)} RSI {s['rsi']} "
            f"ADX {s['adx']} ATR {s['atr_pct']}% BBwidth pctile {s['bb_width_pctile']} relVol {s['rel_volume']} "
            f"distEMA20 {s['dist_ema20_atr']}ATR range-pos {s['donchian_pos']} ROC5 {s['roc_5']}% supertrend {s['supertrend']:+d}"
        )
    if tech.get("signals"):
        lines.append("  signals: " + "; ".join(tech["signals"][:10]))
    lv = tech.get("levels") or {}
    if lv:
        lines.append(f"  support {lv.get('support')} | resistance {lv.get('resistance')} | 30d range {lv.get('low_30d')} - {lv.get('high_30d')}")
    return "\n".join(lines)


def positioning(t: dict) -> str:
    p = t.get("pos") or {}
    if not p:
        return "POSITIONING: n/a"
    lines = [
        f"POSITIONING funding Kraken {_f(p.get('kraken_funding_8h_pct'), 4)}%/8h (APR {_f(p.get('kraken_funding_apr_pct'), 1)}%), "
        f"next {_f(p.get('kraken_predicted_8h_pct'), 4)}%/8h, other venues avg {_f(p.get('cross_funding_8h_pct'), 4)}%/8h "
        f"({', '.join(p.get('venues') or []) or 'none'})",
        f"  OI total {_usd(p.get('oi_usd_total'))}, OI 24h {_f(p.get('oi_change_24h_pct'), 1, True, True)}, 4h {_f(p.get('oi_change_4h_pct'), 1, True, True)}; "
        f"L/S accounts {p.get('ls_ratio_accounts')}, top traders L/S {p.get('ls_ratio_top_positions')}, taker buy/sell 6h {p.get('taker_buy_sell_6h')}; "
        f"positioning score {_f(p.get('score'), 2, sign=True)}",
    ]
    if p.get("notes"):
        lines.append("  " + "; ".join(p["notes"]))
    return "\n".join(lines)


def setups_text(t: dict) -> str:
    lines = []
    act = t.get("active_setups") or []
    if act:
        lines.append("ACTIVE SETUPS: " + "; ".join(
            f"{a['tf']} {a['label']} {a['side']} (own history n={a['n']}, win {a['win_rate'] * 100:.0f}%, E={a['expectancy_r']:+.2f}R)"
            for a in act))
    else:
        lines.append("ACTIVE SETUPS: none (plans below use the unconditional base rate)")
    for side in ("long", "short"):
        p = (t.get("plans") or {}).get(side)
        if not p:
            continue
        lines.append(
            f"PLAN {side.upper()} [{p['setup_label']} on {p['tf']}]: entry {p['entry']}, stop {p['stop']} ({p['stop_pct']}%), "
            f"target {p['target']} ({p['target_pct']}%), max hold {p['max_hold_h']:.0f}h; empirical P(target first) "
            f"{p['p_emp_win']:.2f}, P(stop first) {p['p_emp_loss']:.2f}, timeout {p['p_emp_timeout']:.2f} "
            f"(n={p['bt_n']} own trades, {p['bt_weight_own'] * 100:.0f}% weight on own history); costs {p['cost_pct']}% incl. funding"
        )
    return "\n".join(lines)


def news_lines(t: dict, limit: int = 14) -> list[str]:
    out = []
    for i, n in enumerate((t.get("news") or [])[:limit], 1):
        tags = f" [{', '.join(n['tags'])}]" if n.get("tags") else ""
        out.append(f"[N{i}] {_age(n['ts'])} | {n['source']} | {n['title']}{tags}")
    return out


def social_lines(t: dict, limit: int = 8) -> list[str]:
    s = t.get("social") or {}
    bs = s.get("bluesky") or {}
    out = []
    for i, p in enumerate((bs.get("samples") or [])[:limit], 1):
        out.append(f"[S{i}] {_age(p['ts'])} likes {p['likes']} reposts {p['reposts']}: {p['text'][:220]}")
    return out


def social_summary(t: dict) -> str:
    s = t.get("social") or {}
    bs, biz = s.get("bluesky") or {}, s.get("biz") or {}
    parts = []
    if bs.get("ok"):
        parts.append(f"Bluesky {bs.get('posts_24h', 0)} matching posts in 24h ({bs.get('posts_48h', 0)} in 48h), engagement {bs.get('engagement_48h', 0)}")
    if biz:
        parts.append(f"4chan /biz/ {biz.get('threads', 0)} live threads mention it ({biz.get('replies', 0)} replies)")
    return "SOCIAL: " + ("; ".join(parts) if parts else "no data")


def full(t: dict, market: str, decision_note: str = "") -> str:
    blocks = [header(t), technicals(t), positioning(t), setups_text(t)]
    nl = news_lines(t)
    blocks.append("NEWS (newest first, last 72h):\n" + ("\n".join(nl) if nl else "none found"))
    sl = social_lines(t)
    blocks.append(social_summary(t) + ("\n" + "\n".join(sl) if sl else ""))
    if decision_note:
        blocks.append(decision_note)
    blocks.append(market)
    return "\n\n".join(blocks)
