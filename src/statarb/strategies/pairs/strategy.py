"""Pairs trading strategy: monthly formation, daily Kalman z-score signals, vol-targeted size.

Per session (``on_bar``, after the close):

1. On the first session of a new month, run the formation funnel on data up to today.
   New pairs get a Kalman filter warmed up on the formation window. Pairs that are no
   longer selected *run off*: they keep their exit and stop rules but cannot re-enter (Q-8).
2. For every pair: update the Kalman filter with today's genuine log prices, step the
   signal state machine, and turn its position into share targets:
       entry      size y so the pair's daily P&L stdev = target_pair_daily_vol x capital;
                  x = -beta x y dollars (beta on log prices ~ dollar hedge ratio)
       rebalance  keep y, re-hedge x to the new beta
       otherwise  no target: the position stays exactly as held (no daily resizing, no churn)
3. Return all targets; the engine's risk manager decides what is actually traded.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from quantcore.risk.var import vol_target_notional
from quantcore.strategies.base import BookView, MarketSnapshot, PositionTarget, Strategy, StrategyOutput

from statarb.config import PairsConfig

from .formation import FormationResult, run_formation
from .kalman import KalmanHedge
from .signals import PairSignal

log = logging.getLogger(__name__)
TRADE_EVENTS = {"enter", "exit", "stop", "time_stop", "rebalance"}


def pair_id(a: str, b: str) -> str:
    """Order-independent id: formation may pick either leg as the dependent one in different months."""
    return "/".join(sorted((a, b)))


@dataclass
class PairState:
    pair_id: str
    y: str
    x: str
    half_life: float
    spread_vol: float                  # stdev of daily change in log spread over the formation window
    kalman: KalmanHedge
    signal: PairSignal
    formed: pd.Timestamp
    errors: deque = field(default_factory=deque)   # recent Kalman forecast errors, for z scaling
    retiring: bool = False

    def zscore(self, error: float) -> float:
        """Standardise with the *previous* errors only, then remember this one."""
        past = np.asarray(self.errors, dtype=float)
        sd = past.std(ddof=1) if len(past) >= 20 else np.nan
        self.errors.append(error)
        return float(error / sd) if sd and sd > 0 else np.nan


class PairsStrategy(Strategy):
    name = "pairs"

    def __init__(self, cfg: PairsConfig):
        self.cfg = cfg
        self.pairs: dict[str, PairState] = {}
        self.last_formation: pd.Timestamp | None = None
        self.formations: list[FormationResult] = []

    # -- formation --------------------------------------------------------------------------
    def _needs_formation(self, as_of: pd.Timestamp) -> bool:
        last = self.last_formation
        return last is None or (as_of.year, as_of.month) != (last.year, last.month)

    def select(self, snapshot: MarketSnapshot) -> FormationResult:
        """The month's pairs. Overridden by the random-pair null model (Monte Carlo)."""
        return run_formation(snapshot.history(), snapshot.groups, snapshot.as_of, self.cfg)

    def _form(self, snapshot: MarketSnapshot) -> None:
        sc = self.cfg.signals
        result = self.select(snapshot)
        self.formations.append(result)
        self.last_formation = snapshot.as_of
        window = snapshot.history(self.cfg.formation.lookback_sessions)
        logp = np.log(window.genuine_prices())
        chosen = {pair_id(r.y, r.x): r for r in result.selected.itertuples()}

        for pid, st in list(self.pairs.items()):
            if pid not in chosen:
                if st.signal.position == 0:
                    del self.pairs[pid]
                else:
                    st.retiring = True
        for pid, r in chosen.items():
            if pid in self.pairs:
                self.pairs[pid].retiring = False
                continue
            pair = logp[[r.y, r.x]].dropna()
            spread = pair[r.y] - r.beta * pair[r.x]
            obs_var = sc.kalman_obs_var if sc.kalman_obs_var is not None else float((spread - r.alpha).var())
            kf = KalmanHedge(sc.kalman_delta, obs_var, init_beta=r.beta, init_alpha=r.alpha)
            errors: deque = deque(maxlen=sc.zscore_window)
            for yv, xv in pair.to_numpy():
                errors.append(kf.update(yv, xv).error)  # warm-up: filter state and z scale ready on day 1
            self.pairs[pid] = PairState(pid, r.y, r.x, float(r.half_life), float(spread.diff().std()), kf,
                                        PairSignal(sc, float(r.half_life)), snapshot.as_of, errors)
        log.info("formation %s: %d pairs active (%d running off)", snapshot.as_of.date(),
                 len(self.pairs), sum(st.retiring for st in self.pairs.values()))

    # -- daily ------------------------------------------------------------------------------
    def on_bar(self, snapshot: MarketSnapshot, book: BookView) -> StrategyOutput:
        if self._needs_formation(snapshot.as_of):
            self._form(snapshot)
        symbols = sorted({s for st in self.pairs.values() for s in (st.y, st.x)})
        logp = snapshot.genuine_log_price(symbols)
        close = snapshot.close(symbols)
        moved = snapshot.large_move(symbols)

        targets, diag = [], []
        for pid, st in list(self.pairs.items()):
            z = beta = np.nan
            if pd.notna(logp[st.y]) and pd.notna(logp[st.x]):
                k = st.kalman.update(logp[st.y], logp[st.x])
                z, beta = st.zscore(k.error), k.beta
            s = st.signal.step(z, beta, large_move=bool(moved[st.y] or moved[st.x]),
                               allow_entry=snapshot.allow_new_entries and not st.retiring)
            if s.event in TRADE_EVENTS:  # otherwise no target: the position stays exactly as held
                held = book.positions.get(pid, {})
                shares = self._size(st, s.position, s.beta_held, s.event, close, book.capital, held)
                targets.append(PositionTarget(pid, shares, s.event))
            diag.append({"pair": pid, "z": z, "beta": beta, "position": s.position, "event": s.event,
                         "retiring": st.retiring})
            if st.retiring and s.position == 0:
                del self.pairs[pid]
        return StrategyOutput(snapshot.as_of, targets, pd.DataFrame(diag))

    def _size(self, st: PairState, position: int, beta: float, event: str, close: pd.Series,
              capital: float, held: dict[str, float]) -> dict[str, float]:
        if position == 0:
            return {st.y: 0.0, st.x: 0.0}
        py, px = close.get(st.y), close.get(st.x)
        if not (pd.notna(py) and pd.notna(px) and py > 0 and px > 0):
            return {st.y: held.get(st.y, 0.0), st.x: held.get(st.x, 0.0)}
        if event == "rebalance" and held.get(st.y):
            y_shares = held[st.y]                    # what was actually filled, after any risk resizing
        else:
            notional = vol_target_notional(st.spread_vol, capital, self.cfg.risk.target_pair_daily_vol)
            y_shares = float(np.trunc(position * notional / py))
        x_shares = float(np.trunc(-beta * y_shares * py / px))
        return {st.y: y_shares, st.x: x_shares}

    # -- risk feedback ------------------------------------------------------------------------
    def on_risk(self, closed: set[str], rejected: set[str]) -> None:
        for pid in closed | rejected:
            st = self.pairs.get(pid)
            if st is None:
                continue
            st.signal.force_flat(cooldown=pid in closed)
            if st.retiring:
                del self.pairs[pid]

    def state(self) -> dict:
        return {"last_formation": str(self.last_formation),
                "pairs": {pid: {"position": st.signal.position, "beta_held": st.signal.beta_held,
                                "retiring": st.retiring} for pid, st in self.pairs.items()}}

    def formation_log(self) -> pd.DataFrame:
        """One row per monthly formation: funnel counts, number selected and the selected pair ids."""
        rows = []
        for f in self.formations:
            funnel = {str(r.stage).split()[0]: int(r.count) for r in f.funnel.itertuples()}
            ids = sorted("/".join(sorted((r.y, r.x))) for r in f.selected.itertuples())
            rows.append({"as_of": f.as_of, **funnel, "selected": len(f.selected), "pairs": ";".join(ids)})
        return pd.DataFrame(rows)
