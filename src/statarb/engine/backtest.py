"""Walk-forward backtest engine: replays history one session at a time through ``EngineCore``.

Walk-forward by construction. The strategy re-forms its pairs every month from the trailing
``formation.lookback_sessions`` only, then trades them on the following, unseen sessions.
Every input it gets is a :class:`MarketSnapshot` truncated at the current close, so no
parameter, pair or hedge ratio is ever fitted on data from the period it is traded in.

Per session ``d``:

    1. dividends and borrow fees on the book held overnight into d
    2. fill yesterday's orders at the open of d (or close of d), paying IBKR costs
    3. EngineCore.step(d): mark to close, kill switch, risk, strategy, orders for d+1
    4. record equity, exposure and the risk level

Everything a live engine would add (broker, reconciliation, rejections) is absent; everything
that decides *what* to trade is the same code that would run live.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from statarb.config import PipelineConfig
from statarb.data.panel import PricePanel
from statarb.risk.killswitch import KillSwitch, RiskLevel
from statarb.risk.manager import RiskManager
from statarb.strategies.base import Strategy
from statarb.strategies.pairs import PairsStrategy

from .core import EngineCore
from .costs import order_cost, spread_bps_frame
from .orders import Order
from .portfolio import Portfolio

log = logging.getLogger(__name__)


@dataclass
class _Pending:
    order: Order
    decided: pd.Timestamp
    tries: int = 0


@dataclass
class _Trip:
    """Running tally for one position from its first fill until it is flat again."""

    position_id: str
    opened: pd.Timestamp
    entry_event: str
    trading_pnl: float = 0.0     # fills (incl. costs) + dividends + borrow
    costs: float = 0.0
    borrow: float = 0.0
    dividends: float = 0.0
    gross_entry: float = 0.0     # $ gross of the first fills, for return on notional


@dataclass
class BacktestResult:
    daily: pd.DataFrame                  # one row per session: equity, exposure, costs, level, ...
    fills: pd.DataFrame                  # every simulated execution
    round_trips: pd.DataFrame            # one row per closed position
    risk_events: pd.DataFrame            # non-trivial breaches and kill-switch changes
    formations: pd.DataFrame             # funnel counts per monthly formation
    capital: float
    open_positions: pd.DataFrame = field(default_factory=pd.DataFrame)  # still held at the end, with P&L
    benchmark: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))  # total-return index

    @property
    def equity(self) -> pd.Series:
        return self.daily["equity"]


class Backtester:
    def __init__(self, cfg: PipelineConfig, panel: PricePanel, groups: pd.Series,
                 strategy_factory: Callable[[PipelineConfig], Strategy] = PairsStrategy):
        if cfg.backtest.fill not in ("next_open", "next_close"):
            raise ValueError(f"backtest.fill must be next_open or next_close, not {cfg.backtest.fill!r}")
        self.cfg, self.panel, self.groups = cfg, panel, groups
        self.strategy_factory = strategy_factory
        self.spread = (None if cfg.formation.spread_model == "flat"
                       else spread_bps_frame(panel.dollar_volume, cfg.formation))

    # -- helpers -------------------------------------------------------------------------------
    def _fill_price(self, day: pd.Timestamp, symbol: str) -> float:
        p = self.panel
        if self.cfg.backtest.fill == "next_open" and p.open is not None and symbol in p.open.columns:
            px = p.open.at[day, symbol]
            if pd.notna(px) and px > 0:
                return float(px)
        px = p.close.at[day, symbol] if symbol in p.close.columns else np.nan
        return float(px) if pd.notna(px) and px > 0 else np.nan

    # -- main loop -----------------------------------------------------------------------------
    def run(self, start: str | pd.Timestamp | None = None, end: str | pd.Timestamp | None = None,
            progress: Callable[[pd.Timestamp, Portfolio], None] | None = None) -> BacktestResult:
        cfg, bt, panel = self.cfg, self.cfg.backtest, self.panel
        start = pd.Timestamp(start or bt.start)
        end = pd.Timestamp(end or bt.end or panel.close.index[-1])
        sessions = panel.close.index[(panel.close.index >= start) & (panel.close.index <= end)]
        if len(sessions) < 2:
            raise ValueError(f"no sessions between {start.date()} and {end.date()}")

        strategy = self.strategy_factory(cfg)
        book = Portfolio(bt.capital)
        ks = KillSwitch()                      # in memory: a backtest never touches the live kill switch
        core = EngineCore(strategy, RiskManager(cfg.risk), ks, book, cfg.risk)
        spread_bps = cfg.formation.assumed_spread_bps

        pending: list[_Pending] = []
        trips: dict[str, _Trip] = {}
        daily, fills, closed_trips, events = [], [], [], []
        latched_since: pd.Timestamp | None = None
        prev_day: pd.Timestamp | None = None

        for day in sessions:
            costs_today = borrow_today = divs_today = 0.0

            # 1. overnight cash flows on the book held into today
            if prev_day is not None and book.positions:
                nights = (day - prev_day).days
                div_row = panel.dividend.loc[day] if panel.dividend is not None else None
                for pid, legs in book.positions.items():
                    for sym, q in legs.items():
                        if not q:
                            continue
                        flow = 0.0
                        if div_row is not None:
                            d = div_row.get(sym, 0.0)
                            if pd.notna(d) and d:
                                flow += q * float(d)           # long receives, short pays
                                divs_today += q * float(d)
                                trips[pid].dividends += q * float(d)
                        if q < 0:
                            fee = -q * book.prices.get(sym, 0.0) * cfg.costs.borrow_rate_annual * nights / 360.0
                            flow -= fee
                            borrow_today += fee
                            trips[pid].borrow += fee
                        if flow:
                            book.apply_cash(pid, flow)
                            trips[pid].trading_pnl += flow

            # 2. fill yesterday's orders
            still: list[_Pending] = []
            for p in pending:
                o = p.order
                px = self._fill_price(day, o.symbol)
                if not np.isfinite(px):
                    p.tries += 1
                    if p.tries < bt.max_fill_delay:
                        still.append(p)
                    else:
                        events.append({"date": day, "kind": "unfilled", "position_id": o.position_id,
                                       "detail": f"{o.symbol} {o.shares:+.0f}: no price for {p.tries} sessions"})
                    continue
                bps = spread_bps
                if self.spread is not None and o.symbol in self.spread.columns:
                    bps = float(self.spread.at[day, o.symbol])
                cost = order_cost(o.shares, px, bps, cfg.costs, sell=o.shares < 0)
                was_open = o.position_id in book.positions
                book.apply_fill(o.position_id, o.symbol, o.shares, px, cost)
                trip = trips.get(o.position_id)
                if trip is None or not was_open:
                    trip = trips[o.position_id] = _Trip(o.position_id, day, o.reason)
                if trip.opened == day:
                    trip.gross_entry += abs(o.shares) * px
                trip.trading_pnl += -o.shares * px - cost
                trip.costs += cost
                costs_today += cost
                fills.append({"date": day, "decided": p.decided, "position_id": o.position_id,
                              "symbol": o.symbol, "shares": o.shares, "price": px, "cost": cost,
                              "reason": o.reason})
                if o.position_id not in book.positions:   # flat again: the round trip is complete
                    t = trips.pop(o.position_id)
                    closed_trips.append({
                        "position_id": t.position_id, "opened": t.opened, "closed": day,
                        "sessions": int(sessions.get_loc(day) - sessions.get_loc(t.opened))
                        if t.opened in sessions else np.nan,
                        "entry_event": t.entry_event, "exit_event": o.reason, "pnl": t.trading_pnl,
                        "costs": t.costs, "borrow": t.borrow, "dividends": t.dividends,
                        "gross_entry": t.gross_entry,
                        "return_on_gross": t.trading_pnl / t.gross_entry if t.gross_entry else np.nan})
            pending = still

            # 3. one engine session (backtest: simulate the human reset of a latched stop)
            if latched_since is not None and ks.level(core.scope) >= RiskLevel.HALT:
                if sessions.get_loc(day) - sessions.get_loc(latched_since) >= cfg.risk.backtest_reset_after_sessions:
                    ks.reset(core.scope, by="backtest")
                    events.append({"date": day, "kind": "reset", "position_id": None,
                                   "detail": f"simulated human reset after {cfg.risk.backtest_reset_after_sessions}"
                                             " sessions"})
                    latched_since = None
            result = core.step(day, panel, self.groups)
            if result.level >= RiskLevel.HALT and latched_since is None:
                latched_since = day
                events.append({"date": day, "kind": result.level.name, "position_id": None, "detail": result.note})
            for b in result.breaches:
                if b.rule not in ("size_cap",):
                    events.append({"date": day, "kind": b.rule, "position_id": b.position_id, "detail": b.detail})
            # A new order for the same leg supersedes the old one (targets are absolute, not deltas).
            pending = [p for p in pending
                       if (p.order.position_id, p.order.symbol) not in {(o.position_id, o.symbol)
                                                                        for o in result.orders}]
            pending += [_Pending(o, day) for o in result.orders]

            # 4. record
            expo = book.exposures()
            daily.append({"date": day, "equity": book.equity(), "cash": book.cash,
                          "gross": float(expo.abs().sum()), "net": float(expo.sum()),
                          "positions": len(book.positions), "orders": len(result.orders),
                          "costs": costs_today, "borrow": borrow_today, "dividends": divs_today,
                          "level": result.level.name})
            prev_day = day
            if progress is not None:
                progress(day, book)

        formations = pd.DataFrame()
        if isinstance(strategy, PairsStrategy) and strategy.formations:
            rows = []
            for f in strategy.formations:
                funnel = {str(r.stage).split()[0]: int(r.count) for r in f.funnel.itertuples()}
                ids = sorted("/".join(sorted((r.y, r.x))) for r in f.selected.itertuples())
                rows.append({"as_of": f.as_of, **funnel, "selected": len(f.selected), "pairs": ";".join(ids)})
            formations = pd.DataFrame(rows)

        bench = pd.Series(dtype=float)
        if bt.benchmark in panel.adj_close.columns:
            b = panel.adj_close[bt.benchmark].loc[sessions].ffill()
            bench = bt.capital * b / b.dropna().iloc[0]

        return BacktestResult(
            daily=pd.DataFrame(daily).set_index("date"),
            fills=pd.DataFrame(fills, columns=["date", "decided", "position_id", "symbol", "shares", "price",
                                               "cost", "reason"]),
            round_trips=pd.DataFrame(closed_trips, columns=[
                "position_id", "opened", "closed", "sessions", "entry_event", "exit_event", "pnl", "costs",
                "borrow", "dividends", "gross_entry", "return_on_gross"]),
            risk_events=pd.DataFrame(events, columns=["date", "kind", "position_id", "detail"]),
            formations=formations, capital=bt.capital, benchmark=bench,
            open_positions=pd.DataFrame(
                [{"position_id": pid, "opened": trips[pid].opened if pid in trips else pd.NaT,
                  "legs": dict(legs), "pnl": book.position_pnl(pid)} for pid, legs in book.positions.items()],
                columns=["position_id", "opened", "legs", "pnl"]))


def with_backtest(cfg: PipelineConfig, **overrides) -> PipelineConfig:
    """Copy of ``cfg`` with some ``backtest`` fields replaced (CLI flags, tests)."""
    return replace(cfg, backtest=replace(cfg.backtest, **{k: v for k, v in overrides.items() if v is not None}))
