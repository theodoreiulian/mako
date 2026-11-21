"""Deep equity data collector for Kraken xStocks & any US equity/ETF via Nasdaq API,
Kraken Spot OHLC, and Google/Bing News."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..analysis import sentiment
from ..net import Fetcher, safe
from ..sources import news as news_src
from .macro import SECTOR_NAME_TO_ETF
from .universe import XStockInstrument, fetch_kraken_spot_ohlc

NASDAQ_API = "https://api.nasdaq.com/api"
NQ_HDR = {"Accept": "application/json"}

_SCREENER_CACHE: tuple[float, dict[str, dict]] | None = None
_SCREENER_LOCK: asyncio.Lock | None = None


def _num(s: Any) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s) if np.isfinite(s) else None
    t = str(s).strip().replace("$", "").replace(",", "").replace("%", "")
    if not t or t in ("N/A", "--", "-", "nan", "None", "NA"):
        return None
    # Handle parentheses for negatives e.g. "(1,234)"
    if t.startswith("(") and t.endswith(")"):
        t = "-" + t[1:-1]
    try:
        return float(t)
    except ValueError:
        return None


def _parse_range_pair(s: str | None) -> tuple[float | None, float | None]:
    """Parse '$239.00/$92.11' or '92.11 - 239.00' -> (high, low)."""
    if not s or s in ("N/A", "--"):
        return None, None
    nums = [_num(p) for p in re.split(r"[/\-–]", str(s)) if p.strip()]
    nums = [x for x in nums if x is not None]
    if len(nums) >= 2:
        return max(nums[0], nums[1]), min(nums[0], nums[1])
    return None, None


def _parse_date_ts(d: str) -> float:
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(d.strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return 0.0


async def fetch_nasdaq_screener_map(f: Fetcher) -> dict[str, dict]:
    """Fetch Nasdaq's complete US equity screener (~7,300 stocks & ADRs) in ONE call and cache 1h."""
    global _SCREENER_CACHE, _SCREENER_LOCK
    now = time.time()
    if _SCREENER_CACHE and now - _SCREENER_CACHE[0] < 3600:
        return _SCREENER_CACHE[1]
    if _SCREENER_LOCK is None:
        _SCREENER_LOCK = asyncio.Lock()
    async with _SCREENER_LOCK:
        now = time.time()
        if _SCREENER_CACHE and now - _SCREENER_CACHE[0] < 3600:
            return _SCREENER_CACHE[1]
        js = await safe(
            f.get_json(
                f"{NASDAQ_API}/screener/stocks",
                params={"tableonly": "true", "download": "true"},
                headers=NQ_HDR,
                ttl=3600,
            ),
            {},
            "nq screener",
        )
        rows = (((js or {}).get("data") or {}).get("rows")) or []
        out: dict[str, dict] = {}
        for r in rows:
            sym = (r.get("symbol") or "").strip().upper()
            if not sym:
                continue
            raw_name = (r.get("name") or "").strip()
            clean_name = (
                raw_name.replace(" Common Stock", "")
                .replace(" Ordinary Shares", "")
                .replace(" American Depositary Shares", "")
                .replace(" Class A", "")
                .strip()
            )
            out[sym] = {
                "name": clean_name or sym,
                "market_cap": _num(r.get("marketCap")),
                "sector": (r.get("sector") or "").strip() or None,
                "industry": (r.get("industry") or "").strip() or None,
                "country": (r.get("country") or "").strip() or None,
                "last_sale": _num(r.get("lastsale")),
                "volume": _num(r.get("volume")),
            }
        if out:
            _SCREENER_CACHE = (now, out)
        return out


async def fetch_nasdaq_history(f: Fetcher, nasdaq_sym: str, is_etf: bool, days: int = 400) -> tuple[dict[str, np.ndarray], list[str], str]:
    """Fetch 1y+ daily OHLCV from Nasdaq; auto-tries stock then etf if ambiguous.

    Returns (ohlcv_dict, date_strings, resolved_assetclass).
    """
    frm = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    order = ("etf", "stocks") if is_etf else ("stocks", "etf")
    for ac in order:
        js = await safe(
            f.get_json(
                f"{NASDAQ_API}/quote/{nasdaq_sym}/historical",
                params={"assetclass": ac, "fromdate": frm, "limit": 300},
                headers=NQ_HDR,
                ttl=600,
            ),
            {},
            f"nq hist {nasdaq_sym} {ac}",
        )
        rows = (((js or {}).get("data") or {}).get("tradesTable") or {}).get("rows") or []
        if rows:
            ts, o, h, l, c, v, dates = [], [], [], [], [], [], []
            for r in reversed(rows):
                cl = _num(r.get("close"))
                if cl is None or cl <= 0:
                    continue
                d_str = r.get("date", "")
                ts.append(_parse_date_ts(d_str))
                o.append(_num(r.get("open")) or cl)
                h.append(_num(r.get("high")) or cl)
                l.append(_num(r.get("low")) or cl)
                c.append(cl)
                v.append(_num(r.get("volume")) or 0.0)
                dates.append(d_str)
            if c:
                return (
                    {
                        "t": np.array(ts, dtype=float),
                        "o": np.array(o, dtype=float),
                        "h": np.array(h, dtype=float),
                        "l": np.array(l, dtype=float),
                        "c": np.array(c, dtype=float),
                        "v": np.array(v, dtype=float),
                    },
                    dates,
                    ac,
                )
    return {k: np.array([], dtype=float) for k in ("t", "o", "h", "l", "c", "v")}, [], order[0]


async def fetch_nasdaq_summary(f: Fetcher, nasdaq_sym: str, assetclass: str) -> dict:
    js = await safe(
        f.get_json(f"{NASDAQ_API}/quote/{nasdaq_sym}/summary", params={"assetclass": assetclass}, headers=NQ_HDR, ttl=900),
        {},
        f"nq sum {nasdaq_sym}",
    )
    info = await safe(
        f.get_json(f"{NASDAQ_API}/quote/{nasdaq_sym}/info", params={"assetclass": assetclass}, headers=NQ_HDR, ttl=600),
        {},
        f"nq info {nasdaq_sym}",
    )
    sd = ((js or {}).get("data") or {}).get("summaryData") or {}
    idata = (info or {}).get("data") or {}
    pdata = idata.get("primaryData") or {}

    def sval(*keys: str) -> str | None:
        for k in keys:
            if k in sd and isinstance(sd[k], dict):
                v = sd[k].get("value")
                if v and v not in ("N/A", "--"):
                    return str(v)
        return None

    hi52, lo52 = _parse_range_pair(sval("FiftTwoWeekHighLow", "FiftyTwoWeekHighLow"))
    sector = sval("Sector")
    industry = sval("Industry")
    mcap = _num(sval("MarketCap"))
    pe = _num(sval("PERatio"))
    fwd_pe = _num(sval("ForwardPE1Yr"))
    eps_ttm = _num(sval("EarningsPerShare"))
    beta = _num(sval("Beta"))
    div_yield = _num(sval("Yield", "AnnualizedDividendYield"))
    avg_vol = _num(sval("AverageVolume", "FiftyDayAvgDailyVol"))
    target_1y = _num(sval("OneYrTarget"))
    prev_close = _num(sval("PreviousClose"))
    last_sale = _num(pdata.get("lastSalePrice"))
    name = (idata.get("companyName") or "").replace(" Common Stock", "").replace(" Ordinary Shares", "").strip()
    return {
        "name": name or nasdaq_sym,
        "exchange": idata.get("exchange") or sval("Exchange"),
        "stock_type": idata.get("stockType") or assetclass,
        "sector": sector,
        "sector_etf": SECTOR_NAME_TO_ETF.get(sector or "", None),
        "industry": industry,
        "market_cap": mcap,
        "pe_trailing": pe,
        "pe_forward": fwd_pe,
        "eps_ttm": eps_ttm,
        "beta": beta,
        "div_yield_pct": div_yield,
        "avg_volume": avg_vol,
        "target_1y_summary": target_1y,
        "high_52w": hi52,
        "low_52w": lo52,
        "prev_close": prev_close,
        "last_sale": last_sale,
    }


def _extract_fin_series(rows: list[dict], patterns: list[str]) -> list[float | None]:
    """Find first row whose value1 matches any pattern (exact or substring) and return [v2, v3, v4, v5]."""
    for pat in patterns:
        pat_l = pat.lower()
        for r in rows or []:
            lbl = (r.get("value1") or "").strip().lower()
            if lbl == pat_l or pat_l in lbl:
                vals = [_num(r.get(f"value{i}")) for i in (2, 3, 4, 5)]
                if any(v is not None for v in vals):
                    return vals
    return [None, None, None, None]


async def fetch_nasdaq_financials(f: Fetcher, nasdaq_sym: str) -> dict:
    """Parse 4-year annual financial statements & ratios (Nasdaq reports monetary values in $thousands)."""
    js = await safe(
        f.get_json(f"{NASDAQ_API}/company/{nasdaq_sym}/financials", params={"frequency": 1}, headers=NQ_HDR, ttl=3600),
        {},
        f"nq fin {nasdaq_sym}",
    )
    data = (js or {}).get("data") or {}
    inc = data.get("incomeStatementTable") or {}
    bal = data.get("balanceSheetTable") or {}
    cf = data.get("cashFlowTable") or {}
    rat = data.get("financialRatiosTable") or {}
    if not (inc.get("rows") or bal.get("rows") or cf.get("rows")):
        return {}

    hdrs = inc.get("headers") or bal.get("headers") or cf.get("headers") or {}
    periods = [hdrs.get(f"value{i}") for i in (2, 3, 4, 5) if hdrs.get(f"value{i}")]

    inc_r = inc.get("rows") or []
    bal_r = bal.get("rows") or []
    cf_r = cf.get("rows") or []
    rat_r = rat.get("rows") or []

    # Monetary rows are in thousands -> convert to USD (* 1000)
    scale = lambda arr: [v * 1000.0 if v is not None else None for v in arr]
    rev = scale(_extract_fin_series(inc_r, ["total revenue", "revenue"]))
    gp = scale(_extract_fin_series(inc_r, ["gross profit"]))
    op_inc = scale(_extract_fin_series(inc_r, ["operating income", "earnings before interest and tax"]))
    net_inc = scale(_extract_fin_series(inc_r, ["net income", "net income applicable to common"]))
    rnd = scale(_extract_fin_series(inc_r, ["research and development"]))

    cash = scale(_extract_fin_series(bal_r, ["cash and cash equivalents"]))
    st_inv = scale(_extract_fin_series(bal_r, ["short-term investments", "short term investments"]))
    cur_assets = scale(_extract_fin_series(bal_r, ["total current assets"]))
    cur_liab = scale(_extract_fin_series(bal_r, ["total current liabilities"]))
    lt_debt = scale(_extract_fin_series(bal_r, ["long-term debt", "long term debt"]))
    st_debt = scale(_extract_fin_series(bal_r, ["short-term debt", "current portion of long-term debt"]))
    tot_equity = scale(_extract_fin_series(bal_r, ["total equity", "total stockholders", "stockholders' equity"]))

    ocf = scale(_extract_fin_series(cf_r, ["net cash flow-operating", "operating activities", "cash flows-operating"]))
    # Note: in Nasdaq cashFlowTable, "Net Cash Flow-Operating" is the summary row.
    capex = scale(_extract_fin_series(cf_r, ["capital expenditures"]))

    # Ratios table
    cur_ratio_pct = _extract_fin_series(rat_r, ["current ratio"])[0]
    gross_m_pct = _extract_fin_series(rat_r, ["gross margin"])[0]
    op_m_pct = _extract_fin_series(rat_r, ["operating margin"])[0]
    net_m_pct = _extract_fin_series(rat_r, ["profit margin", "after tax roe"])[0]

    def first(arr):
        return arr[0] if arr else None

    r0, r1 = rev[0], rev[1]
    rev_growth_yoy = round((r0 / r1 - 1.0) * 100.0, 1) if (r0 and r1 and r1 > 0) else None
    rev_cagr_3y = (
        round(((rev[0] / rev[3]) ** (1 / 3) - 1.0) * 100.0, 1)
        if (len(rev) >= 4 and rev[0] and rev[3] and rev[0] > 0 and rev[3] > 0)
        else None
    )

    gross_margin = round(gross_m_pct, 1) if gross_m_pct is not None else (
        round(gp[0] / r0 * 100.0, 1) if (gp[0] is not None and r0 and r0 > 0) else None
    )
    op_margin = round(op_m_pct, 1) if op_m_pct is not None else (
        round(op_inc[0] / r0 * 100.0, 1) if (op_inc[0] is not None and r0 and r0 > 0) else None
    )
    net_margin = round(net_inc[0] / r0 * 100.0, 1) if (net_inc[0] is not None and r0 and r0 > 0) else (
        round(net_m_pct, 1) if net_m_pct is not None else None
    )

    # Cash & debt
    total_cash = (cash[0] or 0.0) + (st_inv[0] or 0.0) if (cash[0] is not None or st_inv[0] is not None) else None
    total_debt = (lt_debt[0] or 0.0) + (st_debt[0] or 0.0) if (lt_debt[0] is not None or st_debt[0] is not None) else None
    net_cash = (total_cash - total_debt) if (total_cash is not None and total_debt is not None) else None
    current_ratio = round(cur_ratio_pct / 100.0, 2) if cur_ratio_pct is not None else (
        round(cur_assets[0] / cur_liab[0], 2) if (cur_assets[0] and cur_liab[0] and cur_liab[0] > 0) else None
    )
    debt_to_equity = (
        round(total_debt / tot_equity[0], 2)
        if (total_debt is not None and tot_equity[0] and tot_equity[0] > 0)
        else None
    )

    # Free cash flow (capex in cash flow statement is usually negative; handle both signs safely)
    fcf_series = []
    for i in range(4):
        if ocf[i] is not None:
            cx = abs(capex[i]) if capex[i] is not None else 0.0
            fcf_series.append(ocf[i] - cx)
        else:
            fcf_series.append(None)
    fcf0 = fcf_series[0]
    fcf_margin = round(fcf0 / r0 * 100.0, 1) if (fcf0 is not None and r0 and r0 > 0) else None
    capex_abs0 = abs(capex[0]) if capex[0] is not None else None
    capex_abs1 = abs(capex[1]) if capex[1] is not None else None
    capex_yoy = (
        round((capex_abs0 / capex_abs1 - 1.0) * 100.0, 1)
        if (capex_abs0 and capex_abs1 and capex_abs1 > 0)
        else None
    )
    capex_to_ocf = (
        round(capex_abs0 / ocf[0] * 100.0, 1)
        if (capex_abs0 is not None and ocf[0] and ocf[0] > 0)
        else None
    )

    return {
        "periods": periods,
        "revenue": rev[: len(periods)],
        "gross_profit": gp[: len(periods)],
        "operating_income": op_inc[: len(periods)],
        "net_income": net_inc[: len(periods)],
        "rnd": rnd[: len(periods)],
        "ocf": ocf[: len(periods)],
        "capex": [abs(x) if x is not None else None for x in capex[: len(periods)]],
        "fcf": fcf_series[: len(periods)],
        "latest_revenue": r0,
        "latest_net_income": net_inc[0],
        "latest_fcf": fcf0,
        "rev_growth_yoy_pct": rev_growth_yoy,
        "rev_cagr_3y_pct": rev_cagr_3y,
        "gross_margin_pct": gross_margin,
        "op_margin_pct": op_margin,
        "net_margin_pct": net_margin,
        "fcf_margin_pct": fcf_margin,
        "total_cash": total_cash,
        "total_debt": total_debt,
        "net_cash": net_cash,
        "current_ratio": current_ratio,
        "debt_to_equity": debt_to_equity,
        "capex_yoy_pct": capex_yoy,
        "capex_to_ocf_pct": capex_to_ocf,
    }


async def fetch_nasdaq_analysts(f: Fetcher, nasdaq_sym: str, deep: bool = False) -> dict:
    """Fetch consensus price target, PEG, EPS surprises, and (if deep) ratings, short interest,
    insider trades, institutional holdings, and company profile."""
    coros = [
        safe(f.get_json(f"{NASDAQ_API}/analyst/{nasdaq_sym}/targetprice", headers=NQ_HDR, ttl=1800), {}, "nq tgt"),
        safe(f.get_json(f"{NASDAQ_API}/analyst/{nasdaq_sym}/peg-ratio", headers=NQ_HDR, ttl=1800), {}, "nq peg"),
        safe(f.get_json(f"{NASDAQ_API}/company/{nasdaq_sym}/earnings-surprise", headers=NQ_HDR, ttl=1800), {}, "nq eps"),
    ]
    if deep:
        coros += [
            safe(f.get_json(f"{NASDAQ_API}/analyst/{nasdaq_sym}/ratings", headers=NQ_HDR, ttl=1800), {}, "nq rat"),
            safe(f.get_json(f"{NASDAQ_API}/quote/{nasdaq_sym}/short-interest", params={"assetclass": "stocks"}, headers=NQ_HDR, ttl=3600), {}, "nq short"),
            safe(f.get_json(f"{NASDAQ_API}/company/{nasdaq_sym}/insider-trades", params={"limit": 12}, headers=NQ_HDR, ttl=3600), {}, "nq ins"),
            safe(f.get_json(f"{NASDAQ_API}/company/{nasdaq_sym}/institutional-holdings", params={"limit": 8, "type": "TOTAL"}, headers=NQ_HDR, ttl=3600), {}, "nq inst"),
            safe(f.get_json(f"{NASDAQ_API}/company/{nasdaq_sym}/company-profile", headers=NQ_HDR, ttl=86400), {}, "nq prof"),
        ]
    res = await asyncio.gather(*coros)
    tp_raw, peg_raw, eps_raw = res[0], res[1], res[2]

    out: dict[str, Any] = {}

    # Target price + historical consensus trend
    tp_d = (tp_raw or {}).get("data") or {}
    ov = tp_d.get("consensusOverview") or {}
    if ov:
        buys = int(ov.get("buy") or 0)
        holds = int(ov.get("hold") or 0)
        sells = int(ov.get("sell") or 0)
        tot = buys + holds + sells
        hist = tp_d.get("historicalConsensus") or []
        tgt_trend_pct = None
        if len(hist) >= 4:
            old_t = _num(hist[-4].get("y"))
            new_t = _num(ov.get("priceTarget")) or _num(hist[-1].get("y"))
            if old_t and new_t and old_t > 0:
                tgt_trend_pct = round((new_t / old_t - 1.0) * 100.0, 1)
        out["targets"] = {
            "mean": _num(ov.get("priceTarget")),
            "low": _num(ov.get("lowPriceTarget")),
            "high": _num(ov.get("highPriceTarget")),
            "buy": buys,
            "hold": holds,
            "sell": sells,
            "total": tot,
            "buy_pct": round(buys / tot * 100.0, 0) if tot else None,
            "target_trend_3m_pct": tgt_trend_pct,
        }

    # PEG ratio + trailing/forward P/E from Nasdaq peg-ratio charts
    peg_d = (peg_raw or {}).get("data") or {}
    peg_v = _num((peg_d.get("pegr") or {}).get("pegValue"))
    pe_v = _num((peg_d.get("per") or {}).get("peValue"))
    gr_v = _num((peg_d.get("gr") or {}).get("grValue"))
    pe_trailing = pe_v
    pe_forward = None
    pe_chart = (peg_d.get("per") or {}).get("peRatioChart") or []
    for pt in pe_chart:
        lbl = str(pt.get("x") or "").lower()
        val = _num(pt.get("y"))
        if val is None or val <= 0:
            continue
        if "actual" in lbl and pe_trailing is None:
            pe_trailing = round(val, 2)
        elif "estimate" in lbl and pe_forward is None:
            pe_forward = round(val, 2)
    if pe_trailing is None and pe_chart:
        v0 = _num(pe_chart[0].get("y"))
        if v0 and v0 > 0:
            pe_trailing = round(v0, 2)
    if gr_v is None:
        gr_chart = (peg_d.get("gr") or {}).get("peGrowthChart") or []
        for pt in gr_chart:
            val = _num(pt.get("y"))
            if val is not None:
                gr_v = round(val, 2)
                break
    if any(x is not None for x in (peg_v, pe_trailing, pe_forward, gr_v)):
        out["peg"] = {
            "peg": peg_v,
            "pe": pe_trailing,
            "pe_trailing": pe_trailing,
            "pe_forward": pe_forward,
            "growth_rate_pct": gr_v,
        }

    # Earnings surprises
    eps_rows = (((eps_raw or {}).get("data") or {}).get("earningsSurpriseTable") or {}).get("rows") or []
    if eps_rows:
        parsed = []
        for r in eps_rows[:4]:
            surp = _num(r.get("percentageSurprise"))
            parsed.append({
                "quarter": r.get("fiscalQtrEnd"),
                "date": r.get("dateReported"),
                "eps": _num(r.get("eps")),
                "forecast": _num(r.get("consensusForecast")),
                "surprise_pct": surp,
            })
        surps = [p["surprise_pct"] for p in parsed if p["surprise_pct"] is not None]
        beats = sum(1 for x in surps if x > 0)
        misses = sum(1 for x in surps if x < 0)
        out["earnings"] = {
            "quarters": parsed,
            "beats_4q": beats,
            "misses_4q": misses,
            "avg_surprise_pct": round(float(np.mean(surps)), 1) if surps else None,
            "last_report_date": parsed[0]["date"] if parsed else None,
            "last_surprise_pct": parsed[0]["surprise_pct"] if parsed else None,
        }

    if deep:
        rat_raw, short_raw, ins_raw, inst_raw, prof_raw = res[3:]
        rat_d = (rat_raw or {}).get("data") or {}
        if rat_d:
            out["ratings"] = {
                "mean_rating": rat_d.get("meanRatingType"),
                "summary": rat_d.get("ratingsSummary"),
                "brokers_count": len(rat_d.get("brokerNames") or []),
            }
        sh_rows = (((short_raw or {}).get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
        if sh_rows:
            r0 = sh_rows[0]
            r1 = sh_rows[1] if len(sh_rows) > 1 else None
            si0 = _num(r0.get("interest"))
            si1 = _num(r1.get("interest")) if r1 else None
            out["short_interest"] = {
                "date": r0.get("settlementDate"),
                "shares": si0,
                "days_to_cover": round(_num(r0.get("daysToCover")) or 0.0, 2),
                "chg_pct": round((si0 / si1 - 1.0) * 100.0, 1) if (si0 and si1 and si1 > 0) else None,
            }
        ins_d = (ins_raw or {}).get("data") or {}
        nt_rows = (ins_d.get("numberOfTrades") or {}).get("rows") or []
        if nt_rows:
            buys_3m = sells_3m = buys_12m = sells_12m = 0
            for r in nt_rows:
                lbl = (r.get("insiderTrade") or "").lower()
                if "buy" in lbl:
                    buys_3m = int(_num(r.get("months3")) or 0)
                    buys_12m = int(_num(r.get("months12")) or 0)
                elif "sell" in lbl:
                    sells_3m = int(_num(r.get("months3")) or 0)
                    sells_12m = int(_num(r.get("months12")) or 0)
            tx = ((ins_d.get("transactionTable") or {}).get("rows") or [])[:6]
            out["insiders"] = {
                "buys_3m": buys_3m,
                "sells_3m": sells_3m,
                "buys_12m": buys_12m,
                "sells_12m": sells_12m,
                "recent": [
                    {
                        "insider": t.get("insider"),
                        "relation": t.get("relation"),
                        "type": t.get("transactionType"),
                        "date": t.get("lastDate"),
                        "shares": t.get("sharesTraded"),
                        "price": t.get("lastPrice"),
                    }
                    for t in tx
                ],
            }
        inst_d = (inst_raw or {}).get("data") or {}
        os_d = inst_d.get("ownershipSummary") or {}
        ap_rows = (inst_d.get("activePositions") or {}).get("rows") or []
        if os_d:
            inc_sh = dec_sh = None
            for r in ap_rows:
                p = (r.get("positions") or "").lower()
                if "increased" in p:
                    inc_sh = _num(r.get("shares"))
                elif "decreased" in p:
                    dec_sh = _num(r.get("shares"))
            out["institutions"] = {
                "ownership_pct": _num((os_d.get("SharesOutstandingPCT") or {}).get("value")),
                "increased_shares": inc_sh,
                "decreased_shares": dec_sh,
            }
        prof_d = (prof_raw or {}).get("data") or {}
        if prof_d:
            desc = (prof_d.get("CompanyDescription") or {}).get("value")
            if desc:
                out["description"] = str(desc).strip()[:900]

    return out


async def fetch_equity_news(f: Fetcher, underlying: str, name: str | None, limit: int = 10) -> list[dict]:
    """Fetch last-7-day equity news via Google News RSS (Bing fallback)."""
    clean_name = (name or "").split(" - ")[0].replace("Inc.", "").replace("Corporation", "").replace("Corp.", "").strip()
    if clean_name and clean_name.upper() != underlying.upper() and len(clean_name) >= 3:
        q = f'("{clean_name}" OR "{underlying}") stock when:7d'
    else:
        q = f'"{underlying}" stock when:7d'
    items = await safe(news_src.search_news(f, q), [], f"news {underlying}")
    items = news_src.dedupe(items)[:limit]
    out = []
    for it in items:
        d = it.to_dict()
        txt = it.title + " " + it.summary
        d["lex"] = round(sentiment.headline_score(txt), 2)
        d["tags"] = sentiment.event_tags(txt)
        out.append(d)
    return out


async def gather_ticker_bundle(
    f: Fetcher,
    inst: XStockInstrument,
    *,
    deep: bool = False,
    fetch_news: bool = True,
) -> dict:
    """Collect full price, fundamental, analyst, Kraken spot, and news bundle for one ticker."""
    errors: list[str] = []
    ohlc: dict[str, np.ndarray] = {k: np.array([], dtype=float) for k in ("t", "o", "h", "l", "c", "v")}
    dates: list[str] = []
    assetclass = "etf" if inst.is_etf else "stocks"
    price_source = "nasdaq"

    if not inst.is_pre_ipo:
        ohlc, dates, assetclass = await fetch_nasdaq_history(f, inst.nasdaq_symbol, inst.is_etf)

    # Fallback to Kraken Spot OHLC for pre-IPO / newly listed (e.g., ANTx, SPCXx, SKHYx) or if Nasdaq returned empty.
    if len(ohlc["c"]) < 5 and inst.pair:
        k_ohlc = await fetch_kraken_spot_ohlc(f, inst.pair, interval=1440)
        if len(k_ohlc["c"]) > len(ohlc["c"]):
            ohlc = k_ohlc
            dates = [datetime.fromtimestamp(t, timezone.utc).strftime("%m/%d/%Y") for t in k_ohlc["t"]]
            price_source = "kraken_spot"

    if len(ohlc["c"]) == 0:
        errors.append("no daily price history")

    summary: dict = {"name": inst.underlying, "sector": None, "industry": None}
    financials: dict = {}
    analysts: dict = {}

    if not inst.is_pre_ipo:
        is_etf_resolved = assetclass == "etf"
        coros = [fetch_nasdaq_summary(f, inst.nasdaq_symbol, assetclass)]
        if not is_etf_resolved:
            coros.append(fetch_nasdaq_financials(f, inst.nasdaq_symbol))
            coros.append(fetch_nasdaq_analysts(f, inst.nasdaq_symbol, deep=deep))
            coros.append(fetch_nasdaq_screener_map(f))
        res = await asyncio.gather(*coros)
        summary = res[0] or summary
        if not is_etf_resolved:
            financials = res[1] or {}
            analysts = res[2] or {}
            screener = res[3] or {}
            scr = screener.get(inst.nasdaq_symbol.upper()) or screener.get(inst.underlying.upper())
            if scr:
                if not summary.get("name") or summary.get("name") == inst.nasdaq_symbol:
                    summary["name"] = scr["name"]
                if not summary.get("market_cap") and scr.get("market_cap"):
                    summary["market_cap"] = scr["market_cap"]
                if not summary.get("sector") and scr.get("sector"):
                    summary["sector"] = scr["sector"]
                    summary["sector_etf"] = SECTOR_NAME_TO_ETF.get(scr["sector"], summary.get("sector_etf"))
                if not summary.get("industry") and scr.get("industry"):
                    summary["industry"] = scr["industry"]
                if scr.get("country"):
                    summary["country"] = scr["country"]
                if not summary.get("last_sale") and scr.get("last_sale"):
                    summary["last_sale"] = scr["last_sale"]
        if is_etf_resolved:
            inst.is_etf = True

    news_items: list[dict] = []
    if fetch_news:
        news_items = await fetch_equity_news(f, inst.underlying, summary.get("name"), limit=15 if deep else 8)

    # Compute weekend / live Kraken xStock tracking basis vs underlying Friday close
    underlying_close = float(ohlc["c"][-1]) if len(ohlc["c"]) else (summary.get("last_sale") or summary.get("prev_close"))
    weekend_basis_pct = None
    if inst.kraken_mid and underlying_close and underlying_close > 0:
        weekend_basis_pct = round((inst.kraken_mid / underlying_close - 1.0) * 100.0, 2)

    return {
        "underlying": inst.underlying,
        "xstock": inst.base,
        "pair": inst.pair,
        "name": summary.get("name") or inst.underlying,
        "inst": inst.to_dict(),
        "price_source": price_source,
        "underlying_close": round(underlying_close, 4) if underlying_close else None,
        "weekend_basis_pct": weekend_basis_pct,
        "_ohlc": ohlc,
        "_dates": dates,
        "summary": summary,
        "financials": financials,
        "analysts": analysts,
        "news": news_items,
        "errors": errors,
    }
