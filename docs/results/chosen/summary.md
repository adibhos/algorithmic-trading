# Backtest 2012-01-03 to 2026-12-02

Commit `089782c`, fills at **next open**, starting capital $1,000,000.

> Variant w252_bh05: {'lookback_sessions': 252, 'multiple_testing': 'bh', 'fdr_alpha': 0.05}

| Metric | Value |
|---|---|
| start_equity | 1,000,000.00 |
| end_equity | 1,008,979.97 |
| years | 14.88 |
| total_return | 0.90% |
| cagr | 0.06% |
| ann_volatility | 0.17% |
| sharpe | 0.35 |
| sortino | 0.09 |
| max_drawdown | -0.35% |
| max_drawdown_sessions | 1,535.00 |
| calmar | 0.17 |
| best_day | 0.22% |
| worst_day | -0.20% |
| pct_positive_days | 2.03% |
| pct_positive_months | 9.50% |
| beta_to_benchmark | 0.00 |
| correlation_to_benchmark | 0.07% |
| alpha_annual | 0.06% |
| benchmark_total_return | 647.75% |
| benchmark_cagr | 14.48% |
| benchmark_max_drawdown | -33.72% |
| benchmark_sharpe | 0.90 |
| avg_gross_leverage | 0.00 |
| avg_net_exposure | -0.00% |
| avg_positions | 0.03 |
| total_costs | 4,349.59 |
| total_borrow | 54.63 |
| total_dividends_net | 317.52 |
| costs_pct_of_start_equity | 0.44% |
| sessions_not_normal | 0.00 |
| round_trips | 43.00 |
| trades_per_year | 2.89 |
| win_rate | 55.81% |
| avg_win | 728.48 |
| avg_loss | -447.56 |
| profit_factor | 2.06 |
| avg_holding_sessions | 2.30 |
| median_return_on_gross | 0.07% |

## Calendar-year returns

      strategy  benchmark
year                     
2012      0.00      14.17
2013     -0.12      32.31
2014      0.00      13.46
2015      0.00       1.23
2016      0.03      12.00
2017      0.40      21.71
2018      0.00      -4.57
2019      0.57      31.22
2020      0.01      18.33
2021     -0.02      28.73
2022      0.04     -18.18
2023     -0.05      26.18
2024     -0.06      24.89
2025      0.00      17.72
2026      0.09       9.20

## How positions were closed

            trades  win_rate  total_pnl  avg_pnl
exit_event                                      
exit            40       0.6  11410.603  285.265
stop             3       0.0  -2430.637 -810.212

![equity_curve.png](equity_curve.png)

![exposure.png](exposure.png)

![trade_returns.png](trade_returns.png)
