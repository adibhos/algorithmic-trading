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
"""

from __future__ import annotations

import pandas as pd

from statarb.config import SignalConfig


def generate_signals(zscore: pd.Series, beta: pd.Series, half_life: float, cfg: SignalConfig,
                     blocked: pd.Series | None = None) -> pd.DataFrame:
    """Return per-session ``position``, ``beta_held`` and ``event`` columns."""
    idx = zscore.index
    blocked = (blocked.reindex(idx, fill_value=False).astype(bool) if blocked is not None
               else pd.Series(False, index=idx))
    max_hold = cfg.max_holding_half_lives * half_life if half_life and half_life > 0 else float("inf")

    position, beta_held, held_for, cooldown = 0, float("nan"), 0, 0
    rows = []
    for t in idx:
        z, b, event = zscore.loc[t], beta.loc[t], ""
        if pd.isna(z) or pd.isna(b):
            rows.append((position, beta_held, "no_data"))
            continue
        if position == 0:
            if cooldown > 0:
                cooldown -= 1
            elif not blocked.loc[t] and abs(z) >= cfg.entry_z and abs(z) < cfg.stop_z:
                position = -1 if z > 0 else 1
                beta_held, held_for, event = b, 0, "enter"
        else:
            held_for += 1
            reverted = (position == 1 and z >= -cfg.exit_z) or (position == -1 and z <= cfg.exit_z)
            if abs(z) >= cfg.stop_z:
                position, event, cooldown = 0, "stop", cfg.cooldown_sessions
            elif reverted:
                position, event = 0, "exit"
            elif held_for >= max_hold:
                position, event, cooldown = 0, "time_stop", cfg.cooldown_sessions
            elif abs(b - beta_held) > cfg.rebalance_band * max(abs(beta_held), 1e-9):
                beta_held, event = b, "rebalance"
            if position == 0:
                beta_held = float("nan")
        rows.append((position, beta_held, event))
    return pd.DataFrame(rows, index=idx, columns=["position", "beta_held", "event"])


def breakdown_block(large_move_y: pd.Series, large_move_x: pd.Series, lookback: int) -> pd.Series:
    """True for ``lookback`` sessions after a large-move flag on either leg."""
    either = (large_move_y.fillna(False) | large_move_x.fillna(False)).astype(int)
    return either.rolling(lookback, min_periods=1).max().astype(bool)
