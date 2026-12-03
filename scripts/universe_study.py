"""Expanded stock search: does a wider universe find more (and better) pairs?

Protocol (fixed before running):
* Universe A, "sp500": the S&P 500 with the default $50M/day liquidity floor and a flat 3 bp spread.
* Universe B, "sp1500": S&P 500 + MidCap 400 + SmallCap 600, liquidity floor lowered to $10M/day,
  and the liquidity spread model (thinner names pay up to 5x the large-cap spread, D-33), so the
  extra names are not given large-cap trading costs.
* Each universe with both selection rules (BH FDR 5% = chosen rule, raw p < 5% = baseline).
* Every run is the same rolling walk-forward: 12-month formation, trade month 13, roll 1 month.
  Development 2012-2019 / holdout 2020+ reported separately; plus a 5,000-path block bootstrap
  of each run's out-of-sample daily returns.

Usage:  python scripts/universe_study.py [--jobs 8]
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from statarb.analysis.montecarlo import bootstrap_paths, summarize_distribution
from statarb.config import PipelineConfig, load_config
from statarb.engine.study import Job, default_jobs, run_jobs, warm_formation_cache

log = logging.getLogger("universe")
RULES = {"bh05": {"multiple_testing": "bh", "fdr_alpha": 0.05},
         "raw05": {"multiple_testing": "none", "fdr_alpha": 0.05}}


def universe_cfg(cfg: PipelineConfig, universe: str) -> PipelineConfig:
    if universe == "sp500":
        return cfg
    return replace(cfg, backtest=replace(cfg.backtest, indices=("sp500", "sp400", "sp600")),
                   filters=replace(cfg.filters, min_median_dollar_volume=10_000_000.0),
                   formation=replace(cfg.formation, spread_model="liquidity"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/pipeline.yaml")
    ap.add_argument("--jobs", type=int, default=default_jobs())
    ap.add_argument("--out", type=Path, default=Path("docs/results/universe"))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    base = load_config(args.config)
    unis = {u: universe_cfg(base, u) for u in ("sp500", "sp1500")}
    for u, c in unis.items():
        warm_formation_cache([c], args.jobs)
        log.info("cache warm for %s (%.0fs)", u, time.time() - t0)

    jobs = [Job(f"{u}_{r}", replace(c, formation=replace(c.formation, **kw)), keep_daily=True,
                tags={"universe": u, "rule": r}) for u, c in unis.items() for r, kw in RULES.items()]
    rows = run_jobs(jobs, min(args.jobs, len(jobs)))
    table, boots, funnels = [], {}, {}
    for row in rows:
        daily, forms = row.pop("_daily"), row.pop("_formations")
        row.pop("_round_trips")
        paths = bootstrap_paths(daily["equity"].pct_change().dropna(), 5000, 21, seed=7)
        dist = summarize_distribution(paths)
        row["boot_sharpe_p05"], row["boot_sharpe_p95"] = dist.at["sharpe", "p05"], dist.at["sharpe", "p95"]
        row["boot_prob_sharpe_positive"] = dist.at["sharpe", "prob_positive"]
        boots[row["name"]] = paths
        cols = [c for c in forms.columns if c[:1].isdigit() or c == "selected"]
        funnels[row["name"]] = forms[cols].mean().round(1).to_dict()
        forms.to_csv(args.out / f"formations_{row['name']}.csv", index=False)
        table.append(row)
    table = pd.DataFrame(table)
    table.to_csv(args.out / "universe_runs.csv", index=False)
    (args.out / "universe.json").write_text(json.dumps(
        {"runs": table.to_dict(orient="records"), "avg_funnel": funnels, "runtime_seconds": time.time() - t0},
        indent=2, default=float))

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(8, 4.5))
    for name, p in boots.items():
        ax.hist(p["sharpe"], bins=60, alpha=0.5, label=name)
    ax.axvline(0, color="black", lw=0.8)
    ax.set_title("Bootstrapped Sharpe ratio (2012-2026), S&P 500 vs S&P 1500 search")
    ax.set_xlabel("Sharpe ratio")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(args.out / "universe.png", dpi=130)
    plt.close(fig)
    log.info("done in %.0fs\n%s", time.time() - t0, table[[
        "name", "full_sharpe", "dev_sharpe", "holdout_sharpe", "full_total_return", "full_round_trips",
        "avg_pairs_selected", "boot_sharpe_p05", "boot_sharpe_p95"]].to_string())
    return 0


if __name__ == "__main__":
    np.seterr(all="ignore")
    sys.exit(main())
