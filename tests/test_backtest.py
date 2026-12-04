"""Walk-forward backtester: accounting, timing (no look-ahead), costs, dividends, metrics."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from quantcore.analysis.performance import annual_returns, drawdown_series, max_drawdown_duration, summary
from quantcore.data.universe import snapshots_from_date_added, snapshots_to_intervals
from quantcore.engine.backtest import Backtester, with_backtest
from quantcore.engine.report import write_report
from quantcore.strategies.base import PositionTarget, Strategy, StrategyOutput

from helpers import synthetic_pair_panel
from statarb.config import CostConfig, PairsConfig
from statarb.strategies.pairs import PairsStrategy

BASE, GROUPS, PLANTED = synthetic_pair_panel(seed=5, end="2023-09-29")
OPEN = BASE.close * np.exp(np.random.default_rng(1).normal(0, 0.002, BASE.close.shape))
PANEL = replace(BASE, open=OPEN, dividend=BASE.close * 0.0)
START = str(PANEL.close.index[260].date())
CFG = with_backtest(PairsConfig(), start=START)


@pytest.fixture(scope="module")
def result():
    return Backtester(CFG, PANEL, GROUPS, strategy_factory=PairsStrategy).run()


# -- accounting -----------------------------------------------------------------------------------
def test_runs_every_session_and_trades(result):
    sessions = PANEL.close.index[PANEL.close.index >= pd.Timestamp(START)]
    assert list(result.daily.index) == list(sessions)
    assert len(result.round_trips) >= 5
    assert set(result.round_trips["position_id"]) <= {f"{a}/{b}" for a, b in PLANTED}


def test_pnl_adds_up(result):
    """Every dollar of equity change is explained by closed trades plus positions still open."""
    explained = result.round_trips["pnl"].sum() + result.open_positions["pnl"].sum()
    assert result.equity.iloc[-1] - CFG.backtest.capital == pytest.approx(explained, abs=0.01)


def test_costs_are_charged_and_reconcile(result):
    assert result.fills["cost"].gt(0).all()
    assert result.daily["costs"].sum() == pytest.approx(result.fills["cost"].sum())
    free = replace(CFG, costs=CostConfig(tiered_per_share=0, tiered_min=0, exchange_per_share=0,
                                         clearing_per_share=0, finra_taf_per_share=0, sec_fee_rate=0,
                                         slippage_bps=0, borrow_rate_annual=0, assumed_spread_bps=0.0),
                   formation=replace(CFG.formation, min_cost_coverage=0.0))
    no_cost = Backtester(free, PANEL, GROUPS, strategy_factory=PairsStrategy).run()
    assert no_cost.fills["cost"].sum() == 0
    assert result.equity.iloc[-1] < no_cost.equity.iloc[-1]


# -- timing: no look-ahead --------------------------------------------------------------------------
def test_orders_fill_at_the_next_open_never_the_same_close(result):
    f = result.fills
    assert (f["date"] > f["decided"]).all()
    for r in f.head(50).itertuples():
        assert r.price == pytest.approx(PANEL.open.at[r.date, r.symbol])


def test_future_prices_cannot_change_past_results(result):
    cut = PANEL.close.index[330]
    shock = pd.DataFrame(1.0, index=PANEL.close.index, columns=PANEL.close.columns)
    shock.loc[cut:] = np.exp(np.random.default_rng(9).normal(0, 0.05, shock.loc[cut:].shape)).cumprod(axis=0)
    shocked = replace(PANEL, adj_close=PANEL.adj_close * shock, close=PANEL.close * shock,
                      open=PANEL.open * shock, log_returns=np.log(PANEL.adj_close * shock).diff())
    other = Backtester(CFG, shocked, GROUPS, strategy_factory=PairsStrategy).run()
    before = result.daily.index < cut
    pd.testing.assert_series_equal(result.equity[before], other.equity[before])


def test_next_close_mode_fills_at_close():
    cfg = with_backtest(CFG, fill="next_close")
    r = Backtester(cfg, PANEL, GROUPS, strategy_factory=PairsStrategy).run(end=PANEL.close.index[340])
    for row in r.fills.head(20).itertuples():
        assert row.price == pytest.approx(PANEL.close.at[row.date, row.symbol])


# -- dividends, borrow and unfillable orders, with a strategy that holds a fixed book ---------------
class Hold(Strategy):
    name = "hold"

    def __init__(self, legs):
        self.legs, self.sent = legs, False

    def on_bar(self, snapshot, book):
        if self.sent:
            return StrategyOutput(snapshot.as_of, [])
        self.sent = True
        return StrategyOutput(snapshot.as_of, [PositionTarget("P", dict(self.legs), "enter")])

    def on_risk(self, closed, rejected):
        pass


def test_dividends_paid_on_shorts_received_on_longs_and_borrow_charged():
    dates = PANEL.close.index
    a, b = PLANTED[0]
    div = PANEL.dividend.copy()
    ex = dates[275]
    div.loc[ex, a], div.loc[ex, b] = 1.0, 2.0
    panel = replace(PANEL, dividend=div)
    cfg = with_backtest(CFG, start=str(dates[270].date()))
    r = Backtester(cfg, panel, GROUPS, strategy_factory=lambda c: Hold({a: 100.0, b: -100.0})).run(end=dates[280])
    assert r.daily.at[ex, "dividends"] == pytest.approx(100 * 1.0 - 100 * 2.0)
    assert r.daily["borrow"].iloc[2:].gt(0).all()          # the short leg pays borrow every night


def test_order_without_a_price_is_retried_then_dropped():
    dates = PANEL.close.index
    a, b = PLANTED[0]
    gone = PANEL.open.copy(), PANEL.close.copy()
    for frame in gone:
        frame.loc[dates[271]:, b] = np.nan
    panel = replace(PANEL, open=gone[0], close=gone[1])
    cfg = with_backtest(CFG, start=str(dates[270].date()), max_fill_delay=3)
    r = Backtester(cfg, panel, GROUPS, strategy_factory=lambda c: Hold({a: 100.0, b: -100.0})).run(end=dates[285])
    assert set(r.fills["symbol"]) == {a}
    assert (r.risk_events["kind"] == "unfilled").sum() == 1


# -- reporting and metrics ----------------------------------------------------------------------------
def test_report_writes_all_outputs(result, tmp_path):
    m = write_report(result, CFG, tmp_path)
    for f in ("daily.csv", "fills.csv", "round_trips.csv", "metrics.json", "summary.md", "annual_returns.csv"):
        assert (tmp_path / f).exists()
    assert np.isfinite(m["sharpe"]) and m["round_trips"] == len(result.round_trips)


def test_performance_metrics_on_known_series():
    idx = pd.bdate_range("2020-01-01", periods=253)
    eq = pd.Series(100 * 1.001 ** np.arange(253), index=idx)
    m = summary(eq)
    assert m["total_return"] == pytest.approx(1.001 ** 252 - 1)
    assert m["max_drawdown"] == 0 and m["pct_positive_days"] == 1
    dd = pd.Series([100, 120, 90, 95, 130, 117], index=pd.bdate_range("2020-01-01", periods=6), dtype=float)
    assert drawdown_series(dd).min() == pytest.approx(-0.25)
    assert max_drawdown_duration(dd) == 2
    assert summary(dd)["max_drawdown"] == pytest.approx(-0.25)
    yr = annual_returns(pd.Series([100.0, 110.0, 121.0], index=pd.to_datetime(["2020-01-02", "2020-12-31",
                                                                              "2021-12-31"])))
    assert yr["strategy"].round(6).tolist() == [0.1, 0.1]


def test_benchmark_beta_of_a_levered_copy_is_the_leverage():
    idx = pd.bdate_range("2020-01-01", periods=300)
    r = np.random.default_rng(0).normal(0, 0.01, 300)
    bench = pd.Series(100 * np.cumprod(1 + r), index=idx)
    strat = pd.Series(100 * np.cumprod(1 + 0.5 * r), index=idx)
    assert summary(strat, bench)["beta_to_benchmark"] == pytest.approx(0.5)


# -- point-in-time membership backfill -----------------------------------------------------------------
def test_members_become_eligible_only_from_their_date_added():
    cons = pd.DataFrame({"symbol": ["OLD", "NEW", "UNK"], "index": "sp500",
                         "date_added": pd.to_datetime(["1990-01-01", "2015-06-01", None])})
    snaps = snapshots_from_date_added(cons, "2010-01-01", "2026-01-01")
    iv = snapshots_to_intervals(snaps).set_index("symbol")
    assert iv.at["OLD", "start"] == pd.Timestamp("2010-01-01")
    assert iv.at["UNK", "start"] == pd.Timestamp("2010-01-01")
    assert iv.at["NEW", "start"] == pd.Timestamp("2015-06-01")
    assert iv["end"].isna().all()
