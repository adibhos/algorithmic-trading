"""Command line: every core command (``quantcore``) plus the pairs-specific ones.

    statarb universe snapshot|history|import   # point-in-time index membership (core)
    statarb ingest | clean | run | report      # data pipeline (core)
    statarb form [--as-of DATE]                # monthly pair-formation funnel (pairs)
    statarb backtest [--start --end --fill]    # walk-forward backtest of the pairs strategy (core engine)
    statarb risk status|reset                  # kill switch (core)
"""

from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd
from quantcore import cli as core_cli
from quantcore.data.panel import load_panel
from quantcore.data.store import DataStore

from .config import PairsConfig

log = logging.getLogger("statarb")


def cmd_form(cfg: PairsConfig, store: DataStore, args: argparse.Namespace) -> int:
    from .strategies.pairs.formation import run_formation

    master = store.read_reference("security_master")
    if master is None:
        raise SystemExit("no security master: run `statarb universe snapshot` first")
    intervals = None if args.no_membership else store.read_reference("universe_intervals")
    if args.no_membership:
        log.warning("membership check disabled: results are survivorship-biased (smoke test only)")
    panel = load_panel(store, store.list_symbols("clean"), cfg.filters, intervals=intervals, indices=cfg.indices)
    groups = master.drop_duplicates("symbol").set_index("symbol")[cfg.backtest.group_by]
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


def add_pairs_commands(sub: argparse._SubParsersAction) -> None:
    form = sub.add_parser("form", help="run the monthly pair-formation funnel")
    form.add_argument("--as-of", help="formation date (default: last clean session)")
    form.add_argument("--no-membership", action="store_true",
                      help="skip point-in-time index membership (survivorship-biased; smoke tests only)")
    form.set_defaults(func=cmd_form)


def main(argv: list[str] | None = None) -> int:
    from .strategies.pairs import PairsStrategy
    return core_cli.main(argv, prog="statarb", factory=PairsStrategy, config_cls=PairsConfig,
                         label="Pairs strategy", extend=add_pairs_commands)


if __name__ == "__main__":
    sys.exit(main())
