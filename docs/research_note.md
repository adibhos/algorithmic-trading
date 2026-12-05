# Do statistically selected stock pairs still pay? A walk-forward and Monte Carlo study of US equity pairs trading, 2012–2026

*Adib Hossain, Independent · research note, December 2026 · code and data pipeline: [github.com/adibhos/algorithmic-trading](https://github.com/adibhos/algorithmic-trading)*

## Summary

I built an end-to-end pairs-trading system covering the full workflow:

- a survivorship-aware price database;
- monthly pair selection with formal statistical tests;
- daily trading with an adaptive hedge ratio and an independent risk manager;
- an event-driven backtest that runs the same code a live engine would.

On S&P 500 stocks from 2012 to 2026, with next-open fills and full Interactive Brokers costs, the selection rule
chosen in advance made **+0.06% over 15 years** (Sharpe 0.04 in development, −0.00 in an untouched 2020+
holdout). These are the numbers after a code review fixed bugs in the hedge-ratio filter and the loss limits; the
first run, reported in earlier versions of this note, gave +0.9% and a development Sharpe of 0.68 that fell to
0.01 in the holdout.

Four further tests say there is no skill:

- **Bootstrap:** resampling the daily returns gives a Sharpe 90% range centred on zero (−0.29 to 0.39).
- **Random pairs:** random related pairs traded with identical rules do as well (p = 0.43; first run 0.15).
- **Small parameter changes:** no ±20% change gives a Sharpe above 0.22; a shorter window turns it negative.
- **Synthetic markets:** the same pipeline finds planted edges in simulated markets. A null result on real data
  is therefore informative, but only for fast-reverting relationships.

One lead survives most of the tests: a wider S&P 1500 search without multiple-testing control, which made +6.1%
after costs (first run +10%). But almost all of its profit comes from mid/small-cap pairs, whose index history is
survivorship-biased, so it remains open.

A pre-registered second version (Section 7) chose the entry, exit and stop thresholds by purged, embargoed
cross-validation inside every training window. It made things no better: Sharpe **−0.07** over 2012–2026
(first run 0.12), and random pairs traded with the same thresholds did better (p = 0.81).

## 1. Question

Pairs trading bets that two related stocks which drift apart will drift back together. Gatev, Goetzmann and
Rouwenhorst (2006) documented large excess returns from it, and later work (Do and Faff 2010; Krauss 2017)
found those returns shrinking.

The question here is narrow. Using only information available at each date, daily bars and realistic costs,
**does a statistically disciplined pair-selection process still find pairs that pay in US large caps?** And if
the answer is no, is that because nothing is there, or because the method cannot see it?

## 2. Data

| | |
|---|---|
| Universe | S&P 500 with point-in-time membership: a stock can be traded only on dates it was in the index. Extension: S&P MidCap 400 and SmallCap 600 |
| Prices | Daily OHLCV, dividends and splits, 2010–2026, about 1,500 symbols (Yahoo; Interactive Brokers adapter included) |
| Storage | Parquet. Raw vendor data is kept untouched, alongside a cleaned layer, reference tables, and a manifest recording each file's source, row count and content hash |
| Updates | Incremental. Each update re-fetches a 14-day overlap and reloads a symbol's full history if a new dividend or split has restated it |
| Cleaning | Flags rather than silent fixes: filled gaps, bad ticks that spike and revert, splits missed by the vendor, stale prices, extreme moves. Uses trailing windows only |
| Validation | An independent checker applies 10 rules (calendar, schema, OHLC consistency, fills, derived columns, adjustments). Vendor errors with a known fix are repaired and re-checked. Anything else is quarantined (10 of 1,509 symbols) |
| Eligibility | Decided as of the previous close: index member, at least one year of history, at least $50M median daily dollar volume, price of at least $10 |

## 3. Method

**Walk-forward.** On the first trading day of each month, pairs are formed using only the trailing 12 months
(252 sessions). They are traded through the following month, then the process rolls forward one month. That
gives 180 out-of-sample folds. The window is capped at 12 months because relationships between stocks drift;
a 24-month variant was retired.

**Selection funnel (each month).**

1. **Group related stocks.** OPTICS density clustering (Ankerst et al. 1999) runs on return correlations
   within each GICS sector, so only economically related stocks are paired.
2. **Test for cointegration.** Each candidate pair gets an Engle–Granger test (Engle and Granger 1987) on log
   prices, with the **Benjamini–Hochberg false-discovery rate** controlled at 5% across all of the month's tests.
3. **Confirm.** Survivors need Johansen confirmation (Johansen 1991), a half-life between 2 and 30 sessions and
   a Hurst exponent below 0.45.
4. **Cost gate.** The expected profit per trade must cover estimated round-trip costs at least 2.5 times.

**Trading.**

- The hedge ratio is updated daily with a Kalman filter.
- Entry when the spread's z-score passes ±2.0, exit at ±0.5, stop-loss at ±4.0, and a time stop after 3
  half-lives.
- Signals are computed at the close and filled at the **next open**.

**Costs and risk.**

- **Costs:** IBKR commissions with minimums, exchange, clearing and regulatory fees, half of a 3 bp spread plus
  2 bp of slippage on each leg, short-borrow fees, and dividends paid on short legs.
- **Risk:** an independent risk manager enforces per-pair, gross, net, liquidity (1% of daily volume), VaR and
  drawdown limits.

**Protocol (fixed before any run).**

- Six variants were declared in advance: a 12- or 24-month window, each crossed with three test thresholds
  (FDR 5%, FDR 10%, or a raw p-value below 5%).
- One variant was chosen on **2012–2019 only**.
- **2020 onward was a holdout**, reported for every variant and used for no decision.

## 4. Results

| Variant (12-month window) | Sharpe 2012–19 | Sharpe 2020+ | Return 2012–26 | Max drawdown | Round trips | Costs |
|---|---:|---:|---:|---:|---:|---:|
| **FDR 5% (chosen)** | **0.04** (0.68) | **−0.00** (0.01) | **+0.06%** (+0.9%) | −0.53% | 40 | $3.9k |
| FDR 10% | −0.14 (0.33) | 0.05 (0.21) | −0.15% (+1.0%) | −0.59% | 80 | $7.8k |
| Raw p < 5% (no multiple-testing control) | −0.35 (−0.06) | −0.30 (−0.12) | −5.7% (−1.9%) | −6.9% | 876 | $81.9k |

Re-run on the fixed code; first-run values in parentheses. The 24-month-window variants of the first run were
retired before the review (decision D-32) and not re-run.

![Six pre-declared variants: development vs holdout](results/variants.png)

$1M of capital; market beta to SPY is 0.00. Each month about 200 related candidate pairs are tested.

- **Few pairs pass the tests.** At a raw 5% threshold about 12 pairs pass, barely above the 10 that chance
  alone would produce. With false-discovery control, an average of 0.3 pass.
- **Multiple-testing control is the difference between flat and losing.** Without it, the strategy wins 55% of
  its trades and still loses money: roughly $25k of profit before costs becomes a loss after $82k of costs.

## 5. Is it skill or luck?

| Test | What it asks | Result for the chosen rule |
|---|---|---|
| **Stationary block bootstrap** (Politis and Romano 1994), 5,000 paths, 21-day mean block | How lucky was this path? | Sharpe 0.02, 90% range −0.29 to 0.39 (first run 0.37, 0.02 to 0.74) |
| **Random-pair null**: the full walk-forward re-run 50 times with each month's pairs drawn at random from the same candidates, with the same count, rules and costs | Does selection beat chance? | **p = 0.43** (2012–26), **0.51** (2020+); first run 0.15 and 0.62 with 12 runs. No detectable skill |
| **Synthetic markets** with planted cointegrated pairs (24 per cell) | Can the method see an edge when one exists? | Finds 94% of strong pairs (Sharpe 1.3) and 53% of decaying ones. Picks 0.03 false pairs a month when there is no edge. Finds only **8%** of weak pairs (half-life about 14 sessions) |
| **Soft parameter test**: each of 10 settings moved ±20% on its own | Is there a result to protect? | **No.** Sharpe from −0.23 (10-month window) to 0.22; the base (0.02) is near the bottom. First run: a spike, 0.37 at the base |

![Bootstrap, random-pair null and synthetic markets](results/montecarlo/montecarlo.png)

The synthetic test matters for interpreting the null result. The pipeline has power against fast-reverting
relationships and good control of false positives. But it is close to blind to slow ones: a spread that halves
in about three weeks does not pass the tests on 12 months of daily data. So on real data, "no edge found"
means no *fast-reverting* edge.

## 6. A lead: the S&P 1500 search

Adding mid and small caps more than doubles the search, to about 440 candidate pairs a month. The liquidity
floor drops to $10M a day, and spreads scale with liquidity up to 5 times the large-cap spread.

The raw-p rule made **+6.1% over 2012–26** (Sharpe 0.21; first run +10.1%, 0.34). It was positive in both
periods: 0.19 in development and 0.23 in the holdout, over 1,526 round trips.

| Check | Result |
|---|---|
| Bootstrap 90% Sharpe range | −0.19 to 0.57 (first run −0.02 to 0.69) |
| Random-pair null (30 runs) | p = 0.10 for 2012–19, 0.23 for 2020+, 0.10 overall (first run 0.03, 0.23, 0.13) |
| Soft parameter test | 8 of 10 settings hold. Sharpe stays between 0.04 and 0.28, never negative. A plateau, not a spike |
| Profit by leg type | Two mid/small caps: **+$94k**. One mid/small cap: −$5k. Two S&P 500 stocks: **−$32k** (first run +$95k, +$11k, −$8k) |

This is a better-behaved result than the chosen rule, but it is **not adopted**, for three reasons:

- It was not the rule chosen in advance.
- Its bootstrap range includes zero.
- Its profit sits entirely in the part of the data that is not point-in-time. Mid- and small-cap index history
  is built from today's members, so every one of those companies survived to 2026, and pairs of survivors are
  more likely to have stayed together.

## 7. Version 2: choosing the thresholds by cross-validation

Version 1 fixed the trading thresholds (entry ±2.0, exit ±0.5, stop ±4.0) in advance. A natural objection is
that the null result is about those numbers rather than about the pairs. Version 2 tests that, with a design
written down and committed before any run (`docs/preregistration_v2.md`).

**Design.**

- Each month, the thresholds are chosen from a grid of 27 settings (entry 1.5 / 2.0 / 2.5, exit 0 / 0.5 /
  1.0, stop 3 / 4 / 5) by **5-fold blocked cross-validation inside the training window**. Folds are
  contiguous blocks; training days within 21 sessions of the validation block are dropped on both sides
  (purging and embargo, López de Prado 2018). Hedge ratio, intercept, residual variance and half-life are fitted on the
  training folds only, and each setting is scored by the Sharpe ratio of the validation block after costs,
  pooled across the 100–350 candidate pairs that reach the cointegration test that month.
- **Default unless clearly better:** the v1 setting is kept unless the best setting beats it by more than one
  standard error of the five paired fold differences.
- To make five one-quarter folds possible, the window grows from 12 to 15 months. An **ablation** run with the
  15-month window and the v1 thresholds separates the effect of the window from the effect of the tuning.

**Results (2012–2026, same engine, costs and fills as v1).**

| | v2: 15 months, CV thresholds | Ablation: 15 months, v1 thresholds | v1: 12 months, v1 thresholds |
|---|---:|---:|---:|
| Sharpe 2012–2026 (first run) | **−0.07** (0.12) | 0.19 (0.14) | 0.02 (0.37) |
| Sharpe 2012–2019 | 0.46 (0.50) | 0.56 (0.47) | 0.04 (0.68) |
| Sharpe 2020+ (seen in v1) | −0.39 (−0.11) | −0.04 (−0.04) | −0.00 (−0.00) |
| Total return | −0.21% | +0.48% | +0.06% |
| Round trips | 53 | 54 | 40 |

Re-run after the code review; first-run values in parentheses (`docs/results_v2.md`).

![v2 thresholds chosen each month and the random-pair null](results/v2/choices_and_null.png)

- **None of the three pre-registered criteria was met:** Sharpe above 0.5 (−0.07; first run 0.12); a bootstrap
  90% interval above zero ([−0.38, 0.34]; first run [−0.21, 0.50]); a random-pair null p-value of at most 0.05
  (p = 0.81 over 30 runs; first run 0.55).
- The cross-validation overruled the default in 135 of 180 months, most often by exiting at the mean (z = 0,
  111 months). Those choices won inside each window, but they did not improve the next month's trades. The
  few pairs actually selected (0–7 a month) are a small, unusual subset of the pool that was scored, and
  in-window spreads revert by construction, which favours holding to the mean. Neither explanation was tested.
- In the first run the longer window cost more than tuning changed (0.37 to 0.14 with the same thresholds). On
  the fixed code the 15-month window with default thresholds does slightly better than v1 (0.19 against 0.02),
  and tuning made it worse (−0.07). All of these differences are well inside the noise of the random-pair null.

So the null result is not an artefact of the thresholds. The 2020+ part of the v2 run is not a fresh test,
since v1's holdout had been seen.

## 8. Limitations

- **Survivorship bias in mid/small-cap data.** Membership is not point-in-time; S&P 500 membership is.
- **Free vendor data.** Yahoo adjusted prices have no delisted symbols, and their corporate-action history
  needs repair.
- **Daily bars only.** The average trade lasts about 2 sessions, so much of the reversion happens between bars
  the strategy never sees.
- **Small trade counts.** The chosen rule made 40 trades in 15 years, too few for a precise Sharpe estimate.
- **Limited Monte Carlo runs.** The random-pair tests used 30–50 runs per rule (the smallest possible p-value
  is 1/51), so the p-values are coarse.
- **Linear cost model.** Market impact is assumed to be linear and small. That holds at the strategy's gross
  exposure (well under 1% of daily volume), not at larger size.

## 9. What would change the conclusion

1. **Survivorship-free mid/small-cap history** (Norgate Data or CRSP), re-running the S&P 1500 tests unchanged.
   This either confirms the lead or shows how much survivorship bias inflates such results. Both outcomes are
   worth reporting.
2. **Intraday bars**, which give more observations per window. That raises power against the slow reversion
   that daily data cannot detect.
3. **Live paper trading** on Interactive Brokers, comparing realised fills and costs with the backtest's
   assumptions.

## Reproducing

```
pip install -e ".[dev]"
statarb universe history --index sp500 sp400 sp600   # index membership
statarb run                                # download, clean, validate
python scripts/walk_forward_study.py       # Section 4
python scripts/monte_carlo_study.py        # Section 5: bootstrap, null, synthetic
python scripts/sensitivity_study.py        # Section 5: soft parameter test
python scripts/universe_study.py           # Section 6
python scripts/v2_study.py                 # Section 7 (pre-registered v2)
```

About 100 automated tests run on every push (GitHub Actions). Every design decision is logged with its
rationale in [docs/methodology.md](methodology.md).

## References

- Ankerst, M., Breunig, M., Kriegel, H.-P., Sander, J. (1999). OPTICS: ordering points to identify the clustering structure. *ACM SIGMOD*.
- Benjamini, Y., Hochberg, Y. (1995). Controlling the false discovery rate. *Journal of the Royal Statistical Society B*, 57(1).
- Do, B., Faff, R. (2010). Does simple pairs trading still work? *Financial Analysts Journal*, 66(4).
- Engle, R., Granger, C. (1987). Co-integration and error correction. *Econometrica*, 55(2).
- Gatev, E., Goetzmann, W., Rouwenhorst, K. G. (2006). Pairs trading: performance of a relative-value arbitrage rule. *Review of Financial Studies*, 19(3).
- Johansen, S. (1991). Estimation and hypothesis testing of cointegration vectors. *Econometrica*, 59(6).
- López de Prado, M. (2018). *Advances in Financial Machine Learning*. Wiley.
- Krauss, C. (2017). Statistical arbitrage pairs trading strategies: review and outlook. *Journal of Economic Surveys*, 31(2).
- Politis, D., Romano, J. (1994). The stationary bootstrap. *Journal of the American Statistical Association*, 89(428).
