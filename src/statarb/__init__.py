"""statarb: statistical-arbitrage pairs trading, built on the shared ``quantcore`` package.

Layout
------
statarb.config               PairsConfig = quantcore PipelineConfig + formation + signals sections.
statarb.analysis             Clustering, cointegration, mean-reversion tests; synthetic pair markets.
statarb.strategies.pairs     Formation funnel, Kalman hedge, signals, PairsStrategy, random-pair null.
statarb.engine.study         Pairs studies (formation cache, null runs) on the core study runner.
statarb.cli                  ``statarb --help``: core data/backtest commands plus ``form``.

Data, backtesting, costs, risk and reporting come from ``quantcore``.
"""

__version__ = "0.2.0"
