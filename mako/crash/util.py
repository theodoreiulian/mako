"""Helpers shared by the Perpetuals scan, the portfolio manager and the server."""

from __future__ import annotations

from typing import Any

import numpy as np


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf and numpy scalars so FastAPI/Starlette strict JSON never fails."""
    if isinstance(obj, dict):
        return {k: sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sanitize_json(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if np.isfinite(v) else None
    if isinstance(obj, (np.integer,)):
        return int(obj)
    return obj
