# Statistical-Arbitrage Pairs Trading

Research and trading system for pairs trading across S&P 500 and Nasdaq-100 stocks, executed through
Interactive Brokers. It finds co-moving pairs, watches for pairs whose relationship has broken, and
evaluates the strategy with walk-forward, out-of-sample backtests.

## Status

| Component | State |
|---|---|
| Data pipeline: ingestion, point-in-time universe, cleaning, validation with repair and quarantine | ✅ `src/statarb/data` ([docs](docs/data_pipeline.md)) |
| Pair formation: liquidity floors, sector + OPTICS, Engle-Granger + Johansen with FDR, half-life + Hurst, cost gate | ✅ `src/statarb/analysis` |
| Daily layer: Kalman hedge ratio, turnover-limited signals, IBKR cost model | ✅ `src/statarb/trading` |
| Risk: volatility sizing, VaR / Expected Shortfall, stress replay | ✅ `src/statarb/risk` |
| Walk-forward backtester with costs, purged cross-validation | Planned |
| Live execution via IBKR | Prototype (legacy modules in repo root) |

**Docs:** [architecture flowchart](docs/architecture.md) · [methodology and decision log](docs/methodology.md) · [data pipeline](docs/data_pipeline.md)

## Quick start

```bash
python -m venv .venv && .venv\Scripts\activate
pip install -e ".[dev]"
statarb universe snapshot
statarb run --limit 20
statarb report
statarb form --no-membership   # formation funnel (import membership history first for real use)
pytest
```

## Layout

```
src/statarb/         installable package
  config.py          typed config loaded from config/pipeline.yaml
  cli.py             `statarb` command
  data/              sources, store, universe, calendar, cleaning, panel, pipeline
  analysis/          monthly formation: liquidity, clustering, cointegration, mean_reversion, formation
  trading/           daily: kalman, signals, costs
  risk/              sizing, VaR / ES, stress tests
tests/               pytest suite (synthetic data, no network)
config/pipeline.yaml research configuration
docs/                design notes
```
