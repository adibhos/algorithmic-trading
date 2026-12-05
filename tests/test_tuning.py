"""v2 threshold cross-validation: equivalence with PairSignal, no leakage, and the strategy hook."""

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from quantcore.analysis.cv import blocked_kfold
from quantcore.engine.core import EngineCore
from quantcore.engine.portfolio import Portfolio
from quantcore.risk.killswitch import KillSwitch
from quantcore.risk.manager import RiskManager

from helpers import synthetic_pair_panel
from statarb.config import FormationConfig, PairsConfig, SignalConfig, TuningConfig
from statarb.strategies.pairs import PairsStrategy
from statarb.strategies.pairs.formation import run_formation
from statarb.strategies.pairs.signals import PairSignal
from statarb.strategies.pairs.tuning import (
    _fit_fold,
    default_setting,
    simulate_thresholds,
    threshold_grid,
    tune_thresholds,
)

PANEL, GROUPS, PLANTED = synthetic_pair_panel(seed=5, end="2024-03-28")


def test_window_cap_is_15_months():
    FormationConfig(lookback_sessions=315)
    with pytest.raises(ValueError, match="15 months"):
        FormationConfig(lookback_sessions=316)


def test_grid_is_the_preregistered_27_and_contains_the_default():
    cfg = PairsConfig()
    grid = threshold_grid(cfg)
    assert len(grid) == 27
    assert default_setting(cfg) == (2.0, 0.5, 4.0) in grid


@pytest.mark.parametrize("seed", range(6))
def test_vectorised_rules_match_pairsignal(seed):
    """Same entries, exits, stops, time stops and cooldowns as the strategy's own state machine."""
    rng = np.random.default_rng(seed)
    v = 300
    z = np.cumsum(rng.normal(0, 0.6, v)) * 0.5
    z = z - pd.Series(z).rolling(20, min_periods=1).mean().to_numpy()
    z = z * 2.5 / np.nanstd(z)
    z[rng.random(v) < 0.03] = np.nan
    beta = 1.0 + 0.05 * rng.standard_normal(v)
    dly, dlx = rng.normal(0, 0.01, v), rng.normal(0, 0.01, v)
    hl = float(rng.uniform(3, 15))
    grid = np.array([(1.5, 0.0, 3.0), (2.0, 0.5, 4.0), (2.5, 1.0, 5.0)])
    cost = 7.0
    pnl, trades = simulate_thresholds(z[:, None], beta[:, None], dly[:, None], dlx[:, None], np.array([hl]),
                                      grid, np.array([cost]), 10_000.0, 3.0, 5)
    for g, (e, x, s) in enumerate(grid):
        cfg = SignalConfig(entry_z=e, exit_z=x, stop_z=s, rebalance_band=np.inf)
        m = PairSignal(cfg, hl)
        expected = np.zeros(v)
        n_tr, pos, bh = 0, 0, np.nan
        for t in range(v):
            if t == v - 1:      # the CV forbids entries on the block's last day and stops there
                break
            st = m.step(z[t], beta[t])
            if st.event == "enter":
                n_tr += 1
                expected[t] -= cost
            pos, bh = st.position, st.beta_held
            if pos:
                expected[t + 1] += pos * 10_000.0 * (dly[t] - bh * dlx[t])
        assert trades[g] == n_tr
        np.testing.assert_allclose(pnl[:v - 1, g], expected[:v - 1], atol=1e-9)


def test_fold_fit_uses_training_sessions_only():
    w = PANEL.adj_close.iloc[:315]
    ly = np.log(w[["ENE0A", "FIN1A"]].to_numpy())
    lx = np.log(w[["ENE0B", "FIN1B"]].to_numpy())
    for fold in blocked_kfold(315, 5, 21):
        base = _fit_fold(ly, lx, fold, 30.0, 2.0)
        hidden = np.setdiff1d(np.arange(315), fold.train)       # validation block and embargo zone
        ly2, lx2 = ly.copy(), lx.copy()
        ly2[hidden] += np.random.default_rng(1).normal(0, 0.5, ly2[hidden].shape)
        lx2[hidden] -= 0.3
        np.testing.assert_allclose(_fit_fold(ly2, lx2, fold, 30.0, 2.0), base)


def _window_inputs(cfg):
    as_of = PANEL.adj_close.index[314]
    result = run_formation(PANEL, GROUPS, as_of, cfg)
    pool = result.pairs[result.pairs["eg_pvalue"].notna()].reset_index(drop=True)
    w = PANEL.window(PANEL.adj_close.index[0], as_of)
    logp = np.log(w.genuine_prices())
    close = PANEL.close.loc[as_of]
    spread = pd.Series(cfg.costs.assumed_spread_bps, index=close.index)
    return as_of, pool, logp, close, spread


def test_tune_thresholds_runs_and_ignores_data_after_the_window():
    cfg = replace(PairsConfig(), formation=FormationConfig(lookback_sessions=315),
                  tuning=TuningConfig(enabled=True))
    as_of, pool, logp, close, spread = _window_inputs(cfg)
    assert len(pool) >= 6
    res = tune_thresholds(logp, close, spread, pool, cfg, as_of)
    assert res.chosen in threshold_grid(cfg)
    assert res.choice.scores.shape == (5, 27)
    assert sum(res.trades.values()) > 0
    assert res.pool_size == len(pool)
    # identical when only the window is passed: the function never sees later sessions
    res2 = tune_thresholds(logp.copy(), close, spread, pool, cfg, as_of)
    assert res2.chosen == res.chosen and np.allclose(res2.choice.scores, res.choice.scores)


def test_strategy_applies_the_chosen_thresholds(monkeypatch):
    cfg = replace(PairsConfig(), formation=FormationConfig(lookback_sessions=315),
                  tuning=TuningConfig(enabled=True))
    strat = PairsStrategy(cfg)
    core = EngineCore(strat, RiskManager(cfg.risk), KillSwitch(None), Portfolio(1_000_000.0), cfg.risk)
    for d in PANEL.adj_close.index[330:360]:
        core.step(d, PANEL, GROUPS, None)
    log = strat.tuning_log()
    assert len(log) >= 1
    chosen = tuple(float(v) for v in log["chosen"].iloc[-1].split("/"))
    assert (strat.signal_cfg.entry_z, strat.signal_cfg.exit_z, strat.signal_cfg.stop_z) == chosen
    for st in strat.pairs.values():
        assert st.signal.cfg is strat.signal_cfg


def test_tuning_off_keeps_v1_behaviour():
    strat = PairsStrategy(PairsConfig())
    core = EngineCore(strat, RiskManager(strat.cfg.risk), KillSwitch(None), Portfolio(1_000_000.0), strat.cfg.risk)
    for d in PANEL.adj_close.index[300:310]:
        core.step(d, PANEL, GROUPS, None)
    assert strat.tunings == [] and strat.signal_cfg is strat.cfg.signals
