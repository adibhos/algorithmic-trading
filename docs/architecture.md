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
    subgraph FORM["statarb.analysis · monthly formation (D-01)"]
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
    subgraph DAY["statarb.trading + statarb.risk · daily"]
        KF["kalman.py<br/>β_t, α_t on log prices (D-12)<br/>z = forecast error / σ_forecast"]
        SIG["signals.py<br/>enter |z|≥2 · exit |z|≤0.5 · stop |z|≥4<br/>time stop 3×HL · cooldown · large-move block (D-14)<br/>re-hedge only if β drifts >15% (D-13)"]
        RISK["risk/var.py<br/>inverse-vol sizing (D-16)<br/>VaR / ES 99% limits · stress replay (D-17)"]
        COST["costs.py<br/>IBKR tiered fees + spread + slippage + borrow (D-15)"]
    end

    PAIRS --> KF
    PANEL -- "today's prices, large-move flags" --> KF
    KF --> SIG --> RISK
    COST --> S5
    COST --> RISK

    %% ---------------- planned ----------------
    subgraph PLAN["Planned"]
        BT["Walk-forward backtester<br/>form on [t−252, t] → trade (t, t+21]<br/>with costs → roll forward<br/>purged CV for parameter tuning"]
        EXE["Order execution<br/>IBKR at t+1 (MOO / MOC)"]
        MON["Live vs backtest<br/>tracking report"]
    end

    RISK -.-> EXE -.-> MON
    PAIRS -.-> BT
    SIG -.-> BT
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
| Kalman | Log prices of each pair | Recursive β, α; standardised forecast error | β_t, z_t | Signals |
| Signals | z_t, β_t, half-life, flags | State machine with hysteresis and stops | Target position, events | Risk, execution |
| Risk | Pair spread returns, targets | Volatility sizing, VaR/ES, stress replay | Sized orders within limits | Execution |
| Backtest | Panel history | Walk-forward: form → trade one month → roll | Out-of-sample P&L, turnover, cost sensitivity | Parameter decisions (Q-1 to Q-4) |

## Timing

| When | Job | Command |
|---|---|---|
| Daily, after 16:30 ET | Ingest, clean, Kalman update, signals, risk | `statarb run` (+ daily loop, planned) |
| First session of each month | Formation | `statarb form` |
| Monthly or quarterly | Walk-forward re-run, live-vs-backtest review | planned |
| On a schedule | Universe snapshot (builds point-in-time history) | `statarb universe snapshot` |
