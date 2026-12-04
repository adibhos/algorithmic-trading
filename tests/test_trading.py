from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from quantcore.engine.costs import commission
from quantcore.risk.var import expected_shortfall, historical_var, stress_test, vol_target_notional

from statarb.config import CostConfig, SignalConfig
from statarb.costs import pair_round_trip_cost
from statarb.strategies.pairs.kalman import kalman_hedge
from statarb.strategies.pairs.signals import breakdown_block, generate_signals


# -- Kalman ---------------------------------------------------------------------------------
def test_kalman_tracks_beta_and_adapts_to_a_shift():
    rng = np.random.default_rng(0)
    n = 1500
    x = pd.Series(4 + np.cumsum(rng.normal(0, 0.01, n)))
    true_beta = np.where(np.arange(n) < 750, 0.8, 1.1)
    y = pd.Series(true_beta * x + 0.5 + rng.normal(0, 0.005, n))
    out = kalman_hedge(y, x, delta=1e-4, obs_var=1e-4)
    assert out["beta"].iloc[700] == pytest.approx(0.8, abs=0.05)
    assert out["beta"].iloc[-1] == pytest.approx(1.1, abs=0.05)
    assert abs(out["zscore"].iloc[100:].mean()) < 0.2


def test_kalman_forecast_uses_only_past():
    rng = np.random.default_rng(1)
    x = pd.Series(np.cumsum(rng.normal(0, 0.01, 300)))
    y = 0.9 * x + rng.normal(0, 0.01, 300)
    base = kalman_hedge(y, x)
    y2 = y.copy()
    y2.iloc[200:] += 1.0
    pd.testing.assert_frame_equal(base.iloc[:200], kalman_hedge(y2, x).iloc[:200])


# -- costs ----------------------------------------------------------------------------------
def test_commission_minimum_and_cap():
    cfg = CostConfig()
    small = commission(10, 50.0, cfg)  # 10 shares: broker minimum $0.35 applies
    assert small == pytest.approx(0.35 + 10 * (cfg.exchange_per_share + cfg.clearing_per_share))
    big = commission(1000, 50.0, cfg)
    assert big == pytest.approx(1000 * (0.0035 + cfg.exchange_per_share + cfg.clearing_per_share))
    penny = commission(1000, 0.10, cfg)  # 1% cap on $100 of stock = $1 broker fee
    assert penny == pytest.approx(1.0 + 1000 * (cfg.exchange_per_share + cfg.clearing_per_share))
    assert commission(100, 50, cfg, sell=True) > commission(100, 50, cfg, sell=False)
    assert commission(100, 50, CostConfig(plan="fixed")) == pytest.approx(1.0)


def test_round_trip_cost_scales_with_spread_and_holding():
    cfg = CostConfig()
    base = pair_round_trip_cost(10_000, 1.0, 50, 80, 5, 5, 10, cfg)
    assert pair_round_trip_cost(10_000, 1.0, 50, 80, 20, 20, 10, cfg) > base
    assert pair_round_trip_cost(10_000, 1.0, 50, 80, 5, 5, 60, cfg) > base
    assert 5 < base < 40  # ~$20k gross traded twice: a few bps all-in


# -- signals --------------------------------------------------------------------------------
def _run(z_values, beta_values=None, half_life=10.0, blocked=None, **overrides):
    idx = pd.bdate_range("2024-01-01", periods=len(z_values))
    z = pd.Series(z_values, index=idx, dtype=float)
    beta = pd.Series(beta_values if beta_values is not None else [1.0] * len(z_values), index=idx)
    cfg = SignalConfig(**{"cooldown_sessions": 2, **overrides})
    return generate_signals(z, beta, half_life, cfg, blocked=None if blocked is None else pd.Series(blocked, index=idx))


def test_hysteresis_entry_exit():
    out = _run([0, 2.1, 1.5, 0.9, 0.4, 0.0, -2.2, -1.0, -0.3])
    assert out["event"].tolist() == ["", "enter", "", "", "exit", "", "enter", "", "exit"]
    assert out["position"].tolist() == [0, -1, -1, -1, 0, 0, 1, 1, 0]


def test_no_flip_flop_around_entry_threshold():
    out = _run([2.05, 1.95, 2.05, 1.95, 2.05, 1.95])
    assert (out["event"] == "enter").sum() == 1


def test_stop_and_cooldown():
    out = _run([2.5, 3.0, 4.2, 2.5, 2.5, 2.5])
    assert out["event"].tolist() == ["enter", "", "stop", "", "", "enter"]


def test_time_stop():
    out = _run([2.5] + [1.5] * 6, half_life=2.0)  # max hold = 3 x 2 = 6 sessions
    assert "time_stop" in out["event"].tolist()


def test_rebalance_only_outside_band():
    out = _run([2.5, 1.5, 1.5, 1.5], beta_values=[1.0, 1.05, 1.10, 1.20])
    assert out["event"].tolist() == ["enter", "", "", "rebalance"]
    assert out["beta_held"].iloc[-1] == 1.20


def test_breakdown_block_prevents_entry():
    flags = pd.Series([False, True, False, False, False, False, False, False])
    blocked = breakdown_block(flags, pd.Series(False, index=flags.index), lookback=5)
    assert blocked.tolist() == [False, True, True, True, True, True, False, False]
    out = _run([0, 2.5, 2.5, 0, 0, 0, 2.5, 0], blocked=blocked.tolist())
    assert out["event"].tolist()[:6] == ["", "", "", "", "", ""]
    assert out["event"].iloc[6] == "enter"


# -- risk -----------------------------------------------------------------------------------
def test_var_and_expected_shortfall():
    pnl = pd.Series(np.arange(-50, 50, dtype=float))  # uniform -50..49
    assert historical_var(pnl, 0.95) == pytest.approx(45.05)
    assert expected_shortfall(pnl, 0.95) >= historical_var(pnl, 0.95)
    assert vol_target_notional(0.01, 1_000_000, 0.002) == pytest.approx(200_000)


def test_stress_test_reports_each_window():
    idx = pd.bdate_range("2020-01-01", "2020-12-31")
    rets = pd.DataFrame({"P1": -0.001, "P2": 0.0005}, index=idx)
    out = stress_test(rets, pd.Series({"P1": 100_000.0, "P2": 100_000.0}))
    assert out.loc["covid_crash_2020", "total_pnl"] < 0
    assert out.loc["quant_quake_2007", "days"] == 0
