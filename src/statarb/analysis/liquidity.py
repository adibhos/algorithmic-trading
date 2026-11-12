"""Liquidity measures from daily data (stage 1 confirmation).

Used in formation: **Amihud (2002) illiquidity**, the average |return| per dollar traded,
i.e. how far the price moves per $1M of volume. It measures price impact, the cost
component that grows with position size.

Kept for reference, *not* used as filters: bid-ask spread estimators from OHLC bars.

* Abdi-Ranaldo (2017): close vs. high/low midpoint covariance reveals the half-spread.
* Corwin-Schultz (2012): two-day vs. one-day high/low range separates spread from volatility.

On S&P 500 names (Nov 2026 test, 151 stocks) both showed essentially no rank
correlation with dollar volume (0.04 / 0.08), Corwin-Schultz tracked volatility
(0.88), and the two agreed poorly with each other (0.18). Their noise (tens of bps)
swamps true large-cap spreads (1-5 bps). They remain useful for small caps. See
docs/methodology.md, decision D-03.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

_K = 3.0 - 2.0 * np.sqrt(2.0)


def abdi_ranaldo(high: pd.DataFrame, low: pd.DataFrame, close: pd.DataFrame, window: int = 63) -> pd.DataFrame:
    """Rolling Abdi-Ranaldo spread estimate (two-day corrected version)."""
    c = np.log(close)
    eta = (np.log(high) + np.log(low)) / 2.0
    product = (c - eta) * (c - eta.shift(-1))
    # Shift so the estimate on day t only uses bars up to t (the formula needs eta_{t+1}).
    product = product.shift(1)
    s2 = 4.0 * product.rolling(window, min_periods=window // 2).mean()
    return np.sqrt(s2.clip(lower=0.0))


def corwin_schultz(high: pd.DataFrame, low: pd.DataFrame, window: int = 63) -> pd.DataFrame:
    """Rolling Corwin-Schultz spread estimate (negative daily estimates set to 0, as in the paper)."""
    hl = np.log(high / low) ** 2
    beta = hl + hl.shift(1)
    h2 = np.maximum(high, high.shift(1))
    l2 = np.minimum(low, low.shift(1))
    gamma = np.log(h2 / l2) ** 2
    alpha = (np.sqrt(2.0 * beta) - np.sqrt(beta)) / _K - np.sqrt(gamma / _K)
    spread = (2.0 * (np.exp(alpha) - 1.0) / (1.0 + np.exp(alpha))).clip(lower=0.0)
    return spread.rolling(window, min_periods=window // 2).mean()


def amihud_bps_per_million(log_returns: pd.DataFrame, dollar_volume: pd.DataFrame, window: int = 63,
                           genuine: pd.DataFrame | None = None) -> pd.DataFrame:
    """Trailing mean of |return| / (dollar volume in $M), in basis points per $1M traded.

    Filled / zero-volume days are excluded (division by zero would dominate the mean).
    """
    dv_millions = dollar_volume.where(dollar_volume > 0) / 1e6
    ratio = log_returns.abs() / dv_millions * 1e4
    if genuine is not None:
        ratio = ratio.where(genuine)
    return ratio.rolling(window, min_periods=window // 2).mean()
