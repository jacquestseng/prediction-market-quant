# Triangular Arb Module — BUILT (audit-25, 2026-05-15)

> **Status: BUILT and registered in paper-mode override.** This doc
> remains the per-step build spec for reference + future re-builds
> if the strategy is rewritten. The strategy lives at
> `src/strategies/triangular_arb.py`. Tests at
> `tests/test_triangular_arb.py` (20 tests). Operational notes:
> - Paper-mode override pre-installed in `logs/module_modes.json`
> - Clear with `pmq clear-module-mode triangular_arb` after 30
>   settled paper fills with positive CLV.
> - Kill criterion: `check_triangular_arb` (hit<80% AND Sortino<0
>   AND ann_return<1% for 3 consecutive weeks).
> - Backtest harness: deferred to v2 (paper-mode validation is the
>   forward-test gate per CLAUDE.md §P6).

The original step-by-step build spec follows for reference.

## Strategy in one paragraph

Many Kalshi events expose multiple mutually-exclusive YES contracts
that should price as a probability simplex: Σ pᵢ = 1. In practice
they don't — retail flow distorts certain outcomes and the simplex
violation persists for hours-to-days because no single binary
arbitrage closes it. The strategy detects events where Σ yes_ask − 1
is materially negative (basket UNDERpriced) or Σ yes_bid − 1 is
materially positive (basket OVERpriced), then takes a **basket**
position split across the cheapest legs as a maker. Payoff is locked
once all but one leg fills (the remaining leg settles to ≤ $1 by
construction). Edge per contract is small (0.5–2¢) but capital lockup
is shorter than cross-venue arb (the entire basket resolves on the
same event), and it diversifies from FLB.

**Empirical grounding**: This strategy is NOT directly validated in
a paper. It's an extension of Bürgi/Deng/Whelan's binary mispricing
into the multi-outcome simplex. The closest published evidence is:
- Della Vedova 2026 §4: bot edge concentrates in early entry (multi-
  outcome events are typically opened weeks before resolution).
- Akey et al. 2026: top makers concentrate in liquid multi-outcome
  events. Cite both as `source_paper` on emitted Signals.

## Pre-flight (do BEFORE writing code)

1. **Read the manifest workflow.** `CLAUDE.md` §J + `docs/ADD_STRATEGY.md`.
   The triangular arb follows this pattern — drop a new file in
   `src/strategies/`, declare a MANIFEST, add one line to
   `registry.py`. **Never edit `runner._init_strategies`.**
2. **Read FLB's risk-plumbing wiring.** `src/strategies/flb_residual.py`
   `_make_flb_residual` factory closure. Note how it wires
   `runner.risk.dynamic_equity`, `runner.risk.positions.net_yes`,
   and `per_event_cap_pct`. Triangular arb uses the same primitives
   but a different cap dimension (`per_event` binds at the EVENT
   level — perfect for this strategy since one basket = one event).
3. **Check Kalshi event grouping.** Kalshi exposes
   `GET /v2/events/{event_ticker}` which lists all sibling markets.
   `src/core/venues/kalshi.py::KalshiClient.get_event` should
   already exist — verify it. If not, add it before continuing.
4. **Read the news_killswitch.** `src/live/news_killswitch.py`.
   Triangular arb must respect it — abort emission when the event's
   ticker matches a paused event.
5. **Run the suite.** `venv/Scripts/python.exe -m pytest tests/ -q`.
   Baseline should be ≥591 passing as of audit-25.

## Build steps (one PR per step is ideal)

### Step 1 — `src/strategies/triangular_arb_config.py`

Tunable constants ONLY. No logic. Pattern: `flb_config.py`.

> **NOTE (audit-28/audit-60):** the snippet below is ILLUSTRATIVE. The
> authoritative constants live in `src/strategies/triangular_arb_config.py`
> and were retuned in audit-28 — the allowlist and TTR window shown here
> are the CURRENT values, but always read the source for ground truth.
> (audit-60 doc-sync: the original audit-25 allowlist named
> KXSENATESEATS/KXPRIMARYWINNER/KX{ROY,MVP}* which had ZERO live markets;
> they were removed in audit-28.)

```python
"""Triangular-arb tunables. Audit-25, retuned audit-28.

Edge thresholds are intentionally conservative. Multi-outcome
simplex violations on Kalshi tend to be 1-3¢ on event-grouped
markets like KXOSCARPIC, KXNEXTTEAMNBA, KXNEXTUKPM. Set the
minimum mispricing comfortably above the 2-sided spread we'd
pay to enter — otherwise we burn fees on noise.
"""
from decimal import Decimal

# Minimum number of sibling legs for the strategy to consider an
# event. A 2-outcome event reduces to binary FLB territory and
# doesn't add diversification value. ≥3 outcomes is where the
# simplex math matters.
MIN_EVENT_LEGS = 3

# Maximum number of legs we'll basket-trade. Kalshi events with
# 15+ outcomes (e.g. some primary-winner markets) blow past per-
# event cap fragmentation; restrict to the top-K cheapest legs.
MAX_BASKET_LEGS = 6

# Σ yes_ask must be at least this far below 1.0 to fire a BUY
# basket. 0.03 = 3¢ across the basket — covers fees on quadratic
# series plus a margin. Tighter on quadratic_with_maker_fees.
MIN_BASKET_UNDERPRICE_DOLLARS = Decimal("0.03")

# Conservative cap on YES asks we'll consider in the basket.
# Legs at >$0.80 are "favorite" territory — FLB already covers
# them and the residual on the multi-outcome side is dominated
# by the favorite, not the basket. Skip those legs.
MAX_LEG_PRICE = Decimal("0.40")

# Excluded series. Multi-outcome events on Kalshi sometimes have
# stale tail outcomes (e.g. eliminated candidates). The event
# stays "open" but the tail markets have effectively zero
# probability, distorting Σ pᵢ. Use known-good series only.
ALLOWED_EVENT_SERIES_PREFIXES = (   # audit-28 — verified-live only
    # Awards: winner-take-one
    "KXOSCARPIC", "KXOSCARDIR", "KXOSCARACTR", "KXOSCARACTO",
    "KXEMMYWINNER", "KXGRAMMYAOTY", "KXGRAMMYWINNER", "KXTONYAWARD",
    # Politics: single winner per election/appointment
    "CONTROLS", "CONTROLH", "GOVPARTY", "KXPRESPARTY",
    "KXNEXTSPEAKER", "KXNEXTPRESSEC", "KXNEXTLABORSEC", "KXNEXTDEF",
    "KXNEXTAG", "KXNEXTUKPM", "KXNEXTISRAELPM", "KXNEXTROMANIAPM",
    "KXBRPRESIDENT", "KXXISUCCESSOR", "KXNEWPOPE",
    # Sports management: single hire per team/year
    "KXNEXTMANAGERMLB", "KXNEXTNBACOACH", "KXNEXTTEAMNBA", "KXNEXTTEAMNFL",
)

# Maximum time-to-resolution in days. Audit-28: raised 30 → 180.
# Multi-outcome winner-take-one events (next-PM, award winners) have
# year-long horizons; a 30d cap rejected EVERY live event. Capital
# lockup is gated by TRIANGULAR_MIN_ANN_RETURN_PCT=5% instead.
TRIANGULAR_MAX_TTR_DAYS = 180

# Minimum time-to-resolution. Audit-28: raised 6h → 48h (the 6h floor
# sat in the dead zone where retail compression already closed the
# residual; Della Vedova §5.1 shows edge ≈ 0 in the final days).
TRIANGULAR_MIN_TTR_HOURS = 48

# Kelly fraction (separate knob from FLB so they can drift).
TRIANGULAR_KELLY_FRACTION = 0.10
```

### Step 2 — `src/strategies/triangular_arb.py`

The strategy. Skeleton:

```python
"""Triangular-arb on Kalshi multi-outcome events. Audit-25.

Detects Σ yes_ask < 1 − threshold on event-grouped markets and
emits maker BUY signals on the K cheapest legs. The basket
position locks the simplex violation once all but one leg fills.

Per CLAUDE.md P2: maker-only (post_only=True) forever.
Per CLAUDE.md P3: domain-aware (politics has Le-domain α; not
  applied here since the simplex violation is a CROSS-LEG
  residual, not a per-leg directional bet — Le α cancels in
  the basket).
Per CLAUDE.md P4: LIP-rebate-eligible legs get priority sort.
Per CLAUDE.md §E: cap-aware sizing via runner._max_contracts_under_caps.

Source papers:
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
  (binary FLB; the multi-outcome version is the natural extension)
- research/papers/dellavedova_2026_execution_not_information.pdf
  (lifecycle edge applies — bias toward longer-TTR events)
"""
from __future__ import annotations
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Iterable, Optional

from src.core.domain import (
    MIN_TICK, Market, OrderBookSnapshot, Signal,
)
from src.core.strategy_manifest import StrategyManifest
from src.strategies.base import Strategy
from src.strategies.triangular_arb_config import (
    ALLOWED_EVENT_SERIES_PREFIXES,
    MAX_BASKET_LEGS, MAX_LEG_PRICE,
    MIN_BASKET_UNDERPRICE_DOLLARS, MIN_EVENT_LEGS,
    TRIANGULAR_KELLY_FRACTION,
    TRIANGULAR_MAX_TTR_DAYS, TRIANGULAR_MIN_TTR_HOURS,
)


class TriangularArbStrategy(Strategy):
    module_id = "triangular_arb"

    def __init__(
        self, *,
        module_id: str = "triangular_arb",
        capital_allocation: float = 0.10,
        event_sibling_fn: Optional[Callable[[str], list[Market]]] = None,
        position_fn: Optional[Callable[[str], int]] = None,
        bankroll_fn: Optional[Callable[[], Decimal]] = None,
        per_event_cap_pct: float = 0.05,
    ) -> None:
        super().__init__(module_id=module_id, capital_allocation=capital_allocation)
        # event_sibling_fn(event_ticker) -> [Market, ...] for all sibling
        # markets in the event. Wired by the runner from a cache populated
        # at universe build time.
        self.event_sibling_fn = event_sibling_fn
        self.position_fn = position_fn
        self.bankroll_fn = bankroll_fn
        self.per_event_cap_pct = per_event_cap_pct
        # Per-event last-quote memo (avoid re-emitting same basket).
        self._last_basket: dict[str, tuple] = {}

    async def on_orderbook(
        self, snap: OrderBookSnapshot, market: Market
    ) -> Iterable[Signal]:
        # IMPORTANT: this strategy is event-driven, not market-driven.
        # We get called per-market WS update but emit basket signals on
        # the EVENT. To avoid emitting K duplicate baskets per WS tick
        # (one per sibling), dedup on event_ticker + recompute only
        # when the trigger market's price moved enough to matter.

        # 1. Series filter
        if not _allowed_series(market):
            return ()

        # 2. Pull all sibling legs for this event
        if self.event_sibling_fn is None:
            return ()  # not wired (tests)
        siblings = self.event_sibling_fn(market.event_ticker)
        if len(siblings) < MIN_EVENT_LEGS:
            return ()

        # 3. Compute Σ yes_ask (basket cost). Reject if any leg
        # has stale / missing prices.
        legs_with_price = [m for m in siblings if m.yes_ask is not None]
        if len(legs_with_price) < MIN_EVENT_LEGS:
            return ()
        basket_cost = sum((m.yes_ask for m in legs_with_price), Decimal("0"))

        # 4. Mispricing check
        underprice = Decimal("1") - basket_cost
        if underprice < MIN_BASKET_UNDERPRICE_DOLLARS:
            return ()

        # 5. Time-horizon check (event-level deadline; takes the
        # MAX close_time across siblings since they share resolution)
        # ... (use _ttr_days helper, same shape as FLB)

        # 6. Pick the K cheapest legs (those carry the most of the
        # mispricing per dollar deployed)
        cheapest = sorted(legs_with_price, key=lambda m: m.yes_ask)
        basket = [m for m in cheapest if m.yes_ask <= MAX_LEG_PRICE]
        basket = basket[:MAX_BASKET_LEGS]
        if not basket:
            return ()

        # 7. Dedup: only re-emit if basket composition or prices changed
        basket_key = tuple(
            (m.ticker, str(m.yes_ask)) for m in basket
        )
        if self._last_basket.get(market.event_ticker) == basket_key:
            return ()
        self._last_basket[market.event_ticker] = basket_key

        # 8. Build Signals — one per leg (BUY YES at leg's bid+1¢ as maker)
        signals = []
        for m in basket:
            quote_price = max(MIN_TICK, m.yes_bid + MIN_TICK) if m.yes_bid else m.yes_ask
            signals.append(Signal(
                module_id=self.module_id,
                market_ticker=m.ticker,
                side="yes",
                action="buy",
                fair_value=quote_price,
                confidence=0.7,
                urgency="maker_only",
                horizon_seconds=int(...),  # event TTR clamped
                rationale=(
                    f"basket-leg of {len(basket)} ({market.event_ticker}): "
                    f"Σ yes_ask = {basket_cost:.3f}, underprice = "
                    f"${underprice:.3f}"
                ),
                source_paper="research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf",
                # NOTE: Della Vedova lifecycle multiplier applies here too —
                # call lifecycle_multiplier(ttr_days) and pass through.
            ))
        return signals

    def prune_state_for(self, active_tickers: set[str]) -> int:
        # Drop dedup memo entries whose event has no remaining
        # active sibling tickers. Pattern: FLB.prune_state_for.
        ...


def _allowed_series(market: Market) -> bool:
    s = (market.series_ticker or "")
    return any(s.startswith(p) for p in ALLOWED_EVENT_SERIES_PREFIXES)


# ---- Factory + MANIFEST ----

def _make_triangular_arb(runner: object) -> "TriangularArbStrategy":
    """Factory. Wires event-sibling lookup from the runner's universe
    cache, plus the standard risk hooks."""
    s = runner.settings
    return TriangularArbStrategy(
        module_id="triangular_arb",
        capital_allocation=0.10,
        event_sibling_fn=runner._kalshi_event_siblings_cached,
        position_fn=runner.risk.positions.net_yes,
        bankroll_fn=runner.risk.dynamic_equity,
        per_event_cap_pct=getattr(s, "per_event_cap_pct", 0.05),
    )


MANIFEST = StrategyManifest(
    module_id="triangular_arb",
    description=(
        "Module 11 — Kalshi multi-outcome simplex residual. Detects "
        "Σ yes_ask < 1 on event-grouped markets and baskets the "
        "cheapest legs as maker buys. Diversifies from FLB (binary)."
    ),
    venue_kind="kalshi",
    default_capital_allocation=0.10,
    default_enabled=True,
    backtest_supported=True,
    kill_criterion_name="check_triangular_arb",
    make=_make_triangular_arb,
)
```

### Step 3 — Add `runner._kalshi_event_siblings_cached`

In `src/live/runner.py`, add a method that returns sibling markets
for a given `event_ticker` from the universe cache (don't hit Kalshi
REST per-call — too slow on the hot path).

```python
def _kalshi_event_siblings_cached(self, event_ticker: str) -> list[Market]:
    """All Kalshi markets in `event_ticker` currently in the universe.
    Built by `_build_watchlist` indexing markets by event."""
    return self._event_siblings_index.get(event_ticker, [])
```

And populate `self._event_siblings_index` at the end of
`_build_watchlist`. Index by `event_ticker`. Lifetime: per universe-
refresh cycle.

### Step 4 — Kill criterion

In `src/core/kill_criteria.py`, add `check_triangular_arb()` following
the `check_flb_residual` pattern. Triple condition:
- weekly hit_rate < 80% (multi-outcome basket should hit ≥80% — each
  leg has lower individual hit rate but the BASKET only fails if
  no leg wins, which is rare for a 3-6 leg basket on a real event)
- weekly Sortino < 0
- weekly `ann_return_on_locked_capital_pct` < 1%

Register in the manifest's `kill_criterion_name`.

### Step 5 — Universe selector

Add a Tier-A pool to `_build_watchlist` for event-grouped markets.
Triangular arb needs ALL sibling legs subscribed to compute basket
cost, so the universe selector should subscribe sibling-groups
atomically (all-or-none) up to the watchlist budget.

### Step 6 — Registry

`src/strategies/registry.py` — add ONE line:
```python
from src.strategies.triangular_arb import MANIFEST as TRIANGULAR_ARB_MANIFEST
```
And append to `ALL_MANIFESTS`.

### Step 7 — Tests

Create `tests/test_triangular_arb.py`:
1. Emission: 3-leg event with Σ yes_ask = 0.94 → emits 3 buy signals
2. No-emit: 3-leg event with Σ yes_ask = 1.01 → no signals
3. No-emit: 2-leg event (binary — FLB territory) → no signals
4. Series filter: a series not in `ALLOWED_EVENT_SERIES_PREFIXES`
   never emits even when underpriced
5. TTR gate: < `TRIANGULAR_MIN_TTR_HOURS` → no emit
6. Dedup: same basket prices on consecutive ticks → emit ONCE
7. Manifest: registered, factory closure builds a valid strategy
8. Kill criterion: 3 weeks of all-three-conditions → breached

Target: 8–12 tests, ~150 LOC.

### Step 8 — Backtest

`src/backtest/run_triangular_arb.py`. The Becker dataset has Kalshi
multi-outcome event grouping. Iterate events, replay orderbook
snapshots, simulate basket entries at maker prices, settle at event
resolution. Output JSON should match other backtest runners:
`{"strategy": "triangular_arb", "n_baskets": N, "n_wins": W,
"ann_return_on_locked_capital_pct": X, "sortino": Y, ...}`.

Set `backtest_supported=True` on the manifest (already done in the
skeleton). `pmq backtest triangular_arb` picks it up automatically
from `backtest_supported_modules()`.

### Step 9 — Paper-mode override BEFORE first runner restart

```powershell
pmq set-module-mode triangular_arb paper
```

This routes all triangular-arb orders through the paper simulator
**even when KALSHI_MODE=live**. FLB stays live. Audit-24 P3 defense
in depth.

### Step 10 — Restart and validate

```powershell
pmq stop && pmq start
pmq strategies          # confirm triangular_arb appears as `paper*`
```

Watch `/strategies` + `/analyze` + `/positions` for 30+ paper fills.
The forward-test gate (CLAUDE.md §P6.c) blocks live promotion until
n ≥ 30 settled fills with positive avg CLV.

### Step 11 — Promote to live (when ready)

After ≥30 paper fills with positive avg CLV:
```powershell
pmq clear-module-mode triangular_arb
pmq stop && pmq start
```

If you need to live-promote early:
```bash
PMQ_FORWARD_TEST_GATE_OVERRIDE=triangular_arb
```
in `.env`. Fires CRITICAL alert at every startup (intentional).

## Risk-plumbing notes

- **Per-event cap (5% equity)** is the natural binder. One basket
  IS one event, so the cap directly limits basket size in dollars.
  The strategy doesn't need its own per-event accounting.
- **Cross-strike correlation (event-position guard)**: not needed.
  All basket legs ARE the same event by construction. The per-event
  cap aggregates them.
- **Direction-conflict**: Triangular arb only emits BUY YES on
  legs. There's no SELL path. No direction conflict possible.
- **Lifecycle multiplier**: APPLY IT. The Della Vedova overlay
  (`flb_config.lifecycle_multiplier`) was generalized to the
  `Signal.kelly_multiplier` field in audit-25. Set it the same way
  FLB does: compute event TTR, multiply.

## What NOT to do

- ❌ Don't take legs at yes_ask (post_only=False). One leg's taker
   fee can eat the entire basket edge.
- ❌ Don't size the basket as a single position. Each leg is a
   separate order; the runner caps them independently.
- ❌ Don't fire on 2-leg events (binary). FLB already covers those
   with a tighter calibrator. The legitimate triangular edge needs
   ≥3 outcomes for the simplex math to mean anything.
- ❌ Don't apply Le-domain α to leg prices. Le's α is a YES-side
   directional bias on a SINGLE binary contract. In a multi-outcome
   basket, the α cancels across legs (Σᵢ αᵢ = 0 if domain priors
   are mean-zero across outcomes).
- ❌ Don't modify FLB. If shared primitives need updating, add
   helpers; don't refactor FLB's hot path. Audit-25's
   `test_strategy_manifest_registry::test_runner_init_uses_registry`
   regression test guards against accidental coupling.
- ❌ Don't skip the kill criterion. Real arb edges decay; the kill
   criterion catches drift and auto-disables the module.

## Estimated effort

- Step 1 (config): 30 min
- Step 2 (strategy): 4-6 hours (the basket computation + dedup)
- Step 3 (event-siblings cache in runner): 1 hour
- Step 4 (kill criterion): 1 hour
- Step 5 (universe selector update): 2 hours
- Step 6 (registry): 5 min
- Step 7 (tests): 3 hours
- Step 8 (backtest): 4 hours
- Steps 9–11 (operationalize): 30 min + paper-validation time

**Total: ~16 hours engineering, then 1-2 weeks paper validation.**

## Acceptance criteria

- All existing tests still pass (currently 591 as of audit-25)
- New tests for triangular_arb pass
- `pmq strategies` shows `triangular_arb` as `paper*` after the
  paper-mode override
- `pmq backtest triangular_arb` runs to completion and emits the
  standard JSON shape
- ≥30 paper fills with avg CLV ≥ 0 before live promotion
- FLB live trading unchanged throughout (verify
  `pmq strategies` still shows `flb_residual` as `active` / `live`)

## When NOT to build this

- If FLB starts misbehaving (hit rate drops below 85% over 50+
  fills). Triangular arb won't save it; debug FLB first.
- If the operator decides to expand to Polymarket.US instead. PM
  is a bigger ROI lever once it's wired (Della Vedova + lower
  fees) but requires the B1 work first.
- If multi-outcome events are scarce in the live universe. Check
  `pmq universe` to see how many ≥3-outcome events exist — if
  fewer than ~20 at any time, the strategy will be capital-starved.
