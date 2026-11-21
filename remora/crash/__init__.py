"""Top-down market crash study, Kraken xStocks spot dip scanner, and equity research tool."""

from .pipeline import CRASH_STAGES, CrashScanner, research_ticker

__all__ = ["CRASH_STAGES", "CrashScanner", "research_ticker"]
