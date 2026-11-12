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
| 1 Tradability | Can we trade it cheaply? | Point-in-time rules: price, dollar volume, history, index membership | Amihud price impact (bps per $1M traded) | Volume alone ignores how far price moves per dollar traded | `data/panel.py`, `analysis/liquidity.py` |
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

---

## Formation (monthly)

### D-02 Point-in-time eligibility ✅
- **Decision.** A name is eligible on day *t* only if, at the close of *t−1*:
  - it was an index member;
  - it had at least 252 genuine observations;
  - its price was at least $5;
  - its median dollar volume was at least $20M;
  - at least 95% of its recent prices were genuine.
- **Why.** Removes survivorship bias and look-ahead bias. A test (`test_eligibility_has_no_lookahead`) enforces it.

### D-03 Liquidity confirmation: Amihud, not OHLC spread estimators 🔁
- **Original plan.** Estimate the bid-ask spread from daily high/low/close (Abdi-Ranaldo, Corwin-Schultz) and require it to be ≤ 15 bps.
- **Evidence (Nov 2026, 151 S&P 500 names, 1-year window):**

  | Spearman correlation | Abdi-Ranaldo | Corwin-Schultz |
  |---|---|---|
  | with log dollar volume | 0.04 | 0.08 |
  | with return volatility | 0.16 | 0.88 |
  | with each other | 0.18 | 0.18 |

  The median estimates were 35 to 61 bps, and 25% of stocks came out at exactly 0. True large-cap spreads are about 1 to 5 bps. The estimators' noise is far larger than the quantity being measured, so the 15 bps filter was close to random.
- **Revised decision.**
  - Stage 1b uses the **Amihud ratio**: mean of |return| ÷ (dollar volume in $M), in bps per $1M traded. It measures price impact, the cost component that scales with trade size. Cap: 5 bps per $1M.
  - The cost model uses an **assumed spread** (3 bps), to be replaced by live IBKR quote snapshots at formation time when trading.
- **Kept.** The two estimators remain in `liquidity.py`, documented, because they work for small caps.

### D-04 No PCA; remove the market factor explicitly ✅
- **Decision.** Cluster on residual returns, rᵢ − βᵢ·r_SPY, with β estimated in the formation window.
- **Why.** Principal components are hard to interpret and monitor. What PCA actually contributes to clustering is removing the market factor; without that, every stock looks correlated, especially in a sell-off. Doing it explicitly keeps every number explainable.
- **Note.** Hedge ratios never came from PCA, even in the PCA-based literature (Sarmento & Horta, 2020). They always come from regressing the two legs on each other, which is interpretable.

### D-05 Grouping: GICS sector, then OPTICS within each sector ✅
- **Decision.**
  - Group names by GICS sector.
  - Within each sector, run OPTICS on correlation distance d = √(2(1−ρ)) of residual returns.
  - Use `min_samples = 2` and `xi = 0.05`.
  - Candidates are the pairs within each cluster.
- **Why.**
  - OPTICS needs numeric distances, so it can't cluster on categorical sector labels directly. The sector is the economic prior, and OPTICS finds the names inside it that actually co-move.
  - OPTICS chooses the number of clusters itself and labels outliers as noise, so unrelated names are never forced into a pair.
  - `min_samples = 2` lets natural duos (KO/PEP) form a cluster.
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

## Open questions (to settle in walk-forward)

| ID | Question | How to decide |
|---|---|---|
| Q-1 | Formation window: 252 sessions vs 504+ (more statistical power vs staler relationships) | Out-of-sample Sharpe and pair survival rate by window length |
| Q-2 | FDR 5% vs 10%; both-order EG vs better-order EG | Out-of-sample hit rate of selected pairs; not in-sample counts |
| Q-3 | Entry/exit z, δ, rebalance band | Nested walk-forward; report sensitivity tables, not just the best value |
| Q-4 | Kalman forecast-error z vs rolling z-score of the spread | Same walk-forward comparison |
| Q-5 | Survivorship: free data has no delisted names | Report the `empty` count from ingest; consider Norgate or CRSP |
| Q-6 | Live spread input | IBKR `reqMktData` snapshots at formation time replace `assumed_spread_bps` |

## References
- Engle & Granger (1987); Johansen (1991); MacKinnon (2010), critical values.
- Benjamini & Hochberg (1995), *Controlling the False Discovery Rate*.
- Gatev, Goetzmann & Rouwenhorst (2006), *Pairs Trading*.
- Sarmento & Horta (2020), *Enhancing a Pairs Trading Strategy with Machine Learning*.
- Amihud (2002); Corwin & Schultz (2012); Abdi & Ranaldo (2017).
- Chan (2013), *Algorithmic Trading*, chapter 3 (Kalman filter pairs).
- Khandani & Lo (2007), *What Happened to the Quant Funds in August 2007?*
- López de Prado (2018), *Advances in Financial Machine Learning* (purged cross-validation).
