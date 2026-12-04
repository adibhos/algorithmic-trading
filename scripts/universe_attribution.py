"""Where does the S&P 1500 raw-p result come from: large caps or the added mid/small caps?

Re-runs the sp1500 / raw p < 5% walk-forward (from the formation cache) and splits closed-trade
P&L, net of trading costs, borrow and dividends, by the index membership of each pair's two legs:
both S&P 500, one leg mid/small cap, or both legs mid/small cap. The mid/small-cap names come
from today's constituent lists (no join dates, survivorship-biased, D-34), so a result that leans
on them is the part most likely to be flattered by survivorship.

Usage:  python scripts/universe_attribution.py
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
from quantcore.data.store import DataStore
from quantcore.data.universe import all_symbols

from statarb.config import load_config
from statarb.engine.study import CACHE_DIR, DEV_END, Job, run_job, universe_cfg
from statarb.strategies.pairs import formation as formation_mod

OUT = Path("docs/results/universe")


def main() -> int:
    cfg = universe_cfg(load_config("config/pipeline.yaml"), "sp1500")
    cfg = replace(cfg, formation=replace(cfg.formation, multiple_testing="none", fdr_alpha=0.05))
    formation_mod.set_formation_cache(str(CACHE_DIR))
    row = run_job(Job("sp1500_raw05", cfg, keep_daily=True))
    trips = row["_round_trips"]

    store = DataStore(cfg.store_root)
    intervals = store.read_reference("universe_intervals")
    large = set(all_symbols(intervals, ("sp500",)))
    forms = row["_formations"]
    legs = trips["position_id"].astype(str).str.split("/", n=1, expand=True)   # "KO/PEP" -> legs
    trips = trips.assign(a=legs[0], b=legs[1])
    n_small = (~trips["a"].isin(large)).astype(int) + (~trips["b"].isin(large)).astype(int)
    trips["bucket"] = n_small.map({0: "both S&P 500", 1: "one mid/small cap", 2: "both mid/small cap"})
    trips["net"] = trips["pnl"]          # already net: fills incl. costs + dividends + borrow
    trips["period"] = np.where(trips["closed"] <= DEV_END, "2012-2019", "2020+")
    table = trips.pivot_table(index="bucket", columns="period", values="net", aggfunc=["count", "sum"],
                              fill_value=0)
    table.columns = [f"{a}_{b}" for a, b in table.columns]
    table["net_pnl_total"] = trips.groupby("bucket")["net"].sum()
    table["win_rate"] = trips.groupby("bucket")["net"].apply(lambda x: (x > 0).mean())
    table = table.round(2)
    table.to_csv(OUT / "attribution_sp1500_raw05.csv")
    trips.to_csv(OUT / "round_trips_sp1500_raw05.csv", index=False)
    picked = [p for s in forms["pairs"].fillna("") for p in (s.split(";") if s else [])]
    share = pd.Series([sum(x not in large for x in p.split("/")) for p in picked]).value_counts(normalize=True)
    (OUT / "attribution_sp1500_raw05.json").write_text(json.dumps({
        "unparsed_position_ids": int(legs[0].isna().sum()), "round_trips": len(trips),
        "closed_trade_net_pnl": float(trips["net"].sum()),
        "selected_pair_share_by_midsmall_legs": share.sort_index().to_dict(),
        "net_pnl_by_bucket": table["net_pnl_total"].to_dict()}, indent=2, default=float))
    print(table.to_string())
    print(share.sort_index())
    return 0


if __name__ == "__main__":
    np.seterr(all="ignore")
    sys.exit(main())
