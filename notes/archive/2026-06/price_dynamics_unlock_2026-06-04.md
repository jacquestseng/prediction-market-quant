# The data-gap unlock: price-history collector (audit-66e, 2026-06-04)

## The realization (operator was right to keep pushing)
The operator's point — top traders make millions, top 0.1% earn 70%, more
trades = more money, the inefficiency is real — is correct, and it exposed WHY
the edge hunt kept converging on "FLB + selection": **every other promising
lead needed price-DYNAMICS data the project does not store.** `market_mids`
keeps only the LATEST snapshot per (ticker, venue) — an UPSERT, not a log
(verified: 6,050 rows = 6,050 distinct tickers, median 1 obs/market). `pm_trades`
is empty. So the project is **blind to price dynamics**, which makes the entire
stock-market-analogue family UNTESTABLE on our own data:
  - short-term reversal (Jegadeesh-Lehmann) — fade a jump
  - momentum / underreaction (Jegadeesh-Titman; PEAD analogue) — PM's MOST-cited
    inefficiency is slow information incorporation in low-volume markets
  - mean-reversion to a moving anchor (Ornstein-Uhlenbeck stat-arb)
  - statistical pairs / correlation arb (NOT deterministic — that's bot-owned)
  - volatility / turnover selection (where the maker spread is rich)

You can't find a price-path pattern if you never record the path. That is the
genuine "overlooked spot."

## What was built (the unlock)
1. **`price_history` table** (db.py) — APPEND-ONLY (id, ts, venue, ticker,
   yes_bid, yes_ask, mid, last_price), indexed by (ticker, venue, ts). One row
   per market per persist cycle.
2. **Writer integrated into `upsert_market_mid`** — every MTM upsert now ALSO
   appends a history row, in the SAME transaction, **best-effort** (wrapped so a
   failure can NEVER break the live MTM/money path). Collection starts the
   moment this ships.
3. **`prune_old_price_history(30d)`** wired into the supervisor housekeeping
   cycle (the table grows ~1 row/market/cycle).
4. **`load_price_path()`** research helper + **`src/research/price_dynamics.py`**
   — `coverage()` (gating: how much path has accrued) + `reversal_vs_momentum()`
   (model-independent: measures whether a >=X move CONTINUES or REVERTS over a
   forward window, conditioned on move-size AND horizon — the discipline the
   project's generic overreaction-fade lacked). Returns "insufficient data"
   until ~30 rich paths accrue; re-run weekly.
5. 4 regression tests; 932 suite green; live FLB byte-identical.

## How this finds the next edge
As paths accumulate (days-weeks), re-run `price_dynamics.summarize()`:
  - If `reversal_vs_momentum` shows mean-continuation > 0 at a PATIENT horizon
    (60m / 6h) in a domain → an UNDERREACTION/momentum edge a maker can capture
    (trade WITH the move) — the opposite of the failed fade, and PM's most-cited
    inefficiency. Validate vs settlement + costs, then graduate to a paper
    module via the manifest workflow.
  - If mean-continuation < 0 at a specific move-size/horizon/domain → a
    conditioned reversal/fade edge (the generic version inverted; a CONDITIONED
    one may survive).
  - Extend with pairs/correlation (correlated markets' spread mean-reversion)
    and volatility-selection once the single-market dynamics are mapped.

The KEY discipline (learned this session): validate a path signal against
REALIZED settlement / forward price, never a model; separate the patient
(maker-fillable, minutes-hours) horizon from the latency-race horizon bots own.

## Honest framing
This does not hand over an edge today — it removes the blindfold. The prior
hunts were structurally incapable of finding price-dynamics edges because the
data didn't exist. Now it will. Combined with the live `flb_underconfident`
paper test (Le politics band-extension), the project has two running
experiments + a new data foundation for a whole class of untested edges.
Re-run the analysis weekly; the first signal that survives the discipline is
the next strategy.
