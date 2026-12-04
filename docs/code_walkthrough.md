# Code walkthrough (plain English)

A guided tour of the pairs system. Since v0.2 the strategy-independent half (data, strategy contract,
risk, engine, performance and bootstrap tools) lives in the shared
[quant-core](https://github.com/adibhos/quant-core) package: the sections below on `data/`, `risk/`,
`strategies/base.py` and `engine/` describe `quantcore.<folder>`, and everything pairs-specific
(formation, Kalman, signals, studies) is still `statarb`. Two settings moved with the split:
the spread model is now under `costs:` and `group_by` under `backtest:`. No code is reproduced here; each section says what a
file is for, what its classes hold, and what each function does and why. Read it top to bottom once and
you should be able to open any file and recognise what you are looking at.

The legacy SPY options / regime bot in the repository root (`main.py`, `regime_engine.py`,
`strategies/`, `backtest/`, ...) is not covered: none of it is used by `statarb`.

---

## 0. The big picture in one paragraph

Every day the system downloads end-of-day prices for S&P 500 and Nasdaq-100 stocks, stores exactly what
the vendor sent, cleans it, checks that the cleaning worked, and builds a dates × symbols table of
prices plus a "was this stock tradable that day?" mask. Once a month a five-stage funnel picks
pairs of stocks that move together (same sector, similar residual returns, statistically
cointegrated, revert quickly enough, and profitable after IBKR costs). Every day the pairs strategy
updates a Kalman filter hedge ratio for each pair, turns the gap between the two stocks into a z-score,
and runs a small state machine that decides enter / hold / exit. It outputs **target holdings**, not orders.
A separate risk manager checks those targets against size, exposure, VaR, Expected Shortfall, stress and loss
limits, and a kill switch can halt or flatten the strategy. The engine turns approved targets into orders.
The same engine step will be used by both the backtester and live trading.

```
vendor ─► raw store ─► clean + validate (+ repair / quarantine) ─► clean store ─► PricePanel
                                                                                  │
universe snapshots ─► membership intervals ─► eligibility mask ───────────────────┘
                                                                                  ▼
             monthly: formation funnel ─► selected pairs ─► PairsStrategy (daily Kalman + signals)
                                                                                  ▼
                                    targets ─► RiskManager ─► orders ─► (backtest fills | IBKR)
```

Package layout:

| Folder | Package | Role |
|---|---|---|
| `config.py`, `cli.py` | both | core settings and commands; `statarb` adds the `formation` / `signals` sections and `form` |
| `data/` | quantcore | everything from the vendor to the research panel |
| `analysis/` | both | core: performance, bootstrap; statarb: clustering, cointegration, mean reversion, synthetic pairs |
| `strategies/` | both | core: the strategy contract (`base.py`); statarb: the pairs strategy |
| `risk/` | quantcore | limits, the kill switch, VaR / ES / stress |
| `engine/` | quantcore (+ statarb `study.py`) | costs, ledger, orders, the shared per-session step, backtester, study runner |

---

## 1. Configuration: `config.py`

All tunable numbers live in `config/pipeline.yaml`. This module turns that YAML into typed, read-only
Python objects. The idea: a research result is fully defined by *code version + config file + raw data*.

Every config class is a **frozen dataclass** (immutable after creation, with defaults and type hints).

| Class | What it controls | Key attributes |
|---|---|---|
| `CleaningConfig` | thresholds for the cleaner and validator | `max_ffill_sessions` (longest gap that may be filled, 3), `outlier_window` / `outlier_z` / `outlier_min_abs_return` (what counts as an extreme move), `reversal_fraction` (how much of a spike must reverse next day to be a bad tick), `stale_run_sessions`, `split_tolerance`, `split_max_move`, `min_coverage` (warning only), `adjustment_tolerance` |
| `FilterConfig` | point-in-time tradability | `min_price` ($10), `min_median_dollar_volume` ($50M), `liquidity_window` (63 sessions), `min_history_sessions` (252), `min_window_coverage` (95% real prices) |
| `IBKRConfig` | connection to TWS / IB Gateway for data | `host`, `port`, `client_id`, request pacing (`max_requests_per_window`, `window_seconds`), `request_timeout`, `volume_multiplier` |
| `BacktestConfig` | the walk-forward backtest | `start`, `end`, `capital`, `fill` (next open or next close), `max_fill_delay`, `benchmark`, `indices`, `out_dir` |
| `FormationConfig` | the monthly pair-selection funnel | `lookback_sessions`, stage 1 coverage/gap rules, `assumed_spread_bps`, `group_by` (sector), OPTICS settings, `fdr_alpha`, `multiple_testing` (`bh` or `none`, the no-control baseline), `johansen_confidence`, half-life and Hurst bounds, `min_cost_coverage`, `reference_notional`, concentration caps (`max_pairs`, `max_pairs_per_group`, `max_pairs_per_symbol`) |
| `SignalConfig` | daily trading rules | `kalman_delta`, `kalman_obs_var`, `zscore_window`, `entry_z` / `exit_z` / `stop_z`, `max_holding_half_lives`, `cooldown_sessions`, `rebalance_band`, `breakdown_lookback` |
| `CostConfig` | IBKR US-equity fee schedule | tiered vs fixed plan rates and minimums, 1% cap, exchange / clearing fees, FINRA TAF and SEC fees on sells, `slippage_bps`, `borrow_rate_annual` |
| `RiskConfig` | every risk limit | sizing (`target_pair_daily_vol`, `max_pair_gross_pct`, `max_adv_pct`), exposure (`max_gross_leverage`, `max_net_exposure_pct`), tail risk (VaR / ES confidence, window and limits, `var_derisk_multiple`, `max_stress_loss_pct`), loss limits (per pair, daily, drawdown reduce / flatten), operational (`on_strategy_error`, order count and size guards, missing-price limit, broker rejections, margin thresholds, `backtest_reset_after_sessions`) |
| `PipelineConfig` | the top level | `store_root`, `source` (yahoo / ibkr), `start`, `end`, `calendar` (XNYS), `indices`, `extra_symbols` (SPY, QQQ), plus one attribute for each class above |

Functions:

- **`_build(cls, data)`** builds one of these dataclasses from a plain dictionary, recursing into nested
  sections. It **rejects unknown keys**, so a typo in the YAML fails loudly instead of being silently ignored.
  It also converts lists to tuples and strings to `Path` where the defaults expect it.
- **`load_config(path)`** reads the YAML and calls `_build`. With no file it returns all defaults.

---

## 2. Command line: `cli.py`

Defines the `statarb` command (installed by `pyproject.toml`). Each sub-command is a small function that
takes the config, the data store and the parsed arguments.

| Command | Function | What it does |
|---|---|---|
| `statarb universe snapshot` | `cmd_snapshot` | Downloads today's S&P 500 and Nasdaq-100 member lists (with sectors) from Wikipedia, appends them to the stored snapshots, rebuilds the membership intervals, and updates the **security master** (symbol → name, sector, industry), keeping rows for names that have since left the index. |
| `statarb universe history [--index sp500 sp400 sp600]` | `cmd_history` | Backfills membership from the "date added" of each current member, so a stock is only tradable in the backtest from the day it joined the index. The S&P 400 / 600 pages give no dates, so their members count from `start` (more survivorship bias, stated in the results). Adds the new names' sectors to the security master. |
| `statarb universe import FILE --index sp500` | `cmd_import` | Loads a historical membership CSV (e.g. the open-source fja05680/sp500 file) so the past is covered too. |
| `statarb ingest` | `cmd_ingest` | Downloads or updates raw bars for every symbol that was ever a member since `start` (plus SPY / QQQ). `_resolve_symbols` works out that list, or uses `--symbols` / `--limit`. |
| `statarb clean` | `cmd_clean` | Cleans, validates and (if needed) repairs every raw symbol, and prints a status count. |
| `statarb report` | `cmd_report` | Prints the data-quality summary: coverage, fills, bad ticks, large moves, symbols with issues, and the ingest status counts. |
| `statarb form [--as-of DATE]` | `cmd_form` | Loads the research panel, runs the monthly formation funnel, saves every tested pair to the store and prints the funnel counts and the selected pairs. `--no-membership` skips the index-membership check (smoke tests only; survivorship-biased). |
| `statarb run` | `cmd_run` | Snapshot (if no universe yet) + ingest + clean, in one go. |
| `statarb backtest [--start --end --capital --fill]` | `cmd_backtest` | Runs the walk-forward backtest on every clean symbol with point-in-time membership and writes a report folder under `reports/`. `--no-membership` drops the membership check (survivorship-biased). |
| `statarb risk status` | `cmd_risk_status` | Shows which strategies are latched at HALT or FLATTEN, since when and why. |
| `statarb risk reset --scope NAME --by WHO` | `cmd_risk_reset` | The human action that clears a latched kill switch, recording who did it. |

Helpers: `_setup_logging` (quietens chatty vendor libraries), `killswitch_path` (the kill switch lives at
`data_store/state/killswitch.json`), `build_parser` (argparse definitions), `main` (parse, load config,
open store, dispatch).

---

## 3. Data layer: `data/`

### 3.1 `schema.py`: one shape for every vendor

Defines the canonical **raw bar**: `open, high, low, close` (split-adjusted, as traded), `adj_close`
(split *and* dividend adjusted, i.e. a total-return price), `volume`, `dividend`, `split_ratio`, indexed by a
`date` column.

- `PRICE_COLUMNS`, `RAW_COLUMNS`, `INDEX_NAME`: the column lists.
- `SchemaError`: raised when a vendor frame is missing required columns.
- `empty_raw_frame()`: an empty frame with the right columns (returned for "vendor has no data").
- `conform_raw(df)`: turns any vendor frame into the canonical shape: timezone-free midnight dates, all
  float columns, defaults for missing optional columns, split ratio 0 → 1, rows sorted. It deliberately
  **keeps duplicates**; deciding what to do with them is the cleaner's job, and the raw layer must record
  exactly what the vendor sent.
- `to_vendor_symbol(symbol, vendor)`: `BRK.B` → `BRK-B` for Yahoo, `BRK B` for IBKR.
- `normalize_symbol(symbol)`: the reverse, for tickers coming from index lists.

### 3.2 `calendar.py`: exchange trading days

Uses the `exchange_calendars` library so "the vendor skipped a day" can be told apart from "the market was
closed".

- `trading_sessions(start, end, calendar)`: every NYSE session in the range.
- `last_completed_session(calendar, now)`: the latest session whose close has already happened, so a
  partial intraday bar is never stored as a daily bar.

### 3.3 `sources/`: where prices come from

- **`base.py`**
  - `PriceSource` (abstract class): the only thing the pipeline knows about a vendor. One required
    method, `fetch_daily(symbol, start, end)`, which returns a conformed frame, or an **empty frame** (not an
    error) when the vendor simply has no data (e.g. a delisted ticker). It also works as a context manager
    (`with ... as source:`) and has an optional `close()` hook.
  - `DataSourceError`: raised when a request still fails after retries.
  - `RateLimiter`: a sliding-window limiter ("at most N calls per T seconds"). `acquire()` sleeps if the
    window is full. Clock and sleep functions can be injected, which makes it testable without waiting.
  - `with_retries(fn, attempts, backoff)`: calls a function, retrying with exponential back-off, and
    converts the final failure into `DataSourceError`.
- **`yahoo.py`, `YahooSource`**: uses `yfinance`. Asks for both unadjusted and adjusted closes plus
  dividends and splits, renames columns to the canonical names, and rate-limits to 60 requests a minute.
  The module docstring lists Yahoo's caveats (unofficial, no delisted names, revises adjusted history).
- **`ibkr.py`, `IBKRSource`**: uses `ib_async` (or the older `ib_insync`). Connects **read-only** to
  TWS / IB Gateway, qualifies the contract, makes two requests per symbol (`TRADES` for OHLCV,
  `ADJUSTED_LAST` for the adjusted close), and paces them with `RateLimiter`. `_import_ib` picks whichever
  library is installed; `_connect` reconnects lazily; `close` disconnects.
- **`__init__.py`, `make_source(name, config)`**: a factory that imports a vendor SDK only when that
  vendor is chosen.

### 3.4 `store.py`: the on-disk data store

`DataStore` (a dataclass with one attribute, `root`) manages a folder of Parquet files:

```
data_store/
  raw/<source>/<SYMBOL>.parquet   exactly what the vendor returned
  clean/daily/<SYMBOL>.parquet    cleaned, calendar-aligned, flagged
  reference/<name>.parquet        universe snapshots, security master, QC and formation reports
  _manifest.parquet               one row per (layer, source, symbol): rows, date range, hash, status, message
```

- Path helpers: `raw_path`, `clean_path`, `reference_path`, `manifest_path`.
- `_write` writes to a temporary file and renames it (**atomic**: a crash never leaves a half-written file).
  `_read` returns `None` if the file does not exist.
- `write_raw` / `read_raw`, `write_clean` / `read_clean`, `write_reference` / `read_reference`.
- `list_symbols(layer, source)`: which symbols exist in a layer (using the manifest to recover the original
  spelling of sanitised file names).
- `read_manifest`, `record_failure`, `_record`: keep the manifest up to date with every write, including the
  `content_hash` (a short fingerprint of the exact data) for lineage.

Module helpers: `_safe_name` (file-system-safe symbol), `content_hash`.

### 3.5 `universe.py`: which stocks were in the index on each date

This is the guard against **survivorship bias** (testing only on companies that still exist today).

- `fetch_current_constituents(index)`: scrapes the Wikipedia member table for the S&P 500 or Nasdaq-100,
  returning symbol, name, sector, industry. Nasdaq-100 uses ICB industries, which `ICB_TO_GICS` maps onto GICS
  sectors so both indices share one grouping.
- `snapshot_from_constituents`, `append_snapshots`: store membership as dated snapshots; re-running on the
  same day replaces that day's snapshot.
- `load_snapshot_file(path, index)`: reads historical membership in either long (`date,symbol`) or wide
  (`date,tickers`) format.
- `snapshots_to_intervals(snapshots)`: turns snapshots into "member from *start* until *end*" intervals.
  Changes are dated to the snapshot where they were first *seen*, so it never uses future information.
- `membership_mask(intervals, dates, symbols, indices)`: a dates × symbols True/False table.
- `all_symbols(intervals, indices)`: every symbol that was ever a member.

### 3.6 `cleaning.py`: turning raw bars into research-grade bars

Principles: never edit raw data; flag first and only fix the unambiguous; no look-ahead in anything a strategy
can act on; measure everything.

- `QualityReport` (dataclass): one per symbol. Counts of duplicates, off-calendar rows, non-positive prices,
  OHLC repairs, bad ticks, large moves, split suspects, fills, remaining gaps, stale runs; `coverage`
  (share of sessions with a real price); `passed`; a list of `issues`; and, filled in later by the validation
  ladder, `status` (ok / repaired / quarantined), `repairs` and `violations`. `to_dict()` flattens the lists for
  storage.
- Helpers:
  - `run_lengths(mask)`: how long each run of consecutive True values is.
  - `robust_zscore(returns, window)`: a return divided by the *trailing* median / MAD scale (robust to the very
    outliers it is looking for, and uses only past data).
  - `unadjusted_split(prices, split_ratio, max_move)`: days where the vendor reports a split of *k* and the
    price falls by about 1/*k*, i.e. history was not adjusted.
  - `_matches_split`: does a price jump match a common split ratio (2:1, 3:2, ...)?
- **`clean_daily_bars(raw, sessions, config, symbol, market)`**: the main routine, in nine steps:
  1. drop duplicate dates (keep last) and non-trading days;
  2. zero / negative prices become missing;
  3. widen high / low so they contain open and close;
  4. **bad ticks vs real moves**: measured on returns *relative to the market* (so March 2020 is not mistaken
     for bad data). An extreme move that reverses next day is a bad tick and is removed; an extreme move
     that persists is kept and flagged `flag_large_move` (likely news, a likely pair-breaking day);
  5. split checks: jumps that look like split ratios, confirmed when the vendor's own split column agrees;
  6. align to the exchange calendar and forward-fill only gaps of ≤ 3 sessions (longer gaps stay empty,
     because invented flat prices would fake low volatility);
  7. flag stale runs (unchanged price on zero volume);
  8. add derived columns: adjusted OHLC, `log_return`, `dollar_volume`;
  9. write the verdict into the `QualityReport`.
  The output carries six boolean flags: `flag_filled`, `flag_bad_tick`, `flag_large_move`,
  `flag_split_suspect`, `flag_ohlc_repaired`, `flag_stale`.
- `_empty_clean()`: an empty frame in the clean schema.

### 3.7 `validation.py`: independent check of the cleaner's output

The cleaner *applies* rules; this module *verifies* the result, so a cleaning bug cannot slip into research.

- `Violation` (frozen dataclass): `rule` (e.g. "V09 split"), `kind`, `rows` affected, `first` date, `detail`.
  `kind` is either **invariant** (a promise the cleaner makes; failure means a cleaner bug) or **data**
  (a vendor problem with a known repair).
- `DataValidationError`: carries the symbol and the list of violations; `only_data` says whether every
  violation is repairable.
- Rules checked by **`validate_clean`**: V01 index (unique, sorted, on calendar, nothing missing), V02 schema,
  V03 values, V04 OHLC containment, V05 gaps, V06 fills, V07 derived columns, V08 stale flagging,
  V09 unadjusted split *(data)*, V10 broken dividend adjustment *(data)*.
- `adjustment_breaks`: days where the dividend-adjustment factor changes without a dividend or split.
- `assert_valid`: raises `DataValidationError` if anything fails.
- `_violation`, `_close`: small helpers.

### 3.8 `repair.py`: verifiable fixes for vendor errors

Each repair rebuilds a value from other vendor fields that pin it down exactly; it never guesses.
It works on a copy of the raw data (the raw file on disk is never edited).

- `back_adjust_splits(raw, max_move)` (**R1**, fixes V09): divides prices before an unadjusted split by the
  ratio (and multiplies volume).
- `rebuild_adjusted_close(raw)` (**R2**, fixes V10): recomputes the total-return price from close and cash
  dividends, the way CRSP does.
- `repair_raw(raw, violations, cfg)`: applies whichever repairs the violations call for and returns notes.

There is intentionally no "more aggressive outlier removal" repair: on real data it deleted real crashes.

### 3.9 `pipeline.py`: orchestration

- `IngestResult` (dataclass): `symbol`, `status` (created / updated / reloaded / unchanged / empty / failed),
  `rows`, `message`.
- `resolve_end(config)`: the configured end date, or the last completed session.
- **`ingest_symbol`**: incremental, idempotent download for one symbol. New symbol → full history. Existing →
  fetch from 14 days *before* the last stored bar; if the overlapping adjusted prices changed (a new
  dividend re-scaled history), re-download everything ("reloaded"). Vendor failures are recorded, not raised.
- `ingest`: loops over symbols, logs progress, saves an ingest report.
- `market_proxy(store, source)`: a market index built from the *median* daily return of all stored stocks,
  used by the cleaner to judge moves relative to the market (robust to a bad print in any one series).
- **`clean_symbol`**: the **validation ladder** for one symbol: clean → validate → if only *data* rules fail,
  repair a copy of the raw data, clean and validate again → otherwise, or if still failing, **quarantine**
  (saved for inspection, excluded from research).
- `clean`: runs `clean_symbol` for every symbol, catching crashes so one bad symbol cannot stop a 650-symbol
  run, writes clean files and the `quality_report`.

### 3.10 `panel.py`: the hand-off to research

- **`PricePanel`** (dataclass): wide dates × symbols tables:
  `adj_close` (for statistics), `close` (for sizing and costs), `adj_high`, `adj_low`, `log_returns`
  (only between two *genuine* prices), `dollar_volume`, `genuine` (True where the price is a real observation,
  not filled / bad / stale), `eligible` (point-in-time tradability), `large_move`.
  Methods: `genuine_prices()` (prices with non-genuine values blanked), `eligible_on(date)` (list of tradable
  symbols), `window(start, end)` (a date slice of every table).
- **`compute_eligibility`**: a stock is tradable on day *t* if, using data up to *t − 1*: it has a year of
  genuine history, median dollar volume ≥ $50M, price ≥ $10, ≥ 95% genuine prices in the window, and (if
  supplied) it was an index member. The one-day lag is what prevents look-ahead.
- `_usable_symbols`: drops quarantined symbols and symbols whose raw data is newer than their clean data.
- **`load_panel`**: reads the clean files and assembles a `PricePanel`.

---

## 4. Statistical tools: `analysis/`

Generic building blocks, not tied to any strategy.

### 4.1 `clustering.py`: candidate generation

- `market_residual_returns(returns, market)`: each stock's return minus beta × market return. This is the
  part of PCA that matters (removing the market factor), done in an interpretable way.
- `correlation_distance(returns)`: turns correlation into a proper distance, √(2(1 − ρ)), from 0 (identical)
  to 2 (opposite).
- `cluster_within_groups(resid, groups, ...)`: runs **OPTICS** density clustering inside each sector.
  Labels look like `"Energy:2"`; names that resemble nothing are labelled `"noise"` and are never forced into
  a pair.
- `candidate_pairs(labels)`: every pair of names within the same cluster.

### 4.2 `cointegration.py`: are the two prices tied together?

- `EngleGrangerResult` (frozen dataclass): the worse of the two p-values, both individual p-values, which leg
  is the dependent one, the hedge ratio `beta` and intercept `alpha`.
- `engle_granger(y, x)`: runs the Engle-Granger test **in both directions** (the result depends on which
  stock is regressed on which) and requires both to pass by reporting the worse p-value.
- `johansen_confirms(y, x, confidence)`: the Johansen trace test as an independent, symmetric confirmation.
- `benjamini_hochberg(pvalues, alpha)`: controls the **false-discovery rate**. Testing thousands of pairs at
  5% would otherwise produce hundreds of lucky false positives.
- `_ols`: the small regression used for beta.

### 4.3 `mean_reversion.py`: how fast does the gap close?

- `half_life(spread)`: fits an AR(1) / Ornstein-Uhlenbeck model and returns the number of sessions for a
  deviation to halve (`inf` if it never reverts). It sets the expected holding period and the time stop.
- `hurst_exponent(series)`: 0.5 = random walk, below 0.5 = mean-reverting, above = trending. Used as a loose
  confirmation because it is noisy on one year of data.

---

### 4.4 `performance.py`: how good was it?

- `summary(equity, benchmark, round_trips, daily)`: total return, CAGR, volatility, **Sharpe** and **Sortino**
  (zero risk-free rate, stated), **max drawdown** and how long it lasted, Calmar, share of positive days and
  months; against SPY: beta, correlation, alpha; from the trades: count, win rate, average win and loss, profit
  factor, holding time; from the daily table: average leverage and net exposure, total costs.
- `drawdown_series`, `max_drawdown_duration`, `annual_returns` (calendar years vs SPY), `exit_breakdown`
  (trades and P&L by how they were closed: target, stop, time stop, risk close).

### 4.5 `montecarlo.py`: was it skill, luck, or a method that cannot see?

The walk-forward produces one path. This module asks three questions of it (run by
`scripts/monte_carlo_study.py`):

- `bootstrap_paths(daily_returns)`: a **stationary block bootstrap**. It rebuilds 5,000 return paths from
  random month-long blocks of the real out-of-sample days (blocks keep calm and volatile stretches together),
  and `path_stats` measures Sharpe, total return and max drawdown on each. `summarize_distribution` gives the
  5th / 50th / 95th percentiles and the probability the statistic is positive.
- `monthly_folds(daily, formations)`: the walk-forward as a table of folds: formation window (trailing 12
  months), test month (month 13), pairs selected, return that month.
- `permutation_pvalue(actual, null)`: the share of "random pair" runs that did at least as well as the real
  one (see `pairs/null.py`).
- `synthetic_market(spec, seed)`: a simulated market with a known number of truly cointegrated pairs per sector
  (strong, weak, decaying or no edge) hidden among unrelated stocks that share sector moves. Running the normal
  walk-forward on it measures how often the method finds the real pairs and how many fake ones it picks.

## 5. Strategies: `strategies/`

### 5.1 `base.py`: the contract between a strategy and the engine

Four rules: data is pushed in (a strategy never calls a vendor, broker, clock or file); it can only see the
past; it outputs **targets** (desired holdings), not orders; every position has a tag so one pair can be closed
without touching others.

- **`MarketSnapshot`** (frozen): everything known at the close of `as_of`: the `panel`, the `groups`
  (symbol → sector) and `allow_new_entries` (False when risk is at REDUCE or worse). Every accessor stops at
  `as_of`, so look-ahead is impossible by construction. Methods: `history(sessions)`, `close(symbols)`,
  `genuine_log_price(symbols)`, `large_move(symbols)`, `median_dollar_volume(symbols)`.
- **`PositionTarget`** (frozen): `position_id` (e.g. "KO/PEP"), `shares` (symbol → signed target shares),
  `event` (why: enter, exit, stop, ...).
- **`StrategyOutput`**: `as_of`, a list of targets, and a `diagnostics` table (z, beta, ... per pair).
- **`BookView`** (frozen): what the strategy may know about its own book: `capital` and `positions`.
- **`Strategy`** (abstract): `on_bar(snapshot, book)` returns targets once per session (a position with no
  target is left alone, never closed by omission); `on_risk(closed, rejected)` tells the strategy what risk
  management force-closed or refused so its internal state stays in sync; `state()` for restarts and audit.

### 5.2 `pairs/formation.py`: the monthly five-stage funnel

- `FormationResult` (dataclass): `as_of`, the `funnel` table (how many survived each stage), `pairs` (every
  tested pair with all statistics and the stage it failed, so "why was KO/PEP dropped?" is answerable), and
  `selected`.
- **`run_formation(panel, groups, as_of, cfg)`**, using only the trailing 252 sessions up to `as_of`:
  1. **Tradability**: eligible names, then enough genuine prices and no gap longer than 5 sessions in the window.
  2. **Grouping**: market-residual returns → OPTICS within each sector → candidate pairs.
  3. **Cointegration**: Engle-Granger both ways with Benjamini-Hochberg across all tested pairs, then Johansen.
  4. **Mean-reversion quality**: half-life between 2 and 30 sessions, then Hurst < 0.45.
  5. **Economics**: expected gross profit per round trip ÷ expected IBKR round-trip cost (commissions, fees,
     half-spread, slippage, borrow) must be ≥ 2.5.
  Then **selection** by best cost coverage, subject to concentration caps (max pairs, per sector, per stock).
- `MARKET_SYMBOL = "SPY"` is used as the market factor when available.

### 5.3 `pairs/kalman.py`: a hedge ratio that adapts over time

Models log(y) = beta × log(x) + alpha + noise, where beta and alpha drift slowly as a random walk.

- `KalmanStep` (frozen): one day's `beta`, `alpha`, forecast `error`, its predicted `error_std`, and `zscore`.
- **`KalmanHedge`**: the incremental filter. Attributes: `state` (current beta, alpha), `cov` (uncertainty),
  `w` (how fast beta may move, from `delta`), `obs_var` (measurement noise), `last`. `update(y, x)` forecasts
  today using only yesterday's state (no look-ahead), then updates.
- `kalman_hedge(y, x, ...)`: runs the same filter over whole series for research.

### 5.4 `pairs/signals.py`: the trading rules, designed to limit turnover

Position convention: +1 = long the spread (long y, short beta × x), −1 = short the spread.

- `SignalStep` (frozen): `position`, `beta_held`, `event`.
- **`PairSignal`**: a small state machine per pair. Attributes: `position`, `beta_held`, `held_for`,
  `cooldown`, `block`, `max_hold`. `step(z, beta, large_move, allow_entry)` applies, in order:
  - **entry** when |z| ≥ 2 (but below the stop level), unless in cooldown, blocked, or entries are disallowed;
  - **stop** when |z| ≥ 4 (the relationship has probably broken) → cooldown;
  - **exit** when z has come back inside ±0.5 (the gap between 2 and 0.5 is *hysteresis*, which stops
    flip-flopping);
  - **time stop** after 3 × half-life sessions → cooldown;
  - **rebalance** only if the Kalman beta has drifted more than 15% from the beta actually held;
  - a **breakdown block** prevents entries for 5 sessions after a large idiosyncratic move on either stock.
  `force_flat(cooldown)` is how risk management closes it.
- `generate_signals(...)` and `breakdown_block(...)`: research-time wrappers over whole series.

### 5.5 `pairs/strategy.py`: the daily pairs strategy

- `pair_id(a, b)`: an order-independent id ("KO/PEP").
- **`PairState`** (dataclass): everything about one live pair: legs `y` and `x`, `half_life`, `spread_vol`
  (for sizing), its `kalman` filter, its `signal` machine, `formed` date, a rolling list of recent forecast
  `errors`, and `retiring`. `zscore(error)` standardises today's error by the spread of the *previous* 63
  errors, then remembers it.
- **`PairsStrategy`** (implements `Strategy`). Attributes: `cfg`, `pairs` (id → `PairState`),
  `last_formation`, `formations` (history of results).
  - `_needs_formation`: first session of a new month?
  - `_form(snapshot)`: runs the funnel; new pairs get a Kalman filter **warmed up** on the formation window so
    they are ready on day one; pairs no longer selected are marked `retiring` (they can still exit, but not
    re-enter) or dropped if flat.
  - `on_bar(snapshot, book)`: re-forms if needed; for each pair updates the Kalman filter with today's genuine
    prices, steps the signal machine, and only on a trade event (enter / exit / stop / time stop / rebalance)
    emits a target. Returns targets plus diagnostics.
  - `_size(...)`: entry sizes the y leg so the pair's expected daily P&L volatility equals 0.2% of capital
    (`vol_target_notional`), and the x leg as −beta × that in dollars. A rebalance keeps the y shares actually
    held and re-hedges x.
  - `on_risk(closed, rejected)`: forces the affected pairs flat.
  - `state()`: a serialisable summary for restarts.
  - `select(snapshot)`: the month's pairs (the real funnel); the one method the null model replaces.

### 5.6 `pairs/null.py`: the random-pair null model

`RandomPairsStrategy` is `PairsStrategy` with a different `select`: it runs the real funnel only to learn how
many pairs it chose (k), then picks k pairs **at random** from that month's related-stock candidates, skipping
every statistical test. Hedge ratio, half-life, trading rules, sizing, costs and risk are unchanged, so the
only difference from the real strategy is *which* pairs are traded. Many seeds give the "no selection skill"
distribution used by the Monte Carlo permutation test.

---

## 6. Risk: `risk/`

### 6.1 `var.py`: risk measurement and sizing

- `STRESS_WINDOWS`: named historical crises (2007 quant quake, 2010 flash crash, 2011 downgrade, 2020 COVID
  crash, 2020 momentum crash, 2022 rate shock).
- `historical_var(pnl, confidence)`: the loss exceeded on only 1% of days, read straight from history (no
  normal-distribution assumption).
- `expected_shortfall(pnl, confidence)`: the average loss on those worst days (sees how bad the tail is).
- `portfolio_pnl`, `stress_test`: replay today's book through each crisis window.
- `vol_target_notional(spread_vol, capital, target)`: dollars per pair so that its daily volatility is a fixed
  share of capital (quiet and wild pairs contribute similar risk).

### 6.2 `killswitch.py`: escalation levels that survive restarts

- **`RiskLevel`** (ordered enum): `NORMAL` → `REDUCE` (no new entries; exits continue) → `HALT` (send nothing,
  keep positions, alert a human) → `FLATTEN` (liquidate the strategy and stay off).
- `Trip` (dataclass): `level`, `reason`, `at`.
- **`KillSwitch`**: stores latched levels per scope (a strategy name, or "global") in a JSON file.
  `level(scope)` (the worse of the scope and global), `reason(scope)`, `trip(...)` (only escalates, never
  de-escalates; only HALT and FLATTEN latch), `reset(scope, by)` (the human action), `tripped()`, `_save()`
  (atomic write). Because it persists, a crash-and-restart loop cannot resume trading on its own.
- Design note: software or data errors HALT rather than FLATTEN, because selling into a bad price or an
  unreachable broker can cost more than it saves; only loss and margin limits flatten automatically.

### 6.3 `manager.py`: the independent risk manager

"The strategy proposes, the risk manager disposes."

- `Breach` (frozen): `rule`, `level`, `detail`, optional `position_id`.
- `EngineHealth` (frozen): operational facts reported by the engine: `data_fresh`, `broker_connected`,
  `positions_reconciled`, `rejections_today`, `excess_liquidity_pct` (margin headroom). The backtest uses
  the all-good defaults.
- `BookAssessment`: the `level`, `breaches`, and the set of positions to `close`.
- `RiskDecision`: approved `targets`, `reasons`, `closed`, `rejected`, `breaches`, `metrics`.
- **`RiskManager`** runs three times per session:
  1. **`assess_book`** (before the strategy runs): broker / data / reconciliation / rejection problems →
     HALT; margin → REDUCE or FLATTEN; drawdown 5% → REDUCE, 10% → FLATTEN; daily loss 2% → REDUCE. Per pair:
     close it if only one leg is held, if it lost 1% of capital, or if a leg has had no genuine price for 3
     sessions.
  2. **`review`** (on the strategy's targets): malformed output → HALT. Decides from the numbers (not the
     strategy's label) which targets are *opening* risk; at REDUCE those are refused. Openings are scaled
     down to the per-pair gross cap and 1%-of-daily-volume cap, keeping the hedge ratio. Then gross
     leverage, net exposure, VaR, ES and stress loss are computed on the **proposed** book (`_book_metrics`),
     and openings that would breach are refused. If the existing book alone is more than 1.5× over the VaR
     limit, everything is scaled down.
  3. **`check_orders`** (on final orders): too many orders in one session (runaway loop) or a single
     non-reducing order above 10% of capital (fat finger) → HALT.
- **Drawdown reset.** Drawdown is measured from a high-water mark the manager keeps itself. If the book has been
  flat for `drawdown_rebase_sessions` (21) while in drawdown, the mark resets to current equity and a
  `drawdown_rebase` event is logged. Without this, REDUCE would block new trades forever, because a flat book
  can never earn back the loss (a bug the backtest found).

---

## 7. Engine: `engine/`

### 7.1 `costs.py`: IBKR transaction-cost model

- `commission(shares, price, cfg, sell)`: broker commission with IBKR's per-order minimum and 1% cap, plus
  exchange / clearing fees (tiered plan), plus FINRA and SEC fees on sells.
- `order_cost(...)`: commission + half the bid-ask spread + slippage.
- `pair_round_trip_cost(...)`: open and close both legs, plus borrow fees on the short leg for the expected
  holding period.
- `expected_gross_profit(...)`: profit if the spread reverts from the entry band to the exit band.

### 7.2 `portfolio.py`: the position ledger

- **`Portfolio`** (dataclass). Attributes: `capital`, `cash`, `positions` (position id → {symbol: shares}),
  `position_cash` (cash flows per position, for per-pair P&L), `prices` (last valuation price),
  `equity_curve`, `fees_paid`.
- Methods: `apply_fill` (update shares, cash and fees; drop a position once fully closed), `mark` (revalue
  and record equity), `holdings` (net shares per symbol), `exposures` (signed dollars per symbol, for the
  current or a hypothetical book), `equity`, `position_pnl`, `daily_pnl`, `drawdown` (from the high-water
  mark), `view` (the read-only `BookView` given to the strategy).

### 7.3 `orders.py`: the only place orders are created

- `Order` (frozen): `position_id`, `symbol`, signed `shares`, `reason`, `risk_reducing`.
- `orders_from_targets(targets, book, reasons)`: order = target − current holding. Because targets are
  idempotent, a rejected order, partial fill or restart just produces the remaining difference next time, with
  no separate retry logic.
- `flatten_orders(book, reason, only)`: orders that close every position (or selected ones), both legs together.
- `_reducing`: does an order move a holding toward zero without flipping it?

### 7.4 `core.py`: one session, shared by backtest and live

- `StepResult` (dataclass): `as_of`, risk `level`, `orders`, `breaches`, the strategy `output`, the risk
  `decision`, a `note`.
- **`EngineCore`** holds the `strategy`, `risk` manager, kill switch (`ks`), `book` and config.
  `step(as_of, panel, groups, health)` runs, in order:
  mark the book → if the kill switch is latched, flatten or do nothing → `assess_book` → `strategy.on_bar`
  → `risk.review` → orders from targets → `check_orders` → tell the strategy what risk changed → return the
  orders.
  It is **fail-closed**: if the strategy *or the risk manager itself* throws an exception, the strategy is
  halted (or flattened, per config) and nothing new is sent. `_stop` records the trip and builds flatten
  orders when needed.
- The backtester (7.5) fills these orders with simulated prices and costs; the live engine (not built yet)
  will send them to IBKR. Neither contains strategy or risk logic, so a backtest is a faithful rehearsal.

### 7.5 `backtest.py`: the walk-forward backtester

- **What "walk-forward" means here.** The strategy re-picks its pairs on the first session of every month
  using only the trailing year, then trades them on the following, unseen days. Nothing is ever fitted on the
  days it is traded on, and because every input is a `MarketSnapshot` cut off at today's close, peeking ahead
  is impossible rather than merely avoided.
- `BacktestConfig` (in `config.py`, section `backtest:`): `start`, `end`, `capital`, `fill`
  (`next_open` or `next_close`), `max_fill_delay`, `benchmark` (SPY), `indices` used for membership, `out_dir`.
- **`Backtester(cfg, panel, groups, strategy_factory)`**. `run(start, end)` loops over every session and, in
  this order:
  1. books overnight cash flows on what was held: **dividends** (longs receive, shorts pay) and the
     **short-borrow fee** for the nights elapsed;
  2. **fills yesterday's orders** at today's open (or close), charging the full IBKR cost model per order.
     An order with no price (halted or delisted stock) is retried for `max_fill_delay` sessions, then dropped
     and logged;
  3. calls `EngineCore.step` for today: mark to market, kill switch, risk, strategy, new orders for tomorrow.
     A latched HALT/FLATTEN is reset after `risk.backtest_reset_after_sessions` to simulate a human stepping in;
  4. records a row of the daily table.
  It also follows each position from its first fill until it is flat again and records a **round trip**
  (P&L net of costs, borrow and dividends, holding time, how it was opened and closed).
- **`BacktestResult`**: `daily` (equity, cash, gross and net exposure, positions, costs, borrow, dividends, risk
  level), `fills`, `round_trips`, `risk_events`, `formations` (funnel counts per month), `open_positions`,
  `benchmark` (SPY total return scaled to the starting capital).
- `with_backtest(cfg, **overrides)`: copy of the config with some backtest fields replaced.

### 7.6 `report.py`: writing a run to disk

`write_report(result, cfg, folder)` saves the CSV tables, `metrics.json` (with the git commit and settings),
three charts (equity vs SPY with drawdown, gross vs net exposure, distribution of trade outcomes) and a
`summary.md`. Run it with `statarb backtest`.

### 7.7 `study.py`: many walk-forwards in parallel

Research studies run the whole walk-forward dozens of times. `Job` describes one run (config, `pairs` or
`null` strategy, seed, optional synthetic market); `run_jobs` runs them across processes and returns one row of
development (2012-2019), holdout (2020+) and full-period metrics per run. `warm_formation_cache` first computes
every month's formation in parallel; `formation.set_formation_cache` then lets each run reuse the expensive
stages (clustering and Engle-Granger on every candidate, ~90% of a run). The cache key includes the date, every
setting those stages use, the tradable names and a checksum of their prices, so a hit is the same computation.

### 7.8 Study scripts: `scripts/`

| Script | Question |
|---|---|
| `walk_forward_study.py` | Which pair-selection rule to use (D-30), chosen on 2012-2019 only |
| `monte_carlo_study.py` | Bootstrap confidence intervals, random-pair permutation test, synthetic markets (D-34) |
| `sensitivity_study.py` | Does each result hold when a parameter moves 10-20% (D-35)? |
| `universe_study.py` | Does searching the S&P 1500 instead of the S&P 500 find better pairs (D-33)? |
| `universe_attribution.py` | Splits the S&P 1500 result's trade P&L by large-cap vs mid/small-cap legs |
| `build_research_note.py` | Renders `docs/research_note.md` to PDF (`pip install -e ".[note]"`) |

---

## 8. Tests: `tests/`

About 100 pytest tests on **synthetic data** (no network). `helpers.py` builds fake but consistent price
bars and a panel with planted cointegrated pairs among unrelated "noise" stocks.

| File | What it proves |
|---|---|
| `test_cleaning.py` | gaps, bad ticks vs real jumps, market-wide moves not flagged, splits, OHLC repair, stale runs, no look-ahead in the z-score |
| `test_validation.py` | clean output passes every rule; each broken invariant is caught; splits and dividend adjustments are repaired exactly; cleaner bugs and crashes are quarantined; statistics ignore filled prices |
| `test_pipeline.py` | ingest create / update / revision reload, failures recorded, end-to-end clean → panel, eligibility has no look-ahead, rate limiter |
| `test_universe.py` | membership intervals (joins, exits, re-joins), point-in-time mask, snapshot import |
| `test_analysis.py` | market factor removed, OPTICS finds related names, Engle-Granger / Johansen / BH, half-life and Hurst recover known values, formation finds the planted pairs and rejects noise |
| `test_trading.py` | Kalman tracks and adapts, uses only the past; commission minimums and caps; hysteresis, stop, cooldown, time stop, rebalance band, breakdown block; VaR / ES; stress windows |
| `test_backtest.py` | P&L reconciles to the cent (closed trades + open positions); orders fill at the *next* open, never the same close; changing future prices cannot change past results; costs, dividends and borrow are booked; unfillable orders are retried then dropped; metrics on known series; members are tradable only after their date added |
| `test_montecarlo.py` | bootstrap keeps blocks and finds a known drift; permutation p-value; cached formation equals uncached; the random-pair null draws the same number of pairs from the real candidates; formation window above 12 months is rejected; liquidity spreads scale as specified; on a synthetic market the method finds planted pairs and selects (almost) nothing when there are none |
| `test_engine.py` | snapshots never return future data; the strategy trades the planted pairs hedged; size caps; strategy errors halt (or flatten) and survive restart; drawdown flattens; broker disconnect halts; risk-manager crash fails closed; REDUCE refuses entries but allows exits; VaR refuses entries; invalid output halts; per-pair closes; fat finger / runaway orders halt; P&L and drawdown tracking |

---

## 9. What is not built yet

- **Parameter tuning**: the backtest runs the default settings untouched. Tuning them properly needs a nested
  walk-forward on a development period with a held-out final period (docs/methodology.md D-20).
- **Live engine**: send `EngineCore` orders to IBKR (tagging `orderRef` with the position id), reconcile
  positions, and feed real `EngineHealth`.
