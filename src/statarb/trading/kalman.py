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
  follows a new beta is a separate decision: see ``signals.rebalance_band``.

Output z-score = forecast error / its predicted standard deviation, using only
information up to t-1 for the forecast (no look-ahead).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def kalman_hedge(y: pd.Series, x: pd.Series, delta: float = 1e-5, obs_var: float = 1e-3,
                 init_beta: float | None = None, init_alpha: float | None = None) -> pd.DataFrame:
    """Run the filter over aligned log-price series. Rows with NaN in either leg are skipped."""
    df = pd.concat({"y": y, "x": x}, axis=1).dropna()
    n = len(df)
    out = np.full((n, 5), np.nan)
    if n == 0:
        return pd.DataFrame(out, index=df.index, columns=["beta", "alpha", "error", "error_std", "zscore"])

    state = np.array([init_beta if init_beta is not None else 1.0,
                      init_alpha if init_alpha is not None else 0.0])
    cov = np.eye(2) * (1.0 if init_beta is None else 1e-3)
    w = delta / (1.0 - delta) * np.eye(2)
    yv, xv = df["y"].to_numpy(float), df["x"].to_numpy(float)

    for t in range(n):
        h = np.array([xv[t], 1.0])
        cov_pred = cov + w                         # predict (state is a random walk)
        forecast = h @ state
        err = yv[t] - forecast
        q = h @ cov_pred @ h + obs_var             # forecast-error variance
        out[t, 2], out[t, 3] = err, np.sqrt(q)
        out[t, 4] = err / np.sqrt(q)
        gain = cov_pred @ h / q                     # update
        state = state + gain * err
        cov = cov_pred - np.outer(gain, h) @ cov_pred
        out[t, 0], out[t, 1] = state
    return pd.DataFrame(out, index=df.index, columns=["beta", "alpha", "error", "error_std", "zscore"])
