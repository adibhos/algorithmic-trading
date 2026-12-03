"""Command-line interface.

    statarb universe snapshot             # record today's S&P 500 / Nasdaq-100 members
    statarb universe history              # backfill S&P 500 membership from "date added"
    statarb universe import FILE --index sp500
    statarb ingest [--source yahoo|ibkr] [--symbols AAPL MSFT] [--limit N]
    statarb clean  [--source yahoo] [--symbols ...]
    statarb report                        # QC + ingest summary
    statarb form [--as-of DATE]           # monthly pair-formation funnel
    statarb run                           # snapshot (if needed) + ingest + clean
    statarb backtest [--start --end]      # walk-forward backtest -> reports/<name>/
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

from .config import PipelineConfig, load_config
from .data import pipeline, universe
from .data.sources import make_source
from .data.store import DataStore

log = logging.getLogger("statarb")
DEFAULT_CONFIG = Path("config/pipeline.yaml")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Vendor SDKs are chatty at INFO.
    for noisy in ("yfinance", "peewee", "urllib3", "ib_insync", "ib_async"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# -- commands -----------------------------------------------------------------------------
def cmd_snapshot(cfg: PipelineConfig, store: DataStore, _: argparse.Namespace) -> int:
    today = pd.Timestamp.today().normalize()
    snaps, masters = [], []
    for index in cfg.indices:
        constituents = universe.fetch_current_constituents(index)
        snaps.append(universe.snapshot_from_constituents(constituents, today))
        masters.append(constituents)
    snapshots = universe.append_snapshots(store.read_reference("universe_snapshots"), pd.concat(snaps))
    store.write_reference("universe_snapshots", snapshots)
    store.write_reference("universe_intervals", universe.snapshots_to_intervals(snapshots))

    master = pd.concat(masters).drop_duplicates("symbol", keep="first")
    old = store.read_reference("security_master")
    if old is not None:  # keep sector info for names that have since left the index
        master = pd.concat([master, old[~old["symbol"].isin(master["symbol"])]])
    store.write_reference("security_master", master.reset_index(drop=True))
    log.info("snapshot %s: %s", today.date(), {s["index"].iloc[0]: len(s) for s in snaps})
    return 0


def cmd_history(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    today = pd.Timestamp.today().normalize()
    snaps, masters = [], []
    for index in args.index or ["sp500"]:
        constituents = universe.fetch_current_constituents(index)
        new = universe.snapshots_from_date_added(constituents, cfg.start, today)
        snaps += [new, universe.snapshot_from_constituents(constituents, today)]
        masters.append(constituents)
        dated = int(constituents["date_added"].notna().sum()) if "date_added" in constituents else 0
        log.info("backfilled %d %s snapshot dates (%d/%d members dated)",
                 new["date"].nunique(), index, dated, len(constituents))
    snapshots = universe.append_snapshots(store.read_reference("universe_snapshots"),
                                          pd.concat(snaps, ignore_index=True))
    store.write_reference("universe_snapshots", snapshots)
    store.write_reference("universe_intervals", universe.snapshots_to_intervals(snapshots))
    master = pd.concat(masters).drop_duplicates("symbol", keep="first")
    old = store.read_reference("security_master")
    if old is not None:
        master = pd.concat([old, master[~master["symbol"].isin(old["symbol"])]])
    store.write_reference("security_master", master.reset_index(drop=True))
    return 0


def cmd_import(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    new = universe.load_snapshot_file(args.file, args.index)
    snapshots = universe.append_snapshots(store.read_reference("universe_snapshots"), new)
    store.write_reference("universe_snapshots", snapshots)
    store.write_reference("universe_intervals", universe.snapshots_to_intervals(snapshots))
    log.info("imported %d snapshot dates for %s", new["date"].nunique(), args.index)
    return 0


def _resolve_symbols(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> list[str]:
    if args.symbols:
        return list(dict.fromkeys(s.upper() for s in args.symbols))
    intervals = store.read_reference("universe_intervals")
    if intervals is None or intervals.empty:
        raise SystemExit("no universe yet: run `statarb universe snapshot` or pass --symbols")
    # Every symbol that was a member at any point since `start`, not just today's members.
    active = intervals[intervals["end"].isna() | (intervals["end"] >= pd.Timestamp(cfg.start))]
    symbols = universe.all_symbols(active, cfg.indices) + list(cfg.extra_symbols)
    symbols = list(dict.fromkeys(symbols))
    return symbols[: args.limit] if args.limit else symbols


def cmd_ingest(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    symbols = _resolve_symbols(cfg, store, args)
    with make_source(args.source or cfg.source, cfg) as source:
        report = pipeline.ingest(store, source, symbols, cfg)
    print(report["status"].value_counts().to_string())
    return 0


def cmd_clean(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    source = args.source or cfg.source
    symbols = [s.upper() for s in args.symbols] if args.symbols else None
    qc = pipeline.clean(store, source, symbols, cfg)
    if qc.empty:
        print("nothing to clean")
        return 1
    counts = qc["status"].value_counts()
    print(f"{len(qc)} symbols: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return 0


def cmd_report(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    qc = store.read_reference("quality_report")
    if qc is None:
        print("no quality report yet: run `statarb clean`")
        return 1
    pd.set_option("display.width", 160)
    cols = ["coverage", "filled", "bad_ticks", "large_moves", "split_suspects", "stale", "missing_after_fill"]
    status = qc["status"] if "status" in qc else pd.Series("", index=qc.index)
    print(f"symbols: {len(qc)}   " + "   ".join(f"{k}: {v}" for k, v in status.value_counts().items()) + "\n")
    print(qc[cols].describe().T[["mean", "50%", "max"]].round(3).to_string(), "\n")
    detail = [c for c in ("status", "coverage", "issues", "repairs", "violations") if c in qc]
    flagged = qc[(status != "ok") | (qc["issues"] != "")]
    if not flagged.empty:
        print("symbols with issues, repairs or violations:")
        print(flagged[["symbol", *detail]].head(args.top).to_string(index=False))
    ingest = store.read_reference(f"ingest_report_{args.source or cfg.source}")
    if ingest is not None:
        print("\ningest status:\n" + ingest["status"].value_counts().to_string())
    return 0


def cmd_form(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    from .data.panel import load_panel
    from .strategies.pairs.formation import run_formation

    master = store.read_reference("security_master")
    if master is None:
        raise SystemExit("no security master: run `statarb universe snapshot` first")
    intervals = None if args.no_membership else store.read_reference("universe_intervals")
    if args.no_membership:
        log.warning("membership check disabled: results are survivorship-biased (smoke test only)")
    panel = load_panel(store, store.list_symbols("clean"), cfg.filters, intervals=intervals, indices=cfg.indices)
    groups = master.drop_duplicates("symbol").set_index("symbol")[cfg.formation.group_by]
    as_of = pd.Timestamp(args.as_of) if args.as_of else panel.adj_close.index[-1]
    result = run_formation(panel, groups, as_of, cfg)

    store.write_reference(f"formation_{result.as_of:%Y%m%d}", result.pairs)
    pd.set_option("display.width", 160)
    print(f"\nformation as of {result.as_of.date()}\n")
    print(result.funnel.to_string(index=False))
    if not result.selected.empty:
        cols = ["y", "x", "cluster", "beta", "eg_pvalue", "half_life", "hurst", "cost_coverage"]
        print("\nselected pairs:\n" + result.selected[cols].round(4).to_string(index=False))
    return 0


def cmd_run(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    if store.read_reference("universe_intervals") is None and not args.symbols:
        cmd_snapshot(cfg, store, args)
    cmd_ingest(cfg, store, args)
    return cmd_clean(cfg, store, args)


def cmd_backtest(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    import time

    from .data.panel import load_panel
    from .engine.backtest import Backtester, with_backtest
    from .engine.report import write_report

    cfg = with_backtest(cfg, start=args.start, end=args.end, capital=args.capital, fill=args.fill)
    bt = cfg.backtest
    master = store.read_reference("security_master")
    if master is None:
        raise SystemExit("no security master: run `statarb universe snapshot` first")
    notes = []
    intervals = None if args.no_membership else store.read_reference("universe_intervals")
    if intervals is not None and intervals["start"].min() > pd.Timestamp(bt.start):
        raise SystemExit(f"index membership only starts {intervals['start'].min().date()}, after the backtest start: "
                         "run `statarb universe history` (or import a membership file), or pass --no-membership")
    if args.no_membership:
        log.warning("membership check disabled: results are survivorship-biased")
        notes.append("Membership check disabled: universe is today's index members (survivorship-biased).")
    symbols = [s.upper() for s in args.symbols] if args.symbols else store.list_symbols("clean")
    if args.limit:
        symbols = symbols[: args.limit]
    if bt.benchmark not in symbols and bt.benchmark in store.list_symbols("clean"):
        symbols.append(bt.benchmark)
    panel = load_panel(store, symbols, cfg.filters, intervals=intervals, indices=bt.indices)
    groups = master.drop_duplicates("symbol").set_index("symbol")[cfg.formation.group_by]
    log.info("backtest %s -> %s on %d symbols", bt.start, bt.end or "latest", panel.close.shape[1])

    t0, last = time.time(), [0.0]

    def progress(day: pd.Timestamp, book) -> None:
        if time.time() - last[0] > 30:
            last[0] = time.time()
            log.info("%s equity $%s, %d positions (%.0fs)", day.date(), f"{book.equity():,.0f}", len(book.positions),
                     time.time() - t0)

    result = Backtester(cfg, panel, groups).run(progress=progress)
    name = args.name or f"backtest_{result.equity.index[0]:%Y%m%d}_{result.equity.index[-1]:%Y%m%d}"
    out = Path(bt.out_dir) / name
    m = write_report(result, cfg, out, notes)
    print(f"\nwrote {out}  ({time.time() - t0:.0f}s)")
    for k in ("total_return", "cagr", "ann_volatility", "sharpe", "max_drawdown", "round_trips", "win_rate",
              "beta_to_benchmark", "total_costs"):
        if k in m:
            print(f"  {k:<20} {m[k]:,.4f}")
    return 0


def killswitch_path(store: DataStore) -> Path:
    return Path(store.root) / "state" / "killswitch.json"


def cmd_risk_status(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    from .risk.killswitch import KillSwitch, RiskLevel

    trips = KillSwitch(killswitch_path(store)).tripped()
    if not trips:
        print("no latched levels: all strategies NORMAL")
    for scope, t in trips.items():
        print(f"{scope:<12} {RiskLevel(t.level).name:<8} since {t.at}  {t.reason}")
    return 0


def cmd_risk_reset(cfg: PipelineConfig, store: DataStore, args: argparse.Namespace) -> int:
    from .risk.killswitch import KillSwitch

    ks = KillSwitch(killswitch_path(store))
    if args.scope not in ks.tripped():
        print(f"{args.scope}: nothing latched")
        return 1
    ks.reset(args.scope, by=args.by)
    print(f"{args.scope}: reset by {args.by}")
    return 0


# -- parser -------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="statarb", description="Pairs-trading research data pipeline")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="pipeline YAML (default: %(default)s)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    uni = sub.add_parser("universe", help="manage point-in-time index membership")
    uni_sub = uni.add_subparsers(dest="universe_command", required=True)
    uni_sub.add_parser("snapshot", help="append today's constituents").set_defaults(func=cmd_snapshot)
    hist = uni_sub.add_parser("history", help="backfill membership from each member's date added "
                              "(S&P 400/600 have none: members count from `start`)")
    hist.add_argument("--index", nargs="+", choices=["sp500", "nasdaq100", "sp400", "sp600"],
                      help="indices to backfill (default sp500)")
    hist.set_defaults(func=cmd_history)
    imp = uni_sub.add_parser("import", help="import historical membership CSV")
    imp.add_argument("file", type=Path)
    imp.add_argument("--index", required=True, choices=["sp500", "nasdaq100"])
    imp.set_defaults(func=cmd_import)

    def data_args(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--source", choices=["yahoo", "ibkr"], help="override config source")
        sp.add_argument("--symbols", nargs="+", help="explicit symbols (default: universe)")
        sp.add_argument("--limit", type=int, help="only the first N symbols (smoke tests)")

    for name, func, help_ in (("ingest", cmd_ingest, "download / update raw bars"),
                              ("clean", cmd_clean, "validate and clean raw bars"),
                              ("run", cmd_run, "snapshot + ingest + clean")):
        sp = sub.add_parser(name, help=help_)
        data_args(sp)
        sp.set_defaults(func=func)

    form = sub.add_parser("form", help="run the monthly pair-formation funnel")
    form.add_argument("--as-of", help="formation date (default: last clean session)")
    form.add_argument("--no-membership", action="store_true",
                      help="skip point-in-time index membership (survivorship-biased; smoke tests only)")
    form.set_defaults(func=cmd_form)

    bt = sub.add_parser("backtest", help="walk-forward backtest of the pairs strategy")
    bt.add_argument("--start", help="first trading session (default: backtest.start)")
    bt.add_argument("--end", help="last session (default: latest data)")
    bt.add_argument("--capital", type=float)
    bt.add_argument("--fill", choices=["next_open", "next_close"])
    bt.add_argument("--symbols", nargs="+", help="restrict the universe (default: every clean symbol)")
    bt.add_argument("--limit", type=int, help="only the first N symbols (smoke tests)")
    bt.add_argument("--no-membership", action="store_true",
                    help="skip point-in-time index membership (survivorship-biased)")
    bt.add_argument("--name", help="output folder name under backtest.out_dir")
    bt.set_defaults(func=cmd_backtest)

    rep = sub.add_parser("report", help="print data-quality summary")
    rep.add_argument("--source", choices=["yahoo", "ibkr"])
    rep.add_argument("--top", type=int, default=25)
    rep.set_defaults(func=cmd_report)

    risk = sub.add_parser("risk", help="inspect or reset the kill switch")
    risk_sub = risk.add_subparsers(dest="risk_command", required=True)
    risk_sub.add_parser("status", help="show latched HALT / FLATTEN levels").set_defaults(func=cmd_risk_status)
    reset = risk_sub.add_parser("reset", help="clear a latched level (human action, logged)")
    reset.add_argument("--scope", required=True, help="strategy name, or 'global'")
    reset.add_argument("--by", required=True, help="who is resetting, for the audit log")
    reset.set_defaults(func=cmd_risk_reset)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)
    cfg = load_config(args.config if args.config.exists() else None)
    store = DataStore(cfg.store_root)
    return int(args.func(cfg, store, args) or 0)


if __name__ == "__main__":
    sys.exit(main())
