# Pre-registration v2: pairs trading with thresholds cross-validated inside every window

Written and committed **before any v2 run on real data**. The v2 design was approved on 2026-12-04. Any later
change is logged at the bottom with its date and reason, and both versions are reported.

**What has already been seen.** v1 ([results.md](results.md), decision log D-30 to D-35 in
[methodology.md](methodology.md)) chose a variant on 2012–2019 and held out 2020 onward; the holdout,
Monte Carlo and sensitivity results have all been seen. v2 has no holdout: each month is traded with
thresholds chosen only on the trailing window, and 2012–2026 is reported as one out-of-sample stream. The 2020+
part of that stream is **not** a fresh test, and every v2 document says so.

## Question

Does choosing the trading thresholds by purged cross-validation inside each formation window, instead of using
the textbook defaults, turn the v1 S&P 500 pairs strategy into one with a reliable edge after costs?

## What stays as in v1

Universe (S&P 500 point-in-time membership, D-29), data pipeline and filters, the five-stage formation funnel
(sector + OPTICS candidates, Engle-Granger with Benjamini-Hochberg FDR 5%, Johansen 95%, half-life 2–30,
Hurst < 0.45, cost coverage ≥ 2.5), selection caps (20 pairs, 4 per group, 1 per symbol), Kalman hedge
(δ = 1e-5), z-score on the previous 63 errors, time stop 3 × half-life, cooldown 5 sessions, re-hedge band 15%,
volatility-targeted sizing, risk manager, next-open fills, IBKR costs, dividends and borrow, $1M capital.

## What changes

1. **Formation window: 315 sessions (15 months)** instead of 252. This deliberately lifts the 12-month cap of
   D-32 for v2 only, logged as decision **D-36** in methodology.md (D-34 and D-35 were already used). Pair
   *selection* still runs on the whole window, because the cointegration tests need a continuous series.
   Trading: month 16, rolling one month.
2. **Trading thresholds chosen each month by cross-validation** on that window:
   - Grid: entry z ∈ {1.5, 2.0, 2.5} × exit z ∈ {0, 0.5, 1.0} × stop z ∈ {3, 4, 5} (27 settings).
     **Default 2.0 / 0.5 / 4.**
   - **Candidate pool:** every pair of the month that reaches the Engle-Granger stage (stage 3a, all pairs
     with a test statistic, typically 100–350), not only the 0–2 selected, so each fold has enough trades.
   - **Folds:** the 315 sessions are cut into 5 contiguous blocks of 63. Never shuffled. For each block, the
     other sessions are training, minus every session within **21 sessions** of the block on either side
     (purge and embargo).
   - **Fitted on training sessions only**, per pool pair: OLS hedge ratio and intercept of log prices
     (dependent leg as Engle-Granger chose it), the residual variance (Kalman measurement noise) and the
     half-life (for the time stop).
   - **Validation:** the Kalman filter starts from those training estimates at the start of the window and
     runs causally through the end of the validation block on genuine log prices; z is the forecast error over
     the standard deviation of the previous 63 errors. On the validation block each pool pair is traded with
     the setting's entry / exit / stop rules, the time stop and the cooldown, starting flat and forced flat on
     the block's last session. Position decided at the close of t earns the log-spread change from t to t+1
     with the hedge ratio fixed at entry. Each pair trades $10,000 per leg (the formation cost test's
     reference notional) and pays the formation cost model's round-trip cost per trade.
   - **Score:** annualised Sharpe of the pool's daily P&L (sum over pairs / (pool size × $20,000)).
   - **Default-unless-clearly-better:** keep 2.0 / 0.5 / 4 unless the setting with the highest mean CV score
     beats it by more than one standard error of the five paired fold differences (sd / √5). Equal fold weights.
   - The chosen setting applies to every pair the strategy holds or enters from the next session until the
     next formation.
3. Nothing else is tuned.

## Test period and runs

Walk-forward 2012-01-03 to the last full month of data (as v1). Runs:
- **Primary:** v2 as above.
- **Reference:** v1's chosen variant (252 sessions, FDR 5%, default thresholds), already run; re-run through the
  same code version so differences are only the design.
- **Ablation:** 315-session window with default thresholds (no CV), to separate the effect of the window from
  the effect of the tuning.

## Tests (all reported, whatever they show)

1. Sharpe, total return, CAGR, max drawdown, market beta, trades, hit rate, costs, for 2012–2026, plus
   2012–2019 and 2020+ (the latter labelled as already seen).
2. **Threshold choices over time:** how often each setting was chosen, how often the default was overruled, the
   mean CV score of the default and the winner by month.
3. **Block bootstrap** of daily returns (5,000 paths, 21-day mean block): Sharpe 90% interval.
4. **Random-pair null** as in v1 (random related pairs from the same candidates, traded with the same monthly
   chosen thresholds): **30 runs**. p = (1 + #null Sharpe ≥ real) / (1 + 30).
5. v1 vs ablation vs v2 table.

## What counts as success

All three must hold for the primary run, 2012–2026:
- Sharpe above 0.5 after costs;
- bootstrap 90% Sharpe interval above 0;
- random-pair null p ≤ 0.05.

Anything less is reported as "no reliable edge", with the partial evidence.

## Not checked by this design

Pair selection sees the whole window, validation blocks included, so the pool is chosen with knowledge of the
validation data; only the thresholds are cross-validated. The CV simulation is simplified (no risk manager,
fixed notional, close-to-close P&L, no re-hedging, borrow and dividends ignored); the traded month runs through
the full engine. Survivorship bias is reduced but not removed (D-29). Formation-stage settings are v1's and are
not tuned.

## Change log

- 2026-12-04: initial version.
- 2026-12-05, after the v2 results were reported (code review, plan task 13): two bugs fixed and the whole
  v2 study re-run unchanged otherwise. (1) Pairs strategy: on a formation day a new pair's Kalman filter was
  warmed up on a window that included that day's prices, and `on_bar` then fed the same prices again (commit
  b7fe6c2). (2) quantcore v0.4.1: the daily-loss and per-pair loss limits were fractions of starting capital
  instead of equity. Results before and after are both in `docs/results_v2.md`; the verdict is unchanged
  (no criterion met). quantcore's large-move flag fix in the same release only takes effect when the data is
  re-cleaned; the stored data was not (219 of 5.58 million symbol-days would change flag).
