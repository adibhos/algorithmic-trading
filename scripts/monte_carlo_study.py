"""Monte Carlo study of the rolling walk-forward (docs/results.md, "Monte Carlo").

The walk-forward itself: every month, form pairs on the trailing 12 months only, trade them on
month 13, roll forward one month, repeat (2012 -> today). Three Monte Carlo tests on top of it:

1. Bootstrap      resample the real out-of-sample daily returns in month-long blocks (5,000 paths)
                  -> confidence intervals for Sharpe, total return and max drawdown.
2. Random-pair    re-run the identical walk-forward N times with each month's pairs drawn at
   null           random from the same related-stock candidates (same count as the real funnel)
                  -> permutation p-value: does the selection beat chance?
3. Synthetic      run the identical walk-forward on simulated markets with a known edge (strong,
   markets        weak, decaying) and with none -> detection rate, false pairs and Sharpe when
                  the answer is known, i.e. the method's power and its false-positive rate.

Usage:  python scripts/monte_carlo_study.py [--null-runs 50] [--synthetic-runs 24] [--jobs 10]
        python scripts/monte_carlo_study.py --universe sp1500 --synthetic-runs 0   (S&P 1500 search)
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

from statarb.analysis.montecarlo import (
    SyntheticSpec,
    bootstrap_paths,
    monthly_folds,
    path_stats,
    permutation_pvalue,
    summarize_distribution,
)
from statarb.config import load_config
from statarb.engine.study import DEV_END, Job, default_jobs, run_jobs, universe_cfg, warm_formation_cache

log = logging.getLogger("montecarlo")
BASES = {   # the two selection rules from the variant study: with and without FDR control
    "w252_bh05": {"multiple_testing": "bh", "fdr_alpha": 0.05},
    "w252_raw05": {"multiple_testing": "none", "fdr_alpha": 0.05},
}
SCENARIOS = {
    "strong edge": SyntheticSpec(),                                    # half-life ~4 sessions
    "weak edge": SyntheticSpec(ou_phi=0.95, spread_vol=0.006),         # half-life ~14 sessions
    "decaying edge": SyntheticSpec(break_prob=0.25),                   # pairs break at random
    "no edge": SyntheticSpec(true_pairs=0, noise_names=14),
}


def chart(out: Path, boot: dict, null: pd.DataFrame, actual: dict, synth: pd.DataFrame) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 3, figsize=(16, 4.6))
    ax = axes[0]
    for name, paths in boot.items():
        ax.hist(paths["sharpe"], bins=60, alpha=0.55, label=name)
    ax.axvline(0, color="black", lw=0.8)
    ax.set_title("1. Bootstrap: Sharpe of 5,000 resampled\nout-of-sample paths (2012-2026)")
    ax.set_xlabel("Sharpe ratio")
    ax.legend(fontsize=8)

    ax = axes[1]
    for i, (name, grp) in enumerate(null.groupby("base")):
        ax.hist(grp["holdout_sharpe"], bins=25, alpha=0.55, label=f"{name} random pairs", color=f"C{i}")
        ax.axvline(actual[name]["holdout_sharpe"], color=f"C{i}", lw=2, ls="--", label=f"{name} actual")
    ax.set_title("2. Random-pair null: holdout Sharpe (2020+)\nvs the real selection (dashed)")
    ax.set_xlabel("Sharpe ratio")
    ax.legend(fontsize=7)

    ax = axes[2]
    if synth.empty:
        ax.set_axis_off()
        fig.tight_layout()
        fig.savefig(out / "montecarlo.png", dpi=130)
        plt.close(fig)
        return
    order = list(SCENARIOS)
    data = [synth.loc[(synth["scenario"] == s) & (synth["base"] == "w252_bh05"), "full_sharpe"].fillna(0.0)
            for s in order]   # a run that never trades is flat: Sharpe 0
    ax.boxplot(data, tick_labels=order)
    ax.axhline(0, color="black", lw=0.8)
    ax.set_title("3. Synthetic markets with a known answer\n(BH 5% rules, 4 years each; no trades = 0)")
    ax.set_ylabel("Sharpe ratio")
    fig.tight_layout()
    fig.savefig(out / "montecarlo.png", dpi=130)
    plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/pipeline.yaml")
    ap.add_argument("--null-runs", type=int, default=50)
    ap.add_argument("--synthetic-runs", type=int, default=24)
    ap.add_argument("--paths", type=int, default=5000)
    ap.add_argument("--jobs", type=int, default=default_jobs())
    ap.add_argument("--universe", choices=["sp500", "sp1500"], default="sp500")
    ap.add_argument("--chart-only", action="store_true",
                    help="redraw montecarlo.png from saved null/synthetic runs (re-runs only the two real backtests)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if args.out is None:
        args.out = Path("docs/results/montecarlo" + ("" if args.universe == "sp500" else f"_{args.universe}"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    args.out.mkdir(parents=True, exist_ok=True)
    base_cfg = universe_cfg(load_config(args.config), args.universe)
    cfgs = {n: replace(base_cfg, formation=replace(base_cfg.formation, **kw)) for n, kw in BASES.items()}
    t0 = time.time()

    warm_formation_cache([cfgs["w252_bh05"]], args.jobs)   # stages 1-3a are shared by both bases
    log.info("cache warm (%.0fs)", time.time() - t0)

    # real walk-forward runs (from cache) -------------------------------------------------------
    real = run_jobs([Job(n, c, keep_daily=True, tags={"base": n}) for n, c in cfgs.items()], args.jobs)
    actual, boot, folds_summary = {}, {}, {}
    for row in real:
        n = row["name"]
        daily, forms = row.pop("_daily"), row.pop("_formations")
        row.pop("_round_trips")
        actual[n] = row
        rets = daily["equity"].pct_change().dropna()
        paths = bootstrap_paths(rets, args.paths, mean_block=21, seed=7)
        boot[n] = paths
        dist = summarize_distribution(paths, path_stats(rets.to_numpy()))
        dist.to_csv(args.out / f"bootstrap_{n}.csv")
        folds = monthly_folds(daily, forms, base_cfg.formation.lookback_sessions)
        folds.to_csv(args.out / f"folds_{n}.csv", index=False)
        folds_summary[n] = {"folds": len(folds), "months_with_pairs": int((folds["pairs_selected"] > 0).sum()),
                            "positive_months": float((folds["month_return"] > 0).mean()),
                            "mean_month_return": float(folds["month_return"].mean())}
        log.info("%s: Sharpe %.2f, bootstrap 90%% CI [%.2f, %.2f], P(Sharpe>0)=%.2f", n, row["full_sharpe"],
                 dist.at["sharpe", "p05"], dist.at["sharpe", "p95"], dist.at["sharpe", "prob_positive"])

    if args.chart_only:
        synth_csv = args.out / "synthetic_runs.csv"
        synth = pd.read_csv(synth_csv) if synth_csv.exists() else pd.DataFrame()
        chart(args.out, boot, pd.read_csv(args.out / "null_runs.csv"), actual, synth)
        log.info("chart redrawn -> %s", args.out / "montecarlo.png")
        return 0

    # random-pair null --------------------------------------------------------------------------
    jobs = [Job(f"{n}_null{s}", c, strategy="null", seed=1000 + s, tags={"base": n})
            for n, c in cfgs.items() for s in range(args.null_runs)]
    null = pd.DataFrame(run_jobs(jobs, args.jobs))
    null.to_csv(args.out / "null_runs.csv", index=False)
    perm = {}
    for n, grp in null.groupby("base"):
        perm[n] = {f"p_{p}_sharpe": permutation_pvalue(actual[n][f"{p}_sharpe"], grp[f"{p}_sharpe"])
                   for p in ("full", "dev", "holdout")}
        perm[n].update({f"null_median_{p}_sharpe": float(grp[f"{p}_sharpe"].median())
                        for p in ("full", "dev", "holdout")})
        perm[n]["null_runs"] = len(grp)
        log.info("%s null: p(full)=%.3f p(holdout)=%.3f", n, perm[n]["p_full_sharpe"], perm[n]["p_holdout_sharpe"])
    log.info("null done (%.0fs)", time.time() - t0)

    # synthetic markets -------------------------------------------------------------------------
    synth = pd.DataFrame(columns=["scenario", "base", "full_sharpe", "detection_rate", "false_pairs_per_month",
                                  "avg_pairs_selected"])
    if args.synthetic_runs and args.universe == "sp500":     # synthetic markets do not depend on the universe
        jobs = [Job(f"{sc}_{n}_{s}", cfgs[n], seed=s, synthetic=spec, tags={"scenario": sc, "base": n})
                for sc, spec in SCENARIOS.items() for n in cfgs for s in range(args.synthetic_runs)]
        synth = pd.DataFrame(run_jobs(jobs, args.jobs))
        synth.to_csv(args.out / "synthetic_runs.csv", index=False)
    synth_table = pd.DataFrame() if synth.empty else synth.groupby(["scenario", "base"]).agg(
        runs=("full_sharpe", "size"), median_sharpe=("full_sharpe", "median"),
        p05_sharpe=("full_sharpe", lambda x: x.quantile(0.05)),
        share_positive=("full_sharpe", lambda x: (x > 0).mean()),
        detection_rate=("detection_rate", "mean"), false_pairs_per_month=("false_pairs_per_month", "mean"),
        pairs_per_month=("avg_pairs_selected", "mean")).reset_index()
    synth_table.to_csv(args.out / "synthetic_summary.csv", index=False)
    log.info("synthetic done (%.0fs)\n%s", time.time() - t0, synth_table.to_string())

    chart(args.out, boot, null, actual, synth)
    summary = {
        "protocol": {"universe": args.universe,
                     "formation_window_sessions": base_cfg.formation.lookback_sessions, "test": "following month",
                     "roll": "1 month", "dev_end": str(DEV_END.date()), "bootstrap_paths": args.paths,
                     "bootstrap_mean_block_sessions": 21, "null_runs_per_base": args.null_runs,
                     "synthetic_runs_per_cell": args.synthetic_runs},
        "actual": {n: {k: v for k, v in r.items() if not k.startswith("_")} for n, r in actual.items()},
        "bootstrap": {n: summarize_distribution(p).to_dict() for n, p in boot.items()},
        "folds": folds_summary,
        "permutation": perm,
        "synthetic": synth_table.to_dict(orient="records"),
        "runtime_seconds": time.time() - t0,
    }
    (args.out / "montecarlo.json").write_text(json.dumps(summary, indent=2, default=float))
    log.info("done in %.0fs -> %s", time.time() - t0, args.out)
    return 0


if __name__ == "__main__":
    np.seterr(all="ignore")
    sys.exit(main())
