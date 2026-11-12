# Data pipeline

```
 Wikipedia / historical CSV ──► universe snapshots ──► membership intervals ─┐
                                                                            │
 Yahoo | IBKR ──► raw/<source>/SYM.parquet ──► cleaning ──► clean/daily/SYM.parquet
     (PriceSource)      (immutable, as sent)     (flags + QC)         │
                                                                      ▼
                                                PricePanel (dates × symbols)
                                                + point-in-time eligibility mask
```

| Layer | Contents | Rebuildable from |
|---|---|---|
| `raw/` | Vendor bars conformed to one schema. Never edited. | Vendor |
| `clean/` | Calendar-aligned bars, repairs, per-row flags, derived returns | `raw/` + `config/pipeline.yaml` |
| `reference/` | Universe snapshots and intervals, security master (sectors), QC and ingest reports | Snapshots + `raw/` |
| `_manifest.parquet` | Rows, date range, content hash and status per (layer, source, symbol) | n/a |

## Design decisions

**Source abstraction.** `PriceSource.fetch_daily(symbol, start, end)` is the only thing the pipeline
knows about a vendor. Yahoo is free and good for prototyping. IBKR (`--source ibkr`) is the same feed
the live bot trades on, which removes research-vs-live price mismatches. A paid survivorship-free
vendor (Norgate, CRSP via WRDS, Tiingo, Databento) plugs in as one more class.

**Survivorship bias.** Index membership is stored as dated snapshots and converted to `[start, end)`
intervals. The panel only lets a symbol be paired on dates it was actually in the index.
Import history with `statarb universe import <csv> --index sp500`. The open-source
[fja05680/sp500](https://github.com/fja05680/sp500) "Historical Components & Changes" file works
as-is. Then run `statarb universe snapshot` on a schedule to keep the history growing. Delisted names
have membership but no free price data. The ingest report counts them as `empty`, so the bias that
remains is measured.

**Adjustments.** `close` is split-adjusted (what traded), and `adj_close` is split- and
dividend-adjusted (total return). Spreads and correlations use `adj_close`. Position sizing and
transaction costs use `close`. Vendors re-adjust history whenever a dividend goes ex. Each incremental
update re-downloads a 14-day overlap and reloads the full history if the adjusted prices changed.

**Cleaning policy.** The cleaner flags first and fixes only what is unambiguous:

| Check | Action |
|---|---|
| Duplicate dates, bars on non-trading days | Dropped (counted) |
| Price ≤ 0 | Treated as missing |
| High/low not containing open/close | High/low widened (`flag_ohlc_repaired`) |
| Gap of 3 or fewer sessions | Forward-filled, volume 0 (`flag_filled`) |
| Longer gap | Left as NaN. Flat prices would fake low volatility |
| Spike that reverts next day, measured relative to the market | Replaced (`flag_bad_tick`) |
| Large persistent move relative to the market | Kept and flagged (`flag_large_move`). Real news, and a likely point where a pair breaks |
| Jump in adjusted price equal to a split ratio | Flagged (`flag_split_suspect`). QC fails if the vendor's split column confirms it |
| Unchanged price on zero volume for 5+ sessions | `flag_stale` |

Outlier scales use trailing median/MAD windows, so no future data is involved. The market reference is
the cross-sectional median return of every stock in the store, which is robust to a bad print in any
single series.

**Point-in-time eligibility.** A symbol is tradable on day *t* only if, as of the close of *t-1*:
it was an index member, had one year of genuine history, traded at $5 or more, had a trailing
median dollar volume of at least $20M, and 95% of its recent prices were genuine observations.

## Commands

```bash
pip install -e ".[dev]"            # add ",ibkr" for the IBKR source
statarb universe snapshot           # today's S&P 500 + Nasdaq-100 constituents and sectors
statarb universe import "S&P 500 Historical Components & Changes (Updated).csv" --index sp500
statarb run --limit 20              # smoke test: ingest + clean 20 symbols
statarb run                         # full universe (~650 symbols, ~10 min on Yahoo)
statarb report                      # QC summary
pytest
```

```python
from statarb.config import load_config
from statarb.data.store import DataStore
from statarb.data.panel import load_panel

cfg = load_config("config/pipeline.yaml")
store = DataStore(cfg.store_root)
panel = load_panel(store, store.list_symbols("clean"), cfg.filters,
                   intervals=store.read_reference("universe_intervals"), indices=cfg.indices)
panel.eligible_on("2020-06-01")     # pair candidates known on that morning
```
