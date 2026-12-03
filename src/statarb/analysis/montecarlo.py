"""Monte Carlo tools for judging a walk-forward result.

The walk-forward backtest gives one path: every month a fold forms pairs on the trailing
12 months and trades them on month 13, then the window rolls forward one month. Three
Monte Carlo questions are asked of that path (scripts/monte_carlo_study.py runs them):

1. **How lucky was the path?** :func:`bootstrap_paths` resamples the out-of-sample *daily* returns
   in blocks (stationary bootstrap, mean block one month, so autocorrelation and volatility
   clustering survive) and recomputes Sharpe, total return and max drawdown on each simulated
   path. The spread of those numbers is what the single backtest number hides.
2. **Does selection beat chance?** Re-run the identical walk-forward with randomly chosen
   related pairs (:mod:`statarb.strategies.pairs.null`) many times; :func:`permutation_pvalue`
   is the share of null runs that did at least as well as the real one.
3. **Would the method find an edge if there were one?** :func:`synthetic_market` builds markets
   with a known number of truly cointegrated pairs (and markets with none). Running the same
   walk-forward on them measures detection power, false discoveries and the Sharpe ratio the
   machinery delivers when the edge is real, so a flat result on real data can be read as
   "no edge" rather than "broken pipeline".
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

TRADING_DAYS = 252


# -- 1. bootstrap ---------------------------------------------------------------------------
def stationary_bootstrap_indices(n: int, mean_block: float, rng: np.random.Generator) -> np.ndarray:
    """Politis-Romano stationary bootstrap: blocks of geometric length (mean ``mean_block``), wrapping."""
    if n <= 0:
        return np.empty(0, dtype=int)
    p = 1.0 / max(mean_block, 1.0)
    idx = np.empty(n, dtype=int)
    idx[0] = rng.integers(n)
    new_block = rng.random(n) < p
    starts = rng.integers(n, size=n)
    for t in range(1, n):
        idx[t] = starts[t] if new_block[t] else (idx[t - 1] + 1) % n
    return idx


def path_stats(returns: np.ndarray) -> dict[str, float]:
    r = np.asarray(returns, dtype=float)
    sd = r.std(ddof=1) if len(r) > 1 else np.nan
    equity = np.cumprod(1.0 + r)
    peak = np.maximum.accumulate(equity)
    return {
        "sharpe": float(r.mean() / sd * np.sqrt(TRADING_DAYS)) if sd and sd > 0 else 0.0,
        "total_return": float(equity[-1] - 1.0) if len(r) else 0.0,
        "max_drawdown": float((equity / peak - 1.0).min()) if len(r) else 0.0,
    }


def bootstrap_paths(daily_returns: pd.Series, n_paths: int = 5000, mean_block: float = 21.0,
                    seed: int = 0) -> pd.DataFrame:
    """One row of :func:`path_stats` per resampled path of the same length as the input."""
    r = daily_returns.dropna().to_numpy(float)
    rng = np.random.default_rng(seed)
    rows = [path_stats(r[stationary_bootstrap_indices(len(r), mean_block, rng)]) for _ in range(n_paths)]
    return pd.DataFrame(rows)


def summarize_distribution(paths: pd.DataFrame, actual: dict[str, float] | None = None) -> pd.DataFrame:
    """5th / 50th / 95th percentiles per statistic, P(stat > 0) and the actual value."""
    q = paths.quantile([0.05, 0.5, 0.95]).T
    q.columns = ["p05", "median", "p95"]
    q["prob_positive"] = (paths > 0).mean()
    if actual is not None:
        q["actual"] = pd.Series(actual)
    return q


def monthly_folds(daily: pd.DataFrame, formations: pd.DataFrame, lookback_sessions: int) -> pd.DataFrame:
    """The walk-forward as a table of folds: formation window -> test month -> result.

    Fold m forms on the trailing ``lookback_sessions`` ending at the first session of month m
    (i.e. the previous 12 months) and trades from the next session to the end of month m.
    """
    eq = daily["equity"]
    sessions = eq.index
    rows = []
    for f in formations.itertuples():
        as_of = pd.Timestamp(f.as_of)
        month = sessions[(sessions.year == as_of.year) & (sessions.month == as_of.month)]
        if len(month) == 0:
            continue
        pos = sessions.get_loc(month[0])
        start_eq = eq.iloc[pos - 1] if pos > 0 else eq.iloc[0]
        rows.append({
            "test_month": as_of.strftime("%Y-%m"),
            "formation_start": None,  # filled below from the panel calendar when available
            "formation_end": as_of.date(),
            "pairs_selected": int(getattr(f, "selected", 0)),
            "month_return": float(eq.loc[month[-1]] / start_eq - 1.0),
            "avg_positions": float(daily.loc[month, "positions"].mean()) if "positions" in daily else np.nan,
            "costs": float(daily.loc[month, "costs"].sum()) if "costs" in daily else np.nan,
        })
    out = pd.DataFrame(rows)
    if not out.empty:
        out["formation_start"] = f"{lookback_sessions} sessions before formation_end"
    return out


# -- 2. permutation test --------------------------------------------------------------------
def permutation_pvalue(actual: float, null: np.ndarray | pd.Series) -> float:
    """Share of null outcomes >= actual, with the +1 correction (never exactly 0)."""
    null = np.asarray(null, dtype=float)
    null = null[np.isfinite(null)]
    return float((1 + (null >= actual).sum()) / (1 + len(null)))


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
    from statarb.data.calendar import trading_sessions
    from statarb.data.panel import PricePanel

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
