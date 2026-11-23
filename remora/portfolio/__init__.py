"""Portfolio Manager: health diagnostics, hold/close verdicts, and Crash Dips replacement matching."""

from .analyzer import PORTFOLIO_STAGES, PortfolioAnalyzer, sync_portfolio_fast
from .health import (
    evaluate_deriv_position,
    evaluate_spot_position,
    find_deriv_replacements,
    find_spot_replacements,
    summarize_portfolio_health,
)

__all__ = [
    "PORTFOLIO_STAGES",
    "PortfolioAnalyzer",
    "sync_portfolio_fast",
    "evaluate_spot_position",
    "evaluate_deriv_position",
    "find_spot_replacements",
    "find_deriv_replacements",
    "summarize_portfolio_health",
]
