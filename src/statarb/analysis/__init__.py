"""Pair formation (run monthly): a funnel of stages, each with a primary test and a confirmation.

    1 tradability   liquidity rules (data.panel)      + Amihud price impact       (liquidity)
    2 grouping      economic sector                    + OPTICS on residual corr   (clustering)
    3 cointegration Engle-Granger, both orders + FDR   + Johansen trace test        (cointegration)
    4 reversion     half-life in range                 + Hurst exponent < 0.5       (mean_reversion)
    5 economics     expected profit / expected cost    (trading.costs)
    -> selection with concentration limits             (formation)

Rationale for every choice: docs/methodology.md.
"""
