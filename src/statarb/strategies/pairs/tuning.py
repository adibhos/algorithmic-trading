"""Per-window cross-validation of the trading thresholds (v2 design, docs/preregistration_v2.md).

At each formation the entry / exit / stop z thresholds are chosen on the formation window only:

* **Pool.** Every pair of the month that reaches the Engle-Granger stage, not only the few selected,
  so each fold has enough trades to score a setting.
* **Folds.** quantcore's purged, embargoed blocked k-fold over the window's sessions.
* **Fit on training sessions only**, per pool pair: OLS hedge ratio and intercept of log prices, the
  residual variance (the Kalman filter's measurement noise) and the AR(1) half-life (time stop).
  Training data may be two pieces around the validation block; the half-life regression never pairs
  a day with one across the gap.
* **Validate.** The Kalman filter starts from the training estimates at the window start and runs
  causally to the end of the validation block. z = forecast error / stdev of the previous
  ``zscore_window`` errors. On the validation block every pool pair is traded by a vectorised copy
  of :class:`~statarb.strategies.pairs.signals.PairSignal`'s rules (entry, exit, stop, time stop,
  cooldown; no re-hedging, no breakdown block), flat at the start and forced flat on the last day,
  $``reference_notional`` per leg, hedge ratio fixed at entry, one round-trip cost per trade.
* **Score** = annualised Sharpe of the pool's daily P&L. **Choice** = quantcore's
  default-unless-clearly-better rule (default = the ``signals`` thresholds).

Everything is vectorised over pairs and over the threshold grid; one window takes about a second.
"""

from __future__ import annotations

import hashlib
import pickle
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from quantcore.analysis.cv import Choice, Fold, blocked_kfold, contiguous_segments, default_unless_better

from statarb.config import PairsConfig
from statarb.costs import pair_round_trip_cost

TRADING_DAYS = 252
_CACHE_DIR: Path | None = None


def set_tuning_cache(path: str | Path | None) -> None:
    """Cache each window's choice on disk (the null runs re-use the real run's choices)."""
    global _CACHE_DIR
    _CACHE_DIR = Path(path) if path is not None else None
    if _CACHE_DIR is not None:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class TuneResult:
    as_of: pd.Timestamp
    chosen: tuple[float, float, float]
    choice: Choice
    pool_size: int
    trades: dict                       # setting -> total validation trades across folds


def threshold_grid(cfg: PairsConfig) -> list[tuple[float, float, float]]:
    tc = cfg.tuning
    return [(float(e), float(x), float(s)) for e in tc.entry_z for x in tc.exit_z for s in tc.stop_z
            if x < e < s]


def default_setting(cfg: PairsConfig) -> tuple[float, float, float]:
    sc = cfg.signals
    return float(sc.entry_z), float(sc.exit_z), float(sc.stop_z)


# -- per-fold fitting -------------------------------------------------------------------------
def _ols(y: np.ndarray, x: np.ndarray) -> tuple[float, float, float]:
    """beta, alpha, residual variance of y on x (rows with NaN dropped)."""
    ok = np.isfinite(y) & np.isfinite(x)
    if ok.sum() < 30:
        return np.nan, np.nan, np.nan
    yy, xx = y[ok], x[ok]
    xm, ym = xx.mean(), yy.mean()
    vx = ((xx - xm) ** 2).sum()
    if vx <= 0:
        return np.nan, np.nan, np.nan
    beta = ((xx - xm) * (yy - ym)).sum() / vx
    alpha = ym - beta * xm
    resid = yy - beta * xm - alpha - beta * (xx - xm)
    return float(beta), float(alpha), float(resid.var(ddof=2))


def _half_life(resid: np.ndarray, segments: list[np.ndarray]) -> float:
    """AR(1) half-life from day pairs inside each training segment only (never across a gap)."""
    lag, dif = [], []
    for seg in segments:
        e = resid[seg]
        ok = np.isfinite(e[1:]) & np.isfinite(e[:-1])
        lag.append(e[:-1][ok])
        dif.append((e[1:] - e[:-1])[ok])
    lag, dif = np.concatenate(lag), np.concatenate(dif)
    if len(lag) < 30:
        return np.nan
    lm = lag.mean()
    b = ((lag - lm) * (dif - dif.mean())).sum() / max(((lag - lm) ** 2).sum(), 1e-12)
    return float(-np.log(2) / np.log1p(b)) if -1 < b < 0 else np.nan


def _fit_fold(ly: np.ndarray, lx: np.ndarray, fold: Fold, max_hl: float, min_hl: float) -> np.ndarray:
    """(P, 4): beta, alpha, obs_var, half_life per pair, from the fold's training sessions only."""
    tr = fold.train
    segs = fold.train_segments
    out = np.full((ly.shape[1], 4), np.nan)
    for p in range(ly.shape[1]):
        beta, alpha, var = _ols(ly[tr, p], lx[tr, p])
        if not np.isfinite(beta):
            continue
        resid = ly[:, p] - beta * lx[:, p] - alpha
        hl = _half_life(resid, segs)
        hl = float(np.clip(hl if np.isfinite(hl) else max_hl, min_hl, max_hl))
        out[p] = beta, alpha, var, hl
    return out


def _kalman_z(ly: np.ndarray, lx: np.ndarray, params: np.ndarray, end: int, delta: float,
              z_window: int) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised KalmanHedge over pairs for sessions [0, end]: z-scores and betas, (end+1, P)."""
    n_p = ly.shape[1]
    state = np.column_stack([params[:, 0], params[:, 1]])           # beta, alpha
    cov = np.broadcast_to(np.eye(2) * 1e-3, (n_p, 2, 2)).copy()
    w = delta / (1.0 - delta) * np.eye(2)
    obs = np.where(np.isfinite(params[:, 2]) & (params[:, 2] > 0), params[:, 2], 1e-3)
    err = np.full((end + 1, n_p), np.nan)
    betas = np.full((end + 1, n_p), np.nan)
    for t in range(end + 1):
        y, x = ly[t], lx[t]
        ok = np.isfinite(y) & np.isfinite(x) & np.isfinite(state[:, 0])
        if not ok.any():
            continue
        h = np.column_stack([np.where(ok, x, 0.0), np.ones(n_p)])     # (P, 2)
        cp = cov + w
        e = np.where(ok, y, 0.0) - (h * state).sum(axis=1)
        ch = np.einsum("pij,pj->pi", cp, h)                            # cov_pred @ h
        q = (h * ch).sum(axis=1) + obs
        gain = ch / q[:, None]
        new_state = state + gain * e[:, None]
        new_cov = cp - np.einsum("pi,pj->pij", gain, ch)               # gain h' cov_pred (symmetric)
        state = np.where(ok[:, None], new_state, state)
        cov = np.where(ok[:, None, None], new_cov, cov)
        err[t] = np.where(ok, e, np.nan)
        betas[t] = np.where(ok, state[:, 0], np.nan)
    sd = pd.DataFrame(err).rolling(z_window, min_periods=20).std().shift(1).to_numpy()
    with np.errstate(invalid="ignore", divide="ignore"):
        z = np.where(sd > 0, err / sd, np.nan)
    return z, betas


def simulate_thresholds(z: np.ndarray, beta: np.ndarray, dly: np.ndarray, dlx: np.ndarray,
                        half_life: np.ndarray, grid: np.ndarray, cost: np.ndarray, notional: float,
                        max_hold_hl: float, cooldown: int) -> tuple[np.ndarray, np.ndarray]:
    """Trade every pair with every threshold setting over one validation block.

    z, beta: (V, P) at each validation close. dly, dlx: (V, P) log-price change from close t to t+1
    (the last row is unused: everything is flat after the last close). grid: (G, 3) entry, exit,
    stop. cost: (P,) $ per round trip. Returns daily P&L (V, G) summed over pairs, and trades (G,).
    """
    n_v, n_p = z.shape
    entry, exit_, stop = (grid[:, i][:, None] for i in range(3))
    pos = np.zeros((len(grid), n_p))
    held = np.zeros_like(pos)
    cool = np.zeros_like(pos)
    bh = np.full_like(pos, np.nan)
    max_hold = np.where(half_life > 0, max_hold_hl * half_life, np.inf)[None, :]
    pnl = np.zeros((n_v, len(grid)))
    trades = np.zeros(len(grid))
    for t in range(n_v):
        zt, bt = z[t][None, :], beta[t][None, :]
        valid = np.isfinite(zt) & np.isfinite(bt)
        az = np.abs(np.where(valid, zt, 0.0))
        flat = pos == 0
        # flat: count down a cooldown, else enter (PairSignal order: cooldown day cannot enter)
        cooling = flat & valid & (cool > 0)
        cool = np.where(cooling, cool - 1, cool)
        enter = flat & valid & ~cooling & (az >= entry) & (az < stop)
        if t == n_v - 1:
            enter[:] = False
        side = np.where(zt > 0, -1.0, 1.0)
        trades += enter.sum(axis=1)
        pnl[t] -= (enter * cost[None, :]).sum(axis=1)
        # in a position: stop, exit on reversion, time stop
        inpos = ~flat & valid
        held = np.where(inpos, held + 1, held)
        stopped = inpos & (az >= stop)
        reverted = inpos & ~stopped & (((pos == 1) & (zt >= -exit_)) | ((pos == -1) & (zt <= exit_)))
        timed = inpos & ~stopped & ~reverted & (held >= max_hold)
        close = stopped | reverted | timed
        cool = np.where(stopped | timed, float(cooldown), cool)
        pos = np.where(close, 0.0, pos)
        bh = np.where(close, np.nan, bh)
        pos = np.where(enter, side, pos)
        bh = np.where(enter, bt, bh)
        held = np.where(enter | close, 0.0, held)
        if t == n_v - 1:                         # forced flat at the block end: no P&L after it
            break
        move = np.nan_to_num(dly[t])[None, :] - np.nan_to_num(bh) * np.nan_to_num(dlx[t])[None, :]
        pnl[t + 1] += (pos * notional * move).sum(axis=1)
    return pnl, trades


def _sharpe(daily: np.ndarray) -> float:
    sd = daily.std(ddof=1)
    return float(daily.mean() / sd * np.sqrt(TRADING_DAYS)) if sd > 0 else 0.0


def tune_thresholds(logp: pd.DataFrame, close: pd.Series, spread_bps: pd.Series, pool: pd.DataFrame,
                    cfg: PairsConfig, as_of: pd.Timestamp) -> TuneResult:
    """Choose (entry, exit, stop) on one formation window. ``logp``: genuine log prices of the window."""
    tc, sc, fc = cfg.tuning, cfg.signals, cfg.formation
    grid_list = threshold_grid(cfg)
    default = default_setting(cfg)
    if default not in grid_list:
        raise ValueError(f"default thresholds {default} are not in the tuning grid")
    grid = np.array(grid_list)
    ys, xs = pool["y"].tolist(), pool["x"].tolist()
    ly = logp[ys].to_numpy(float)
    lx = logp[xs].to_numpy(float)
    n = len(logp)
    notional = fc.reference_notional
    cost = np.array([pair_round_trip_cost(notional, b, close[y], close[x], spread_bps[y], spread_bps[x],
                                          tc.holding_days_for_cost, cfg.costs)
                     for y, x, b in zip(ys, xs, pool["beta"].to_numpy(float), strict=True)])
    dly = np.vstack([np.diff(ly, axis=0), np.full((1, len(ys)), np.nan)])
    dlx = np.vstack([np.diff(lx, axis=0), np.full((1, len(ys)), np.nan)])

    folds = blocked_kfold(n, tc.folds, tc.embargo)
    scores = {g: [] for g in grid_list}
    trades = {g: 0 for g in grid_list}
    for fold in folds:
        params = _fit_fold(ly, lx, fold, fc.max_half_life, fc.min_half_life)
        v0, v1 = int(fold.validation[0]), int(fold.validation[-1])
        z, beta = _kalman_z(ly, lx, params, v1, sc.kalman_delta, sc.zscore_window)
        pnl, n_tr = simulate_thresholds(z[v0:v1 + 1], beta[v0:v1 + 1], dly[v0:v1 + 1], dlx[v0:v1 + 1],
                                        params[:, 3], grid, cost, notional, sc.max_holding_half_lives,
                                        sc.cooldown_sessions)
        capital = max(len(ys), 1) * 2.0 * notional
        for g, setting in enumerate(grid_list):
            scores[setting].append(_sharpe(pnl[:, g] / capital))
            trades[setting] += int(n_tr[g])
    choice = default_unless_better(scores, default)
    return TuneResult(pd.Timestamp(as_of), choice.chosen, choice, len(ys), trades)


def tune_cached(logp: pd.DataFrame, close: pd.Series, spread_bps: pd.Series, pool: pd.DataFrame,
                cfg: PairsConfig, as_of: pd.Timestamp) -> TuneResult:
    if _CACHE_DIR is None:
        return tune_thresholds(logp, close, spread_bps, pool, cfg, as_of)
    parts = (str(pd.Timestamp(as_of).date()), repr(cfg.tuning), repr(cfg.signals), repr(cfg.costs),
             cfg.formation.reference_notional, cfg.formation.min_half_life, cfg.formation.max_half_life,
             tuple(pool["y"]), tuple(pool["x"]), round(float(np.nansum(pool["beta"].to_numpy(float))), 8),
             round(float(np.nansum(logp.to_numpy())), 6))
    key = hashlib.sha1(repr(parts).encode()).hexdigest()[:16]
    path = _CACHE_DIR / f"tune_{pd.Timestamp(as_of).date()}_{key}.pkl"
    if path.exists():
        return pickle.loads(path.read_bytes())
    result = tune_thresholds(logp, close, spread_bps, pool, cfg, as_of)
    path.write_bytes(pickle.dumps(result))
    return result


__all__ = ["TuneResult", "contiguous_segments", "default_setting", "set_tuning_cache", "simulate_thresholds",
           "threshold_grid", "tune_cached", "tune_thresholds"]
