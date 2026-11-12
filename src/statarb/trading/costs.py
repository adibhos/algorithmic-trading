"""Interactive Brokers US-equity transaction-cost model.

Costs per order = commission (with IBKR's per-order minimum and 1% cap)
                + venue / clearing fees (tiered plan)
                + regulatory fees on sells (FINRA TAF, SEC Section 31)
                + half the bid-ask spread + slippage (market impact)
and per position: short-borrow fee for the days held.

The per-order minimum makes small orders disproportionately expensive, which is why
the signal layer avoids small re-hedges. Default rates live in ``CostConfig`` and
must be checked against IBKR's current schedule.
"""

from __future__ import annotations

from statarb.config import CostConfig


def commission(shares: float, price: float, cfg: CostConfig, sell: bool = False) -> float:
    """Broker + exchange + regulatory fees for one order, in dollars."""
    shares = abs(shares)
    if shares == 0:
        return 0.0
    value = shares * price
    if cfg.plan == "tiered":
        broker = max(shares * cfg.tiered_per_share, cfg.tiered_min)
        fees = shares * (cfg.exchange_per_share + cfg.clearing_per_share)
    elif cfg.plan == "fixed":
        broker = max(shares * cfg.fixed_per_share, cfg.fixed_min)
        fees = 0.0  # bundled into the fixed rate
    else:
        raise ValueError(f"unknown IBKR plan {cfg.plan!r}")
    broker = min(broker, cfg.max_pct_of_value * value)
    regulatory = 0.0
    if sell:
        regulatory = min(shares * cfg.finra_taf_per_share, cfg.finra_taf_max) + value * cfg.sec_fee_rate
    return broker + fees + regulatory


def order_cost(shares: float, price: float, spread_bps: float, cfg: CostConfig, sell: bool = False) -> float:
    """All-in cost of one order: fees plus crossing half the spread plus slippage."""
    value = abs(shares) * price
    return commission(shares, price, cfg, sell) + value * (spread_bps / 2.0 + cfg.slippage_bps) / 1e4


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
