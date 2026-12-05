# Results: walk-forward backtest, 2012 – 2026

**Setup.** S&P 500 stocks with point-in-time membership (each stock tradable only after it joined the index),
$1M starting capital, pairs re-formed every month from the trailing window only, signals at the close, fills at
the **next open**, full IBKR costs (commission with minimums, exchange, clearing and regulatory fees, half a
3 bp spread plus 2 bp slippage per side), short-borrow fees and dividends. Code: `scripts/walk_forward_study.py`,
`statarb backtest`. Raw numbers: [results/study.csv](results/study.csv).

**Protocol (fixed before any run).** Six pre-declared variants of the two open formation questions
(window 252 / 504 sessions x pair test: Benjamini-Hochberg FDR 5%, FDR 10%, or raw p < 5% with no
multiple-testing control). The variant is **chosen on 2012-2019 only** (highest Sharpe, default kept unless a
variant is positive); **2020 onward is a holdout** reported for every variant and used for nothing.

![variants](results/variants.png)

## Re-run after the code review (2026-12-05)

A code review found bugs that touch every backtest here: on a formation day a new pair's Kalman filter saw that
day's prices twice; quantcore's daily-loss and per-pair loss limits were fractions of starting capital rather
than equity; and a data-quality flag used the next day's price (all fixed; quantcore v0.4.1). The walk-forward,
Monte Carlo and parameter studies below were **re-run unchanged on the fixed code, and the re-run is now the
reported result**; first-run numbers are shown in parentheses or in `results/study_first_run.csv`.

- The chosen rule's small profit is gone: full-period Sharpe **0.02** (first run 0.35), development **0.04**
  (0.68), holdout **−0.00** (0.01), +0.06% over 15 years (+0.9%).
- The verdict does not change; it gets stronger. Random pairs now do better than the chosen rule more often than
  not (p = 0.43), and the bootstrap interval is centred on zero.
- Two things in the protocol differ from the first run. The 504-session variants were retired by D-32 before the
  review and were not re-run; the chosen rule is picked among the three 252-session variants, and it is the same
  one (FDR 5%). The Monte Carlo script's run counts had been raised after the first run (random-pair null 12 → 50
  runs, synthetic markets 6 → 24 per cell), and the parameter test now also runs ±10% and the raw-p rule; the
  re-run uses the current settings.

## The numbers

| Variant | Dev Sharpe | Holdout Sharpe | Full-period return | Max drawdown | Round trips | Costs paid |
|---|---:|---:|---:|---:|---:|---:|
| **252 sessions, FDR 5% (default, chosen)** | **0.04** (0.68) | **−0.00** (0.01) | **+0.06%** (+0.9%) | **−0.53%** | 40 | $3.9k |
| 252 sessions, FDR 10% | −0.14 (0.33) | 0.05 (0.21) | −0.15% (+1.0%) | −0.59% | 80 | $7.8k |
| 252 sessions, raw p < 5% | −0.35 (−0.06) | −0.30 (−0.12) | **−5.7%** (−1.9%) | −6.9% | 876 | $81.9k |
| *First run only (retired by D-32, not re-run):* | | | | | | |
| 504 sessions, FDR 5% | -0.26 | 0.50 | +0.8% | -0.73% | 58 | $5.8k |
| 504 sessions, FDR 10% | -0.05 | 0.55 | +1.7% | -0.86% | 98 | $9.5k |
| 504 sessions, raw p < 5% | -0.66 | 0.17 | **-3.8%** | -7.0% | 856 | $78.7k |

SPY over the same period: +648% total return, Sharpe 0.90, max drawdown -34%. The strategy's beta to SPY is
0.00 (it is market-neutral by construction), so the comparison is about risk taken, not a race.

## What the results say

1. **Statistically reliable pairs are rare among S&P 500 stocks.** Each month the funnel tests about 200
   economically related candidate pairs. At a raw 5% threshold, about 12 pass (6%), barely more than the
   10 that pure chance would produce. With false-discovery control at 5%, an average of 0.3 pairs pass, and
   most months have none. The strategy is idle most of the time: average gross exposure is 0.3% of capital.
2. **Multiple-testing control is what separates a flat strategy from a losing one.** Without it, the strategy
   trades about 875 round trips, wins 55% of them and still loses money: roughly +$25k before costs over 15
   years (first run: +$41k to +$64k across the two windows) became −5.7% after about $82k of IBKR costs. The
   losses come from stops and risk closes on pairs that were never really cointegrated. With FDR control the
   same machinery is flat and the worst drawdown stays under 1%.
3. **There is no evidence of an edge.** On the fixed code the chosen variant is flat in both periods (Sharpe
   0.04 in development, −0.00 in the holdout). In the first run its development Sharpe of 0.68 already failed to
   carry into the holdout (0.01). Its 40 trades over 15 years are far too few for any Sharpe estimate to mean
   much. In the first run some 504-session variants did better in the holdout (FDR 10%: 0.55), but picking them
   would have been choosing on the holdout, so they were reported and not adopted.
4. **This matches the literature.** Classic pairs-trading returns on US large caps have decayed since the
   early 2000s (Do & Faff 2010; Gatev, Goetzmann & Rouwenhorst 2006 already showed a decline). A backtest that
   finds otherwise with daily data and realistic costs should be treated with suspicion.

## Chosen variant in detail

![equity curve](results/chosen/equity_curve.png)

40 round trips; 52.5% winners; average win $539 vs average loss $566 (profit factor 1.05); held 2.3 sessions on
average; 37 closed at the profit target and 3 at the stop (first run: 43 trips, profit factor 2.1). Full tables: [results/chosen/summary.md](results/chosen/summary.md).

## Is it skill or luck? Monte Carlo and robustness tests

The walk-forward is a chain of monthly folds: **form pairs on the trailing 12 months, trade them in month 13,
roll forward one month, repeat** (180 folds, 2012-2026; decision D-32 caps the window at 12 months because
relationships between stocks drift). On top of that single path, three Monte Carlo tests and a soft parameter
test ask whether the chosen strategy's result is anything more than luck (in the first run they were asked of a
small positive result; on the fixed code there is barely a result to test). Code: `scripts/monte_carlo_study.py`,
`scripts/sensitivity_study.py`, `scripts/universe_study.py`; data in [results/montecarlo](results/montecarlo),
[results/sensitivity](results/sensitivity), [results/universe](results/universe).

![monte carlo](results/montecarlo/montecarlo.png)

**1. Bootstrap (how lucky was the path?).** 5,000 paths resampled from the real out-of-sample days in
month-long blocks:

| Rule | Actual Sharpe | Bootstrap 90% range | P(Sharpe > 0) | Total return 90% range |
|---|---:|---:|---:|---:|
| FDR 5% (chosen) | 0.02 (0.37) | −0.29 to 0.39 (0.02 to 0.74) | 57% (96%) | −0.8% to +0.9% |
| raw p < 5% | −0.31 (−0.15) | −0.72 to 0.07 (−0.55 to 0.23) | 9% (25%) | −12.4% to +1.1% |

In the first run the chosen rule looked marginally positive on this test; on the fixed code its interval is
centred on zero. Either way the bootstrap only reshuffles the days that happened; it cannot tell whether the
pairs were chosen well or just happened to work.

**2. Random-pair null (does selection beat chance?).** The full walk-forward re-run 50 times per rule (first run:
12), each month trading the same number of pairs drawn at random from the same related-stock candidates, with
identical rules, costs and risk limits:

| Rule | Actual Sharpe 2012-26 / 2020+ | Random pairs, median | Permutation p-value 2012-26 / 2020+ (first run) |
|---|---:|---:|---:|
| FDR 5% (chosen) | 0.02 / −0.00 | −0.04 / 0.01 | **0.43 / 0.51** (0.15 / 0.62) |
| raw p < 5% | −0.31 / −0.30 | −0.06 / −0.07 | 0.82 / 0.86 (0.69 / 0.92) |

Random related pairs did as well as the funnel's picks: over the full period about four random runs in ten
matched or beat the chosen rule, and half of them in the 2020+ holdout. The selection shows **no detectable skill**.

**3. Synthetic markets (can the method see an edge when one exists?).** The same walk-forward on simulated 4-year markets
(4 sectors, related "noise" stocks sharing sector moves, 24 markets per cell; first run 6):

| Market | Pairs found / month (planted) | Share of planted pairs found | False pairs / month | Median Sharpe (FDR 5%) |
|---|---:|---:|---:|---:|
| Strong edge (half-life ~4 sessions) | 11.4 (12) | 94% | 0.02 | 1.32 (1.16) |
| Decaying edge (pairs break at random) | 6.3 (12) | 53% | 0.02 | 0.76 (0.84) |
| Weak edge (half-life ~14 sessions) | 1.0 (12) | **8%** | 0.01 | **−0.26** (−0.26) |
| No edge | 0.03 (0) | | 0.03 | 0.10 (−0.27); a handful of trades, positive in 8 of 24 markets |

The method finds strong and decaying edges, profits from them, and picks almost no false pairs. With no edge it
stays out. But it is **nearly blind to a weak edge**: a spread that halves in about three weeks does not pass
the tests on 12 months of daily data, and the few pairs it does pick lose after costs. So "no edge found" on
real data means no *fast-reverting* edge; slower relationships would need longer windows (ruled out by D-32)
or more data per window (intraday bars).

**4. Soft parameter test (does the result survive small changes?).** Each setting moved on its own by -20% and
+20% (formation window only down, to 10 months), full walk-forward each time:

![sensitivity](results/sensitivity/sensitivity.png)

| Setting | Base | -20% | +20% | Verdict |
|---|---:|---:|---:|---|
| entry z | 2.0 | 0.18 | 0.03 | moves |
| exit z | 0.5 | 0.07 | 0.02 | holds |
| stop z | 4.0 | 0.18 | 0.11 | moves |
| z-score window | 63 | 0.11 | 0.22 | moves |
| time stop (half-lives) | 3.0 | 0.02 | 0.02 | no effect |
| FDR alpha | 0.05 | 0.01 | −0.03 | holds |
| max half-life, max Hurst, min cost coverage | | 0.02 | 0.02 | no effect (FDR already removes everything they would) |
| formation window | 252 | **−0.23** (10 months) | (capped) | **turns negative** |

Full-period Sharpe shown; base 0.02 (first run 0.37). Steps of ±10% were also run
([results/sensitivity](results/sensitivity)); the full-period Sharpe stays between −0.34 and +0.22 at every
setting, and the 2020+ Sharpe between −0.49 and +0.36. The first run read this as a spike (a base of 0.37 that a
20% move wiped out). On the fixed code the base sits near the bottom of its neighbourhood: most single changes
raise the Sharpe a little, none above 0.22, and a shorter window makes it negative. Picking the best neighbour now
would be tuning on the full sample, so none is adopted; the picture is noise around zero either way.

**5. Wider search: S&P 1500 instead of S&P 500.** Adding the S&P MidCap 400 and SmallCap 600 (liquidity floor
$10M/day, spreads scaled up to 5x for thinner names) more than doubles the search: about 925 eligible names and
440 candidate pairs a month instead of 370 and 210.

![universe](results/universe/universe.png)

| Universe, rule | Sharpe 2012-26 | 2012-19 | 2020+ | Return | Round trips | Pairs / month | Bootstrap 90% range |
|---|---:|---:|---:|---:|---:|---:|---:|
| S&P 500, FDR 5% (chosen) | 0.02 | 0.04 | −0.00 | +0.06% | 40 | 0.2 | −0.29 to 0.39 |
| S&P 500, raw p < 5% | −0.31 | −0.35 | −0.30 | −5.7% | 876 | 6.2 | −0.72 to 0.07 |
| S&P 1500, FDR 5% | −0.11 | 0.20 | −0.31 | −0.6% | 56 | 0.5 | −0.35 to 0.15 |
| S&P 1500, raw p < 5% | **0.21** (0.34) | 0.19 (0.46) | 0.23 (0.27) | **+6.1%** (+10.1%) | 1,526 | 11.4 | −0.19 to 0.57 (−0.02 to 0.69) |

Re-run on the fixed code (D-37); first-run values for the S&P 1500 raw-p rule in parentheses
(`results/universe/universe_runs.csv` holds the re-run; the first run is in git history).

The one encouraging line is still the wider search without FDR control: positive in both periods, +6.1% over 15
years after costs (first run +10.1%). It is **not adopted**, for three reasons. It was not the pre-declared choice. Its bootstrap range
still includes zero. And the S&P 400 / 600 members are today's members counted back to 2010 (Wikipedia gives
no join dates), so the mid and small caps are survivors by construction, which flatters exactly this result. It
is the lead worth testing properly: with survivorship-free mid-cap data and its own random-pair null.

**6. Testing the S&P 1500 lead.** The raw-p S&P 1500 rule got the same three checks as the chosen rule
(`monte_carlo_study.py --universe sp1500`, `sensitivity_study.py --universe sp1500`,
`universe_attribution.py`):

| Check | Result |
|---|---|
| Random-pair null (30 runs, re-run) | p = **0.10** over 2012-26 and **0.10 in 2012-19**, 0.23 after 2019 (first run 0.13, 0.03, 0.23). Random pairs from the same candidates: median Sharpe −0.09 |
| Soft parameter test (±20%, re-run) | **8 of 10 settings hold** and the Sharpe stays positive in every run (0.04 to 0.28; first run 7 of 10, 0.03 to 0.39). Fragile spots: entry threshold −20% and +20% (0.04, 0.07), z-score window +20% (0.06) |
| Where the profit comes from (re-run) | Closed trades net **+$58k** (first run +$98k). Pairs of two mid/small caps: **+$94k** (540 trips, 59% wins). One mid/small leg: −$5k (+$11k). Two S&P 500 stocks: **−$32k** (574 trips; first run −$8k) |

![sensitivity sp1500](results/sensitivity_sp1500/sensitivity.png)

This is a much better-behaved result than the chosen rule: a plateau rather than a spike, and a selection that
ranks near the top of the random runs (first run: beat every random run before 2020; re-run: p = 0.10, so no
longer significant at 5% in any period). But essentially all of the profit comes from pairs of mid and small caps,
which is exactly the part of the data built from today's index members. A pair of two companies that both
survived to 2026 and stayed in the index is more likely to have kept moving together, so survivorship bias
flatters this result most. The large-cap pairs, where membership is point-in-time, lose money ($32k in the
re-run).
So the lead is still open: it can only be confirmed or killed with survivorship-free mid- and small-cap
history (CRSP or Norgate), re-run without changing anything else.

**Verdict.** All four checks agree with the holdout: the chosen rule has no edge. In the first run its +0.9% over
15 years was already consistent with luck; on the fixed code it is +0.06%, the bootstrap interval is centred on
zero, random pairs do as well (p = 0.43), and no ±20% parameter change produces a Sharpe above 0.22. The machinery works where it should: on synthetic markets it finds
strong edges and makes money, and with no edge it stays out. Its blind spot is slow reversion, which the
synthetic test exposed; the S&P 1500 raw-p lead is the place to look next.

## A bug the backtest found

The first study run left one variant switched off for 7.5 years. A 5% drawdown put the risk manager in REDUCE
mode (exits only). The book went flat, and a flat book can never earn back to its old high, so the limit never
cleared. Drawdown limits now reset their high-water mark after 21 flat sessions, and the reset is logged
(decision D-31 in [methodology.md](methodology.md), with a regression test).

The 504-session variants above were run before the 12-month cap (D-32) and are kept for the record only.

## What would be needed to make it tradable

These are research directions, not results:
- **More candidates per test**, without testing more noise: industry-level grouping (decision log Q-7),
  sector ETFs or futures, or a wider universe (Russell 1000) where mispricings persist longer.
- **Intraday data.** On daily bars the average trade lasts about two sessions, so most of the reversion
  happens between bars that the strategy never sees.
- **Lower costs.** About 3 bp of spread plus 2 bp of slippage per side, plus the $0.35 IBKR minimum on small
  hedge orders, is large relative to a median profit of 0.07% of gross per trade.
- **Data without survivorship bias** (CRSP or Norgate), to include the stocks that left the index.
