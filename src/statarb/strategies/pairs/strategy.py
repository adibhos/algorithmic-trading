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
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd
from quantcore.engine.costs import spread_bps_frame
from quantcore.risk.var import vol_target_notional
from quantcore.strategies.base import BookView, MarketSnapshot, PositionTarget, Strategy, StrategyOutput

from statarb.config import PairsConfig

from .formation import FormationResult, run_formation
from .kalman import KalmanHedge
from .signals import PairSignal
from .tuning import TuneResult, tune_cached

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
        self.signal_cfg = cfg.signals            # this month's thresholds (v2: chosen by CV each formation)
        self.tunings: list[TuneResult] = []

    # -- formation --------------------------------------------------------------------------
    def _needs_formation(self, as_of: pd.Timestamp) -> bool:
        last = self.last_formation
        return last is None or (as_of.year, as_of.month) != (last.year, last.month)

    def select(self, snapshot: MarketSnapshot) -> FormationResult:
        """The month's pairs. Overridden by the random-pair null model (Monte Carlo)."""
        return run_formation(snapshot.history(), snapshot.groups, snapshot.as_of, self.cfg)

    def tune(self, snapshot: MarketSnapshot, result: FormationResult, logp: pd.DataFrame,
             window) -> TuneResult | None:
        """v2: cross-validate the thresholds on the window's Engle-Granger pool (docs/preregistration_v2.md)."""
        pool = result.pairs[result.pairs["eg_pvalue"].notna()] if "eg_pvalue" in result.pairs else result.pairs
        if pool.empty:
            return None
        as_of = snapshot.as_of
        close = window.close.loc[as_of]
        if self.cfg.costs.spread_model == "flat":
            spread = pd.Series(self.cfg.costs.assumed_spread_bps, index=close.index)
        else:
            spread = spread_bps_frame(window.dollar_volume, self.cfg.costs).iloc[-1]
        return tune_cached(logp, close, spread, pool.reset_index(drop=True), self.cfg, as_of)

    def _form(self, snapshot: MarketSnapshot) -> None:
        result = self.select(snapshot)
        self.formations.append(result)
        self.last_formation = snapshot.as_of
        window = snapshot.history(self.cfg.formation.lookback_sessions)
        logp = np.log(window.genuine_prices())
        if self.cfg.tuning.enabled:
            tuned = self.tune(snapshot, result, logp, window)
            entry, exit_, stop = tuned.chosen if tuned is not None else (
                self.cfg.signals.entry_z, self.cfg.signals.exit_z, self.cfg.signals.stop_z)
            self.signal_cfg = replace(self.cfg.signals, entry_z=entry, exit_z=exit_, stop_z=stop)
            if tuned is not None:
                self.tunings.append(tuned)
            for st in self.pairs.values():       # the month's thresholds apply to every pair held
                st.signal.cfg = self.signal_cfg
        sc = self.signal_cfg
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
            # Warm-up on the window *before* today: on_bar feeds today's prices to the filter right after
            # formation, so including them here would count today's observation twice.
            for yv, xv in pair.loc[pair.index < snapshot.as_of].to_numpy():
                errors.append(kf.update(yv, xv).error)  # filter state and z scale ready on day 1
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

    def tuning_log(self) -> pd.DataFrame:
        """One row per formation with CV: chosen and best setting, margin, SE, pool size, trades."""
        rows = []
        for t in self.tunings:
            c = t.choice
            means = c.mean_scores
            rows.append({"as_of": t.as_of, "chosen": "/".join(f"{v:g}" for v in t.chosen),
                         "best": "/".join(f"{v:g}" for v in c.best), "overruled": c.overruled,
                         "margin": c.margin, "se": c.se, "default_score": means[c.default],
                         "best_score": means[c.best], "pool": t.pool_size,
                         "default_trades": t.trades[c.default], "chosen_trades": t.trades[c.chosen]})
        return pd.DataFrame(rows)

    def formation_log(self) -> pd.DataFrame:
        """One row per monthly formation: funnel counts, number selected and the selected pair ids."""
        rows = []
        for f in self.formations:
            funnel = {str(r.stage).split()[0]: int(r.count) for r in f.funnel.itertuples()}
            ids = sorted("/".join(sorted((r.y, r.x))) for r in f.selected.itertuples())
            rows.append({"as_of": f.as_of, **funnel, "selected": len(f.selected), "pairs": ";".join(ids)})
        out = pd.DataFrame(rows)
        if self.tunings and len(out):                # v2: the month's CV choice next to its funnel
            tl = self.tuning_log().add_prefix("cv_").rename(columns={"cv_as_of": "as_of"})
            out = out.merge(tl, on="as_of", how="left")
        return out
