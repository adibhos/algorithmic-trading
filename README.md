# Statistical-Arbitrage Pairs Trading

[![CI](https://github.com/adibhos/algorithmic-trading/actions/workflows/ci.yml/badge.svg)](https://github.com/adibhos/algorithmic-trading/actions/workflows/ci.yml)

**Research note (7 pages):** [PDF](docs/research_note.pdf) · [Markdown](docs/research_note.md): question, data, method,
results, Monte Carlo tests, limitations.

An end-to-end research and trading system for **pairs trading on US large-cap stocks**: it builds a
survivorship-aware price database, selects statistically robust pairs every month, trades them daily with an
adaptive hedge ratio under an independent risk manager, and evaluates the whole loop in a **walk-forward
backtest** that runs the same code a live engine would. Execution target: Interactive Brokers.

The data pipeline, backtester, cost model and risk manager live in the shared
[quant-core](https://github.com/adibhos/quant-core) package (`quantcore`), which every strategy repository
reuses. This repository holds only what is specific to pairs trading.

## Results in brief

Walk-forward backtest on S&P 500 stocks, 2012–2026: $1M capital, next-open fills, IBKR costs, borrow fees
and dividends. Six variants of the pair-selection rules were fixed in advance. One was chosen on 2012–2019
only, and 2020 onward was held out for evaluation ([full write-up](docs/results.md)).

![variants](docs/results/variants.png)

- **Rigorous selection finds very few tradable pairs.** About 200 related candidates are tested each month,
  and with false-discovery control an average of 0.3 pass. The chosen variant made **+0.06% over 15 years with
  a −0.53% worst drawdown and zero market beta** (Sharpe 0.04 in development, −0.00 out of sample): no edge.
  These are the numbers after a code review fixed bugs in the hedge-ratio filter and the loss limits; the first
  run gave +0.9% and a development Sharpe of 0.68 that fell to 0.01 out of sample.
- **Skipping multiple-testing control loses money.** The same machinery without it trades about 875 times,
  wins 55% of trades, and still loses 5.7% once ~$82k of costs are paid. The selected pairs pass the
  5% test about as often as chance alone predicts.
- **The backtest caught a real risk-management bug.** A drawdown limit put the strategy in exits-only mode.
  Exits-only meant a flat book, and a flat book could never recover the drawdown, so one variant stayed
  switched off for 7.5 years. It is fixed and covered by a regression test.

- **Monte Carlo and robustness tests find no skill.** The walk-forward forms pairs on the trailing 12 months
  and trades month 13, rolling monthly. Random related pairs traded with the same rules do as well
  (permutation p = 0.43, 0.51 after 2019), and no ±20% parameter change lifts the Sharpe above 0.22. On
  synthetic markets the same pipeline finds a strong planted edge (94% of pairs, Sharpe 1.3) and stays out when
  there is none, but misses a weak, slow-reverting one: its blind spot.
- **A wider S&P 1500 search** (mid and small caps, liquidity-scaled costs) is the one lead: +6.1% over 15 years
  without FDR control (first run +10%), positive before and after 2020. It survives ±20% parameter changes (8 of
  10 settings hold, never negative) but does not beat random pairs at 5% in any period (p = 0.10 overall and
  before 2020, 0.23 after; the first run gave 0.03 before 2020). Nearly all of
  its profit comes from mid/small-cap pairs, whose index membership is survivorship-biased, so it stays an
  open lead, not an adopted result ([details](docs/results.md#is-it-skill-or-luck-monte-carlo-and-robustness-tests)).

- **v2: thresholds re-chosen every month by purged cross-validation did not help** ([write-up](docs/results_v2.md),
  [pre-registration](docs/preregistration_v2.md)). With a 15-month window and entry / exit / stop z chosen
  inside each window, the strategy lost 0.2% over 2012–2026 (Sharpe −0.07), less than the same window with
  default thresholds (0.19); random pairs did better (p = 0.81). 0 of 3 pre-registered criteria. These are the
  numbers after a code review fixed two bugs (a Kalman filter that saw formation-day prices twice, and loss limits
  measured against starting capital rather than equity); the first run gave 0.12, also 0 of 3.

The value here is the infrastructure and the discipline: point-in-time data, no look-ahead, honest costs, a
pre-registered selection protocol and an untouched holdout. The conclusion it reaches is the one the
literature does: daily-bar pairs trading on US large caps no longer pays after costs.

## How it works

```
 Yahoo / IBKR ─► ingest ─► clean + validate ─► point-in-time panel
                                                     │
            monthly: formation funnel  ◄─────────────┤   (trailing 12 months only)
   sector ► OPTICS clusters ► Engle-Granger + Johansen with FDR ► half-life / Hurst ► cost gate
                                                     │
            daily: PairsStrategy ── Kalman hedge ratio ► z-score ► entry / exit / stop rules ► targets
                                                     │
            RiskManager ── sizing, exposure, VaR / ES / stress on the proposed book, loss limits
                                                     │
            EngineCore ── orders = target − book ──► backtest fills (next open, IBKR costs) │ live: IBKR
```

1. **Data you can trust.** Daily bars are cleaned (gaps, bad ticks, splits, stale prices), then checked by an
   *independent* validator; failures are repaired only when the fix can be verified, otherwise quarantined.
   Statistics only ever see genuine prices, never filled ones.
2. **No look-ahead, by construction.** Eligibility uses data up to the previous close. The strategy receives a
   snapshot that physically cannot return later data. Orders decided at a close fill at the *next* open. A test
   perturbs all prices after a date and checks that every result before it is unchanged.
3. **Pair selection that controls false discoveries.** Testing thousands of pairs at 5% finds hundreds of
   "cointegrated" pairs by chance. Candidates are restricted to economically related stocks (same sector, then
   OPTICS clusters on market-neutral returns), and the Engle-Granger p-values are controlled with
   Benjamini-Hochberg before a Johansen confirmation, a mean-reversion-speed filter and a check that expected
   profit covers IBKR costs at least 2.5x.
4. **Trading rules that respect costs.** A Kalman filter tracks the hedge ratio; entries need |z| > 2,
   exits at 0.5 (hysteresis), with a stop, a time stop scaled to each pair's half-life, a cooldown, and
   re-hedging only when the ratio drifts more than 15%. Each pair is sized to the same daily volatility.
5. **Risk management that can say no.** A separate risk manager checks every *proposed* book: pair and gross
   size, dollar neutrality, historical VaR and Expected Shortfall, replayed stress windows (2011, 2020, 2022),
   per-pair loss limits and drawdown limits. Escalation levels (REDUCE, HALT, FLATTEN) latch in a kill switch
   that survives restarts and needs a human reset. Any exception fails closed.
6. **One engine for backtest and live.** `EngineCore.step` is the whole decision loop; the backtester only adds
   a clock, simulated fills, dividends and borrow fees. What is tested is what would trade.

Backtest results and how they were obtained: [docs/results.md](docs/results.md).
Design decisions and the alternatives rejected are logged in [docs/methodology.md](docs/methodology.md);
a plain-English tour of every module is in [docs/code_walkthrough.md](docs/code_walkthrough.md).

## Quick start

```bash
python -m venv .venv
.venv\Scripts\activate                 # macOS / Linux: source .venv/bin/activate
pip install "quantcore @ git+https://github.com/adibhos/quant-core@v0.4.1"   # the shared core, pinned
pip install -e ".[dev]"

statarb universe snapshot              # today's S&P 500 / Nasdaq-100 members and sectors (Wikipedia)
statarb universe history               # backfill S&P 500 membership from each member's date added
statarb run                            # download (Yahoo) + clean + validate ~520 symbols since 2010
statarb report                         # data-quality summary
statarb form                           # this month's pair-formation funnel
statarb backtest --start 2012-01-03    # walk-forward backtest -> reports/<run>/
python scripts/monte_carlo_study.py    # bootstrap, random-pair null, synthetic markets
python scripts/sensitivity_study.py    # soft parameter test (each setting x0.8 .. x1.2)
python scripts/universe_study.py       # S&P 500 vs S&P 1500 search (needs `universe history --index sp400 sp600`)
python scripts/universe_attribution.py # S&P 1500 profit split: large-cap vs mid/small-cap pairs
# the Monte Carlo and sensitivity scripts take --universe sp1500
pytest                                 # pairs tests (the core has its own suite), no network
```

All settings live in [config/pipeline.yaml](config/pipeline.yaml). Broker settings for live trading go in a
git-ignored `config/settings.yaml` (template: [config/settings.example.yaml](config/settings.example.yaml)).

## Project status

| Component | State |
|---|---|
| Data pipeline: ingestion, point-in-time universe, cleaning, validation, repair, quarantine | ✅ |
| Pair formation funnel (sector + OPTICS, Engle-Granger + Johansen with FDR, half-life, Hurst, cost gate) | ✅ |
| Pairs strategy (Kalman hedge, turnover-limited signals, volatility-targeted sizing) | ✅ |
| Risk manager and latched kill switch | ✅ |
| Walk-forward backtester with IBKR costs, dividends, borrow; performance report | ✅ |
| Monte Carlo (bootstrap, random-pair permutation test, synthetic markets) and soft parameter test | ✅ |
| S&P 1500 search universe with liquidity-scaled costs | ✅ |
| Threshold tuning by purged cross-validation inside every walk-forward window (v2) | ✅ |
| Live / paper execution through IBKR using the same `EngineCore` | Planned |

## Layout

```
src/statarb/                 (data, backtester, costs, risk, reporting: quantcore)
  config.py, cli.py          PairsConfig = core config + formation + signals; `statarb` = core CLI + `form`
  analysis/                  clustering, cointegration, mean reversion; synthetic pair markets
  strategies/pairs/          formation funnel, Kalman hedge, signals, PairsStrategy, random-pair null
  costs.py                   pair round-trip cost for the formation cost gate
  engine/study.py            pairs studies (formation cache, null runs) on the core study runner
tests/                       pytest suite on synthetic data
docs/                        research note, results, methodology and decision log, architecture, code walkthrough
scripts/                     pre-registered studies behind docs/results.md: variants, Monte Carlo, sensitivity, universe
```

The `.py` files in the repository root (`main.py`, `regime_engine.py`, `strategies/`, `backtest/`, ...) are an
earlier single-instrument SPY regime-switching bot (HMM / HSMM regimes routing to rule-based strategies), kept
for reference; the `statarb` package does not depend on them.

## Limitations

- **Survivorship bias is reduced, not removed.** Free data has no prices for companies that left the index, so
  they cannot be traded in the backtest. Membership is rebuilt from each current member's date added, which
  stops the backtest from trading stocks before they joined the index, but delisted names are still missing.
  The S&P 400 / 600 have no join dates at all, so the wider search is more biased than the S&P 500 one.
- **Daily bars.** Fills at the next open use the opening print with an assumed half-spread and slippage, not
  intraday quotes; capacity and market impact beyond that are not modelled.
- **Parameters are the textbook defaults**, set before running any backtest and not tuned on it.

## Licence and citation

MIT ([LICENSE](LICENSE)). To cite, see [CITATION.cff](CITATION.cff).
