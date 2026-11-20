"""Technical indicators on numpy arrays. Every function returns an array aligned with its input
(leading values are NaN until the lookback is filled)."""

from __future__ import annotations

import numpy as np

NaN = np.nan


def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    a = 2 / (n + 1)
    out[n - 1] = np.mean(x[:n])
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    c = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def rolling_std(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1:] = w.std(axis=1)
    return out


def rolling_max(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).max(axis=1)
    return out


def rolling_min(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).min(axis=1)
    return out


def wilder(x: np.ndarray, n: int) -> np.ndarray:
    """Wilder's smoothing (RMA)."""
    out = np.full(len(x), NaN)
    if len(x) < n:
        return out
    out[n - 1] = np.nanmean(x[:n])
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    out = np.full(len(c), NaN)
    if len(c) <= n:
        return out
    d = np.diff(c, prepend=c[0])
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = wilder(up[1:], n), wilder(dn[1:], n)
    rs = np.divide(au, ad, out=np.full_like(au, np.inf), where=ad > 0)
    out[1:] = 100 - 100 / (1 + rs)
    return out


def true_range(h, l, c) -> np.ndarray:
    pc = np.roll(c, 1)
    pc[0] = c[0]
    return np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))


def atr(h, l, c, n: int = 14) -> np.ndarray:
    return wilder(true_range(h, l, c), n)


def macd(c, fast=12, slow=26, signal=9):
    m = ema(c, fast) - ema(c, slow)
    valid = ~np.isnan(m)
    sig = np.full(len(c), NaN)
    if valid.sum() >= signal:
        idx = np.where(valid)[0]
        sig[idx] = ema(m[idx], signal)
    return m, sig, m - sig


def adx(h, l, c, n: int = 14):
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = wilder(true_range(h, l, c), n)
    pdi = 100 * wilder(plus_dm, n) / tr
    mdi = 100 * wilder(minus_dm, n) / tr
    dx = 100 * np.abs(pdi - mdi) / np.where((pdi + mdi) == 0, NaN, pdi + mdi)
    valid = ~np.isnan(dx)
    out = np.full(len(c), NaN)
    if valid.sum() >= n:
        idx = np.where(valid)[0]
        out[idx] = wilder(dx[idx], n)
    return out, pdi, mdi


def bollinger(c, n=20, k=2.0):
    mid = sma(c, n)
    sd = rolling_std(c, n)
    return mid, mid + k * sd, mid - k * sd


def obv(c, v) -> np.ndarray:
    d = np.sign(np.diff(c, prepend=c[0]))
    return np.cumsum(d * v)


def supertrend(h, l, c, n=10, mult=3.0) -> np.ndarray:
    """+1 when in an uptrend, -1 in a downtrend."""
    a = atr(h, l, c, n)
    hl2 = (h + l) / 2
    ub, lb = hl2 + mult * a, hl2 - mult * a
    direction = np.zeros(len(c))
    fu, fl = ub.copy(), lb.copy()
    for i in range(1, len(c)):
        if np.isnan(a[i]):
            continue
        fu[i] = ub[i] if (np.isnan(fu[i - 1]) or ub[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (np.isnan(fl[i - 1]) or lb[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        prev = direction[i - 1] or 1
        if prev == 1 and c[i] < fl[i]:
            direction[i] = -1
        elif prev == -1 and c[i] > fu[i]:
            direction[i] = 1
        else:
            direction[i] = prev
    return direction


def swing_points(h, l, left=3, right=3):
    """Indices of confirmed swing highs and lows."""
    highs, lows = [], []
    for i in range(left, len(h) - right):
        if h[i] == max(h[i - left: i + right + 1]):
            highs.append(i)
        if l[i] == min(l[i - left: i + right + 1]):
            lows.append(i)
    return highs, lows


def percentile_rank(x: np.ndarray, lookback: int) -> float | None:
    """Where the last value sits within the last `lookback` values (0-100)."""
    w = x[~np.isnan(x)][-lookback:]
    if len(w) < 10:
        return None
    return float((w < w[-1]).mean() * 100)


def last(x: np.ndarray):
    if len(x) == 0:
        return None
    v = x[-1]
    return None if np.isnan(v) else float(v)
