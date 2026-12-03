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

## A bug the backtest found

The first study run left one variant switched off for 7.5 years. A 5% drawdown put the risk manager in REDUCE
mode (exits only). The book went flat, and a flat book can never earn back to its old high, so the limit never
cleared. Drawdown limits now reset their high-water mark after 21 flat sessions, and the reset is logged
(decision D-31 in [methodology.md](methodology.md), with a regression test).

## What would be needed to make it tradable

These are research directions, not results:
- **More candidates per test**, without testing more noise: industry-level grouping (decision log Q-7),
  sector ETFs or futures, or a wider universe (Russell 1000) where mispricings persist longer.
- **Intraday data.** On daily bars the average trade lasts about two sessions, so most of the reversion
  happens between bars that the strategy never sees.
- **Lower costs.** About 3 bp of spread plus 2 bp of slippage per side, plus the $0.35 IBKR minimum on small
  hedge orders, is large relative to a median profit of 0.07% of gross per trade.
- **Data without survivorship bias** (CRSP or Norgate), to include the stocks that left the index.
