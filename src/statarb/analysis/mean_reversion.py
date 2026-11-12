"""Mean-reversion quality of a spread (stage 4).

Primary: half-life. Fit the spread as a discrete Ornstein-Uhlenbeck / AR(1) process
s_t = c + phi * s_{t-1} + e. A deviation decays by half in ln(2) / -ln(phi) sessions.
It answers "how fast", and directly sets the z-score lookback and the time stop.

Confirmation: Hurst exponent. The scatter of s_{t+k} - s_t grows like k^H:
H = 0.5 random walk, H < 0.5 mean-reverting, H > 0.5 trending. It answers "is
reversion a persistent property across horizons", which a single AR(1) fit can miss.
Estimates are noisy on one year of data, so it is used as a loose filter only.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def half_life(spread: pd.Series) -> float:
    """Half-life in sessions; ``inf`` if the spread does not mean-revert (phi >= 1)."""
    s = spread.dropna().to_numpy(float)
    if len(s) < 20:
        return float("nan")
    lag, cur = s[:-1], s[1:]
    lag_c = lag - lag.mean()
    phi = float((lag_c * (cur - cur.mean())).sum() / (lag_c ** 2).sum())
    if phi >= 1.0:
        return float("inf")
    if phi <= 0.0:
        return 0.0  # reverts within one session (or oscillates): too fast to trade on daily bars
    return float(np.log(2.0) / -np.log(phi))


def hurst_exponent(series: pd.Series, min_lag: int = 2, max_lag: int = 50) -> float:
    """Hurst exponent from the scaling of lagged-difference standard deviations."""
    s = series.dropna().to_numpy(float)
    max_lag = min(max_lag, len(s) // 4)
    if max_lag <= min_lag + 2:
        return float("nan")
    lags = np.arange(min_lag, max_lag)
    tau = np.array([np.std(s[lag:] - s[:-lag]) for lag in lags])
    ok = tau > 0
    if ok.sum() < 3:
        return float("nan")
    slope = np.polyfit(np.log(lags[ok]), np.log(tau[ok]), 1)[0]
    return float(slope)
