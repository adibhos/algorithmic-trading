"""Reusable statistical tools, independent of any one strategy.

    clustering      market-residual returns, correlation distance, OPTICS within groups
    cointegration   Engle-Granger (both orders), Johansen, Benjamini-Hochberg
    mean_reversion  half-life (AR(1)/OU), Hurst exponent

The pairs strategy combines them into its monthly formation funnel
(``statarb.strategies.pairs.formation``). Rationale: docs/methodology.md.
"""
