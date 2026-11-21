"""Learned edge model: P(target before stop) for one trade plan.

A ridge-regularised logistic regression on point-in-time features (the plan's own
backtest, multi-timeframe trend and momentum, cross-sectional strength, BTC regime,
funding, news). Directional features are multiplied by the side's sign, so one
model covers longs and shorts ("aligned with the trend" is one feature).

It is fitted by the historical replay (python -m remora.backtest train) on
outcomes that happened strictly before the evaluation period, and the
coefficients are stored in remora/edge_model.json. Without that file the
model is not used and the scanner falls back to the shrunk backtest rate.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

MODEL_PATH = Path(__file__).resolve().parent.parent / "edge_model.json"
SETUP_NAMES = ("trend_pullback", "breakout", "momentum", "mean_reversion", "baseline")


def _f(x, default=0.0) -> float:
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else default


def _logit(p: float) -> float:
    p = min(0.98, max(0.02, p))
    return math.log(p / (1 - p))


def features(row: dict) -> dict[str, float]:
    """row: a candidate record (see backtest.replay._cand_row / model.edge_row)."""
    sg = 1.0 if row["side"] == "long" else -1.0
    rv = max(10.0, _f(row.get("rv_30d"), 60.0))  # annualised %, floors stablecoins
    d_vol = rv / math.sqrt(365)  # daily % move of one sigma
    x = {
        "p_emp_logit": _logit(_f(row.get("p_emp_win"), 0.33)),
        "weight_own": _f(row.get("weight_own")),
        "log_rr": math.log(max(0.2, _f(row.get("rr"), 2.0))),
        "log_stop": math.log(max(0.05, _f(row.get("stop_pct"), 1.0))),
        "tf_4h": 1.0 if row.get("tf") == "4h" else 0.0,
        "adx_4h": _f(row.get("adx_4h"), 20) / 25 - 1,
        "bbw_4h": _f(row.get("bbw_pct_4h"), 50) / 100 - 0.5,
        "tf_agree": _f(row.get("tf_agree"), 0.5) - 0.5,
        "log_vol": math.log10(max(1e4, _f(row.get("vol_usd"), 1e6))) - 6.5,
        "tradfi": 0.0 if row.get("asset_class") in ("crypto", "stablecoin") else 1.0,
        "news_n": math.log1p(_f(row.get("news_n"))),
        "social": math.log1p(_f(row.get("social_posts"))) / 3,
        # directional (x side sign)
        "d_trend": sg * _f(row.get("trend")),
        "d_mom": sg * _f(row.get("momentum")),
        "d_trend_1d": sg * _f(row.get("trend_1d")),
        "d_trend_1h": sg * _f(row.get("trend_1h")),
        "d_rsi_1h": sg * (_f(row.get("rsi_1h"), 50) - 50) / 25,
        "d_rsi_4h": sg * (_f(row.get("rsi_4h"), 50) - 50) / 25,
        "d_rsi_1d": sg * (_f(row.get("rsi_1d"), 50) - 50) / 25,
        "d_stretch_4h": sg * float(np.clip(_f(row.get("dist_e20_4h")), -6, 6)) / 3,
        "d_ret_1d": sg * float(np.clip(_f(row.get("ret_1d")) / d_vol, -4, 4)) / 2,
        "d_ret_7d": sg * float(np.clip(_f(row.get("ret_7d")) / (d_vol * 2.65), -4, 4)) / 2,
        "d_ret_30d": sg * float(np.clip(_f(row.get("ret_30d")) / (d_vol * 5.5), -4, 4)) / 2,
        "d_rk_1d": sg * (_f(row.get("rk_ret_1d"), 0.5) - 0.5),
        "d_rk_7d": sg * (_f(row.get("rk_ret_7d"), 0.5) - 0.5),
        "d_rk_30d": sg * (_f(row.get("rk_ret_30d"), 0.5) - 0.5),
        "d_btc_trend": sg * _f(row.get("btc_trend")),
        "d_btc_mom": sg * _f(row.get("btc_mom")),
        "d_btc_7d": sg * float(np.clip(_f(row.get("btc_ret_7d")) / 8, -2, 2)),
        "d_funding": -sg * float(np.clip(_f(row.get("funding_8h")) / 0.01, -5, 5)),
        "d_rk_funding": -sg * (_f(row.get("rk_funding"), 0.5) - 0.5),
        "d_pos": sg * _f(row.get("pos_score")),
        "d_news": sg * _f(row.get("news_lex")),
        "d_fng": sg * (_f(row.get("fng"), 50) - 50) / 25,
    }
    for s in SETUP_NAMES:
        x[f"setup_{s}"] = 1.0 if row.get("setup") == s else 0.0
    return x


FEATURES = list(features({"side": "long"}).keys())


def matrix(rows: list[dict], names: list[str] | None = None) -> np.ndarray:
    names = names or FEATURES
    return np.array([[f[k] for k in names] for f in map(features, rows)], float)


def fit(X: np.ndarray, y: np.ndarray, l2: float = 1.0, w: np.ndarray | None = None, iters: int = 50) -> dict:
    """Newton-Raphson logistic regression with an L2 penalty (intercept unpenalised)."""
    mu, sd = X.mean(0), X.std(0)
    sd[sd < 1e-9] = 1.0
    Z = np.column_stack([np.ones(len(X)), (X - mu) / sd])
    w = np.ones(len(y)) if w is None else w
    beta = np.zeros(Z.shape[1])
    beta[0] = _logit(float(np.average(y, weights=w)))
    pen = np.full(Z.shape[1], l2)
    pen[0] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(Z @ beta, -30, 30)))
        g = Z.T @ (w * (p - y)) + pen * beta
        Hm = (Z * (w * p * (1 - p))[:, None]).T @ Z + np.diag(pen)
        step = np.linalg.solve(Hm, g)
        beta -= step
        if np.abs(step).max() < 1e-7:
            break
    return {"mu": mu.tolist(), "sd": sd.tolist(), "beta": beta.tolist(), "l2": l2}


def predict(m: dict, X: np.ndarray) -> np.ndarray:
    Z = np.column_stack([np.ones(len(X)), (X - np.array(m["mu"])) / np.array(m["sd"])])
    return 1 / (1 + np.exp(-np.clip(Z @ np.array(m["beta"]), -30, 30)))


class Edge:
    def __init__(self, path: Path = MODEL_PATH):
        self.m = json.loads(path.read_text()) if path.exists() else None

    @property
    def ok(self) -> bool:
        return self.m is not None

    def p_win(self, row: dict) -> float | None:
        if not self.m:
            return None
        x = np.array([[features(row)[k] for k in self.m["features"]]])
        return float(predict(self.m, x)[0])


# ------------------------------------------------------------------ ranker (expected R)
RANKER_PATH = Path(__file__).resolve().parent.parent / "ranker.json"
# The only effects that held their sign in all 9 train months of the replay
# (docs/backtest-results.md, iteration 3): wider stops, liquidity, funding carry, crypto > tradfi.
RANKER_FEATURES = ["log_stop", "log_vol", "d_rk_funding", "tradfi"]


def fit_ridge(X: np.ndarray, y: np.ndarray, l2: float = 100.0) -> dict:
    mu, sd = X.mean(0), X.std(0)
    sd[sd < 1e-9] = 1.0
    Z = np.column_stack([np.ones(len(X)), (X - mu) / sd])
    P = np.eye(Z.shape[1]) * l2
    P[0, 0] = 0.0
    beta = np.linalg.solve(Z.T @ Z + P, Z.T @ y)
    return {"type": "ridge_r", "mu": mu.tolist(), "sd": sd.tolist(), "beta": beta.tolist(), "l2": l2}


def predict_ridge(m: dict, X: np.ndarray) -> np.ndarray:
    return np.column_stack([np.ones(len(X)), (X - np.array(m["mu"])) / np.array(m["sd"])]) @ np.array(m["beta"])


class Ranker:
    """Expected all-in R of a plan (fees, spread, gaps, funding), used to rank picks."""

    def __init__(self, model: dict | None = None, path: Path = RANKER_PATH):
        if model is None and path.exists():
            model = json.loads(path.read_text())
        self.m = model

    @property
    def ok(self) -> bool:
        return self.m is not None

    def expected_r(self, row: dict) -> float | None:
        if not self.m:
            return None
        f = features(row)
        return float(predict_ridge(self.m, np.array([[f[k] for k in self.m["features"]]]))[0])


class Combined:
    """Calibration for P(win) and outcome shares, ranker for the expected R of this exact plan."""

    def __init__(self, cal, ranker):
        self.cal, self.ranker = cal, ranker
        self.ok = True

    def set_time(self, T: float) -> None:  # walk-forward wrappers only
        for m in (self.cal, self.ranker):
            if hasattr(m, "set_time"):
                m.set_time(T)

    def p_win(self, row: dict):
        return self.cal.p_win(row)

    def probs(self, row: dict):
        pr = self.cal.probs(row)
        r = self.ranker.expected_r(row)
        if pr is not None and r is not None:
            pr = dict(pr, r_cap=r)
        return pr

    def expected_r(self, row: dict):
        return self.ranker.expected_r(row)
