"""Monte Carlo tests for the pairs strategy.

The bootstrap and permutation p-value are the core's (:mod:`quantcore.analysis.montecarlo`,
re-exported here). This module adds what is specific to pairs:

* the random-pair null is :mod:`statarb.strategies.pairs.null` (same candidates, same count,
  same rules, pairs drawn at random);
* :func:`synthetic_market` builds markets with a known number of truly cointegrated pairs (and
  markets with none). Running the same walk-forward on them measures detection power, false
  discoveries and the Sharpe ratio the machinery delivers when the edge is real, so a flat
  result on real data can be read as "no edge" rather than "broken pipeline".
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from quantcore.analysis.montecarlo import (  # noqa: F401  (re-exported)
    bootstrap_paths,
    monthly_folds,
    path_stats,
    permutation_pvalue,
    stationary_bootstrap_indices,
    summarize_distribution,
)


# -- 3. synthetic markets -------------------------------------------------------------------
@dataclass(frozen=True)
class SyntheticSpec:
    """A market with ``true_pairs`` cointegrated pairs per sector hidden among unrelated names."""

    sectors: int = 4
    true_pairs: int = 3                  # per sector; 0 = a market with no edge at all
    noise_names: int = 8                 # per sector: share the sector factor, no cointegration
    years: float = 4.0
    ou_phi: float = 0.85                 # daily AR(1) of the planted spread -> half-life ~4.3 sessions
    spread_vol: float = 0.008            # daily innovation of the planted spread
    idio_vol: float = 0.012
    market_vol: float = 0.01
    break_prob: float = 0.0              # per pair per year: the relationship permanently breaks


def synthetic_market(spec: SyntheticSpec, seed: int, start: str = "2015-01-02"):
    """Build a :class:`PricePanel` (plus groups and the planted pairs) from ``spec``.

    Imported lazily so analysis code does not depend on the data layer at import time.
    """
    from quantcore.data.calendar import trading_sessions
    from quantcore.data.panel import PricePanel

    rng = np.random.default_rng(seed)
    dates = trading_sessions(start, str((pd.Timestamp(start) + pd.DateOffset(days=int(365.25 * spec.years))).date()))
    n = len(dates)
    market = np.cumsum(rng.normal(0, spec.market_vol, n))
    logp, groups, planted = {"SPY": market + 5.0}, {"SPY": "Index"}, []
    for s in range(spec.sectors):
        sector = f"Sector{s}"
        factor = np.cumsum(rng.normal(0, 0.006, n))
        for k in range(spec.true_pairs):
            base = market + factor + np.cumsum(rng.normal(0, spec.idio_vol, n))
            spread = np.zeros(n)
            eps = rng.normal(0, spec.spread_vol, n)
            for t in range(1, n):
                spread[t] = spec.ou_phi * spread[t - 1] + eps[t]
            if spec.break_prob > 0 and rng.random() < spec.break_prob * spec.years:
                t0 = int(rng.integers(n // 4, n))   # after the break the spread is a random walk
                spread[t0:] = spread[t0] + np.cumsum(rng.normal(0, spec.spread_vol, n - t0))
            beta = float(rng.uniform(0.6, 1.4))
            a, b = f"S{s}P{k}A", f"S{s}P{k}B"
            logp[a] = 4.0 + base
            logp[b] = 3.5 + beta * base + spread
            groups[a] = groups[b] = sector
            planted.append(tuple(sorted((a, b))))
        for k in range(spec.noise_names):
            name = f"S{s}N{k}"
            logp[name] = 4.0 + market + factor + np.cumsum(rng.normal(0, spec.idio_vol * 1.2, n))
            groups[name] = sector
    adj = pd.DataFrame(np.exp(pd.DataFrame(logp, index=dates)))
    true = pd.DataFrame(True, index=dates, columns=adj.columns)
    opens = adj * np.exp(rng.normal(0, 0.002, adj.shape))
    panel = PricePanel(adj_close=adj, close=adj, adj_high=adj * 1.01, adj_low=adj * 0.99,
                       log_returns=np.log(adj).diff(), dollar_volume=adj * 0 + 2e8, genuine=true,
                       eligible=true, large_move=~true, open=opens, dividend=adj * 0.0)
    return panel, pd.Series(groups), planted
