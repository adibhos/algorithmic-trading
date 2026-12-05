"""The pre-registered v2 study (docs/preregistration_v2.md): thresholds cross-validated in every window.

Runs, all walk-forward 2012-01-03 to the latest session on the S&P 500 universe:

* ``v2``        15-month window, thresholds chosen each month by purged blocked 5-fold CV (primary)
* ``ablation``  15-month window, default thresholds (separates the window from the tuning)
* ``v1``        12-month window, default thresholds: v1's chosen variant, re-run on this code version
* ``null``      30 random-pair runs of the v2 design (same monthly chosen thresholds)

Then a 5,000-path block bootstrap of v2's daily returns (21-day mean block). Writes everything to
``docs/results/v2/``. Usage:  python scripts/v2_study.py [--jobs 10] [--null-runs 30]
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

from statarb.analysis.montecarlo import bootstrap_paths, permutation_pvalue
from statarb.config import PairsConfig, TuningConfig, load_config
from statarb.engine.study import Job, default_jobs, run_jobs, warm_formation_cache

SUCCESS_SHARPE = 0.5
OUT = Path("docs/results/v2")


def configs(base: PairsConfig) -> dict[str, PairsConfig]:
    w315 = replace(base.formation, lookback_sessions=315)
    return {
        "v2": replace(base, formation=w315, tuning=TuningConfig(enabled=True)),
        "ablation": replace(base, formation=w315, tuning=TuningConfig(enabled=False)),
        "v1": replace(base, formation=replace(base.formation, lookback_sessions=252),
                      tuning=TuningConfig(enabled=False)),
    }


def plot(results: dict[str, dict], formations: pd.DataFrame, null: pd.DataFrame, actual: float) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 4.5))
    for name, style in (("v2", "-"), ("ablation", "--"), ("v1", ":")):
        d = results[name]["_daily"]["equity"]
        ax.plot(d.index, d / d.iloc[0], ls=style, lw=1.8 if name == "v2" else 1.2,
                label={"v2": "v2: 15-month window, CV thresholds", "ablation": "15-month window, default thresholds",
                       "v1": "v1: 12-month window, default thresholds"}[name])
    ax.axvline(pd.Timestamp("2020-01-01"), color="grey", lw=0.8)
    ax.text(pd.Timestamp("2020-01-01"), ax.get_ylim()[1], "  2020+ (seen in v1)", va="top", fontsize=8)
    ax.set_ylabel("Growth of $1 (net of costs)")
    ax.legend(frameon=False, fontsize=8)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(OUT / "equity_v2.png", dpi=130)
    plt.close(fig)

    if "cv_chosen" in formations:
        f = formations.dropna(subset=["cv_chosen"])
        order = f["cv_chosen"].value_counts().index.tolist()
        fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4), gridspec_kw={"width_ratios": [2, 1]})
        y = f["cv_chosen"].map({s: i for i, s in enumerate(order)})
        a1.scatter(pd.to_datetime(f["as_of"]), y, s=10, c=np.where(f["cv_overruled"], "C3", "C0"))
        a1.set_yticks(range(len(order)), order, fontsize=7)
        a1.set_title("Chosen entry / exit / stop z by month (red = default overruled)", fontsize=9)
        a1.grid(alpha=0.3)
        a2.hist(null, bins=12, color="C7", alpha=0.8, label="random pairs (null)")
        a2.axvline(actual, color="C3", lw=2, label="v2")
        a2.set_title("Sharpe 2012-2026: v2 vs random-pair null", fontsize=9)
        a2.legend(frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(OUT / "choices_and_null.png", dpi=130)
        plt.close(fig)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/pipeline.yaml")
    ap.add_argument("--jobs", type=int, default=default_jobs())
    ap.add_argument("--null-runs", type=int, default=30)
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    OUT.mkdir(parents=True, exist_ok=True)
    cfgs = configs(load_config(args.config))
    t0 = time.time()
    warm_formation_cache([cfgs["v2"], cfgs["v1"]], args.jobs)
    print(f"formation cache warm after {time.time() - t0:.0f}s", flush=True)

    main_jobs = [Job(n, c, keep_daily=True, tags={"run": n}) for n, c in cfgs.items()]
    rows = run_jobs(main_jobs, min(args.jobs, 3))
    results = {r["name"]: r for r in rows}
    print(f"main runs done after {time.time() - t0:.0f}s", flush=True)
    for n in results:
        results[n]["_daily"].to_csv(OUT / f"daily_{n}.csv")
        results[n]["_formations"].to_csv(OUT / f"formations_{n}.csv", index=False)
        results[n]["_round_trips"].to_csv(OUT / f"round_trips_{n}.csv", index=False)
    table = pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
    table.to_csv(OUT / "runs.csv", index=False)

    null_jobs = [Job(f"null_{s}", cfgs["v2"], strategy="null", seed=s, tags={"run": "null"})
                 for s in range(args.null_runs)]
    null = pd.DataFrame(run_jobs(null_jobs, args.jobs))
    null.to_csv(OUT / "null_runs.csv", index=False)
    print(f"null runs done after {time.time() - t0:.0f}s", flush=True)

    v2 = results["v2"]
    rets = v2["_daily"]["equity"].pct_change().dropna()
    paths = bootstrap_paths(rets, 5000, mean_block=21, seed=7)
    lo, hi = paths["sharpe"].quantile([0.05, 0.95])
    p_null = permutation_pvalue(v2["full_sharpe"], null["full_sharpe"])
    p_null_periods = {p: permutation_pvalue(v2[f"{p}_sharpe"], null[f"{p}_sharpe"]) for p in ("dev", "holdout")}

    f = v2["_formations"]
    choices = {}
    if "cv_chosen" in f:
        cv = f.dropna(subset=["cv_chosen"])
        choices = {"months_with_cv": len(cv), "default_overruled": int(cv["cv_overruled"].astype(bool).sum()),
                   "counts": cv["cv_chosen"].value_counts().to_dict(),
                   "median_pool": float(cv["cv_pool"].median())}
    criteria = {"sharpe_above_0.5": bool(v2["full_sharpe"] > SUCCESS_SHARPE),
                "bootstrap_90_above_0": bool(lo > 0), "null_p_le_0.05": bool(p_null <= 0.05)}
    summary = {"full_sharpe": v2["full_sharpe"], "bootstrap_sharpe_90": [float(lo), float(hi)],
               "null_runs": len(null), "null_p": p_null, "null_p_2012_2019": p_null_periods["dev"],
               "null_p_2020_plus": p_null_periods["holdout"], "null_median_sharpe": float(null["full_sharpe"].median()),
               "criteria": criteria, "verdict": "success" if all(criteria.values()) else "no reliable edge",
               "choices": choices, "runtime_s": round(time.time() - t0),
               "note": "2020+ was the v1 holdout and has been seen; it is not a fresh test."}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    plot(results, f, null["full_sharpe"].to_numpy(), v2["full_sharpe"])
    print(json.dumps(summary, indent=2, default=str))
    keep = [c for c in table.columns if c.split("_", 1)[-1] in
            ("sharpe", "total_return", "max_drawdown", "round_trips", "total_costs")]
    print(table.set_index("name")[keep].round(3).T.to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
