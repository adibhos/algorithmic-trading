"""Candidate generation (stage 2): economic grouping, then OPTICS within each group.

Why not PCA: principal components are statistical blends that are hard to explain and
monitor. What PCA really contributes to clustering is *removing the market factor*
(otherwise every stock looks correlated, especially in a sell-off). We do that
explicitly and interpretably instead: each stock's return minus beta x market return.

Why OPTICS: density-based, no need to pick the number of clusters, and it labels
names that resemble nothing as noise, so they are never forced into a pair.
Running it within each sector keeps groups economically meaningful and small.
"""

from __future__ import annotations

import itertools
import logging

import numpy as np
import pandas as pd
from sklearn.cluster import OPTICS

log = logging.getLogger(__name__)
NOISE = "noise"


def market_residual_returns(returns: pd.DataFrame, market: pd.Series) -> pd.DataFrame:
    """Returns with the market factor removed: r_i - beta_i * r_m (beta from the same window)."""
    m = market.reindex(returns.index)
    valid = m.notna()
    r, m = returns.loc[valid], m.loc[valid]
    m_c = m - m.mean()
    beta = r.sub(r.mean()).mul(m_c, axis=0).sum() / (m_c ** 2).sum()
    return r - np.outer(m, beta)


def correlation_distance(returns: pd.DataFrame) -> pd.DataFrame:
    """d_ij = sqrt(2 (1 - rho_ij)): a proper metric, 0 for identical, 2 for opposite."""
    corr = returns.corr(min_periods=int(len(returns) * 0.8))
    return np.sqrt((2.0 * (1.0 - corr)).clip(lower=0.0))


def cluster_within_groups(resid: pd.DataFrame, groups: pd.Series, min_samples: int = 2,
                          xi: float = 0.05, max_eps: float = np.inf) -> pd.Series:
    """OPTICS cluster label per symbol, e.g. ``"Information Technology:2"`` or ``"noise"``."""
    labels = pd.Series(NOISE, index=resid.columns, dtype="object")
    known = groups.reindex(resid.columns).dropna()
    for group, members in known.groupby(known):
        names = list(members.index)
        if len(names) < max(2, min_samples):
            continue
        dist = correlation_distance(resid[names])
        usable = dist.notna().all(axis=1)
        dist = dist.loc[usable, usable]
        if len(dist) < max(2, min_samples):
            continue
        model = OPTICS(metric="precomputed", min_samples=min_samples, xi=xi, max_eps=max_eps)
        found = model.fit_predict(dist.to_numpy())
        for sym, lab in zip(dist.index, found, strict=True):
            if lab >= 0:
                labels[sym] = f"{group}:{lab}"
        log.debug("group %s: %d names -> %d clusters", group, len(dist), len(set(found) - {-1}))
    return labels


def candidate_pairs(labels: pd.Series) -> list[tuple[str, str]]:
    """All within-cluster pairs, alphabetically ordered, noise excluded."""
    pairs: list[tuple[str, str]] = []
    clustered = labels[labels != NOISE]
    for _, members in clustered.groupby(clustered):
        pairs.extend(itertools.combinations(sorted(members.index), 2))
    return pairs
