"""Sharpe ratios on returns in excess of T-bills for the v2 study's runs (plan task 14; secondary statistic).

The pre-registered statistic is the Sharpe ratio of raw daily equity returns (zero risk-free rate). These
backtests credit **no interest on cash** (``cash_rate_annual`` = 0), and a pairs book holds almost all of its
capital in cash, so two excess-return versions are reported:

- ``sharpe_excess_as_run``: equity return minus the T-bill return on the whole account, with no interest
  credited. This charges the strategy for interest it was never paid, so it mostly measures the T-bill rate.
- ``sharpe_excess_cash_credited``: the T-bill return is credited on the day's opening cash and the T-bill
  return on the whole account is then subtracted, i.e. what the excess return would be had the account
  earned interest on its idle cash (no margin or short-rebate modelling).

T-bill return on session t = DTB3 (FRED, annual %, value known at t-1, carried forward) x calendar days / 360,
the engine's own convention. Rates file: ``--rates`` (default: the regime-jump repo's stored DTB3 download).
Null runs store summaries only, so null p-values are not recomputed. No verdict changes.

Usage:  python scripts/excess_sharpe.py [--rates PATH]   (writes docs/results/v2/excess_sharpe.csv)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path("docs/results/v2/excess_sharpe.csv")
RUNS = {"v2 (CV thresholds)": "docs/results/v2/daily_v2.csv",
        "ablation (default thresholds)": "docs/results/v2/daily_ablation.csv",
        "v1 (12-month window)": "docs/results/v2/daily_v1.csv"}


def rate_series(path: Path, dates: pd.DatetimeIndex) -> pd.Series:
    raw = pd.read_csv(path)
    raw.columns = ["date", "rate"]
    s = pd.Series(pd.to_numeric(raw["rate"], errors="coerce").to_numpy(), index=pd.to_datetime(raw["date"]))
    s = s.dropna().sort_index()
    return s.reindex(s.index.union(dates)).ffill().loc[dates]


def sharpe(x: pd.Series) -> float:
    sd = x.std(ddof=1)
    return float(x.mean() / sd * np.sqrt(252)) if sd > 0 else float("nan")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rates", type=Path, default=Path("../regime-jump/data_store/rates/DTB3.csv"))
    args = ap.parse_args()
    rows = []
    for label, path in RUNS.items():
        d = pd.read_csv(path, index_col=0, parse_dates=True)
        eq, cash = d["equity"], d["cash"]
        r = eq.pct_change().dropna()
        days = pd.Series(r.index, index=r.index).diff().dt.days.fillna(1)
        rf = (rate_series(args.rates, eq.index).shift(1).loc[r.index] / 100.0 * days / 360.0).fillna(0.0)
        credited = r + rf * cash.shift(1).loc[r.index].clip(lower=0) / eq.shift(1).loc[r.index]
        rows.append({"run": label, "start": r.index[0].date(), "end": r.index[-1].date(),
                     "sharpe_raw": sharpe(r), "sharpe_excess_as_run": sharpe(r - rf),
                     "sharpe_excess_cash_credited": sharpe(credited - rf),
                     "mean_cash_share": float((cash / eq).mean()), "mean_tbill_ann": float(rf.mean() * 252)})
    out = pd.DataFrame(rows)
    out.to_csv(OUT, index=False, float_format="%.4f")
    print(out.to_string(index=False, float_format=lambda v: f"{v:.3f}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
