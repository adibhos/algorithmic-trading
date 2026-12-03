"""Run many walk-forward backtests in parallel for research studies.

Used by the Monte Carlo study (random-pair null runs, synthetic markets) and the parameter
sensitivity study. Each job is one complete walk-forward (12-month formation, trade month 13,
roll one month) with its own config and strategy; jobs share the on-disk formation cache, which
:func:`warm_formation_cache` fills in parallel first (formation is ~90% of a run's cost and is
identical across jobs that differ only in trading, risk or late-funnel settings).
"""

from __future__ import annotations

import logging
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from statarb.analysis.performance import summary
from statarb.config import PipelineConfig
from statarb.data.panel import PricePanel, load_panel
from statarb.data.store import DataStore
from statarb.data.universe import all_symbols
from statarb.strategies.pairs import formation as formation_mod

from .backtest import Backtester, BacktestResult

log = logging.getLogger(__name__)
DEV_END = pd.Timestamp("2019-12-31")          # D-20: development 2012-2019, holdout 2020 onward
CACHE_DIR = Path("reports/cache/formation")
KEEP = ["total_return", "cagr", "ann_volatility", "sharpe", "max_drawdown", "round_trips", "win_rate",
        "avg_gross_leverage", "total_costs"]

_PANELS: dict[tuple, tuple[PricePanel, pd.Series]] = {}


def load_inputs(cfg: PipelineConfig) -> tuple[PricePanel, pd.Series]:
    """Panel + groups for ``cfg.backtest.indices``, memoised per process."""
    key = (str(cfg.store_root), tuple(cfg.backtest.indices), cfg.filters, cfg.formation.group_by)
    if key not in _PANELS:
        store = DataStore(cfg.store_root)
        intervals = store.read_reference("universe_intervals")
        # Only names that were ever in the studied indices (+ benchmarks): the store also holds other
        # universes, and every extra column slows each session down without ever being eligible.
        wanted = set(all_symbols(intervals, tuple(cfg.backtest.indices))) | set(cfg.extra_symbols)
        symbols = [s for s in store.list_symbols("clean") if s in wanted]
        panel = load_panel(store, symbols, cfg.filters, intervals=intervals, indices=cfg.backtest.indices)
        groups = store.read_reference("security_master").drop_duplicates("symbol").set_index("symbol")[
            cfg.formation.group_by]
        _PANELS[key] = (panel, groups)
    return _PANELS[key]


def _quiet() -> None:
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger().setLevel(logging.WARNING)


def universe_cfg(cfg: PipelineConfig, universe: str) -> PipelineConfig:
    """``sp500`` = the configured universe; ``sp1500`` adds the MidCap 400 and SmallCap 600 with a
    $10M/day liquidity floor and the liquidity spread model (D-33)."""
    from dataclasses import replace
    if universe == "sp500":
        return cfg
    if universe != "sp1500":
        raise ValueError(f"unknown universe {universe!r}")
    return replace(cfg, backtest=replace(cfg.backtest, indices=("sp500", "sp400", "sp600")),
                   filters=replace(cfg.filters, min_median_dollar_volume=10_000_000.0),
                   formation=replace(cfg.formation, spread_model="liquidity"))


def formation_dates(sessions: pd.DatetimeIndex, start, end) -> list[pd.Timestamp]:
    """First session of every month in [start, end]: the walk-forward re-formation dates."""
    s = sessions[(sessions >= pd.Timestamp(start)) & (sessions <= pd.Timestamp(end))]
    months = pd.Series(s, index=s).groupby([s.year, s.month]).first()
    return list(months)


def _warm(args: tuple[PipelineConfig, list[pd.Timestamp], str]) -> int:
    cfg, dates, cache = args
    _quiet()
    formation_mod.set_formation_cache(cache)
    panel, groups = load_inputs(cfg)
    for d in dates:
        formation_mod.run_formation(panel.window(panel.adj_close.index[0], d), groups, d, cfg)
    return len(dates)


def warm_formation_cache(cfgs: list[PipelineConfig], jobs: int, cache: Path = CACHE_DIR) -> None:
    """Compute every formation the given configs will need, months spread across processes."""
    cfg0 = cfgs[0]
    panel, _ = load_inputs(cfg0)
    sessions = panel.close.index
    end = cfg0.backtest.end or sessions[-1]
    dates = formation_dates(sessions, cfg0.backtest.start, end)
    tasks = []
    for cfg in cfgs:
        for i in range(jobs):
            chunk = dates[i::jobs]
            if chunk:
                tasks.append((cfg, chunk, str(cache)))
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        done = sum(ex.map(_warm, tasks))
    log.info("formation cache warm: %d formations for %d configs", done, len(cfgs))


@dataclass
class Job:
    name: str
    cfg: PipelineConfig
    strategy: str = "pairs"                       # pairs | null
    seed: int = 0
    tags: dict = field(default_factory=dict)      # carried through to the result row
    keep_daily: bool = False
    synthetic: object = None                      # SyntheticSpec: run on a simulated market instead


def period_metrics(r: BacktestResult, start=None, end=None) -> dict[str, float]:
    daily = r.daily.loc[slice(start, end)]
    if len(daily) < 3:
        return dict.fromkeys(KEEP, float("nan"))
    rt = r.round_trips
    if len(rt):
        lo = pd.Timestamp(start) if start is not None else rt["closed"].min()
        hi = pd.Timestamp(end) if end is not None else rt["closed"].max()
        rt = rt[(rt["closed"] >= lo) & (rt["closed"] <= hi)]
    m = summary(daily["equity"], None, rt, daily)
    return {k: m.get(k, float("nan")) for k in KEEP}


def run_job(job: Job) -> dict:
    _quiet()
    formation_mod.set_formation_cache(None if job.synthetic is not None else str(CACHE_DIR))
    from statarb.strategies.pairs import PairsStrategy
    from statarb.strategies.pairs.null import RandomPairsStrategy

    factory = PairsStrategy if job.strategy == "pairs" else (lambda c: RandomPairsStrategy(c, seed=job.seed))
    planted: list = []
    if job.synthetic is not None:
        from statarb.analysis.montecarlo import synthetic_market

        from .backtest import with_backtest
        panel, groups, planted = synthetic_market(job.synthetic, seed=job.seed)
        cfg = with_backtest(job.cfg, start=str(panel.close.index[260].date()), end=None)
        cfg = with_backtest(cfg, benchmark="none")
    else:
        cfg = job.cfg
        panel, groups = load_inputs(cfg)
    r = Backtester(cfg, panel, groups, strategy_factory=factory).run()
    row: dict = {"name": job.name, "strategy": job.strategy, "seed": job.seed, **job.tags}
    periods = {"full": (None, None)} if job.synthetic is not None else {
        "full": (None, None), "dev": (None, DEV_END), "holdout": (DEV_END + pd.Timedelta(days=1), None)}
    for p, (a, b) in periods.items():
        for k, v in period_metrics(r, a, b).items():
            row[f"{p}_{k}"] = v
    f = r.formations
    row["avg_pairs_selected"] = float(f["selected"].mean()) if len(f) else 0.0
    if planted and len(f) and "pairs" in f:
        truth = {"/".join(p) for p in planted}
        picked = [p for s in f["pairs"] for p in (s.split(";") if s else [])]
        row["true_pairs_per_month"] = len(truth)
        row["detection_rate"] = sum(p in truth for p in picked) / (len(truth) * len(f)) if truth else float("nan")
        row["false_pairs_per_month"] = sum(p not in truth for p in picked) / len(f)
    if job.keep_daily:
        row["_daily"] = r.daily
        row["_formations"] = r.formations
        row["_round_trips"] = r.round_trips
    return row


def run_jobs(jobs_list: list[Job], jobs: int) -> list[dict]:
    if jobs <= 1:
        return [run_job(j) for j in jobs_list]
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        return list(ex.map(run_job, jobs_list))


def default_jobs() -> int:
    return max(1, (os.cpu_count() or 2) - 2)
