"""Cointegration tests (stage 3).

Primary: Engle-Granger, run in *both* orders. The test regresses y on x and runs an
ADF test on the residuals with MacKinnon critical values. Its result depends on which
leg is y, so we require both orders to pass and report the worse p-value.

(An extra "ADF on the residuals" would be the same test again with the wrong critical
values: standard ADF tables ignore that beta was estimated, so they are too lenient.)

Multiple testing: thousands of pairs tested at 5% produce hundreds of false positives
by luck. Benjamini-Hochberg controls the expected share of false discoveries instead.

Confirmation: the Johansen trace test treats both legs symmetrically and estimates the
relationship by maximum likelihood, a methodologically different route to the same
question.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from statsmodels.tsa.stattools import coint
from statsmodels.tsa.vector_ar.vecm import coint_johansen

_JOHANSEN_COL = {0.90: 0, 0.95: 1, 0.99: 2}


@dataclass(frozen=True)
class EngleGrangerResult:
    pvalue: float          # worse (max) of the two orderings
    pvalue_yx: float       # y regressed on x
    pvalue_xy: float       # x regressed on y
    dependent: str         # "y" or "x": the ordering with the lower p-value (used for the spread)
    beta: float            # hedge ratio for the chosen ordering (log prices)
    alpha: float


def _ols(y: np.ndarray, x: np.ndarray) -> tuple[float, float]:
    x_c = x - x.mean()
    beta = float((x_c * (y - y.mean())).sum() / (x_c ** 2).sum())
    return beta, float(y.mean() - beta * x.mean())


def engle_granger(y: pd.Series, x: pd.Series) -> EngleGrangerResult:
    """Both-order Engle-Granger test on (log) price series of equal length, no NaNs."""
    yv, xv = y.to_numpy(float), x.to_numpy(float)
    p_yx = float(coint(yv, xv, trend="c", autolag="aic")[1])
    p_xy = float(coint(xv, yv, trend="c", autolag="aic")[1])
    if p_yx <= p_xy:
        beta, alpha = _ols(yv, xv)
        dependent = "y"
    else:
        beta, alpha = _ols(xv, yv)
        dependent = "x"
    return EngleGrangerResult(max(p_yx, p_xy), p_yx, p_xy, dependent, beta, alpha)


def johansen_confirms(y: pd.Series, x: pd.Series, confidence: float = 0.95) -> tuple[bool, float, float]:
    """(passes, trace statistic, critical value) for rank >= 1 with a constant, 1 lag."""
    res = coint_johansen(np.column_stack([y.to_numpy(float), x.to_numpy(float)]), det_order=0, k_ar_diff=1)
    stat, crit = float(res.lr1[0]), float(res.cvt[0, _JOHANSEN_COL[confidence]])
    return stat > crit, stat, crit


def benjamini_hochberg(pvalues: pd.Series, alpha: float) -> pd.Series:
    """True where the null is rejected with the false-discovery rate held at ``alpha``."""
    p = pvalues.dropna().sort_values()
    m = len(p)
    if m == 0:
        return pd.Series(False, index=pvalues.index)
    thresholds = alpha * np.arange(1, m + 1) / m
    below = np.nonzero(p.to_numpy() <= thresholds)[0]
    reject = pd.Series(False, index=pvalues.index)
    if below.size:
        reject.loc[p.index[: below.max() + 1]] = True
    return reject
