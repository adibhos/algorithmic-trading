"""Pair-level cost estimates used by the formation funnel's cost gate (stage 5).

Per-order costs (IBKR commissions, fees, spread, slippage) are the core's
:mod:`quantcore.engine.costs`; this module only prices a whole pair round trip.
"""

from __future__ import annotations

from quantcore.config import CostConfig
from quantcore.engine.costs import order_cost


def pair_round_trip_cost(notional_y: float, beta: float, price_y: float, price_x: float,
                         spread_bps_y: float, spread_bps_x: float, holding_days: float,
                         cfg: CostConfig) -> float:
    """Open and close a pair: $notional_y in y against $beta * notional_y in x (opposite side).

    Assumes the short leg pays borrow; both legs are bought once and sold once,
    so each leg incurs exactly one sell-side regulatory fee.
    """
    shares_y = notional_y / price_y
    shares_x = abs(beta) * notional_y / price_x
    legs = 0.0
    for shares, price, spread in ((shares_y, price_y, spread_bps_y), (shares_x, price_x, spread_bps_x)):
        legs += order_cost(shares, price, spread, cfg, sell=False) + order_cost(shares, price, spread, cfg, sell=True)
    short_notional = max(notional_y, abs(beta) * notional_y)  # conservative: the larger leg
    borrow = short_notional * cfg.borrow_rate_annual * holding_days / 360.0
    return legs + borrow


def expected_gross_profit(notional_y: float, spread_std: float, entry_z: float, exit_z: float) -> float:
    """Profit if the log spread reverts from the entry band to the exit band."""
    return notional_y * spread_std * (entry_z - exit_z)
