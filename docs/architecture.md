# System architecture

End to end: where data comes from, what is calculated at each step, and how each result is
used. Solid boxes are implemented; dashed boxes are planned. Decision IDs (`D-xx`) link to
[methodology.md](methodology.md).

```mermaid
flowchart TD
    %% ---------------- external ----------------
    subgraph EXT["External sources"]
        WIKI["Wikipedia constituents<br/>+ historical membership CSV"]
        YF["Yahoo Finance<br/>daily OHLCV, adj close, splits, dividends"]
        IBH["IBKR historical<br/>TRADES + ADJUSTED_LAST"]
    end

    %% ---------------- data layer ----------------
    subgraph DATA["statarb.data · daily after the close"]
        UNI["universe.py<br/>snapshots → membership intervals<br/>sectors (ICB→GICS)"]
        ING["pipeline.ingest<br/>incremental fetch, 14-day overlap,<br/>full reload if adjustments changed"]
        RAW[("raw/ Parquet<br/>exactly what the vendor sent")]
        CLN["cleaning.py<br/>exchange calendar · gaps ≤3 filled<br/>bad ticks vs market · split check · stale<br/>→ per-row flags + QC report"]
        VAL{"validation.py<br/>re-check rules V01-V10"}
        REP["repair.py<br/>R1 split back-adjust<br/>R2 dividend-factor rebuild"]
        QUAR[("quarantined<br/>excluded from panels")]
        CLEAN[("clean/ Parquet")]
        PANEL["panel.py · PricePanel<br/>dates × symbols: prices, returns, $volume<br/>eligibility lagged 1 day (D-02)"]
    end

    WIKI --> UNI
    YF --> ING
    IBH -.-> ING
    ING --> RAW --> CLN --> VAL
    VAL -- "pass" --> CLEAN --> PANEL
    VAL -- "vendor problem, fixable" --> REP --> CLN
    VAL -- "invariant broken / still failing" --> QUAR
    UNI -- "point-in-time membership" --> PANEL

    %% ---------------- formation ----------------
    subgraph FORM["strategies/pairs/formation.py · monthly formation (D-01)"]
        S1["Stage 1 Tradability<br/>price ≥ $10, median $vol ≥ $50M, 1y history, member (D-02)<br/>+ ≥95% genuine prices in window (D-03)"]
        S2["Stage 2 Grouping<br/>residual returns rᵢ − βᵢ·r_SPY (D-04)<br/>GICS sector → OPTICS on √(2(1−ρ)) (D-05)"]
        S3["Stage 3 Cointegration<br/>Engle-Granger both orders, p = max (D-06)<br/>Benjamini-Hochberg FDR 5% (D-08)<br/>+ Johansen trace (D-09)"]
        S4["Stage 4 Reversion quality<br/>half-life 2-30 sessions<br/>+ Hurst < 0.45 (D-10)"]
        S5["Stage 5 Economics<br/>σ_spread·(z_in − z_out) ≥ 2.5 × IBKR round-trip cost (D-11)"]
        SEL["Selection<br/>top 20 by cost coverage<br/>≤4 per sector, ≤1 per symbol"]
        PAIRS[("reference/formation_YYYYMMDD<br/>every pair + stage it failed")]
    end

    PANEL --> S1 --> S2 --> S3 --> S4 --> S5 --> SEL --> PAIRS

    %% ---------------- daily trading ----------------
    subgraph DAY["daily, after the close: engine/core.py step (D-24)"]
        SNAP["MarketSnapshot(as_of)<br/>data up to today only"]
        KF["strategies/pairs/kalman.py<br/>β_t, α_t on log prices (D-12)<br/>z = error / σ(previous 63 errors)"]
        SIG["strategies/pairs/signals.py<br/>enter |z|≥2 · exit |z|≤0.5 · stop |z|≥4<br/>time stop 3×HL · cooldown · large-move block (D-14)<br/>re-hedge only if β drifts >15% (D-13)"]
        TGT["position targets<br/>vol-targeted size (D-16)"]
        RM["risk/manager.py (D-26)<br/>size, exposure, VaR / ES, stress, loss limits<br/>→ approve · resize · refuse · close"]
        KS{"risk/killswitch.py (D-25)<br/>NORMAL · REDUCE · HALT · FLATTEN"}
        ORD["engine/orders.py<br/>orders = target − book"]
        BOOK[("engine/portfolio.py<br/>positions tagged by pair · P&L · drawdown")]
        COST["engine/costs.py<br/>IBKR fees + spread + slippage + borrow (D-15)"]
    end

    PAIRS --> KF
    PANEL --> SNAP --> KF --> SIG --> TGT --> RM --> ORD
    BOOK --> RM
    RM <--> KS
    ORD --> BOOK
    COST --> S5

    %% ---------------- planned ----------------
    subgraph PLAN["Planned"]
        BT["Walk-forward backtester<br/>form on [t−252, t] → trade (t, t+21]<br/>with costs → roll forward<br/>purged CV for parameter tuning"]
        EXE["Order execution<br/>IBKR at t+1 (MOO / MOC)"]
        MON["Live vs backtest<br/>tracking report"]
    end

    ORD -.-> EXE -.-> MON
    ORD -.-> BT
    COST -.-> BT
    BT -.-> MON

    classDef planned stroke-dasharray: 5 5,fill:#f6f6f6,color:#555;
    class BT,EXE,MON,IBH planned;
    classDef store fill:#eef4ff,stroke:#4a6fa5;
    class RAW,CLEAN,PAIRS store;
```

## What flows where

| Step | Input | Calculation | Output | Used by |
|---|---|---|---|---|
| Ingest | Vendor API, one request per symbol | Incremental fetch; reload history if the vendor revised adjustments | `raw/` | Cleaning |
| Clean | `raw/` | Calendar alignment, gap fill, bad-tick and split detection, stale flag | Clean frame + QC report | Validation |
| Validate | Clean frame | Re-check rules V01–V10; repair R1/R2 and re-clean once; else quarantine | `clean/` with status ok / repaired / quarantined | Panel |
| Panel | `clean/` + membership | Wide matrices; returns only between genuine prices; eligibility uses data up to *t−1* | `PricePanel` | Formation, daily loop |
| Formation | Last 252 sessions of the panel | 5-stage funnel (table in methodology.md) | `formation_YYYYMMDD` | Daily loop, backtester |
| Snapshot | Panel + `as_of` | Truncates every accessor at `as_of` | `MarketSnapshot` | Strategy |
| Kalman | Genuine log prices of each pair | Recursive β, α; forecast error ÷ σ(previous 63 errors) | β_t, z_t | Signals |
| Signals | z_t, β_t, half-life, large-move flags | State machine with hysteresis and stops | Position, event | Targets |
| Targets | Signal events, book holdings, capital | Vol-targeted size on entry; re-hedge x on rebalance | `PositionTarget`s | Risk manager |
| Risk manager | Targets, book, snapshot, engine health | Sizing caps, exposure, VaR / ES, stress, loss limits; escalation level | Approved targets, closes, refusals | Orders, kill switch |
| Orders | Approved targets − book | Diff; mark risk-reducing; count and fat-finger checks | Orders tagged by pair | Backtest fills / IBKR |
| Backtest | Panel history | Walk-forward: form → trade one month → roll | Out-of-sample P&L, turnover, cost sensitivity | Parameter decisions (Q-1 to Q-4) |

## Timing

| When | Job | Command |
|---|---|---|
| Daily, after 16:30 ET | Ingest, clean, Kalman update, signals, risk | `statarb run` (+ daily loop, planned) |
| First session of each month | Formation | `statarb form` |
| Monthly or quarterly | Walk-forward re-run, live-vs-backtest review | planned |
| On a schedule | Universe snapshot (builds point-in-time history) | `statarb universe snapshot` |
