"""Settle open questions Q-1 and Q-2 (docs/methodology.md) with a development / holdout split.

Protocol (D-20), fixed before any result was seen:

* Variants: formation window {252, 504} sessions  x  pair test {BH FDR 5%, BH FDR 10%, raw p < 5%}.
  (504 retired by D-32's 12-month cap after the study; its results stay in docs/results/study.csv.)
  Everything else stays at the defaults in config/pipeline.yaml.
* Each variant is one continuous walk-forward run, 2012-01-03 to the latest session.
* **Development period** 2012-01-03 .. 2019-12-31: the only period used to choose.
  Rule: highest development Sharpe ratio; if no variant has a positive development Sharpe, the
  default (252, BH 5%) is kept, because "least bad" is not evidence that a change helps.
* **Holdout period** 2020-01-02 .. end: reported for every variant, used for nothing.

Usage:  python scripts/walk_forward_study.py [--jobs 3] [--out docs/results]
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

import pandas as pd
from quantcore.analysis.performance import summary
from quantcore.data.panel import load_panel
from quantcore.data.store import DataStore
from quantcore.engine.backtest import Backtester, BacktestResult
from quantcore.engine.report import write_report

from statarb.config import PairsConfig, load_config
from statarb.strategies.pairs import PairsStrategy

DEV_END = pd.Timestamp("2019-12-31")
VARIANTS = {
    "w252_bh05": {"lookback_sessions": 252, "multiple_testing": "bh", "fdr_alpha": 0.05},   # default
    "w252_bh10": {"lookback_sessions": 252, "multiple_testing": "bh", "fdr_alpha": 0.10},
    "w252_raw05": {"lookback_sessions": 252, "multiple_testing": "none", "fdr_alpha": 0.05},
    # The 504-session (24-month) variants were run in the original study (docs/results/study.csv) and
    # retired afterwards: D-32 caps the formation window at 12 months, so the config now rejects them.
}
DEFAULT = "w252_bh05"
KEEP = ["total_return", "cagr", "ann_volatility", "sharpe", "max_drawdown", "beta_to_benchmark",
        "round_trips", "win_rate", "avg_gross_leverage", "avg_positions", "total_costs"]


def variant_config(cfg: PairsConfig, name: str) -> PairsConfig:
    return replace(cfg, formation=replace(cfg.formation, **VARIANTS[name]))


def period_metrics(r: BacktestResult, start: pd.Timestamp | None, end: pd.Timestamp | None) -> dict[str, float]:
    sl = slice(start, end)
    daily = r.daily.loc[sl]
    rt = r.round_trips
    rt = rt[(rt["closed"] >= (start or rt["closed"].min())) & (rt["closed"] <= (end or rt["closed"].max()))]
    bench = r.benchmark.loc[sl] if len(r.benchmark) else None
    m = summary(daily["equity"], bench, rt, daily)
    return {k: m.get(k, float("nan")) for k in KEEP}


def run_variant(args: tuple[str, str]) -> tuple[str, dict, str]:
    name, config_path = args
    logging.basicConfig(level=logging.WARNING)
    cfg = variant_config(load_config(config_path), name)
    store = DataStore(cfg.store_root)
    panel = load_panel(store, store.list_symbols("clean"), cfg.filters,
                       intervals=store.read_reference("universe_intervals"), indices=cfg.backtest.indices)
    groups = store.read_reference("security_master").drop_duplicates("symbol").set_index("symbol")[
        cfg.backtest.group_by]
    t0 = time.time()
    r = Backtester(cfg, panel, groups, strategy_factory=PairsStrategy).run()
    out = Path(cfg.backtest.out_dir) / "study" / name
    write_report(r, cfg, out, [f"Variant {name}: {VARIANTS[name]}"])
    rows = {"development": period_metrics(r, None, DEV_END),
            "holdout": period_metrics(r, DEV_END + pd.Timedelta(days=1), None),
            "full": period_metrics(r, None, None)}
    return name, rows, f"{time.time() - t0:.0f}s"


def plot_variants(study: Path, out: Path, chosen: str) -> None:
    """Growth of $1 for every variant, with the development / holdout boundary marked."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(10, 5))
    for name in VARIANTS:
        d = pd.read_csv(study / name / "daily.csv", index_col=0, parse_dates=True)["equity"]
        ax.plot(d.index, d / d.iloc[0], lw=2.0 if name == chosen else 1.0,
                ls="-" if "raw" not in name else "--", label=name + (" (chosen)" if name == chosen else ""))
    ax.axvline(DEV_END, color="black", lw=0.8)
    ax.text(DEV_END, ax.get_ylim()[1], "  holdout →", va="top", fontsize=9)
    ax.text(DEV_END, ax.get_ylim()[1], "← development  ", va="top", ha="right", fontsize=9)
    ax.set_ylabel("Growth of $1 (net of costs)")
    ax.set_title("Pair-selection variants: window (252 / 504 sessions) x test (BH FDR 5%, 10%, raw p < 5%)")
    ax.legend(frameon=False, fontsize=8, ncol=2)
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(out / "variants.png", dpi=130)
    plt.close(fig)


def publish(args: argparse.Namespace, chosen: str) -> None:
    """Variants chart plus the chosen run's report, copied to the docs folder."""
    study = Path(load_config(args.config).backtest.out_dir) / "study"
    plot_variants(study, args.out, chosen)
    dst = args.out / "chosen"
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("summary.md", "metrics.json", "annual_returns.csv", "exits.csv", "formations.csv",
              "equity_curve.png", "exposure.png", "trade_returns.png"):
        if (study / chosen / f).exists():
            shutil.copy2(study / chosen / f, dst / f)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/pipeline.yaml")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--out", type=Path, default=Path("docs/results"))
    args = ap.parse_args()
    results: dict[str, dict] = {}
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        for name, rows, took in pool.map(run_variant, [(n, args.config) for n in VARIANTS]):
            results[name] = rows
            print(f"{name:<12} done in {took}: dev Sharpe {rows['development']['sharpe']:.2f}, "
                  f"holdout Sharpe {rows['holdout']['sharpe']:.2f}", flush=True)

    table = pd.DataFrame([{"variant": n, "period": p, **m} for n, rows in results.items() for p, m in rows.items()])
    dev = table[table["period"] == "development"].set_index("variant")["sharpe"]
    chosen = dev.idxmax() if (dev > 0).any() else DEFAULT
    args.out.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.out / "study.csv", index=False)
    (args.out / "study.json").write_text(json.dumps({"chosen": chosen, "rule": "max development Sharpe, "
                                                     "default unless positive", "dev_end": str(DEV_END.date()),
                                                     "variants": VARIANTS}, indent=2), encoding="utf-8")
    publish(args, chosen)
    print(f"\nchosen on development Sharpe: {chosen}")
    print(table.round(4).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
