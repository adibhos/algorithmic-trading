"""Shared synthetic-data builders for tests."""

from __future__ import annotations

import numpy as np
import pandas as pd

from statarb.data.schema import conform_raw


def make_bars(sessions: pd.DatetimeIndex, seed: int = 0, start_price: float = 100.0,
              vol: float = 0.01) -> pd.DataFrame:
    """Synthetic, internally consistent daily bars on the given sessions."""
    rng = np.random.default_rng(seed)
    close = start_price * np.exp(np.cumsum(rng.normal(0, vol, len(sessions))))
    open_ = close * np.exp(rng.normal(0, vol / 3, len(sessions)))
    high = np.maximum(open_, close) * (1 + rng.uniform(0, vol, len(sessions)))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, vol, len(sessions)))
    df = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "adj_close": close * 0.95,
         "volume": rng.integers(1_000_000, 5_000_000, len(sessions)).astype(float)},
        index=sessions,
    )
    return conform_raw(df)
