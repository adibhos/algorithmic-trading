# Results v2: thresholds cross-validated inside every window

Run on 2026-12-04, exactly as set out in [`preregistration_v2.md`](preregistration_v2.md) (committed before the
run; decision D-36 in [methodology.md](methodology.md)). Every number is a walk-forward backtest through the
quantcore engine on S&P 500 stocks, 2012-01-03 to 2026-12-03: $1M capital, next-open fills, IBKR costs, borrow
and dividends. Raw outputs: [`results/v2/`](results/v2/). Script: `scripts/v2_study.py` (15 minutes on 10 cores).

**Already seen:** 2020 onward was v1's holdout. It is reported below as one part of a continuous stream, but
it is not a fresh test.

## Re-run after the code review (2026-12-05): verdict unchanged, numbers lower

A code review found two bugs that touch every run below (logged in
[`preregistration_v2.md`](preregistration_v2.md#change-log)): on a formation day a new pair's Kalman filter saw
that day's prices twice, and quantcore's daily-loss and per-pair loss limits were fractions of starting capital
rather than equity (fixed in quantcore v0.4.1). The study was re-run unchanged otherwise. **The re-run is now the
reported result;** the original numbers are kept in the sections below, marked "first run".

| 2012-01 → 2026-12, re-run | v2: CV thresholds | Ablation: default thresholds | v1: 12-month window |
|---|---|---|---|
| Sharpe (first run) | **−0.07** (0.12) | 0.19 (0.14) | 0.02 (0.37) |
| Total return | −0.21% | +0.48% | +0.06% |
| Max drawdown | −0.98% | −0.66% | −0.53% |
| Round trips | 53 | 54 | 40 |
| Sharpe 2012–2019 (first run) | 0.46 (0.50) | 0.56 (0.47) | 0.04 (0.68) |
| Sharpe 2020+ (first run) | −0.39 (−0.11) | −0.04 (−0.04) | −0.00 (−0.00) |

| Pre-registered criterion | Re-run | First run | Met? |
|---|---|---|---|
| Sharpe above 0.5 | −0.07 | 0.12 | **No** |
| Bootstrap 90% Sharpe interval above 0 | [−0.38, 0.34] | [−0.21, 0.50] | **No** |
| Random-pair null p ≤ 0.05 (30 runs) | p = 0.81 (null median 0.09) | p = 0.55 (null median 0.17) | **No** |

Null p by period in the re-run: 0.13 over 2012–2019, 0.97 over 2020+. The cross-validation choices are unchanged
(they do not depend on either bug): default kept in 45 of 180 months.

What changes in the reading: v1's development-period Sharpe on this code is 0.04, not 0.68, so the claim in §1
below that the v1 re-run "matches v1's published development Sharpe" no longer holds: v1's own published studies
used the same code and were re-run too (`docs/results.md`, decision D-37); they now give the same 0.04. The conclusion is the same and
stronger: no version shows an edge.

### Sharpe on returns in excess of T-bills (secondary, added after the run)

The pre-registered statistic is the Sharpe ratio of raw daily returns. For comparison with the replication repo,
`scripts/excess_sharpe.py` also computes it on returns in excess of the 3-month T-bill (DTB3, mean 1.7% a year over
2012–2026), on the re-run's daily equity (`results/v2/excess_sharpe.csv`). These backtests credit no interest on cash,
and the book is almost entirely cash, so subtracting the T-bill as run gives about −7 for all three runs: that
measures the uncredited interest, not the strategy. With the T-bill credited on idle cash and then subtracted, the
excess-return Sharpe equals the raw one to three decimals (v2 −0.07, ablation 0.19, v1 0.02). Verdicts are unchanged.
Not modelled: margin requirements and short-sale rebates.

## Verdict (first run): no reliable edge (0 of 3 criteria)

| Pre-registered criterion (2012–2026) | Result | Met? |
|---|---|---|
| Sharpe above 0.5 after costs | 0.12 | **No** |
| Block-bootstrap 90% Sharpe interval above 0 | [−0.21, 0.50] | **No** |
| Random-pair null p ≤ 0.05 (30 runs) | p = 0.55 (null median Sharpe 0.17) | **No** |

Choosing thresholds by cross-validation did not help. v2 made +0.3% over 15 years, less than the ablation with
default thresholds (+0.4%) and less than v1 (+0.9%). Random related pairs traded with the same monthly thresholds
did as well as the selected pairs.

![equity](results/v2/equity_v2.png)

## 1. Three runs, one design change at a time

| 2012-01 → 2026-12 | v2: 15-month window, CV thresholds | Ablation: 15-month window, default thresholds | v1: 12-month window, default thresholds |
|---|---|---|---|
| Sharpe | **0.12** | 0.14 | 0.37 |
| Total return | +0.32% | +0.37% | +0.88% |
| Max drawdown | −0.65% | −0.61% | −0.26% |
| Round trips | 54 | 55 | 40 |
| Win rate | 57% | 60% | 55% |
| Costs | $5.3k | $5.4k | $3.9k |
| Pairs selected per month (mean) | 0.34 | 0.34 | 0.24 |
| Sharpe 2012–2019 | 0.50 | 0.47 | 0.68 |
| Sharpe 2020+ (seen in v1) | −0.11 | −0.04 | −0.00 |

- **The window change (12 → 15 months) cost more than the tuning.** The ablation isolates it: Sharpe 0.37 →
  0.14 with the same thresholds. A longer window finds slightly more pairs (0.34 vs 0.24 per month), and the
  extra ones did not pay.
- **Tuning moved Sharpe from 0.14 to 0.12**, which is within noise for 54 trades. The v1 re-run on this code
  version matches v1's published development Sharpe (0.68), so the comparison is like for like.
- Everything here is tiny: average gross exposure is under 0.5% of capital, because the FDR-controlled funnel
  selects a pair in only 43 of 180 months. That is v1's main finding, and v2 does not change it.

## 2. What the cross-validation chose

![choices](results/v2/choices_and_null.png)

- The default (2.0 / 0.5 / 4) was kept in **45 of 180 months** and overruled in 135. Exit at z = 0 was chosen in
  111 months; entry 2.0 or 2.5 in 157; stop 5 in 82.
- In-window CV scores were high: mean pool Sharpe 0.74 for the default and 1.50 for the best setting, with a
  mean margin of 0.76 against a mean paired standard error of 0.42. Those levels are optimistic by design: the
  pool is the pairs that look cointegrated over the whole window, validation blocks included (stated as not
  checked in the pre-registration). Only the ranking of settings was used.
- **The ranking did not carry over.** The settings that won inside each window, mostly "exit at the mean", did
  not improve the next month's trades of the few pairs actually selected. Two reasons are plausible, and
  neither was tested: the selected pairs (0–7 a month) are a small and unusual subset of the pool, and in-window
  spreads mean-revert by construction, which favours holding to the mean more than out-of-sample spreads do.

## 3. Is the small positive result luck?

- **Bootstrap** (5,000 paths, 21-day mean block): 90% Sharpe interval [−0.21, 0.50].
- **Random-pair null** (30 runs, related pairs drawn from the same candidates, the same thresholds): median
  Sharpe 0.17; p = 0.55 over 2012–2026, 0.10 over 2012–2019, 0.81 over 2020+.

## Not checked

- Pair selection sees the validation blocks; only thresholds are cross-validated (pre-registered limitation).
- The CV simulation is simplified: fixed notional, close-to-close P&L, no re-hedging, risk manager, borrow or
  dividends. The traded month uses the full engine.
- The stage-5 cost gate uses the default thresholds, not the month's chosen ones (v1 funnel unchanged).
- 30 null runs give a coarse p-value (resolution ≈ 0.03).
- Survivorship bias is reduced but not removed (D-29). Formation-stage settings are v1's and were not tuned.
- Only the S&P 500 universe; v1's S&P 1500 lead was not re-run under v2.
