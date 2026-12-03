"""Trade rules for one pair: a small state machine designed to limit turnover.

Position convention: +1 = long the spread (long y, short beta*x), -1 = short the spread.

Controls on trading sensitivity, and what each one prevents:

==========================  ===============================================================
entry_z / exit_z gap        Hysteresis: a z-score hovering near one threshold cannot
                            flip the position back and forth.
stop_z                      Exit when the spread diverges far beyond normal: likely broken.
time stop                   Exit after k x half-life sessions: reversion that slow means the
                            model is wrong, and borrow costs keep accruing.
cooldown                    No re-entry for N sessions after a stop / time stop.
breakdown block             No new entries for N sessions after a large idiosyncratic move
                            (earnings, M&A) on either leg.
rebalance band              Re-hedge only when the Kalman beta drifts > band from the beta
                            actually held; otherwise daily beta noise would trigger trades.
==========================  ===============================================================

Signals are computed at the close of day t and are meant to be executed at t+1.

:class:`PairSignal` is the one implementation: the strategy steps it once a session,
and :func:`generate_signals` (research) loops over it.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from statarb.config import SignalConfig


@dataclass(frozen=True)
class SignalStep:
    position: int          # -1, 0, +1
    beta_held: float       # hedge ratio the book should hold (NaN when flat)
    event: str             # "", enter, exit, stop, time_stop, rebalance, no_data, forced_exit


class PairSignal:
    """Incremental state machine for one pair."""

    def __init__(self, cfg: SignalConfig, half_life: float):
        self.cfg = cfg
        self.max_hold = (cfg.max_holding_half_lives * half_life if half_life and half_life > 0
                         else float("inf"))
        self.position = 0
        self.beta_held = float("nan")
        self.held_for = 0
        self.cooldown = 0
        self.block = 0

    def step(self, z: float, beta: float, large_move: bool = False, allow_entry: bool = True) -> SignalStep:
        cfg = self.cfg
        if large_move:
            self.block = cfg.breakdown_lookback
        blocked = self.block > 0
        self.block = max(self.block - 1, 0)
        if pd.isna(z) or pd.isna(beta):
            return SignalStep(self.position, self.beta_held, "no_data")

        event = ""
        if self.position == 0:
            if self.cooldown > 0:
                self.cooldown -= 1
            elif allow_entry and not blocked and cfg.entry_z <= abs(z) < cfg.stop_z:
                self.position = -1 if z > 0 else 1
                self.beta_held, self.held_for, event = beta, 0, "enter"
        else:
            self.held_for += 1
            reverted = (self.position == 1 and z >= -cfg.exit_z) or (self.position == -1 and z <= cfg.exit_z)
            if abs(z) >= cfg.stop_z:
                self.position, event, self.cooldown = 0, "stop", cfg.cooldown_sessions
            elif reverted:
                self.position, event = 0, "exit"
            elif self.held_for >= self.max_hold:
                self.position, event, self.cooldown = 0, "time_stop", cfg.cooldown_sessions
            elif abs(beta - self.beta_held) > cfg.rebalance_band * max(abs(self.beta_held), 1e-9):
                self.beta_held, event = beta, "rebalance"
            if self.position == 0:
                self.beta_held = float("nan")
        return SignalStep(self.position, self.beta_held, event)

    def force_flat(self, cooldown: bool = True) -> None:
        """Called when risk management closes the pair or rejects an entry."""
        self.position, self.beta_held, self.held_for = 0, float("nan"), 0
        if cooldown:
            self.cooldown = self.cfg.cooldown_sessions


def generate_signals(zscore: pd.Series, beta: pd.Series, half_life: float, cfg: SignalConfig,
                     blocked: pd.Series | None = None) -> pd.DataFrame:
    """Vectorised wrapper: per-session ``position``, ``beta_held`` and ``event``.

    ``blocked`` is a precomputed entry block (e.g. :func:`breakdown_block`), applied as-is.
    """
    idx = zscore.index
    blocked = (blocked.reindex(idx, fill_value=False).astype(bool) if blocked is not None
               else pd.Series(False, index=idx))
    machine = PairSignal(cfg, half_life)
    rows = []
    for t in idx:
        s = machine.step(zscore.loc[t], beta.loc[t], allow_entry=not blocked.loc[t])
        rows.append((s.position, s.beta_held, s.event))
    return pd.DataFrame(rows, index=idx, columns=["position", "beta_held", "event"])


def breakdown_block(large_move_y: pd.Series, large_move_x: pd.Series, lookback: int) -> pd.Series:
    """True for ``lookback`` sessions after a large-move flag on either leg."""
    either = (large_move_y.fillna(False) | large_move_x.fillna(False)).astype(int)
    return either.rolling(lookback, min_periods=1).max().astype(bool)
