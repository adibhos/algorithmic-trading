from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from statarb.analysis.clustering import candidate_pairs, cluster_within_groups, market_residual_returns
from statarb.analysis.cointegration import benjamini_hochberg, engle_granger, johansen_confirms
from statarb.analysis.formation import run_formation
from statarb.analysis.liquidity import abdi_ranaldo, corwin_schultz
from statarb.analysis.mean_reversion import half_life, hurst_exponent
from statarb.config import PipelineConfig
from statarb.data.calendar import trading_sessions
from statarb.data.panel import PricePanel


def _ou(n: int, phi: float, sigma: float, rng: np.random.Generator) -> np.ndarray:
    s = np.zeros(n)
    for t in range(1, n):
        s[t] = phi * s[t - 1] + rng.normal(0, sigma)
    return s


# -- stage 1 --------------------------------------------------------------------------------
def _bars_with_spread(spread: float, n: int = 400, seed: int = 0):
    """Simulate trades bouncing between bid and ask around a random-walk mid-price."""
    rng = np.random.default_rng(seed)
    ticks = 40
    mid = 100 * np.exp(np.cumsum(rng.normal(0, 0.01 / np.sqrt(ticks), n * ticks)))
    trades = mid * (1 + spread / 2 * rng.choice([-1, 1], n * ticks))
    days = trades.reshape(n, ticks)
    idx = pd.bdate_range("2020-01-01", periods=n)
    high = pd.DataFrame({"S": days.max(axis=1)}, index=idx)
    low = pd.DataFrame({"S": days.min(axis=1)}, index=idx)
    close = pd.DataFrame({"S": days[:, -1]}, index=idx)
    return high, low, close


def test_spread_estimators_track_true_spread():
    narrow = abdi_ranaldo(*_bars_with_spread(0.001), window=252).iloc[-1, 0]
    wide = abdi_ranaldo(*_bars_with_spread(0.01), window=252).iloc[-1, 0]
    assert wide > 3 * narrow
    assert 0.004 < wide < 0.02
    cs_wide = corwin_schultz(*_bars_with_spread(0.01)[:2], window=252).iloc[-1, 0]
    assert cs_wide > corwin_schultz(*_bars_with_spread(0.001)[:2], window=252).iloc[-1, 0]


# -- stage 2 --------------------------------------------------------------------------------
def test_market_residual_removes_market_factor():
    rng = np.random.default_rng(0)
    m = pd.Series(rng.normal(0, 0.01, 500))
    r = pd.DataFrame({"A": 1.2 * m + rng.normal(0, 0.005, 500), "B": 0.8 * m + rng.normal(0, 0.005, 500)})
    resid = market_residual_returns(r, m)
    assert abs(resid.corrwith(m)).max() < 0.05
    assert r.corr().iloc[0, 1] > 0.7 and abs(resid.corr().iloc[0, 1]) < 0.15


def test_optics_groups_related_names_and_leaves_noise():
    rng = np.random.default_rng(1)
    n = 250
    f1, f2 = rng.normal(0, 0.01, n), rng.normal(0, 0.01, n)
    data = {f"A{i}": f1 + rng.normal(0, 0.002, n) for i in range(3)}
    data |= {f"B{i}": f2 + rng.normal(0, 0.002, n) for i in range(3)}
    data |= {f"N{i}": rng.normal(0, 0.01, n) for i in range(4)}
    resid = pd.DataFrame(data)
    labels = cluster_within_groups(resid, pd.Series("Tech", index=resid.columns))
    assert labels["A0"] == labels["A1"] == labels["A2"] != "noise"
    assert labels["B0"] == labels["B1"] != labels["A0"]
    assert (labels[[f"N{i}" for i in range(4)]] == "noise").all()
    pairs = candidate_pairs(labels)
    assert ("A0", "A1") in pairs and not any(p[0].startswith("N") for p in pairs)


# -- stage 3 --------------------------------------------------------------------------------
def test_engle_granger_and_johansen():
    rng = np.random.default_rng(2)
    x = pd.Series(np.cumsum(rng.normal(0, 0.01, 500)))
    y = 0.7 * x + pd.Series(_ou(500, 0.9, 0.005, rng))
    eg = engle_granger(y, x)
    assert eg.pvalue < 0.01 and abs(eg.beta - 0.7) < 0.1 or abs(eg.beta - 1 / 0.7) < 0.3
    assert johansen_confirms(y, x)[0]
    z = pd.Series(np.cumsum(rng.normal(0, 0.01, 500)))
    assert engle_granger(z, x).pvalue > 0.05
    assert not johansen_confirms(z, x)[0]


def test_benjamini_hochberg():
    p = pd.Series([0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205, 0.212, 0.216])
    rej = benjamini_hochberg(p, 0.05)
    assert rej.tolist() == [True, True] + [False] * 8  # classic textbook example
    assert not benjamini_hochberg(pd.Series(dtype=float), 0.05).any()


# -- stage 4 --------------------------------------------------------------------------------
def test_half_life_recovers_ou_parameter():
    rng = np.random.default_rng(3)
    phi = 0.9
    hl = half_life(pd.Series(_ou(5000, phi, 0.01, rng)))
    assert hl == pytest.approx(np.log(2) / -np.log(phi), rel=0.15)
    assert half_life(pd.Series(np.cumsum(rng.normal(size=5000)))) > 100


def test_hurst_distinguishes_regimes():
    rng = np.random.default_rng(4)
    walk = pd.Series(np.cumsum(rng.normal(size=3000)))
    ou = pd.Series(_ou(3000, 0.8, 1.0, rng))
    assert 0.4 < hurst_exponent(walk) < 0.6
    assert hurst_exponent(ou) < 0.3


# -- whole funnel -----------------------------------------------------------------------------
def _synthetic_panel(seed: int = 5) -> tuple[PricePanel, pd.Series, list[tuple[str, str]]]:
    rng = np.random.default_rng(seed)
    dates = trading_sessions("2022-01-03", "2023-06-30")
    n = len(dates)
    market = np.cumsum(rng.normal(0, 0.01, n))
    logp, planted, sectors = {"SPY": market}, [], {}
    for sector in ("Energy", "Financials"):
        for k in range(3):
            base = market + np.cumsum(rng.normal(0, 0.012, n))
            a, b = f"{sector[:3].upper()}{k}A", f"{sector[:3].upper()}{k}B"
            logp[a] = 4.0 + base
            logp[b] = 3.5 + 0.9 * base + _ou(n, 0.85, 0.008, rng)
            planted.append(tuple(sorted((a, b))))
            sectors[a] = sectors[b] = sector
        for k in range(3):
            noise = f"{sector[:3].upper()}N{k}"
            logp[noise] = 4.0 + market + np.cumsum(rng.normal(0, 0.015, n))
            sectors[noise] = sector
    adj = pd.DataFrame(np.exp(pd.DataFrame(logp, index=dates)))
    true = pd.DataFrame(True, index=dates, columns=adj.columns)
    panel = PricePanel(adj_close=adj, close=adj, adj_high=adj * 1.01, adj_low=adj * 0.99,
                       log_returns=np.log(adj).diff(), dollar_volume=adj * 1e6, genuine=true,
                       eligible=true, large_move=~true)
    return panel, pd.Series(sectors), planted


def test_formation_finds_planted_pairs_and_rejects_noise():
    panel, sectors, planted = _synthetic_panel()
    result = run_formation(panel, sectors, panel.adj_close.index[-1], PipelineConfig())
    chosen = {tuple(sorted((r.y, r.x))) for r in result.selected.itertuples()}
    assert len(chosen & set(planted)) >= 5
    assert not any(s[3] == "N" for pair in chosen for s in pair)  # noise names are XXXN<k>
    assert result.funnel["count"].is_monotonic_decreasing or result.funnel["count"].iloc[-1] <= result.funnel[
        "count"].iloc[0]
    assert set(result.pairs["failed_stage"].unique()) - {""} <= {
        "3 insufficient overlap", "3a Engle-Granger (FDR)", "3b Johansen", "4a half-life", "4b Hurst",
        "5 cost coverage"}
