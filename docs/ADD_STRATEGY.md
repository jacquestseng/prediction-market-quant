# Adding a new strategy

Audit-24 P3 introduced the StrategyManifest registry. Adding a new
strategy is one new file + one new line in `registry.py` + (optional)
one new kill-criteria function. **You never edit `runner.py`.**

The current roster (`pmq strategies`):

- `lip_mm` — Kalshi maker (currently disabled by operator pending
  bankroll-gated re-enable with concentration refactor)
- `flb_residual` — Kalshi favorite-longshot residual (the alpha — LIVE)
- `cme_macro` — Kalshi FOMC vs CME ZQ futures gap (event-driven idle)
- `triangular_arb` — Kalshi multi-outcome simplex residual (paper)
- `cross_venue_lead_lag` / `cross_venue_retail_fade` /
  `cross_venue_calibration_residual` — gated on
  `config/outcome_mappings.yaml`

See `ROADMAP.md` at the project root for the queued strategies
(Weather ensemble, Yang PM-US longshot maker, LIP concentration
refactor) and rationale.

Estimated time: 2–4 hours for a competent strategy + tests.

---

## 1. Create the strategy file

`src/strategies/<your_strategy>.py`

```python
from src.strategies.base import Strategy   # the ABC (NOT "StrategyBase")
from src.core.domain import Signal
from src.core.strategy_manifest import StrategyManifest

class YourStrategy(Strategy):
    module_id = "your_strategy"

    def __init__(self, *, capital_allocation: float = 0.10, ...) -> None:
        super().__init__(
            module_id=self.module_id,
            capital_allocation=capital_allocation,
        )

    async def on_orderbook(self, snap, market) -> Iterable[Signal]:
        # Strategy logic. Return Signal(...) when you want to trade.
        ...


def _make_your_strategy(runner):
    """Factory closure — receives the runner so callbacks can read
    runner state (positions, equity, caches). The runner attributes
    you can wire to: runner.risk (RiskManager), runner.settings,
    runner.risk.dynamic_equity (for bankroll-relative caps)."""
    return YourStrategy(
        capital_allocation=runner.settings.cap_your_strategy_pct,
        # ... any other runner-state wiring
    )


MANIFEST: StrategyManifest = StrategyManifest(
    module_id="your_strategy",
    description="One-line summary of the thesis",
    venue_kind="kalshi",                # or "polymarket" or "cross_venue"
    default_capital_allocation=0.10,
    default_enabled=True,
    backtest_supported=False,           # True if you add a backtest runner
    kill_criterion_name="check_your_strategy",
    make=_make_your_strategy,
)
```

**Don't put magic numbers in the strategy file.** Create
`src/strategies/<your_strategy>_config.py` for tunable constants
(price bands, edge floors, capital defaults). FLB and LIP MM both
follow this pattern — copy `flb_config.py` as a template.

## 2. Register the manifest

`src/strategies/registry.py` — one import + one entry in `ALL_MANIFESTS`.
That's the whole runner wiring. The runner reads `ALL_MANIFESTS` at
startup, calls `manifest.make(self)` for each, and respects
`disabled_modules.json` + `module_modes.json` overrides.

## 3. Add a kill criterion (if the strategy can be auto-disabled)

`src/core/kill_criteria.py` — add a `check_your_strategy()` function
following the pattern of `check_flb_residual` or `check_lip_mm`.
Wire its name into the manifest's `kill_criterion_name` field. No
dispatch-table edit needed — `kill_criteria.py` reads
`kill_criterion_name` from each manifest.

## 4. Paper-mode override BEFORE restarting the runner

This is the critical safety step that protects FLB (and any other
live module) from a new strategy's regression:

```powershell
pmq set-module-mode <your_strategy> paper
```

Writes to `logs/module_modes.json`. Even if `KALSHI_MODE=live`, the
new module's orders route through the paper simulator. Existing live
modules are unaffected.

## 5. Add a backtest (optional)

`src/backtest/run_<your_strategy>.py` — let an operator run
`pmq backtest <your_strategy>` and see historic performance on the
Becker dataset. Set `backtest_supported=True` on the manifest;
the CLI's argparse `choices=` reads from
`backtest_supported_modules()`.

## 6. Add tests

`tests/test_<your_strategy>.py` — minimum:
- Strategy emits when conditions are met
- Strategy skips when conditions are not met
- Edge calc / decision math directly
- Kill criteria function

Pattern: copy FLB test cases from `tests/test_strategies.py` and
`tests/test_flb_kill_band_threshold.py`.

## 7. Restart and validate

```powershell
pmq restart             # audit-53: now also cycles the dashboard, so
                        # code changes actually show. (stop+start is fine
                        # too; restart is the one-shot.)
pmq strategies          # confirm the new module appears with mode `paper*`
                        # (the `*` indicates the per-module override)
```

FLB continues live. The new module quotes paper.

## 7.5. VERIFY AGAINST REAL VENUE DATA (do not skip — audit-54 lesson)

**Passing unit tests is NOT proof the module works.** Weather was
non-functional for FOUR audits (50→53) while every unit test passed,
because the tests asserted the parser against the parser's *own
assumptions* — and the real Kalshi series convention was different
(`KXHIGHT<CITY>`, not the assumed `KXHIGH<CITY>`). The bug was only
found by looking at the `market_mids` table (real captured data) by hand.

Before trusting any new module, verify its parsing/universe logic against
**actual venue responses**, not fixtures you wrote:

1. **Confirm the real ticker/series shape.** Query what the venue actually
   sends, e.g.:
   ```
   venv/Scripts/python.exe -c "import sqlite3; c=sqlite3.connect('db/pmq.sqlite'); \
   print(sorted({r[0].split('-')[0] for r in c.execute(\"SELECT DISTINCT market_ticker FROM market_mids WHERE market_ticker LIKE 'KX<YOURPREFIX>%'\")}))"
   ```
   Make your parser handle exactly those, and add a regression test that
   pins the *real* shapes (see `test_parse_real_kalshi_kxhight_series`).
2. **Confirm the universe probe returns markets.** Kalshi's
   `series_ticker` filter is EXACT-MATCH — probing a base prefix returns
   nothing. Enumerate the real series (see
   `weather_config.weather_probe_series_tickers`).
3. **Confirm the Signal posts at a valid price.** The runner uses
   `limit_price = qr.fair_value`. `fair_value` MUST be the price you post
   at (e.g. bid+1¢ for a maker), NOT a "fair value"/posterior — or the
   order crosses the ask and is rejected (the audit-54 weather bug).
4. **Watch it actually emit + place in paper.** After restart, confirm
   rows appear (signals/orders tables, the module's dashboard tab). Zero
   activity ≠ "no opportunities" — it's usually a parse/price bug.

A captured-real-fixture contract test (`tests/test_real_ticker_contracts.py`)
exists for the parsers; extend it for your series.

## 8. Promote to live (when ready)

After ≥30 settled paper fills with positive average CLV:

```powershell
pmq clear-module-mode <your_strategy>
pmq stop && pmq start
```

The runner's forward-test gate (CLAUDE.md §P6.c) is checked at
startup; it refuses to start if the gate fails (rc=86). If you need
to live-promote before the gate naturally passes, set
`PMQ_FORWARD_TEST_GATE_OVERRIDE=<your_strategy>` in `.env`. Fires
CRITICAL alert at every startup so you can't deploy live without
seeing the bypass.

## Defense-in-depth: how FLB is protected

If your new module misbehaves, three independent layers protect FLB:

1. **Manifest gate** (`runner._init_strategies`) — only manifests in
   `ALL_MANIFESTS` are instantiated. A factory exception is logged
   and the module is skipped; other modules continue.
2. **Module modes** (`logs/module_modes.json` via `pmq set-module-mode`)
   — `effective_mode_for_module()` in `execution.py` routes orders
   to the paper simulator regardless of `KALSHI_MODE`.
3. **Kill criteria** (`src/core/kill_criteria.py`) — if your strategy
   breaches its kill criterion, it's auto-disabled at the next
   runner restart and a CRITICAL alert fires.

## Common pitfalls

- **Axis confusion**: `qr.fair_value` is side-axis (NO price for
  BUY NO). `live_mid` is YES-axis. Convert one before subtracting.
  The audit-23.13 Kelly axis bug was exactly this — see
  `runner.py` Kelly sizing for the canonical fix.
- **Fractional contracts**: Kalshi V2 sends `count_fp` as fixed-point
  with fractions (e.g. "18.75"). Always `ROUND_HALF_UP`, never `int()`
  truncate.
- **Mode safety**: any new venue-write call MUST go through
  `_assert_writable` in the venue client. Never bypass — the
  three-layer mode gate (env → execution.py → venue) is the
  difference between safe paper and accidental live.
- **Cap-aware sizing**: never trust Kelly alone. Always clamp to
  `_max_contracts_under_caps` in the runner. The 0.8 safety factor
  is intentional (5s exposure cache slip).

## Files this strategy touches

- `src/strategies/<your_strategy>.py` (+ `<your_strategy>_config.py`)
- `src/strategies/registry.py` (one import + one line)
- `src/core/kill_criteria.py` (one function, only if auto-disable wanted)
- `src/backtest/run_<your_strategy>.py` (optional)
- `tests/test_<your_strategy>.py`
- `CLAUDE.md` Section B (one line in the module roster — optional but recommended)

You do **not** edit `src/live/runner.py`. The
`test_strategy_manifest_registry::test_runner_init_uses_registry`
regression test guards this.
