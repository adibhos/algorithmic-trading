"""Kalman-filter hedge ratio for a pair (daily monitoring).

Model, on log prices:  y_t = beta_t * x_t + alpha_t + v_t,   v_t ~ N(0, obs_var)
                        [beta, alpha]_t = [beta, alpha]_{t-1} + w_t,  w_t ~ N(0, W)
with W = delta / (1 - delta) * I.

* ``delta`` sets how fast beta can move. Too high and beta chases prices, the spread
  looks stationary in-sample and fails out of sample; too low and it never adapts.
  Tune it only inside the walk-forward training windows.
* On log prices, beta is approximately the *dollar* hedge ratio: $1 long y against
  $beta short x is neutral to small moves in the spread.
* The filter is updated every session (cheap, no trades). Whether the *portfolio*
  follows a new beta is a separate decision: see ``signals.PairSignal``.

Output z-score = forecast error / its predicted standard deviation, using only
information up to t-1 for the forecast (no look-ahead).

:class:`KalmanHedge` is the one implementation: the live loop calls ``update`` once a
day, and :func:`kalman_hedge` (research, backtests) just loops over it.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

COLUMNS = ["beta", "alpha", "error", "error_std", "zscore"]


@dataclass(frozen=True)
class KalmanStep:
    beta: float
    alpha: float
    error: float
    error_std: float
    zscore: float


class KalmanHedge:
    """Incremental filter: feed one (log y, log x) observation per session."""

    def __init__(self, delta: float = 1e-5, obs_var: float = 1e-3,
                 init_beta: float | None = None, init_alpha: float | None = None):
        self.state = np.array([init_beta if init_beta is not None else 1.0,
                               init_alpha if init_alpha is not None else 0.0])
        self.cov = np.eye(2) * (1.0 if init_beta is None else 1e-3)
        self.w = delta / (1.0 - delta) * np.eye(2)
        self.obs_var = obs_var
        self.last: KalmanStep | None = None

    def update(self, y: float, x: float) -> KalmanStep:
        h = np.array([x, 1.0])
        cov_pred = self.cov + self.w                  # predict (state is a random walk)
        err = y - h @ self.state                      # forecast uses state up to t-1
        q = h @ cov_pred @ h + self.obs_var           # forecast-error variance
        gain = cov_pred @ h / q                       # update
        self.state = self.state + gain * err
        self.cov = cov_pred - np.outer(gain, h) @ cov_pred
        self.last = KalmanStep(float(self.state[0]), float(self.state[1]), float(err), float(np.sqrt(q)),
                               float(err / np.sqrt(q)))
        return self.last


def kalman_hedge(y: pd.Series, x: pd.Series, delta: float = 1e-5, obs_var: float = 1e-3,
                 init_beta: float | None = None, init_alpha: float | None = None) -> pd.DataFrame:
    """Run the filter over aligned log-price series. Rows with NaN in either leg are skipped."""
    df = pd.concat({"y": y, "x": x}, axis=1).dropna()
    kf = KalmanHedge(delta, obs_var, init_beta, init_alpha)
    rows = [kf.update(yv, xv) for yv, xv in zip(df["y"].to_numpy(float), df["x"].to_numpy(float), strict=True)]
    out = np.array([[r.beta, r.alpha, r.error, r.error_std, r.zscore] for r in rows]).reshape(-1, 5)
    return pd.DataFrame(out, index=df.index, columns=COLUMNS)
