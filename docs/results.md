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

## The numbers

| Variant | Dev Sharpe | Holdout Sharpe | Full-period return | Max drawdown | Round trips | Costs paid |
|---|---:|---:|---:|---:|---:|---:|
| **252 sessions, FDR 5% (default, chosen)** | **0.68** | **0.01** | **+0.9%** | **-0.35%** | 43 | $4.3k |
| 252 sessions, FDR 10% | 0.33 | 0.21 | +1.0% | -0.73% | 87 | $8.7k |
| 252 sessions, raw p < 5% | -0.06 | -0.12 | **-1.9%** | -4.7% | 873 | $83.5k |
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
2. **Multiple-testing control is what separates a flat strategy from a losing one.** Without it, both windows
   trade about 870 round trips, win 55-56% of them and still lose money. Before costs they made about +$41k to
   +$64k over 15 years; IBKR costs of about $80k turned that into -1.9% and -3.8%. The losses come from stops and
   risk closes on pairs that were never really cointegrated. With FDR control, the same machinery makes a
   small profit and the worst drawdown stays under 1%.
3. **There is no evidence of an edge large enough to trade.** The chosen variant's development Sharpe (0.68)
   did not carry into the holdout (0.01). Its 43 trades over 15 years are far too few for any Sharpe estimate
   to mean much. Some variants did better in the holdout (504 sessions, FDR 10%: 0.55), but picking them now
   would be choosing on the holdout. That is exactly the selection bias the protocol exists to prevent, so they
   are reported and not adopted.
4. **This matches the literature.** Classic pairs-trading returns on US large caps have decayed since the
   early 2000s (Do & Faff 2010; Gatev, Goetzmann & Rouwenhorst 2006 already showed a decline). A backtest that
   finds otherwise with daily data and realistic costs should be treated with suspicion.

## Chosen variant in detail

![equity curve](results/chosen/equity_curve.png)

43 round trips; 56% winners; average win $728 vs average loss $448 (profit factor 2.1); held 2.3 sessions on
average; 40 closed at the profit target and 3 at the stop. Full tables: [results/chosen/summary.md](results/chosen/summary.md).

## Is it skill or luck? Monte Carlo and robustness tests

The walk-forward is a chain of monthly folds: **form pairs on the trailing 12 months, trade them in month 13,
roll forward one month, repeat** (180 folds, 2012-2026; decision D-32 caps the window at 12 months because
relationships between stocks drift). On top of that single path, three Monte Carlo tests and a soft parameter
test ask whether the chosen strategy's small positive result is real. Code: `scripts/monte_carlo_study.py`,
`scripts/sensitivity_study.py`, `scripts/universe_study.py`; data in [results/montecarlo](results/montecarlo),
[results/sensitivity](results/sensitivity), [results/universe](results/universe).

![monte carlo](results/montecarlo/montecarlo.png)

**1. Bootstrap (how lucky was the path?).** 5,000 paths resampled from the real out-of-sample days in
month-long blocks:

| Rule | Actual Sharpe | Bootstrap 90% range | P(Sharpe > 0) | Total return 90% range |
|---|---:|---:|---:|---:|
| FDR 5% (chosen) | 0.37 | 0.02 to 0.74 | 96% | +0.0% to +1.8% |
| raw p < 5% | -0.15 | -0.55 to 0.23 | 25% | -9.6% to +4.0% |

On its own the chosen rule looks marginally positive, but the bootstrap only reshuffles the days that
happened; it cannot tell whether the pairs were chosen well or just happened to work.

**2. Random-pair null (does selection beat chance?).** The full walk-forward re-run 12 times per rule, each month
trading the same number of pairs drawn at random from the same related-stock candidates, with identical rules,
costs and risk limits:

| Rule | Actual Sharpe 2012-26 / 2020+ | Random pairs, median | Permutation p-value 2012-26 / 2020+ |
|---|---:|---:|---:|
| FDR 5% (chosen) | 0.37 / 0.00 | 0.02 / 0.04 | 0.15 / 0.62 |
| raw p < 5% | -0.15 / -0.25 | 0.03 / 0.00 | 0.69 / 0.92 |

Random related pairs did as well as the funnel's picks: about one random run in seven matched the chosen rule
over the full period, and half of them beat it in the 2020+ holdout. The selection shows **no detectable skill**.

**3. Synthetic markets (can the method see an edge when one exists?).** The same walk-forward on simulated 4-year markets
(4 sectors, related "noise" stocks sharing sector moves, 6 markets per cell):

| Market | Pairs found / month (planted) | Share of planted pairs found | False pairs / month | Median Sharpe (FDR 5%) |
|---|---:|---:|---:|---:|
| Strong edge (half-life ~4 sessions) | 11.3 (12) | 94% | 0.03 | 1.16 |
| Decaying edge (pairs break at random) | 6.3 (12) | 53% | 0.04 | 0.84 |
| Weak edge (half-life ~14 sessions) | 1.0 (12) | **8%** | 0.02 | **-0.26** |
| No edge | 0.03 (0) | | 0.03 | -0.27 (a handful of trades) |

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
| entry z | 2.0 | 0.17 | 0.03 | **fragile** |
| exit z | 0.5 | 0.41 | 0.37 | holds |
| stop z | 4.0 | 0.58 | 0.35 | moves a lot |
| z-score window | 63 | 0.37 | 0.13 | fragile |
| time stop (half-lives) | 3.0 | 0.37 | 0.37 | no effect |
| FDR alpha | 0.05 | 0.37 | 0.29 | holds |
| max half-life, max Hurst, min cost coverage | | 0.37 | 0.37 | no effect (FDR already removes everything they would) |
| formation window | 252 | **-0.34** (10 months) | (capped) | **flips sign** |

Full-period Sharpe shown; base 0.37. The 2020+ Sharpe stays between -0.33 and +0.22 at every setting. The
result is a spike, not a plateau: moving the entry threshold or the window by a fifth wipes it out or reverses it.

**5. Wider search: S&P 1500 instead of S&P 500.** Adding the S&P MidCap 400 and SmallCap 600 (liquidity floor
$10M/day, spreads scaled up to 5x for thinner names) more than doubles the search: about 925 eligible names and
440 candidate pairs a month instead of 370 and 210.

![universe](results/universe/universe.png)

| Universe, rule | Sharpe 2012-26 | 2012-19 | 2020+ | Return | Round trips | Pairs / month | Bootstrap 90% range |
|---|---:|---:|---:|---:|---:|---:|---:|
| S&P 500, FDR 5% (chosen) | 0.37 | 0.68 | 0.00 | +0.9% | 40 | 0.2 | 0.02 to 0.74 |
| S&P 500, raw p < 5% | -0.15 | -0.01 | -0.25 | -2.7% | 881 | 6.2 | -0.55 to 0.23 |
| S&P 1500, FDR 5% | -0.12 | 0.24 | -0.33 | -0.6% | 53 | 0.5 | -0.37 to 0.15 |
| S&P 1500, raw p < 5% | 0.34 | 0.46 | 0.27 | +10.1% | 1,512 | 11.4 | -0.02 to 0.69 |

The one encouraging line is the wider search without FDR control: positive in both periods, +10% over 15 years
after costs. It is **not adopted**, for three reasons. It was not the pre-declared choice. Its bootstrap range
still includes zero. And the S&P 400 / 600 members are today's members counted back to 2010 (Wikipedia gives
no join dates), so the mid and small caps are survivors by construction, which flatters exactly this result. It
is the lead worth testing properly: with survivorship-free mid-cap data and its own random-pair null.

**6. Testing the S&P 1500 lead.** The raw-p S&P 1500 rule got the same three checks as the chosen rule
(`monte_carlo_study.py --universe sp1500`, `sensitivity_study.py --universe sp1500`,
`universe_attribution.py`):

| Check | Result |
|---|---|
| Random-pair null (30 runs) | p = 0.13 over 2012-26, **0.03 in 2012-19** (beat every random run), 0.23 after 2019. Random pairs from the same candidates: median Sharpe -0.06 |
| Soft parameter test (±20%) | **7 of 10 settings hold** and the Sharpe stays positive in every run (0.03 to 0.39). Fragile spots: entry threshold +20% (0.03), z-score window +20% (0.16), formation window -20% (0.09) |
| Where the profit comes from | Closed trades net **+$98k**. Pairs of two mid/small caps: **+$95k** (533 trips, 59% wins). One mid/small leg: +$11k. Two S&P 500 stocks: **-$8k** (574 trips) |

![sensitivity sp1500](results/sensitivity_sp1500/sensitivity.png)

This is a much better-behaved result than the chosen rule: a plateau rather than a spike, and a selection that
beats random pairs before 2020. But essentially all of the profit comes from pairs of mid and small caps,
which is exactly the part of the data built from today's index members. A pair of two companies that both
survived to 2026 and stayed in the index is more likely to have kept moving together, so survivorship bias
flatters this result most. The large-cap pairs, where membership is point-in-time, lose a little money.
So the lead is still open: it can only be confirmed or killed with survivorship-free mid- and small-cap
history (CRSP or Norgate), re-run without changing anything else.

**Verdict.** All four checks agree with the holdout: the chosen rule's +0.9% over 15 years is consistent with
luck. The bootstrap interval sits just above zero, but random pairs do as well, the result does not survive small
parameter changes, and it vanishes after 2019. The machinery works where it should: on synthetic markets it finds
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
