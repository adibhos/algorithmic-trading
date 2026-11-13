# Methodology and decision log

This file records **what** the system does at each stage, **why** that method was chosen,
what was **rejected**, and any **evidence** gathered. Each decision has an ID (`D-xx`).
The config (`config/pipeline.yaml`) and the code docstrings refer to these IDs.

Status: ✅ implemented · 🔁 revised after evidence · 🕓 planned

---

## Overview: two checks per stage

Pair selection is a funnel. Each stage applies a **primary** check, then an independent
**confirmation** that catches what the primary misses. A pair must pass both to move on.

| Stage | Question | Primary | Confirmation | Why both | Module |
|---|---|---|---|---|---|
| 1 Tradability | Can we trade it cheaply, and test it? | Point-in-time rules: price ≥ $10, median dollar volume ≥ $50M, history, index membership | ≥ 95% genuine prices and no hole > 5 sessions in the formation window (D-22) | Liquidity is enforced by hard thresholds; the confirmation makes sure the statistics in stages 2–4 run on real prices, not fills | `data/panel.py`, `analysis/formation.py` |
| 2 Grouping | Which names *should* move together? | GICS sector (economic) | OPTICS on market-removed correlation (statistical) | Economics avoids spurious pairs; statistics finds who actually co-moves | `analysis/clustering.py` |
| 3 Cointegration | Is the price spread stationary? | Engle-Granger in both orders, with FDR control | Johansen trace test | EG is asymmetric and single-equation; Johansen is symmetric, maximum likelihood | `analysis/cointegration.py` |
| 4 Reversion quality | Does it revert fast and reliably? | Half-life (AR(1)/OU) in range | Hurst exponent < 0.45 | Half-life measures speed at one horizon; Hurst checks reversion across horizons | `analysis/mean_reversion.py` |
| 5 Economics | Does it pay after costs? | Expected gross profit ÷ round-trip cost ≥ 2.5 | (single check) | A pair can be statistically real but untradeable after costs | `trading/costs.py` |
| Selection | Is the book diversified? | Rank by cost coverage | Caps: per sector, per symbol | Avoid ten bets on one sector | `analysis/formation.py` |

Daily monitoring runs on the selected pairs:

| Task | Method | Module |
|---|---|---|
| Hedge ratio | Kalman filter on log prices, updated every session | `trading/kalman.py` |
| Signal | Kalman forecast-error z-score, with entry/exit hysteresis | `trading/signals.py` |
| Breakdown | z stop, time stop, large-move block, cooldown | `trading/signals.py` |
| Re-hedge | Only when the Kalman beta drifts outside a band | `trading/signals.py` |
| Risk | Inverse-volatility sizing, historical VaR and Expected Shortfall, stress replay | `risk/var.py` |

---

## Operations

### D-01 Cadence: three loops at different speeds ✅
- **Decision.**
  - *Daily* after the close: ingest data, update the Kalman filters, compute z-scores, generate signals, run risk checks.
  - *Monthly*: re-form pairs.
  - *Monthly or quarterly*: re-run the walk-forward backtest and compare live results with it.
- **Why.** Re-testing cointegration every day makes pairs flip in and out of the list around the p = 0.05 cutoff, and multiplies false discoveries. The daily job only *monitors*. It never re-selects.
- **Rejected.** Daily or weekly re-formation (churn, and costs from closing pairs that have left the list).

### D-18 Data access: research from a local store, not live APIs ✅
- **Decision.**
  - The API is called once per **symbol** per day (incremental) and stored as Parquet.
  - All pair statistics and backtests read the local store.
  - Yahoo is used for research history. IBKR is used for execution and for cross-checking recent prices.
- **Why.**
  - Pairs are computed locally, so there are no per-pair API calls and no rate-limit problem (about 650 requests a day).
  - Backtests must be reproducible and fast (thousands of re-runs), and vendors revise history.
- **Change.** The IBKR rate limiter was raised from 50 to 300 requests per 10 minutes. IBKR's hard limit applies to bars of 30 seconds or less; daily bars are only soft-throttled. Lower the setting if TWS reports error 162.

### D-22 Missing data: statistics never see filled prices; exclusion is point-in-time ✅
- **Decision.**
  - Short gaps (≤ 3 sessions) are still forward-filled, but only so positions can be marked to market. Returns, correlations, cointegration, half-life, Hurst and volatility use genuine prices only: a return exists only between two consecutive genuine prices.
  - A stock is excluded **per formation window** if < 95% of its prices are genuine or it has any hole longer than 5 sessions; and per day by the 63-session eligibility rule (D-02).
  - Whole-history coverage is a warning, not an exclusion.
- **Why.**
  - A filled day adds a fake 0% return (understating volatility), and the day after adds a multi-day return (overstating it). Masking both removes the bias in either direction.
  - Excluding a stock from all dates because of bad data in some period uses future information. AMCR (placeholder prices before its 2019 listing) was excluded from every month under the old rule.
  - A long hole inside the window makes the AR/ADF regressions treat days a week apart as consecutive.
- **Evidence.** Yahoo data for these large caps is clean: 8 filled sessions across 152 symbols × 16 years, no gaps longer than 3 sessions. The rule matters more for other sources and smaller names.

### D-23 Post-clean validation with a repair ladder and quarantine ✅
- **Decision.** Every cleaned symbol is re-checked against ten rules (V01–V10). Cleaner bugs and unexpected errors quarantine the symbol. Vendor problems with an exact fix (unadjusted split, broken dividend adjustment) are repaired on a copy of the raw data, re-cleaned and re-validated once; anything still failing is quarantined. Panels never load quarantined symbols, or symbols whose raw data is newer than their clean data.
- **Why.** The cleaner and the checker are separate code, so a bug in one is caught by the other. A failing symbol never stops a 650-symbol run, and never enters research unnoticed.
- **Rejected: a more aggressive outlier pass.** Tested on stored data: it marked 67 real moves (e.g. 2020-03-18, 2025-04-09) as errors. Repairs are limited to values that other vendor fields pin down exactly.
- **Fixed along the way.** The split check now allows the stock's own move on the split day (up to ±15%); AAPL rose 3.4% on its 2020-08-31 split, which the old 2% tolerance missed. Unconfirmed split-like jumps (all 7 in the stored data were real ±50% earnings moves) now stay flagged as large moves.
- **Details and verification:** [data_pipeline.md](data_pipeline.md#validation-and-repair-ladder).

---

## Formation (monthly)

### D-02 Point-in-time eligibility ✅
- **Decision.** A name is eligible on day *t* only if, at the close of *t−1*:
  - it was an index member;
  - it had at least 252 genuine observations;
  - its price was at least **$10**;
  - its median dollar volume over the last 63 sessions was at least **$50M**;
  - at least 95% of its recent prices were genuine.
- **Why.** Removes survivorship bias and look-ahead bias. A test (`test_eligibility_has_no_lookahead`) enforces it.
- **Revision (Nov 2026) 🔁.** Thresholds raised from $5 / $20M to $10 / $50M, replacing the Amihud check (D-03). Hard thresholds are simpler to explain than a price-impact model, and for S&P 500 / Nasdaq-100 names they remove the same thin tail. On the stored 2024-06-28 sample, 148 of 151 names still pass.

### D-03 Liquidity: hard thresholds only, no spread or price-impact model 🔁
- **Decision.** Stage 1 has no liquidity model. Liquidity is enforced by the D-02 thresholds; the stage 1 confirmation is only that ≥ 95% of the formation window holds genuine prices. The cost model uses an **assumed spread** (`assumed_spread_bps`, 3 bps) until live IBKR quotes replace it (Q-6).
- **History.**
  1. *Original plan:* estimate bid-ask spreads from daily high/low/close (Abdi-Ranaldo, Corwin-Schultz), cap at 15 bps. Rejected on evidence (Nov 2026, 151 S&P 500 names, 1-year window):

     | Spearman correlation | Abdi-Ranaldo | Corwin-Schultz |
     |---|---|---|
     | with log dollar volume | 0.04 | 0.08 |
     | with return volatility | 0.16 | 0.88 |
     | with each other | 0.18 | 0.18 |

     Median estimates were 35 to 61 bps against true large-cap spreads of about 1 to 5 bps; the filter was close to random.
  2. *Interim:* Amihud price impact ≤ 5 bps per $1M traded. Removed (Nov 2026): it never excluded a name in this universe (151 of 151 passed), and a ratio of |return| to dollar volume is harder to explain than a dollar-volume floor. Raising the floor to $50M (D-02) does the job directly.
- **Removed code.** `analysis/liquidity.py` (both estimators and Amihud) was deleted; this entry keeps the evidence.

### D-04 No PCA; remove the market factor explicitly ✅
- **Decision.** Cluster on residual returns, rᵢ − βᵢ·r_SPY, with β estimated in the formation window.
- **Why.** Principal components are hard to interpret and monitor. What PCA actually contributes to clustering is removing the market factor; without that, every stock looks correlated, especially in a sell-off. Doing it explicitly keeps every number explainable.
- **Note.** Hedge ratios never came from PCA, even in the PCA-based literature (Sarmento & Horta, 2020). They always come from regressing the two legs on each other, which is interpretable.

### D-05 Grouping: GICS sector, then OPTICS within each sector ✅
- **Decision.**
  - Group names by GICS sector.
  - Within each sector, run OPTICS on correlation distance d = √(2(1−ρ)) of residual returns.
  - Use `min_samples = 2`, `xi = 0.05`, `max_eps = ∞`.
  - Candidates are the pairs within each cluster.
- **Why.**
  - OPTICS needs numeric distances, so it can't cluster on categorical sector labels directly. The sector is the economic prior, and OPTICS finds the names inside it that actually co-move.
  - OPTICS chooses the number of clusters itself and labels outliers as noise, so unrelated names are never forced into a pair.
  - `min_samples = 2` lets natural duos (KO/PEP) form a cluster.
- **`max_eps = ∞`.** Correlation distance is bounded in [0, 2] and formation runs monthly on at most a few dozen names per sector, so a radius cap would only save time, and it can cut clusters off. Left uncapped.
- **`min_samples` evidence (Nov 2026, ~150 names A–D, sector grouping, 1-year windows).** Raising `min_samples` produces *fewer, larger* clusters, so the number of candidate pairs goes **up**, not down. (In scikit-learn, `min_samples` is also the minimum cluster size, and the pair count grows with the square of cluster size.)

  | `min_samples` | 2019-12-31 pairs | 2022-06-30 pairs | 2024-06-28 pairs | Largest cluster (2024) |
  |---|---|---|---|---|
  | 2 | 103 | 207 | 313 | 19 |
  | 3 | 187 | 209 | 410 | 19 |
  | 5 | 502 | 725 | 841 | 22 |
  | 7 | 693 | 879 | 1,182 | 27 |
  | 10 | 781 | 1,046 | 1,089 | 27 |
  | *all within-sector pairs* | *884* | *1,137* | *1,194* | |

  At `min_samples = 7`, OPTICS keeps 99% of the within-sector pairs in 2024: it barely filters. Sector grouping alone already cuts the full universe (518 names, 133,903 pairs) to 15,148 pairs (11%); OPTICS with `min_samples = 2` cuts that by a further ~70%. Kept at 2.
- **Open.** A cap on cluster size (or on neighbours tested per name) would bound the pairs from one large cluster; grouping by the 25 GICS industry groups instead of 11 sectors is the other lever (Q-7).
- **Detail.** Nasdaq-100 constituents come with ICB industries, which are mapped to the nearest GICS sector (`universe.ICB_TO_GICS`), so the two indices share one grouping.
- **Rejected.** Testing all ~125k pairs: too many false positives and a weaker economic story.

### D-06 Engle-Granger in both orders ✅
- **Decision.** Test y on x and x on y. Report the **worse** (maximum) p-value. Take the hedge ratio from the order with the better p-value.
- **Why.** EG's result depends on which leg is the dependent variable. Requiring both orders to pass removes that arbitrary choice.

### D-07 No separate "ADF on the residuals" ✅
- **Decision.** Dropped as a confirmation step.
- **Why.** Engle-Granger *is* an ADF test on the regression residuals, but with MacKinnon critical values that account for β having been estimated. A plain ADF on the same residuals is the same test with critical values that are too lenient, so it confirms nothing.
- **Replaced by.** Johansen (D-09).

### D-08 False-discovery-rate control (Benjamini-Hochberg) ✅
- **Decision.** Apply BH across all EG p-values in a formation run, with FDR = 5%.
- **Why.** Testing hundreds of pairs at 5% produces about 5% false positives by chance alone. BH bounds the expected share of false discoveries among the pairs selected.
- **Evidence (Nov 2026, 150 names A–D, 1-year windows):**

  | Formation date | Candidate pairs | Raw p < 0.05 | Smallest p | Pass FDR |
  |---|---|---|---|---|
  | 2019-12-31 | 117 | 4 (3.4%) | 0.0047 | 0 |
  | 2022-06-30 | 141 | 7 (5.0%) | 0.0052 | 0 |
  | 2024-06-28 | 313 | 11 (3.5%) | 0.0074 | 0 |
  | 2026-11-11 | 122 | 3 (2.5%) | 0.0319 | 0 |

  The raw pass rate is about what chance alone predicts. Without FDR control, every one of those runs would have selected only pairs that are statistically indistinguishable from false positives. This is the bias the correction exists to prevent.
- **Open.** See Q-1. **Do not** loosen thresholds until pairs pass: that is data snooping. Changes must be justified by walk-forward results.

### D-09 Johansen confirmation ✅
- **Decision.** Johansen trace test, rank ≥ 1, constant term, 1 lag, 95% confidence.
- **Why.** Symmetric in the two legs, estimated by maximum likelihood: a methodologically independent check of the same hypothesis.

### D-10 Mean-reversion quality: half-life primary, Hurst confirmation ✅
- **Decision.** Half-life from s_t = c + φ·s_{t−1} must be in [2, 30] sessions, and the Hurst exponent must be < 0.45.
- **Why.**
  - Half-life is directly usable: it sets the time stop (D-14) and the expected holding period in the cost model (D-11).
  - Below 2 sessions, daily bars can't capture the reversion. Above 30, capital and borrow costs are tied up too long.
  - Hurst is noisy on one year of data, so it is only a loose filter.

### D-11 Cost-coverage gate and selection ✅
- **Decision.**
  - Expected gross profit = notional × σ_spread × (entry_z − exit_z). It must be at least 2.5 × the round-trip cost.
  - Round-trip cost = 4 orders + spread + slippage + borrow over the expected holding period.
  - Expected holding = half-life × log₂(entry_z ÷ exit_z), the average Ornstein-Uhlenbeck decay time.
  - Select up to 20 pairs: at most 4 per sector, each symbol in at most 1 pair.
- **Why.** Most turnover-driven losses come from pairs whose spread moves are too small to pay their own costs. Removing them at selection is cheaper than filtering their trades later.

---

## Daily monitoring and trading

### D-12 Kalman-filter hedge ratio ✅
- **Decision.**
  - State [β, α] follows a random walk with transition covariance δ/(1−δ)·I. Defaults: δ = 1e-5, observation variance 1e-3.
  - The filter runs on **log** prices, so β is approximately the dollar hedge ratio.
  - z = forecast error ÷ forecast standard deviation, using information up to *t−1* only.
- **Why.** Relationships drift. A static OLS β goes stale between monthly formations.
- **Risk.** A large δ lets β chase prices, which produces fake stationarity. Tune δ **only** inside walk-forward training windows.

### D-13 Separate estimation from rebalancing ✅
- **Decision.** Update the filter every day, but re-hedge only when |β_kalman − β_held| ÷ |β_held| > 15%.
- **Why.** Small daily changes in β would otherwise each trigger a trade. With IBKR's per-order minimum, small re-hedges are the most expensive trades per dollar.

### D-14 Trade rules that limit turnover ✅

| Control | Default | What it prevents |
|---|---|---|
| Entry / exit hysteresis | enter at \|z\| ≥ 2, exit at \|z\| ≤ 0.5 | Flip-flopping around a single threshold |
| Divergence stop | \|z\| ≥ 4 | Holding a broken relationship |
| Time stop | 3 × half-life | Waiting on reversion that isn't coming, while paying borrow |
| Cooldown | 5 sessions after a stop | Re-entering straight into the same blow-up |
| Breakdown block | 5 sessions after a large-move flag on either leg | Trading through earnings or M&A news |
| Execution | signal at close *t*, trade at *t+1* | Look-ahead and same-bar fills |

### D-15 IBKR cost model ✅
- **Decision.** Tiered plan by default:
  - $0.0035 per share, $0.35 minimum, capped at 1% of trade value.
  - Plus exchange and clearing fees per share.
  - Plus FINRA TAF and the SEC fee on sells.
  - Plus half the spread and 2 bps of slippage per side.
  - Plus a borrow fee (0.25% a year by default) on the short leg.
  - All rates are in `CostConfig`.
- **Why.** Costs are what decide whether this strategy works. The per-order minimum makes cost non-linear in trade size, so it has to be modelled explicitly.
- **To do.** Verify rates against IBKR's current schedule. Load per-name borrow rates from IBKR's short-stock availability data, because hard-to-borrow names can cost far more than 0.25%.

### D-16 Position sizing: inverse volatility ✅
- **Decision.** Notional per pair = capital × 0.2% ÷ σ(daily spread return).
- **Why.** Each pair contributes similar risk. Otherwise one volatile pair dominates the P&L.

### D-17 Risk: VaR, Expected Shortfall and stress tests ✅
- **Decision.**
  - Measure historical-simulation VaR and Expected Shortfall at 99% over 500 days.
  - Limit portfolio VaR to 2% of capital and gross leverage to 2×.
  - Replay known stress windows: the 2007 quant quake, 2010, 2011, 2020 (crash and momentum reversal) and 2022.
- **Why.**
  - VaR is a **limit**, not a turnover control. Turnover is controlled by D-11, D-13 and D-14.
  - Expected Shortfall measures how bad the tail is, not just where it starts.
  - The defining pairs-trading risk is a spread that never reverts, and that rarely appears in history-based VaR. Stress replay covers it.
- **Note.** The 2007 window needs data from before 2010 (`start` in the config).

---

## Backtesting and tuning

### D-19 Three kinds of parameters 🕓
| Kind | Examples | How it is set |
|---|---|---|
| **Estimated** every period from data | Kalman β and α, clusters, EG β, half-life | Re-estimated automatically; never "tuned" |
| **Structural**, fixed by economics or policy | Price/volume floors, cost rates, FDR level, concentration caps | Chosen once with a written reason (this log); not optimised |
| **Tunable** hyperparameters | Formation lookback, entry/exit/stop z, Kalman δ, rebalance band | Walk-forward search (D-20), ≤ 5 at a time |

- **Why.** Every tuned knob is another trial that inflates the best backtest by luck. Keeping the tuned set small is the main defence against overfitting.

### D-20 Tuning protocol: walk-forward on a development period, untouched holdout 🕓
1. **Split time once.** Development period (e.g. 2014–2022) for all research; holdout (e.g. 2023–2026) run **once**, at the end, with frozen parameters.
2. **Walk-forward fold** = one formation date: form on the trailing 252 sessions, trade the next month out of sample, roll forward one month. A config's score is the P&L of all its out-of-sample months stitched together (~100 months in development).
3. **Search** a coarse grid (tens of configs, not thousands). Pick a value in a **stable plateau** (neighbours perform similarly), not the single best cell; publish sensitivity tables.
4. **Cross-validation without leakage.** Random k-fold is invalid for time series. Use combinatorial purged CV over the out-of-sample monthly blocks, with an embargo of at least the maximum holding period, to get a *distribution* of Sharpe per config and the probability of backtest overfitting (PBO).
5. **Correct for the number of trials.** Report the deflated Sharpe ratio for the number of configs tried.
6. **Live.** Parameters are frozen. Re-run steps 2–5 about once a year on the extended data; change a parameter only if the new value beats the incumbent by more than the noise.
- **Why not re-tune every month.** One month of returns cannot distinguish parameter sets; monthly re-optimisation fits noise. What changes monthly is the *pair list*; what changes daily is the *hedge ratio*.

### D-21 Backtest and live run the same code 🕓
- **Decision.** The backtester calls `run_formation`, `kalman_hedge`, `generate_signals` and the cost and risk functions exactly as the live loop does; only the clock and the order sink differ (simulated fills vs IBKR).
- **Why.** Logic written twice drifts apart, and then the backtest no longer describes what is traded.

---

## Open questions (to settle in walk-forward)

| ID | Question | How to decide |
|---|---|---|
| Q-1 | Formation window: 252 sessions vs 504+ (more statistical power vs staler relationships) | Out-of-sample Sharpe and pair survival rate by window length |
| Q-2 | FDR 5% vs 10%; both-order EG vs better-order EG | Out-of-sample hit rate of selected pairs; not in-sample counts |
| Q-3 | Entry/exit z, δ, rebalance band | Nested walk-forward; report sensitivity tables, not just the best value |
| Q-4 | Kalman forecast-error z vs rolling z-score of the spread | Same walk-forward comparison |
| Q-5 | Survivorship: free data has no delisted names | Report the `empty` count from ingest; consider Norgate or CRSP |
| Q-6 | Live spread input | IBKR `reqMktData` snapshots at formation time replace `assumed_spread_bps` |
| Q-7 | Grouping granularity: 11 sectors vs 25 industry groups; cap on cluster size | Candidate count, FDR survivors and out-of-sample pair survival per option |
| Q-8 | Pair dropped at re-formation while a position is open: close at once, or run off with no new entries | Walk-forward P&L and turnover under both rules |
| Q-9 | Cross-source validation (Yahoo vs IBKR closes and splits) to catch errors one vendor can't reveal, e.g. a split neither applied nor recorded | Daily diff report once the IBKR source is tested |

## References
- Engle & Granger (1987); Johansen (1991); MacKinnon (2010), critical values.
- Benjamini & Hochberg (1995), *Controlling the False Discovery Rate*.
- Gatev, Goetzmann & Rouwenhorst (2006), *Pairs Trading*.
- Sarmento & Horta (2020), *Enhancing a Pairs Trading Strategy with Machine Learning*.
- Corwin & Schultz (2012); Abdi & Ranaldo (2017) (rejected, D-03).
- Bailey & López de Prado (2014), *The Deflated Sharpe Ratio*; Bailey, Borwein, López de Prado & Zhu (2017), *The Probability of Backtest Overfitting*.
- Chan (2013), *Algorithmic Trading*, chapter 3 (Kalman filter pairs).
- Khandani & Lo (2007), *What Happened to the Quant Funds in August 2007?*
- López de Prado (2018), *Advances in Financial Machine Learning* (purged cross-validation).
