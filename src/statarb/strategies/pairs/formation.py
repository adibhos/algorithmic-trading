"""Monthly pair formation: run the five-stage funnel as of one date.

Uses only data up to and including ``as_of`` (the formation window), so the pairs it
returns can be traded from the next session on. In the walk-forward backtest this is
called once per re-formation date.

Every evaluated pair is kept in the output with the stage it failed at, so the funnel
is auditable ("why was KO/PEP dropped this month?").
"""

from __future__ import annotations

import hashlib
import logging
import pickle
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from quantcore.data.cleaning import run_lengths
from quantcore.data.panel import PricePanel
from quantcore.engine.costs import spread_bps_frame

from statarb.analysis.clustering import candidate_pairs, cluster_within_groups, market_residual_returns
from statarb.analysis.cointegration import benjamini_hochberg, engle_granger, johansen_confirms
from statarb.analysis.mean_reversion import half_life, hurst_exponent
from statarb.config import PairsConfig
from statarb.costs import expected_gross_profit, pair_round_trip_cost

log = logging.getLogger(__name__)
MARKET_SYMBOL = "SPY"
_CACHE_DIR: Path | None = None


def set_formation_cache(path: str | Path | None) -> None:
    """Cache the expensive part of formation (clustering + Engle-Granger on every candidate) on disk.

    Studies re-run the same walk-forward many times with different signal, filter or risk
    settings; stages 1-3a do not depend on those, and are ~90% of a backtest's runtime. The
    key covers the date, every setting stages 1-3a use, the tradable names with their groups and
    a checksum of the window's prices, so a hit is the same computation, never an approximation.
    """
    global _CACHE_DIR
    _CACHE_DIR = Path(path) if path is not None else None
    if _CACHE_DIR is not None:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)


def _cache_key(as_of: pd.Timestamp, cfg: PairsConfig, tradable: list[str], groups: pd.Series,
               prices: pd.DataFrame) -> str:
    fc = cfg.formation
    parts = (str(as_of.date()), fc.lookback_sessions, fc.min_formation_coverage, fc.max_formation_gap,
             fc.optics_min_samples, fc.optics_xi, fc.optics_max_eps, tuple(tradable),
             tuple(groups.reindex(tradable).astype(str)), round(float(np.nansum(prices.to_numpy())), 4))
    return hashlib.sha1(repr(parts).encode()).hexdigest()


@dataclass
class FormationResult:
    as_of: pd.Timestamp
    funnel: pd.DataFrame     # stage -> count surviving
    pairs: pd.DataFrame      # every tested pair with all statistics and the stage it failed
    selected: pd.DataFrame   # the pairs to trade until the next formation date


def _group_and_test(w: PricePanel, tradable: list[str], groups: pd.Series, fc, n_window: int):
    """Stage 2 (sector + OPTICS candidates) and the Engle-Granger statistics of stage 3a."""
    stage2: list[tuple[str, int]] = []
    rets = w.log_returns[tradable].iloc[1:]
    market = (w.log_returns[MARKET_SYMBOL].iloc[1:] if MARKET_SYMBOL in w.log_returns
              else rets.mean(axis=1))
    resid = market_residual_returns(rets, market)
    labels = cluster_within_groups(resid, groups, fc.optics_min_samples, fc.optics_xi, fc.optics_max_eps)
    stage2.append(("2a names with a sector", int(groups.reindex(tradable).notna().sum())))
    stage2.append(("2b names in an OPTICS cluster", int((labels != "noise").sum())))
    candidates = candidate_pairs(labels)
    stage2.append(("2c candidate pairs", len(candidates)))

    logp = np.log(w.genuine_prices())  # statistics never see filled prices
    rows = []
    for a, b in candidates:
        pair = logp[[a, b]].dropna()
        row: dict[str, object] = {"a": a, "b": b, "cluster": labels[a], "failed_stage": ""}
        if len(pair) < 0.9 * n_window:
            row["failed_stage"] = "3 insufficient overlap"
            rows.append(row)
            continue
        eg = engle_granger(pair[a], pair[b])
        y, x = (a, b) if eg.dependent == "y" else (b, a)
        row.update(y=y, x=x, eg_pvalue=eg.pvalue, eg_p_ab=eg.pvalue_yx, eg_p_ba=eg.pvalue_xy,
                   beta=eg.beta, alpha=eg.alpha)
        rows.append(row)
    return stage2, candidates, labels, rows


def run_formation(panel: PricePanel, groups: pd.Series, as_of: str | pd.Timestamp,
                  cfg: PairsConfig) -> FormationResult:
    fc, sc = cfg.formation, cfg.signals
    dates = panel.adj_close.index
    as_of = dates[dates <= pd.Timestamp(as_of)][-1]
    end = dates.get_loc(as_of)
    window = dates[max(0, end - fc.lookback_sessions + 1): end + 1]
    w = panel.window(window[0], window[-1])
    funnel: list[tuple[str, int]] = []

    # Stage 1: tradability --------------------------------------------------------------
    eligible = panel.eligible.loc[as_of]
    names = eligible.index[eligible.to_numpy(bool)]
    funnel.append(("1a eligible (price, $volume, history, membership)", len(names)))
    coverage = w.genuine[names].mean()
    longest_gap = (~w.genuine[names]).apply(lambda col: int(run_lengths(col).max()) if len(col) else 0)
    tradable = [s for s in names
                if coverage[s] >= fc.min_formation_coverage and longest_gap[s] <= fc.max_formation_gap]
    funnel.append((f"1b >= {fc.min_formation_coverage:.0%} genuine prices, no gap > {fc.max_formation_gap}",
                   len(tradable)))
    if cfg.costs.spread_model == "flat":
        est_spread = pd.Series(cfg.costs.assumed_spread_bps, index=names)
    else:  # trailing window only: the last row is the spread known at the formation close
        est_spread = spread_bps_frame(w.dollar_volume[names], cfg.costs).iloc[-1]

    # Stages 2 and 3a statistics (cached: they depend on nothing tuned downstream) ----------
    key = path = None
    if _CACHE_DIR is not None:
        key = _cache_key(as_of, cfg, tradable, groups, w.adj_close[tradable])
        path = _CACHE_DIR / f"{as_of.date()}_{key[:16]}.pkl"
    if path is not None and path.exists():
        stage2, candidates, labels, rows = pickle.loads(path.read_bytes())
    else:
        stage2, candidates, labels, rows = _group_and_test(w, tradable, groups, fc, len(window))
        if path is not None:
            path.write_bytes(pickle.dumps((stage2, candidates, labels, rows)))
    funnel += stage2
    logp = np.log(w.genuine_prices())  # statistics never see filled prices
    rows = [dict(r) for r in rows]
    stat_columns = ["y", "x", "eg_pvalue", "eg_p_ab", "eg_p_ba", "beta", "alpha", "johansen_stat", "johansen_crit",
                    "johansen_pass", "half_life", "hurst", "spread_std", "expected_profit", "round_trip_cost",
                    "cost_coverage"]
    pairs = pd.DataFrame(rows, columns=["a", "b", "cluster", "failed_stage", *stat_columns])
    for col in stat_columns[2:]:
        pairs[col] = pairs[col].astype("float64")
    pairs["johansen_pass"] = pairs["johansen_pass"].astype("object")
    if pairs.empty:
        pairs["selected"] = pd.Series(dtype=bool)
        return FormationResult(as_of, pd.DataFrame(funnel, columns=["stage", "count"]), pairs, pairs)

    tested = pairs["eg_pvalue"].notna()
    if fc.multiple_testing == "bh":
        fdr = benjamini_hochberg(pairs.loc[tested, "eg_pvalue"], fc.fdr_alpha).reindex(pairs.index, fill_value=False)
        label = f"3a Engle-Granger both orders, FDR {fc.fdr_alpha:g}"
    elif fc.multiple_testing == "none":
        fdr = tested & (pairs["eg_pvalue"] < fc.fdr_alpha)
        label = f"3a Engle-Granger both orders, p < {fc.fdr_alpha:g} (no FDR control)"
    else:
        raise ValueError(f"formation.multiple_testing must be 'bh' or 'none', not {fc.multiple_testing!r}")
    pairs["fdr_pass"] = fdr
    pairs.loc[tested & ~fdr, "failed_stage"] = "3a Engle-Granger (FDR)"
    funnel.append((label, int(fdr.sum())))

    for i in pairs.index[fdr]:
        y, x = pairs.at[i, "y"], pairs.at[i, "x"]
        pair = logp[[y, x]].dropna()
        ok, stat, crit = johansen_confirms(pair[y], pair[x], fc.johansen_confidence)
        pairs.loc[i, ["johansen_stat", "johansen_crit", "johansen_pass"]] = [stat, crit, ok]
        if not ok:
            pairs.at[i, "failed_stage"] = "3b Johansen"
    alive = pairs["failed_stage"] == ""
    funnel.append(("3b Johansen confirms", int(alive.sum())))

    # Stage 4: mean-reversion quality ---------------------------------------------------
    for i in pairs.index[alive]:
        y, x = pairs.at[i, "y"], pairs.at[i, "x"]
        spread = (logp[y] - pairs.at[i, "beta"] * logp[x] - pairs.at[i, "alpha"]).dropna()
        hl, h = half_life(spread), hurst_exponent(spread)
        pairs.loc[i, ["half_life", "hurst", "spread_std"]] = [hl, h, float(spread.std())]
        if not (fc.min_half_life <= hl <= fc.max_half_life):
            pairs.at[i, "failed_stage"] = "4a half-life"
        elif not h < fc.max_hurst:
            pairs.at[i, "failed_stage"] = "4b Hurst"
    alive = pairs["failed_stage"] == ""
    funnel.append((f"4a half-life in [{fc.min_half_life:g}, {fc.max_half_life:g}]",
                   int((alive | (pairs["failed_stage"] == "4b Hurst")).sum())))
    funnel.append((f"4b Hurst < {fc.max_hurst:g}", int(alive.sum())))

    # Stage 5: economics ----------------------------------------------------------------
    for i in pairs.index[alive]:
        y, x = pairs.at[i, "y"], pairs.at[i, "x"]
        profit = expected_gross_profit(fc.reference_notional, pairs.at[i, "spread_std"], sc.entry_z, sc.exit_z)
        # OU decay from entry_z to exit_z takes log2(entry/exit) half-lives on average.
        expected_holding = pairs.at[i, "half_life"] * np.log2(sc.entry_z / max(sc.exit_z, 0.1))
        cost = pair_round_trip_cost(
            fc.reference_notional, pairs.at[i, "beta"], panel.close.at[as_of, y], panel.close.at[as_of, x],
            est_spread[y], est_spread[x], holding_days=expected_holding, cfg=cfg.costs)
        pairs.loc[i, ["expected_profit", "round_trip_cost", "cost_coverage"]] = [profit, cost, profit / cost]
        if profit / cost < fc.min_cost_coverage:
            pairs.at[i, "failed_stage"] = "5 cost coverage"
    alive = pairs["failed_stage"] == ""
    funnel.append((f"5 profit/cost >= {fc.min_cost_coverage:g}", int(alive.sum())))

    # Selection with concentration limits ----------------------------------------------
    pairs["selected"] = False
    per_group: dict[str, int] = {}
    per_symbol: dict[str, int] = {}
    for i in pairs[alive].sort_values("cost_coverage", ascending=False).index:
        y, x, g = pairs.at[i, "y"], pairs.at[i, "x"], str(pairs.at[i, "cluster"]).split(":")[0]
        if (per_group.get(g, 0) >= fc.max_pairs_per_group or per_symbol.get(y, 0) >= fc.max_pairs_per_symbol
                or per_symbol.get(x, 0) >= fc.max_pairs_per_symbol):
            continue
        pairs.at[i, "selected"] = True
        per_group[g] = per_group.get(g, 0) + 1
        per_symbol[y] = per_symbol.get(y, 0) + 1
        per_symbol[x] = per_symbol.get(x, 0) + 1
        if int(pairs["selected"].sum()) >= fc.max_pairs:
            break
    funnel.append(("selected (concentration limits)", int(pairs["selected"].sum())))

    pairs.insert(0, "as_of", as_of)
    selected = pairs[pairs["selected"]].reset_index(drop=True)
    log.info("formation %s: %d candidates -> %d selected", as_of.date(), len(candidates), len(selected))
    return FormationResult(as_of, pd.DataFrame(funnel, columns=["stage", "count"]), pairs, selected)
