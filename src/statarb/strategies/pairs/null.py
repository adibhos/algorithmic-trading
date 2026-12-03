"""Random-pair null model for the Monte Carlo permutation test.

Question it answers: does the formation funnel *select* better pairs than chance, or would any
related pair traded with the same rules have done as well?

Each month the real funnel runs first, only to learn how many pairs it selected (k). The null
then draws k pairs at random from the same month's stage-2 candidates (economically related
names: same sector, same OPTICS cluster), skipping the cointegration, half-life, Hurst and cost
tests. Everything else is identical: the hedge ratio comes from the same Engle-Granger
regression, the half-life is measured on the same window (clipped into the allowed range so the
time stop is defined), and the trading rules, sizing, costs and risk manager do not change.
Repeating this with different seeds gives the distribution of results under "selection has no
skill"; the real strategy's percentile in it is the permutation p-value.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from statarb.analysis.mean_reversion import half_life
from statarb.config import PipelineConfig
from statarb.strategies.base import MarketSnapshot

from .formation import FormationResult, run_formation
from .strategy import PairsStrategy


class RandomPairsStrategy(PairsStrategy):
    name = "pairs_null"

    def __init__(self, cfg: PipelineConfig, seed: int = 0, k: int | None = None):
        super().__init__(cfg)
        self.rng = np.random.default_rng(seed)
        self.k = k            # fixed pairs per month; None = match the real funnel each month

    def select(self, snapshot: MarketSnapshot) -> FormationResult:
        real = run_formation(snapshot.history(), snapshot.groups, snapshot.as_of, self.cfg)
        k = len(real.selected) if self.k is None else self.k
        pool = real.pairs[real.pairs["eg_pvalue"].notna()]
        if k == 0 or pool.empty:
            return FormationResult(real.as_of, real.funnel, real.pairs, real.pairs.iloc[0:0])
        fc = self.cfg.formation
        window = snapshot.history(fc.lookback_sessions)
        logp = np.log(window.genuine_prices())
        rows, used = [], set()
        for i in self.rng.permutation(len(pool)):
            r = pool.iloc[i]
            if r["y"] in used or r["x"] in used:
                continue          # same one-pair-per-symbol limit as the real selection
            spread = (logp[r["y"]] - r["beta"] * logp[r["x"]] - r["alpha"]).dropna()
            hl = half_life(spread)
            hl = float(np.clip(hl if np.isfinite(hl) else fc.max_half_life, fc.min_half_life, fc.max_half_life))
            rows.append({**r.to_dict(), "half_life": hl, "spread_std": float(spread.std()), "selected": True})
            used |= {r["y"], r["x"]}
            if len(rows) >= k:
                break
        selected = pd.DataFrame(rows).reset_index(drop=True)
        return FormationResult(real.as_of, real.funnel, real.pairs, selected)
