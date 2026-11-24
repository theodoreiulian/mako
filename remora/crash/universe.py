"""Equity ticker sets and mapping used to score the underlyings of Kraken stock and ETF perps."""

from __future__ import annotations

# Known ETF tickers (so we query Nasdaq with assetclass=etf cleanly).
KNOWN_ETFS = {
    "SPY", "QQQ", "VOO", "VTI", "VT", "VUG", "VXUS", "VGK", "IWM", "IJR", "IEMG",
    "SMH", "SOXX", "SOXL", "TQQQ", "XLE", "XOP", "ITA", "GDX", "GLD", "SLV", "PALL",
    "PPLT", "COPX", "URA", "MOO", "DAX", "EWG", "EWQ", "EWU", "EWY", "FEZ", "SCHF",
    "SGOV", "TBLL", "JPST", "JAAA", "FAAA", "FLBL", "FLQM", "FSML", "FGDL", "FDXF",
    "JMKE", "BITX", "BOT", "YLD", "YLDE", "USPX", "KRAQ", "IQM", "STRC",
}

# Leveraged / inverse ETFs carry volatility decay.
LEVERAGED_ETFS = {"TQQQ", "SOXL", "BITX", "SOXS", "SQQQ", "SPXL", "UPRO"}

# Bond / cash / money-market / commodity ETFs (defensive ballast, not equity dip-buys).
DEFENSIVE_BALLAST_ETFS = {"SGOV", "TBLL", "JPST", "JAAA", "FAAA", "GLD", "SLV", "PALL", "PPLT", "FGDL"}

# Pre-IPO / non-US-listed names (no US Nasdaq fundamentals).
PRE_IPO_OR_FOREIGN = {"SPCX", "SPCE", "SKHY", "OPENAI", "OURA", "MOONSHOT"}

# High-beta structural cohorts specifically relevant to the November 2026 crash dynamics.
HYPERSCALERS = {"MSFT", "AAPL", "GOOGL", "GOOG", "AMZN", "META", "ORCL"}
SEMIS_CORE = {"NVDA", "TSM", "AVGO", "AMD", "MU", "ASML", "AMAT", "LRCX", "KLAC", "ARM", "MRVL", "INTC", "TER", "SMH", "SOXX"}
AI_INFRA_NEOCLOUDS = {"CRWV", "NBIS", "BE", "SMCI", "APLD", "IREN", "OKLO", "SMR", "VRT", "CEG", "ETN", "ANET", "PWR", "GEV", "AAOI", "LITE", "DELL", "PLTR", "ANT"}
CYBERSECURITY = {"CRWD", "PANW", "NET", "ZS", "OKTA", "CSCO"}
CRYPTO_PROXIES = {"MSTR", "COIN", "CRCL", "HOOD", "MARA", "RIOT", "CLSK", "HUT", "CORZ", "WULF", "GLXY", "BTBT", "BTGO", "BMNR", "BITX", "SBET", "DFDV", "TONX"}
DEFENSIVE_LEADERS = {"WMT", "COST", "PG", "KO", "PEP", "MCD", "UNH", "JNJ", "LLY", "ABBV", "MRK", "PFE", "ABT", "TMO", "DHR", "MDT", "AZN", "NVO", "PM", "BRK.B", "BRK/B", "LIN", "TMUS"}

def underlying_to_nasdaq(ticker: str) -> str:
    """Convert standard ticker like 'BRK.B' to Nasdaq API format 'BRK/B'."""
    return ticker.strip().upper().replace(".", "/")


def classify_cohort(underlying: str, is_etf: bool) -> list[str]:
    u = underlying.upper()
    tags: list[str] = []
    if u in HYPERSCALERS:
        tags.append("Hyperscaler")
    if u in SEMIS_CORE:
        tags.append("Semiconductors")
    if u in AI_INFRA_NEOCLOUDS:
        tags.append("AI Infra / Power")
    if u in CYBERSECURITY:
        tags.append("Cybersecurity")
    if u in CRYPTO_PROXIES:
        tags.append("Crypto Proxy")
    if u in DEFENSIVE_LEADERS:
        tags.append("Defensive Blue Chip")
    if u in LEVERAGED_ETFS:
        tags.append("Leveraged ETF")
    elif u in DEFENSIVE_BALLAST_ETFS:
        tags.append("Safe-Haven / Cash ETF")
    elif is_etf:
        tags.append("Index / Sector ETF")
    if u in PRE_IPO_OR_FOREIGN:
        tags.append("Pre-IPO / Non-US")
    return tags
