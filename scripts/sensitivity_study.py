"""Soft parameter test: does the result survive small changes to each setting?

A real effect should sit on a plateau: nudging a parameter 10-20% either way moves the result a
little. An effect that exists only at the chosen values (a spike) is a sign of overfitting or luck.

Protocol (fixed before running):
* Each parameter below is moved on its own to x0.8, x0.9, x1.1 and x1.2 of its configured value
  (integers rounded; the formation window only shrinks, because 12 months is the cap, D-32).
  Everything else stays at config/pipeline.yaml.
* Every setting is a full rolling walk-forward (12-month formation, trade month 13, roll 1 month).
* Selection rules: w252_bh05 (chosen) and, optionally (--bases), the w252_raw05 baseline.
* Reported per parameter: the result at each step and whether it "holds": the Sharpe ratio keeps
  the sign of the base value at every step and moves by less than half of its base magnitude
  (or by less than 0.1, for base values near zero). Nothing here feeds back into the defaults.

Usage:  python scripts/sensitivity_study.py [--jobs 10] [--universe sp1500] [--bases w252_raw05]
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

from statarb.config import PipelineConfig, load_config
from statarb.engine.study import Job, default_jobs, run_jobs, universe_cfg, warm_formation_cache

log = logging.getLogger("sensitivity")
BASES = {"w252_bh05": {"multiple_testing": "bh", "fdr_alpha": 0.05},
         "w252_raw05": {"multiple_testing": "none", "fdr_alpha": 0.05}}
PARAMS = {  # section.field
    "signals.entry_z": float, "signals.exit_z": float, "signals.stop_z": float,
    "signals.zscore_window": int, "signals.max_holding_half_lives": float,
    "formation.fdr_alpha": float, "formation.max_half_life": float, "formation.max_hurst": float,
    "formation.min_cost_coverage": float, "formation.lookback_sessions": int,
}
STEPS = (0.8, 0.9, 1.1, 1.2)


def set_param(cfg: PipelineConfig, dotted: str, value) -> PipelineConfig:
    section, name = dotted.split(".")
    return replace(cfg, **{section: replace(getattr(cfg, section), **{name: value})})


def get_param(cfg: PipelineConfig, dotted: str):
    section, name = dotted.split(".")
    return getattr(getattr(cfg, section), name)


def holds(base: float, values: pd.Series) -> bool:
    tol = max(0.5 * abs(base), 0.1)
    same_sign = (np.sign(values) == np.sign(base)) | (values.abs() < 0.05) if abs(base) >= 0.05 else True
    return bool(np.all(same_sign) and np.all((values - base).abs() <= tol))


def chart(out: Path, table: pd.DataFrame) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    params = list(PARAMS)
    fig, axes = plt.subplots(2, 5, figsize=(17, 6.5), sharey=True)
    for ax, p in zip(axes.flat, params, strict=True):
        for i, (b, grp) in enumerate(table[table["param"].isin([p, "base"])].groupby("base_variant")):
            g = grp.assign(step=grp["step"].fillna(1.0)).sort_values("step")
            ax.plot(g["step"], g["full_sharpe"], "o-", color=f"C{i}", label=f"{b} 2012-26")
            ax.plot(g["step"], g["holdout_sharpe"], "x:", color=f"C{i}", alpha=0.7, label=f"{b} 2020+")
        ax.axhline(0, color="black", lw=0.7)
        ax.axvline(1.0, color="grey", lw=0.5)
        ax.set_title(p.split(".")[1], fontsize=10)
        ax.set_xticks(list(STEPS[:2]) + [1.0] + list(STEPS[2:]))
    axes[0, 0].set_ylabel("Sharpe ratio")
    axes[1, 0].set_ylabel("Sharpe ratio")
    axes[0, 0].legend(fontsize=7)
    fig.suptitle("Soft parameter test: each setting moved x0.8 to x1.2 on its own (rolling 12-month walk-forward)")
    fig.tight_layout()
    fig.savefig(out / "sensitivity.png", dpi=130)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/pipeline.yaml")
    ap.add_argument("--jobs", type=int, default=default_jobs())
    ap.add_argument("--steps", nargs="+", type=float, default=list(STEPS))
    ap.add_argument("--bases", nargs="+", choices=list(BASES), default=list(BASES))
    ap.add_argument("--universe", choices=["sp500", "sp1500"], default="sp500")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if args.out is None:
        args.out = Path("docs/results/sensitivity" + ("" if args.universe == "sp500" else f"_{args.universe}"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    args.out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    base_cfg = universe_cfg(load_config(args.config), args.universe)

    jobs: list[Job] = []
    for b in args.bases:
        kw = BASES[b]
        bcfg = replace(base_cfg, formation=replace(base_cfg.formation, **kw))
        jobs.append(Job(f"{b}_base", bcfg, tags={"base_variant": b, "param": "base", "step": 1.0,
                                                 "value": None}))
        for p, typ in PARAMS.items():
            v0 = get_param(bcfg, p)
            for s in args.steps:
                if p == "formation.lookback_sessions" and s > 1:
                    continue
                v = typ(round(v0 * s)) if typ is int else round(v0 * s, 6)
                jobs.append(Job(f"{b}_{p}_{s}", set_param(bcfg, p, v),
                                tags={"base_variant": b, "param": p, "step": s, "value": v}))

    # formation windows other than 252 need their own cached statistics
    lookbacks = sorted({j.cfg.formation.lookback_sessions for j in jobs})
    warm_formation_cache([set_param(base_cfg, "formation.lookback_sessions", lb) for lb in lookbacks], args.jobs)
    log.info("cache warm for windows %s (%.0fs)", lookbacks, time.time() - t0)

    table = pd.DataFrame(run_jobs(jobs, args.jobs))
    table.to_csv(args.out / "sensitivity_runs.csv", index=False)
    verdicts = []
    for b, grp in table.groupby("base_variant"):
        base = grp[grp["param"] == "base"].iloc[0]
        for p in PARAMS:
            g = grp[grp["param"] == p]
            verdicts.append({
                "base_variant": b, "param": p, "base_value": get_param(
                    replace(base_cfg, formation=replace(base_cfg.formation, **BASES[b])), p),
                "base_sharpe": base["full_sharpe"], "min_sharpe": g["full_sharpe"].min(),
                "max_sharpe": g["full_sharpe"].max(), "base_holdout_sharpe": base["holdout_sharpe"],
                "min_holdout_sharpe": g["holdout_sharpe"].min(), "max_holdout_sharpe": g["holdout_sharpe"].max(),
                "holds": holds(base["full_sharpe"], g["full_sharpe"])})
    verdict = pd.DataFrame(verdicts)
    verdict.to_csv(args.out / "sensitivity_summary.csv", index=False)
    chart(args.out, table)
    (args.out / "sensitivity.json").write_text(json.dumps(
        {"steps": args.steps, "params": list(PARAMS), "summary": verdict.to_dict(orient="records"),
         "runtime_seconds": time.time() - t0}, indent=2, default=float))
    log.info("done in %.0fs\n%s", time.time() - t0, verdict.to_string())
    return 0


if __name__ == "__main__":
    np.seterr(all="ignore")
    sys.exit(main())
