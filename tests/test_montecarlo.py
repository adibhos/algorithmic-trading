"""Monte Carlo tools, random-pair null, formation cache, 12-month cap and the liquidity spread model."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from quantcore.engine.costs import spread_bps_frame
from quantcore.strategies.base import MarketSnapshot

from helpers import synthetic_pair_panel
from statarb.analysis.montecarlo import (
    SyntheticSpec,
    bootstrap_paths,
    path_stats,
    permutation_pvalue,
    stationary_bootstrap_indices,
    synthetic_market,
)
from statarb.config import CostConfig, FormationConfig, PairsConfig
from statarb.engine.study import Job, formation_dates, run_job
from statarb.strategies.pairs import formation as formation_mod
from statarb.strategies.pairs.formation import run_formation
from statarb.strategies.pairs.null import RandomPairsStrategy

PANEL, GROUPS, PLANTED = synthetic_pair_panel(seed=5, end="2023-09-29")
CFG = PairsConfig()


def test_stationary_bootstrap_keeps_blocks_and_length():
    idx = stationary_bootstrap_indices(1000, 20, np.random.default_rng(0))
    assert len(idx) == 1000 and idx.min() >= 0 and idx.max() < 1000
    continues = np.mean(np.diff(idx) % 1000 == 1)
    assert 0.9 < continues < 0.99          # ~1 - 1/20 of steps continue the current block


def test_bootstrap_of_a_positive_drift_is_mostly_positive():
    rets = pd.Series(np.random.default_rng(1).normal(0.001, 0.01, 2000))
    paths = bootstrap_paths(rets, n_paths=300, seed=2)
    assert (paths["sharpe"] > 0).mean() > 0.95
    assert path_stats(np.array([0.1, -0.5, 0.2]))["max_drawdown"] == pytest.approx(-0.5)


def test_permutation_pvalue():
    null = np.arange(99)
    assert permutation_pvalue(1000, null) == pytest.approx(1 / 100)
    assert permutation_pvalue(-1, null) == pytest.approx(1.0)


def test_formation_cache_returns_the_same_result(tmp_path):
    as_of = PANEL.close.index[300]
    plain = run_formation(PANEL, GROUPS, as_of, CFG)
    formation_mod.set_formation_cache(tmp_path)
    try:
        first = run_formation(PANEL, GROUPS, as_of, CFG)
        assert len(list(tmp_path.glob("*.pkl"))) == 1
        second = run_formation(PANEL, GROUPS, as_of, CFG)
    finally:
        formation_mod.set_formation_cache(None)
    pd.testing.assert_frame_equal(plain.pairs, first.pairs)
    pd.testing.assert_frame_equal(plain.pairs, second.pairs)
    pd.testing.assert_frame_equal(plain.funnel, second.funnel)


def test_null_draws_the_same_number_of_pairs_from_the_candidates():
    as_of = PANEL.close.index[300]
    real = run_formation(PANEL, GROUPS, as_of, CFG)
    snap = MarketSnapshot(as_of, PANEL, GROUPS)
    null = RandomPairsStrategy(CFG, seed=3).select(snap)
    assert len(null.selected) == len(real.selected) > 0
    candidates = {frozenset((r.a, r.b)) for r in real.pairs.itertuples()}
    assert all(frozenset((r.y, r.x)) in candidates for r in null.selected.itertuples())
    hl = null.selected["half_life"]
    assert hl.between(CFG.formation.min_half_life, CFG.formation.max_half_life).all()


def test_formation_window_is_capped_at_15_months():
    FormationConfig(lookback_sessions=252)
    FormationConfig(lookback_sessions=315)          # D-36 (v2)
    with pytest.raises(ValueError, match="15 months"):
        FormationConfig(lookback_sessions=504)


def test_liquidity_spread_widens_for_thin_names():
    dates = pd.bdate_range("2020-01-01", periods=100)
    dv = pd.DataFrame({"BIG": 1e9, "MID": 12.5e6, "TINY": 1e5}, index=dates)
    flat = spread_bps_frame(dv, CostConfig())
    assert (flat == 3.0).all().all()
    liq = spread_bps_frame(dv, CostConfig(spread_model="liquidity")).iloc[-1]
    assert liq["BIG"] == pytest.approx(3.0)
    assert liq["MID"] == pytest.approx(6.0)        # sqrt(50M / 12.5M) = 2x
    assert liq["TINY"] == pytest.approx(15.0)      # capped at 5x


def test_formation_dates_are_first_session_of_each_month():
    s = pd.bdate_range("2021-01-01", "2021-04-30")
    assert [d.day for d in formation_dates(s, "2021-01-01", "2021-04-30")] == [1, 1, 1, 1]


@pytest.mark.parametrize("spec,expect_edge", [(SyntheticSpec(sectors=2, years=2.5), True),
                                              (SyntheticSpec(sectors=2, years=2.5, true_pairs=0), False)])
def test_synthetic_market_power_and_size(spec, expect_edge):
    row = run_job(Job("t", CFG, seed=11, synthetic=spec))
    if expect_edge:
        assert row["detection_rate"] > 0.5 and row["full_sharpe"] > 0
    else:
        assert row["avg_pairs_selected"] < 1.0
    panel, groups, planted = synthetic_market(spec, seed=11)
    assert len(planted) == spec.sectors * spec.true_pairs and groups.index.isin(panel.close.columns).all()
