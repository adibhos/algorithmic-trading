"""Pairs-strategy configuration: the core config plus the ``formation`` and ``signals`` sections.

Everything shared by every strategy (data, filters, costs, risk, backtest) lives in
:mod:`quantcore.config`; this module only adds what is specific to pairs trading. A research
run is fully described by (code versions, config file, raw data snapshot).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from quantcore.config import (  # noqa: F401  (re-exported for scripts and tests)
    BacktestConfig,
    CleaningConfig,
    CostConfig,
    FilterConfig,
    IBKRConfig,
    PipelineConfig,
    RiskConfig,
)
from quantcore.config import load_config as _load_config

# D-32 capped the formation window at 12 months (252 sessions). D-36 (v2 design, docs/preregistration_v2.md)
# lifts the cap to 15 months (315 sessions) so a window can hold 5 purged cross-validation folds of 63.
MAX_LOOKBACK_SESSIONS = 315


@dataclass(frozen=True)
class FormationConfig:
    """Monthly pair-selection funnel (see docs/methodology.md, stages 1-5)."""

    lookback_sessions: int = 252
    # Stage 1 - tradability is FilterConfig's point-in-time eligibility, plus enough data
    # in the formation window to run the tests.
    min_formation_coverage: float = 0.95
    # Longest run of non-genuine sessions allowed inside the formation window. Longer holes
    # make the AR/ADF regressions treat days a week apart as consecutive.
    max_formation_gap: int = 5
    # Stage 2 - grouping
    optics_min_samples: int = 2         # 2 so that natural duos (KO/PEP) can form a cluster
    optics_xi: float = 0.05
    optics_max_eps: float = float("inf")  # no cap on neighbourhood radius (distance is in [0, 2])
    # Stage 3 - cointegration
    fdr_alpha: float = 0.05             # Benjamini-Hochberg false-discovery rate across all tested pairs
    # "bh" = Benjamini-Hochberg at fdr_alpha; "none" = each pair on its own p < fdr_alpha (no multiple-
    # testing control: kept only as the baseline that shows what the control is worth, D-30).
    multiple_testing: str = "bh"
    johansen_confidence: float = 0.95   # 0.90 | 0.95 | 0.99
    # Stage 4 - mean-reversion quality
    min_half_life: float = 2.0          # sessions
    max_half_life: float = 30.0
    max_hurst: float = 0.45
    # Stage 5 - economics
    min_cost_coverage: float = 2.5      # expected gross profit per round trip / expected cost
    reference_notional: float = 10_000.0  # $ per leg used for the cost test
    # Selection
    max_pairs: int = 20
    max_pairs_per_group: int = 4
    max_pairs_per_symbol: int = 1

    def __post_init__(self) -> None:
        # D-32 / D-36: market relationships change quickly, so a pair is never formed on more than the
        # trailing 15 months (v1 used 12) and is always traded on the month after it.
        if not 20 <= self.lookback_sessions <= MAX_LOOKBACK_SESSIONS:
            raise ValueError(f"formation.lookback_sessions must be in [20, {MAX_LOOKBACK_SESSIONS}] "
                             f"(15 months at most), not {self.lookback_sessions}")


@dataclass(frozen=True)
class SignalConfig:
    """Daily trading rules. Hysteresis between entry and exit limits churn."""

    kalman_delta: float = 1e-5          # hedge-ratio adaptation speed (tuned in walk-forward only)
    # Measurement noise. None = each pair's formation-window residual variance (recommended: a
    # fixed value only standardises the z-score for spreads of one particular volatility).
    kalman_obs_var: float | None = None
    # z = today's Kalman forecast error / stdev of the previous N errors. Empirical scaling keeps
    # entry_z meaning the same whatever kalman_delta / obs_var are tuned to (D-12).
    zscore_window: int = 63
    entry_z: float = 2.0
    exit_z: float = 0.5
    stop_z: float = 4.0
    max_holding_half_lives: float = 3.0  # time stop = this x pair half-life
    cooldown_sessions: int = 5
    rebalance_band: float = 0.15        # re-hedge only if |beta_kalman - beta_held| / |beta_held| exceeds this
    breakdown_lookback: int = 5         # block entries this many sessions after a large-move flag


@dataclass(frozen=True)
class TuningConfig:
    """v2: choose entry / exit / stop z in every formation window by purged blocked k-fold CV.

    The default setting is the ``signals`` section's thresholds; it is kept unless a grid setting
    beats it by more than one paired standard error (quantcore.analysis.cv). Off by default (v1).
    """

    enabled: bool = False
    entry_z: tuple[float, ...] = (1.5, 2.0, 2.5)
    exit_z: tuple[float, ...] = (0.0, 0.5, 1.0)
    stop_z: tuple[float, ...] = (3.0, 4.0, 5.0)
    folds: int = 5
    embargo: int = 21                   # sessions dropped from training on each side of a validation block
    holding_days_for_cost: float = 10.0  # borrow-cost horizon in the CV's per-trade cost

    def __post_init__(self) -> None:
        for name in ("entry_z", "exit_z", "stop_z"):
            object.__setattr__(self, name, tuple(float(v) for v in getattr(self, name)))


@dataclass(frozen=True)
class PairsConfig(PipelineConfig):
    formation: FormationConfig = field(default_factory=FormationConfig)
    signals: SignalConfig = field(default_factory=SignalConfig)
    tuning: TuningConfig = field(default_factory=TuningConfig)


def load_config(path: str | Path | None = None) -> PairsConfig:
    """Load a :class:`PairsConfig` from YAML. Missing file/keys fall back to defaults."""
    return _load_config(path, cls=PairsConfig)
