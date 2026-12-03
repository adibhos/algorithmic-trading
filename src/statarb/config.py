"""Typed pipeline configuration.

All tunable behaviour lives in ``config/pipeline.yaml`` so that a research run is
fully described by (code version, config file, raw data snapshot). Dataclasses give
us defaults, type hints and immutability without an extra dependency.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class CleaningConfig:
    """Thresholds used by :mod:`statarb.data.cleaning`."""

    # Only gaps of at most this many consecutive sessions are forward-filled.
    # Longer gaps stay NaN: inventing a week of flat prices would fake low volatility
    # and distort spread statistics.
    max_ffill_sessions: int = 3
    # Trailing window (sessions) for the robust return-scale estimate.
    outlier_window: int = 63
    # Robust z-score (median/MAD) above which a return is "extreme".
    outlier_z: float = 10.0
    # Extreme moves smaller than this absolute log return are ignored (stops quiet,
    # low-volatility names from being flagged for ordinary 3% days).
    outlier_min_abs_return: float = 0.10
    # A spike is a bad tick if the next return gives back at least this fraction of it.
    reversal_fraction: float = 0.7
    # Run length of unchanged price with zero volume that counts as stale.
    stale_run_sessions: int = 5
    # Relative tolerance when matching a price jump to a split ratio (unconfirmed suspects).
    split_tolerance: float = 0.02
    # When the vendor reports a split of k that day, a fall of ~1/k means history was not
    # adjusted. The stock's own move that day may be up to this much (log), capped at half
    # of log(k) so a correctly adjusted series can never match.
    split_max_move: float = 0.15
    # Whole-history coverage below this is reported as a warning only. Exclusion is decided
    # point-in-time (FilterConfig.min_window_coverage, FormationConfig.min_formation_coverage):
    # dropping a symbol for *all* dates because of a bad patch would use future information.
    min_coverage: float = 0.97
    # Day-to-day change in adj_close/close allowed without a dividend or split (validation V10).
    adjustment_tolerance: float = 1e-4


@dataclass(frozen=True)
class FilterConfig:
    """Point-in-time tradability filters used when building research panels."""

    min_price: float = 10.0
    min_median_dollar_volume: float = 50_000_000.0
    liquidity_window: int = 63
    # Sessions of clean history required before a name may enter a pair formation window.
    min_history_sessions: int = 252
    # Fraction of the trailing liquidity window that must hold real (non-filled) prices.
    min_window_coverage: float = 0.95


@dataclass(frozen=True)
class IBKRConfig:
    host: str = "127.0.0.1"
    port: int = 7497  # 7497 = TWS paper, 7496 = TWS live, 4002/4001 = IB Gateway
    client_id: int = 17  # keep distinct from the live bot's client id
    # IBKR's hard limit of 60 requests / 10 min applies to bars of 30 s or less; daily bars
    # are only soft-throttled. 2 requests per symbol -> ~650 symbols in ~45 min at this rate.
    # Lower it if TWS reports pacing violations (error 162).
    max_requests_per_window: int = 300
    window_seconds: float = 600.0
    request_timeout: float = 120.0
    # Multiply IB bar volume by this. Verify against a second source for your API version.
    volume_multiplier: float = 1.0


MAX_LOOKBACK_SESSIONS = 252   # 12 months of NYSE sessions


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
    # Bid-ask spread assumed by the cost model (daily OHLC estimators proved unreliable for
    # large caps, see docs/methodology.md D-03). Replace with live IBKR quotes when trading.
    assumed_spread_bps: float = 3.0
    # "flat": every name pays assumed_spread_bps. "liquidity": the spread widens for thinner names,
    # assumed_spread_bps x sqrt(spread_reference_dollar_volume / 63-day median $ volume), between
    # 1x and spread_max_multiple x (D-33; needed once mid and small caps are in the search).
    spread_model: str = "flat"
    spread_reference_dollar_volume: float = 50_000_000.0
    spread_max_multiple: float = 5.0
    # Stage 2 - grouping
    group_by: str = "sector"            # security_master column used as the economic grouping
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
        # D-32: market relationships change quickly, so a pair is never formed on more than the
        # trailing 12 months (252 sessions) and is always traded on the month after it.
        if not 20 <= self.lookback_sessions <= MAX_LOOKBACK_SESSIONS:
            raise ValueError(f"formation.lookback_sessions must be in [20, {MAX_LOOKBACK_SESSIONS}] "
                             f"(12 months at most), not {self.lookback_sessions}")
        if self.spread_model not in ("flat", "liquidity"):
            raise ValueError(f"formation.spread_model must be flat or liquidity, not {self.spread_model!r}")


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
class CostConfig:
    """IBKR US-equity cost model. Verify current rates at interactivebrokers.com/pricing."""

    plan: str = "tiered"                # tiered | fixed
    tiered_per_share: float = 0.0035
    tiered_min: float = 0.35
    fixed_per_share: float = 0.005
    fixed_min: float = 1.00
    max_pct_of_value: float = 0.01
    exchange_per_share: float = 0.0030  # tiered only; removing liquidity, varies by venue
    clearing_per_share: float = 0.0002  # tiered only
    finra_taf_per_share: float = 0.000166  # sells only
    finra_taf_max: float = 8.30
    sec_fee_rate: float = 0.0000278     # sells only, x trade value
    slippage_bps: float = 2.0           # per side, on top of half the bid-ask spread
    borrow_rate_annual: float = 0.0025  # general-collateral default; hard-to-borrow names cost far more


@dataclass(frozen=True)
class RiskConfig:
    """Limits enforced by ``risk.manager`` (docs/methodology.md D-24..D-27). All % are of strategy capital."""

    # Sizing (D-16)
    target_pair_daily_vol: float = 0.002     # each pair sized to this daily P&L stdev
    max_pair_gross_pct: float = 0.10         # both legs together
    max_adv_pct: float = 0.01                # each leg <= 1% of 63-day median $ volume (can exit in a day)
    # Exposure
    max_gross_leverage: float = 2.0
    max_net_exposure_pct: float = 0.10       # dollar neutrality
    # Tail risk (D-17): limits on the *proposed* book, checked before every trade
    var_confidence: float = 0.99
    var_window: int = 500                    # sessions of history for historical simulation
    max_var_pct_of_capital: float = 0.02
    es_confidence: float = 0.975
    max_es_pct_of_capital: float = 0.03
    var_derisk_multiple: float = 1.5         # current book above this x limit -> scale whole book down
    max_stress_loss_pct: float = 0.10        # worst historical stress window replayed on the proposed book
    # Loss limits
    pair_loss_limit_pct: float = 0.01        # close a pair that has lost this much since entry
    daily_loss_reduce_pct: float = 0.02      # -> REDUCE (no new entries)
    drawdown_reduce_pct: float = 0.05        # from high-water mark -> REDUCE
    drawdown_flatten_pct: float = 0.10       # -> FLATTEN, latched until a human resets
    # Flat this long while in drawdown -> high-water mark resets to current equity (avoids a REDUCE deadlock)
    drawdown_rebase_sessions: int = 21
    # Operational
    on_strategy_error: str = "halt"          # halt | flatten
    max_orders_per_bar: int = 60             # more means a runaway loop -> HALT
    max_order_pct_of_capital: float = 0.10   # fat-finger guard -> HALT
    max_missing_price_sessions: int = 3      # a held leg with no genuine price this long -> close the pair
    max_rejections_per_day: int = 5          # live: broker rejections -> HALT
    min_excess_liquidity_pct: float = 0.10   # live: IBKR excess liquidity / net liq -> REDUCE below
    flatten_excess_liquidity_pct: float = 0.05  # -> FLATTEN below (IBKR auto-liquidates at 0)
    backtest_reset_after_sessions: int = 21  # backtest only: simulate a human reset after a latched stop


@dataclass(frozen=True)
class BacktestConfig:
    """Walk-forward backtest (``statarb backtest``). Strategy and risk settings come from their own sections."""

    # First trading session. Formation needs ``formation.lookback_sessions`` of history before it,
    # and eligibility needs ``filters.min_history_sessions``, so start >= ~2 years after ``start``.
    start: str = "2012-01-03"
    end: str | None = None                   # None = last session in the store
    capital: float = 1_000_000.0
    # Orders decided at the close of t are filled at the open of t+1 ("next_open") or, more
    # conservatively for daily data, the close of t+1 ("next_close"). Never at the close of t.
    fill: str = "next_open"
    max_fill_delay: int = 5                  # sessions an unfillable order (no price) is retried
    benchmark: str = "SPY"
    indices: tuple[str, ...] = ("sp500",)    # membership used for point-in-time eligibility
    out_dir: Path = Path("reports")


@dataclass(frozen=True)
class PipelineConfig:
    store_root: Path = Path("data_store")
    source: str = "yahoo"
    start: str = "2010-01-01"
    end: str | None = None  # None = last completed session
    calendar: str = "XNYS"
    indices: tuple[str, ...] = ("sp500", "nasdaq100")
    # Always ingested regardless of index membership (benchmarks / hedges).
    extra_symbols: tuple[str, ...] = ("SPY", "QQQ")
    cleaning: CleaningConfig = field(default_factory=CleaningConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    ibkr: IBKRConfig = field(default_factory=IBKRConfig)
    formation: FormationConfig = field(default_factory=FormationConfig)
    signals: SignalConfig = field(default_factory=SignalConfig)
    costs: CostConfig = field(default_factory=CostConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)


def _build(cls: type, data: dict[str, Any] | None) -> Any:
    """Recursively build a (frozen) dataclass from a plain dict, rejecting unknown keys."""
    data = dict(data or {})
    known = {f.name: f for f in fields(cls)}
    unknown = set(data) - set(known)
    if unknown:
        raise ValueError(f"Unknown {cls.__name__} keys: {sorted(unknown)}")
    kwargs: dict[str, Any] = {}
    for name, value in data.items():
        f = known[name]
        default = f.default_factory() if callable(f.default_factory) else f.default  # type: ignore[misc]
        if is_dataclass(default):
            kwargs[name] = _build(type(default), value)
        elif isinstance(default, tuple):
            kwargs[name] = tuple(value)
        elif isinstance(default, Path):
            kwargs[name] = Path(value)
        else:
            kwargs[name] = value
    return cls(**kwargs)


def load_config(path: str | Path | None = None) -> PipelineConfig:
    """Load a :class:`PipelineConfig` from YAML. Missing file/keys fall back to defaults."""
    if path is None:
        return PipelineConfig()
    path = Path(path)
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return _build(PipelineConfig, raw)
