"""Pairs studies on top of the core study runner (:mod:`quantcore.engine.study`).

Adds what only pairs need: the on-disk formation cache (formation is ~90% of a run's cost and
is identical across jobs that differ only in trading, risk or late-funnel settings), the
random-pair null strategy, planted-pair detection on synthetic markets, and the S&P 1500
universe switch. Every backtest still runs through the core ``Backtester`` and ``run_job``.
"""

from __future__ import annotations

import logging
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

import pandas as pd
from quantcore.engine import study as core
from quantcore.engine.study import (  # noqa: F401  (re-exported for the scripts)
    HOLDOUT_START,
    KEEP,
    default_jobs,
    formation_dates,
    load_inputs,
    period_metrics,
)

from statarb.config import PairsConfig
from statarb.strategies.pairs import formation as formation_mod

log = logging.getLogger(__name__)
DEV_END = HOLDOUT_START - pd.Timedelta(days=1)     # D-20: development 2012-2019, holdout 2020 onward
CACHE_DIR = Path("reports/cache/formation")


def universe_cfg(cfg: PairsConfig, universe: str) -> PairsConfig:
    """``sp500`` = the configured universe; ``sp1500`` adds the MidCap 400 and SmallCap 600 with a
    $10M/day liquidity floor and the liquidity spread model (D-33)."""
    if universe == "sp500":
        return cfg
    if universe != "sp1500":
        raise ValueError(f"unknown universe {universe!r}")
    return replace(cfg, backtest=replace(cfg.backtest, indices=("sp500", "sp400", "sp600")),
                   filters=replace(cfg.filters, min_median_dollar_volume=10_000_000.0),
                   costs=replace(cfg.costs, spread_model="liquidity"))


def _warm(args: tuple[PairsConfig, list[pd.Timestamp], str]) -> int:
    cfg, dates, cache = args
    core._quiet()
    formation_mod.set_formation_cache(cache)
    panel, groups = load_inputs(cfg)
    for d in dates:
        formation_mod.run_formation(panel.window(panel.adj_close.index[0], d), groups, d, cfg)
    return len(dates)


def warm_formation_cache(cfgs: list[PairsConfig], jobs: int, cache: Path = CACHE_DIR) -> None:
    """Compute every formation the given configs will need, months spread across processes."""
    cfg0 = cfgs[0]
    panel, _ = load_inputs(cfg0)
    sessions = panel.close.index
    end = cfg0.backtest.end or sessions[-1]
    dates = formation_dates(sessions, cfg0.backtest.start, end)
    tasks = [(cfg, dates[i::jobs], str(cache)) for cfg in cfgs for i in range(jobs) if dates[i::jobs]]
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        done = sum(ex.map(_warm, tasks))
    log.info("formation cache warm: %d formations for %d configs", done, len(cfgs))


@dataclass
class Job:
    """A pairs study job: the real strategy or the random-pair null, on real or synthetic data."""

    name: str
    cfg: PairsConfig
    strategy: str = "pairs"                       # pairs | null
    seed: int = 0
    tags: dict = field(default_factory=dict)
    keep_daily: bool = False
    synthetic: object = None                      # SyntheticSpec: run on a simulated market instead


def _null_factory(cfg: PairsConfig, seed: int):
    from statarb.strategies.pairs.null import RandomPairsStrategy
    return RandomPairsStrategy(cfg, seed=seed)


def _pairs_factory(cfg: PairsConfig):
    from statarb.strategies.pairs import PairsStrategy
    return PairsStrategy(cfg)


def _set_cache(path: str | None, _job) -> None:
    from statarb.strategies.pairs import tuning
    formation_mod.set_formation_cache(path)
    tuning.set_tuning_cache(None if path is None else Path(path).parent / "tuning")


def _synthetic(spec, seed: int):
    from statarb.analysis.montecarlo import synthetic_market
    panel, groups, planted = synthetic_market(spec, seed=seed)
    return panel, groups, {"planted": planted}


def _detection(result, extras: dict) -> dict:
    """Formation-level stats; on synthetic markets also how many planted pairs were found."""
    f = result.formations
    row = {"avg_pairs_selected": float(f["selected"].mean()) if len(f) else 0.0}
    planted = extras.get("planted")
    if planted and len(f) and "pairs" in f:
        truth = {"/".join(p) for p in planted}
        picked = [p for s in f["pairs"] for p in (s.split(";") if s else [])]
        row["true_pairs_per_month"] = len(truth)
        row["detection_rate"] = sum(p in truth for p in picked) / (len(truth) * len(f)) if truth else float("nan")
        row["false_pairs_per_month"] = sum(p not in truth for p in picked) / len(f)
    return row


def to_core(job: Job) -> core.Job:
    factory = _pairs_factory if job.strategy == "pairs" else partial(_null_factory, seed=job.seed)
    synthetic = job.synthetic is not None
    return core.Job(job.name, job.cfg, factory, seed=job.seed, tags={"strategy": job.strategy, **job.tags},
                    keep_daily=job.keep_daily, market=partial(_synthetic, job.synthetic) if synthetic else None,
                    setup=partial(_set_cache, None if synthetic else str(CACHE_DIR)),
                    extra_metrics=_detection, holdout_start=HOLDOUT_START)


def run_job(job: Job) -> dict:
    return core.run_job(to_core(job))


def run_jobs(jobs_list: list[Job], jobs: int) -> list[dict]:
    return core.run_jobs([to_core(j) for j in jobs_list], jobs)
