"""Strategy contract, pairs strategy, risk manager, kill switch and the shared engine step."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from quantcore.engine.core import EngineCore
from quantcore.engine.orders import orders_from_targets
from quantcore.engine.portfolio import Portfolio
from quantcore.risk.killswitch import KillSwitch, RiskLevel
from quantcore.risk.manager import EngineHealth, RiskManager
from quantcore.strategies.base import BookView, MarketSnapshot, PositionTarget, Strategy, StrategyOutput

from helpers import synthetic_pair_panel
from statarb.config import PairsConfig, RiskConfig
from statarb.strategies.pairs import PairsStrategy

CAPITAL = 1_000_000.0
PANEL, GROUPS, PLANTED = synthetic_pair_panel(seed=5, end="2023-09-29")
DATES = PANEL.adj_close.index[260:]


def make_core(risk: RiskConfig | None = None, strategy: Strategy | None = None, ks_path=None) -> EngineCore:
    cfg = PairsConfig()
    risk = risk or cfg.risk
    cfg = replace(cfg, risk=risk)
    return EngineCore(strategy or PairsStrategy(cfg), RiskManager(risk), KillSwitch(ks_path),
                      Portfolio(CAPITAL), risk)


def run(core: EngineCore, dates, health=None):
    """Minimal engine: orders from the close of t are filled at the close of t+1."""
    results, pending = [], []
    for d in dates:
        px = PANEL.close.loc[d]
        for o in pending:
            core.book.apply_fill(o.position_id, o.symbol, o.shares, float(px[o.symbol]))
        r = core.step(d, PANEL, GROUPS, health)
        results.append(r)
        pending = r.orders
    return results


# -- snapshot: no look-ahead by construction ----------------------------------------------------
def test_snapshot_never_returns_future_data():
    as_of = PANEL.adj_close.index[300]
    snap = MarketSnapshot(as_of, PANEL, GROUPS)
    assert snap.history().adj_close.index[-1] == as_of
    assert snap.history(20).adj_close.shape[0] == 20
    assert snap.close(["SPY"])["SPY"] == PANEL.close.at[as_of, "SPY"]


# -- the pairs strategy end to end ---------------------------------------------------------------
@pytest.fixture(scope="module")
def full_run():
    core = make_core()
    return core, run(core, DATES)


def test_pairs_strategy_trades_planted_pairs_hedged(full_run):
    core, results = full_run
    events = pd.concat([r.output.diagnostics for r in results if r.output is not None and len(r.output.diagnostics)])
    assert (events["event"] == "enter").sum() >= 3
    planted = {f"{a}/{b}" for a, b in PLANTED}
    assert set(events["pair"]) <= planted                      # never trades the noise names
    assert all(r.level == RiskLevel.NORMAL for r in results)
    entries = 0
    for r in results:                                          # every approved entry is roughly dollar neutral
        for pid, legs in (r.decision.targets.items() if r.decision else []):
            if r.decision.reasons.get(pid) == "enter":
                expo = pd.Series({s: q * PANEL.close.at[r.as_of, s] for s, q in legs.items()})
                assert abs(expo.sum()) <= 0.35 * expo.abs().sum()
                entries += 1
    assert entries >= 3
    assert len(core.book.equity_curve) == len(DATES)


def test_entries_respect_pair_size_cap(full_run):
    core, results = full_run
    cap = core.cfg.max_pair_gross_pct
    for r in results:
        for o in r.orders:
            assert abs(o.shares) * PANEL.close.at[r.as_of, o.symbol] <= cap * core.book.capital * 1.5


# -- kill switch and fail-safes -------------------------------------------------------------------
class Exploding(PairsStrategy):
    def __init__(self, cfg, fail_on: int):
        super().__init__(cfg)
        self.calls, self.fail_on = 0, fail_on

    def on_bar(self, snapshot, book):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("bug in strategy")
        return super().on_bar(snapshot, book)


def test_strategy_error_halts_latches_and_survives_restart(tmp_path):
    path = tmp_path / "killswitch.json"
    core = make_core(strategy=Exploding(PairsConfig(), fail_on=5), ks_path=path)
    results = run(core, DATES[:10])
    assert results[4].level == RiskLevel.HALT and "bug in strategy" in results[4].note
    assert all(r.level == RiskLevel.HALT and not r.orders for r in results[5:])
    assert KillSwitch(path).level("pairs") == RiskLevel.HALT       # a restart does not clear it
    KillSwitch(path).reset("pairs", by="test")
    assert KillSwitch(path).level("pairs") == RiskLevel.NORMAL


def test_strategy_error_can_be_set_to_flatten():
    cfg = RiskConfig(on_strategy_error="flatten")
    core = make_core(risk=cfg, strategy=Exploding(replace(PairsConfig(), risk=cfg), fail_on=10**9))
    run(core, DATES[:120])
    assert core.book.positions, "need open positions for this test"
    core.strategy.fail_on = core.strategy.calls + 1
    r = core.step(DATES[120], PANEL, GROUPS)
    assert r.level == RiskLevel.FLATTEN
    held = core.book.holdings()
    closing = {}
    for o in r.orders:
        closing[o.symbol] = closing.get(o.symbol, 0) + o.shares
    assert {s: -q for s, q in held.items() if q} == {s: q for s, q in closing.items() if q}


def test_drawdown_limit_flattens_everything_and_stays_flat():
    core = make_core()
    run(core, DATES[:120])
    assert core.book.positions
    core.book.cash -= 0.12 * CAPITAL                                 # simulate a 12% loss
    r = core.step(DATES[120], PANEL, GROUPS)
    assert r.level == RiskLevel.FLATTEN and r.orders
    assert all(o.reason == "flatten" and o.risk_reducing for o in r.orders)
    for o in r.orders:
        core.book.apply_fill(o.position_id, o.symbol, o.shares, float(PANEL.close.at[DATES[121], o.symbol]))
    later = run(core, DATES[121:140])
    assert not core.book.positions and all(not r.orders for r in later)


def test_broker_disconnect_halts_without_trading():
    core = make_core()
    r = core.step(DATES[0], PANEL, GROUPS, EngineHealth(broker_connected=False))
    assert r.level == RiskLevel.HALT and not r.orders


def test_risk_manager_crash_fails_closed(monkeypatch):
    core = make_core()

    def boom(*a, **k):
        raise ZeroDivisionError("bad")

    monkeypatch.setattr(core.risk, "assess_book", boom)
    r = core.step(DATES[0], PANEL, GROUPS)
    assert r.level == RiskLevel.HALT and "risk manager error" in r.note


def test_killswitch_never_deescalates_and_reduce_does_not_latch():
    ks = KillSwitch()
    ks.trip("pairs", RiskLevel.REDUCE, "x")
    assert ks.level("pairs") == RiskLevel.NORMAL
    ks.trip("pairs", RiskLevel.FLATTEN, "dd")
    ks.trip("pairs", RiskLevel.HALT, "later, milder")
    assert ks.level("pairs") == RiskLevel.FLATTEN
    ks.trip("global", RiskLevel.HALT, "account")
    assert ks.level("other_strategy") == RiskLevel.HALT


# -- risk manager rules -----------------------------------------------------------------------------
class Fixed(Strategy):
    name = "fixed"

    def __init__(self, targets):
        self.targets, self.closed, self.rejected = targets, set(), set()

    def on_bar(self, snapshot, book):
        return StrategyOutput(snapshot.as_of, list(self.targets))

    def on_risk(self, closed, rejected):
        self.closed |= closed
        self.rejected |= rejected


def _review(targets, book=None, risk=None, health=None, day=DATES[50]):
    health = health or EngineHealth()
    rm = RiskManager(risk or RiskConfig())
    book = book or Portfolio(CAPITAL)
    snap = MarketSnapshot(day, PANEL, GROUPS)
    book.mark(day, snap.close(sorted(PANEL.adj_close.columns)))
    assessment = rm.assess_book(book, snap, health)
    return rm.review(StrategyOutput(day, targets), book, snap, assessment)


def _pair(shares_a=500.0, shares_b=-560.0, pid="ENE0A/ENE0B"):
    return PositionTarget(pid, {"ENE0A": shares_a, "ENE0B": shares_b}, "enter")


def test_reduce_mode_refuses_entries_but_allows_exits():
    book = Portfolio(CAPITAL)
    book.apply_fill("FIN0A/FIN0B", "FIN0A", 300, 50.0)
    book.apply_fill("FIN0A/FIN0B", "FIN0B", -330, 45.0)
    book.equity_curve.append((DATES[49], CAPITAL * 1.10))            # 6%+ below the high-water mark
    exit_ = PositionTarget("FIN0A/FIN0B", {"FIN0A": 0.0, "FIN0B": 0.0}, "exit")
    d = _review([_pair(), exit_], book=book)
    assert d.level == RiskLevel.REDUCE
    assert "ENE0A/ENE0B" in d.rejected and "ENE0A/ENE0B" not in d.targets
    assert d.targets["FIN0A/FIN0B"] == {"FIN0A": 0.0, "FIN0B": 0.0}


def test_oversized_entry_is_scaled_keeping_hedge_ratio():
    d = _review([_pair(20_000.0, -22_400.0)])
    legs = d.targets["ENE0A/ENE0B"]
    gross = sum(abs(q) * PANEL.close.at[DATES[50], s] for s, q in legs.items())
    assert gross <= RiskConfig().max_pair_gross_pct * CAPITAL * 1.001
    assert legs["ENE0B"] / legs["ENE0A"] == pytest.approx(-22_400 / 20_000, rel=0.01)


def test_var_limit_refuses_the_entry():
    d = _review([_pair()], risk=RiskConfig(max_var_pct_of_capital=1e-6))
    assert "ENE0A/ENE0B" in d.rejected
    assert any(b.rule == "var" for b in d.breaches)


def test_invalid_strategy_output_halts():
    d = _review([PositionTarget("X/Y", {"ENE0A": float("nan"), "NOPE": 5.0}, "enter")])
    assert d.level == RiskLevel.HALT


def test_leg_imbalance_and_position_loss_close_the_pair():
    book = Portfolio(CAPITAL)
    book.apply_fill("ENE0A/ENE0B", "ENE0A", 400, 50.0)
    book.apply_fill("ENE0A/ENE0B", "ENE0B", -450, 45.0)
    book.apply_fill("ENE0A/ENE0B", "ENE0B", 450, 45.0)                # short leg closed alone
    book.apply_fill("FIN1A/FIN1B", "FIN1A", 1000, 500.0)              # bought far above market: big loss
    book.apply_fill("FIN1A/FIN1B", "FIN1B", -1000, 1.0)
    d = _review([], book=book)
    assert {"ENE0A/ENE0B", "FIN1A/FIN1B"} <= d.closed
    assert all(q == 0 for q in d.targets["ENE0A/ENE0B"].values())
    rules = {b.rule for b in d.breaches}
    assert {"leg_imbalance", "position_loss"} <= rules


def test_missing_prices_close_the_pair_after_n_sessions():
    rm, book = RiskManager(RiskConfig(max_missing_price_sessions=3)), Portfolio(CAPITAL)
    book.apply_fill("P", "ENE0A", 100, 50.0)
    book.apply_fill("P", "ENE0B", -110, 45.0)
    gaps = PANEL.genuine.copy()
    gaps.loc[DATES[10]:DATES[12], "ENE0A"] = False
    panel = replace(PANEL, genuine=gaps)
    closes = [rm.assess_book(book, MarketSnapshot(d, panel, GROUPS), EngineHealth()).close for d in DATES[10:13]]
    assert closes == [set(), set(), {"P"}]


def test_fat_finger_and_runaway_orders_halt():
    rm, book = RiskManager(RiskConfig()), Portfolio(CAPITAL)
    orders = orders_from_targets({"P": {"ENE0A": 1_000_000.0}}, book)
    assert any(b.rule == "fat_finger" for b in rm.check_orders(orders, {"ENE0A": 50.0}, CAPITAL))
    many = orders_from_targets({f"P{i}": {"ENE0A": 1.0} for i in range(61)}, book)
    assert any(b.rule == "order_count" for b in rm.check_orders(many, {"ENE0A": 50.0}, CAPITAL))


def test_rejected_entry_is_reported_back_to_the_strategy():
    strat = Fixed([_pair()])
    core = EngineCore(strat, RiskManager(RiskConfig(max_var_pct_of_capital=1e-6)), KillSwitch(),
                      Portfolio(CAPITAL), RiskConfig())
    r = core.step(DATES[50], PANEL, GROUPS)
    assert not r.orders and strat.rejected == {"ENE0A/ENE0B"}


def test_portfolio_tracks_pair_pnl_and_drawdown():
    book = Portfolio(100_000.0)
    book.apply_fill("P", "A", 100, 10.0, cost=1.0)
    book.apply_fill("P", "B", -50, 20.0, cost=1.0)
    book.mark(pd.Timestamp("2024-01-02"), pd.Series({"A": 11.0, "B": 20.0}))
    assert book.position_pnl("P") == pytest.approx(100 - 2)
    book.mark(pd.Timestamp("2024-01-03"), pd.Series({"A": 9.0, "B": 20.0}))
    assert book.drawdown() == pytest.approx(200 / (100_000 + 98))
    assert np.isclose(book.view().capital, book.equity())
    assert isinstance(book.view(), BookView)


def test_drawdown_reduce_does_not_deadlock_a_flat_book():
    """A flat book cannot earn back a drawdown, so after a cooling-off period the high-water mark resets."""
    core = make_core(strategy=Fixed([]))
    core.step(DATES[0], PANEL, GROUPS)
    core.book.cash -= 0.06 * CAPITAL                                   # realised 6% loss, nothing held
    levels = [core.step(d, PANEL, GROUPS).level for d in DATES[1:40]]
    assert levels[0] == RiskLevel.REDUCE
    rebase = core.risk.cfg.drawdown_rebase_sessions
    assert all(lv == RiskLevel.REDUCE for lv in levels[:rebase])
    assert all(lv == RiskLevel.NORMAL for lv in levels[rebase + 1:])


def test_formation_day_prices_enter_the_kalman_filter_once():
    """New pairs are warmed up on the window *before* today; on_bar then adds today's prices once."""
    from statarb.strategies.pairs.kalman import KalmanHedge
    from statarb.strategies.pairs.strategy import pair_id

    cfg = PairsConfig()
    strat = PairsStrategy(cfg)
    day = DATES[0]
    snap = MarketSnapshot(day, PANEL, GROUPS)
    strat.on_bar(snap, BookView(CAPITAL, {}))
    sc = strat.signal_cfg
    logp = np.log(snap.history(cfg.formation.lookback_sessions).genuine_prices())
    selected = strat.formations[-1].selected
    assert len(selected) > 0
    for r in selected.itertuples():
        pair = logp[[r.y, r.x]].dropna()
        spread = pair[r.y] - r.beta * pair[r.x]
        obs_var = sc.kalman_obs_var if sc.kalman_obs_var is not None else float((spread - r.alpha).var())
        ref = KalmanHedge(sc.kalman_delta, obs_var, init_beta=r.beta, init_alpha=r.alpha)
        for yv, xv in pair.to_numpy():          # every session up to and including today, once each
            ref.update(yv, xv)
        np.testing.assert_allclose(strat.pairs[pair_id(r.y, r.x)].kalman.state, ref.state, rtol=1e-12)
