# Adding a new strategy

Quick reference for adding a new strategy module to the bot. Use this
as a checklist; the system has 5 strategy modules already (lip_mm,
flb_residual, cme_macro, informed_flow_fader, cross_venue) so the
pattern is well-established.

Estimated time: 2-4 hours for a competent strategy + tests.

---

## 1. Create the strategy file

`src/strategies/<your_strategy>.py`

```python
from src.strategies.base import StrategyBase
from src.core.domain import Signal

class YourStrategy(StrategyBase):
    module_id = "your_strategy"

    def __init__(self, *, capital_allocation: float = 0.10, ...) -> None:
        super().__init__(
            module_id=self.module_id,
            capital_allocation=capital_allocation,
        )

    async def on_orderbook(self, snap, market) -> Iterable[Signal]:
        # Your strategy logic. Return Signal(...) when you want to trade.
        ...
```

**Don't put magic numbers in the strategy file**. Create
`src/strategies/<your_strategy>_config.py` for tunable constants
(price bands, edge floors, capital allocation defaults). FLB and
LIP MM both follow this pattern — copy `flb_config.py` as a template.

## 2. Wire it into the runner

`src/live/runner.py` — find where `self.strategies` is populated
(search for `flb_residual` to find the location). Add your strategy
to the list. Confirm:
- `capital_allocation` reads from env if you want per-deploy overrides
- Your strategy's `on_orderbook` is called for both Kalshi and PM
  markets, OR add a venue gate inside the strategy if Kalshi-only

## 3. Add kill criteria

`src/core/kill_criteria.py` — add a `check_<your_strategy>` function
following the pattern of `check_flb_residual` or `check_lip_mm`.
The check should:
- Read recent fill rows for your module
- Compute the relevant metric (Sortino, CLV, win rate, etc.)
- Return `True` if the strategy should be auto-disabled

Wire it into the dispatch at the bottom of `kill_criteria.py`.

## 4. Add the forward-test gate

`src/live/runner.py` — find `_GATED_KALSHI_MODULES` (or equivalent
gate list) and add your module_id if it should be gated on
forward-test pass before live promotion.

Decide whether the gate is `clv` (directional) or `maker_net_edge`
(LIP-style maker). If maker, also add to `MAKER_MODULES` set in
runner.py.

## 5. Add a backtest

`src/backtest/run_<your_strategy>.py` — let an operator run
`pmq backtest <your_strategy>` and see the strategy's historic
performance on the Becker dataset.

## 6. Add tests

`tests/test_<your_strategy>.py` — minimum:
- Test that the strategy emits when conditions are met
- Test that the strategy skips when conditions are not met
- Test the edge calc / decision math directly
- Test the kill criteria function

Pattern: copy `tests/test_strategies.py` test cases for FLB or LIP.

## 7. Update CLAUDE.md

Section B's module list — add a one-line entry for your strategy.

## 8. (Optional) Dashboard support

If you want module-specific KPIs on `/now` (Overview), `/performance`,
or `/analyze`, see the `_gate_pill` / `_clv_summary` /
`_maker_forward_test_summary` patterns in
`src/live/project_dashboard.py`. For settled-fill breakdowns,
prefer adding a section to `_page_analyze` (data helpers in
`src/core/analytics.py`) over inventing a new tab.

## 9. Promote to paper, then live

```powershell
# Paper deploy: just start the bot; the new module trades alongside others
pmq stop && pmq start

# Live promotion: requires the forward-test gate to pass (n>=30 settled
# paper fills + positive CLV/net edge per contract).
# pmq readiness --mode=live will surface FAIL if your module hasn't
# accrued enough paper history.
```

If you need to live-promote before the gate naturally passes, set
`PMQ_FORWARD_TEST_GATE_OVERRIDE=<your_strategy>` in `.env`. This
fires a CRITICAL alert at every startup so you can't deploy live
without seeing the bypass.

## Common pitfalls

- **Axis confusion**: `qr.fair_value` is side-axis (NO price for BUY NO).
  `live_mid` is YES-axis. Convert one before subtracting them. The
  audit-23.13 Kelly axis bug was exactly this — see runner.py:2123
  for the canonical fix.
- **Fractional contracts**: Kalshi V2 sends `count_fp` as fixed-point
  with fractions (e.g. "18.75"). Always `ROUND_HALF_UP`, never `int()`
  truncate.
- **Mode safety**: any new venue-write call MUST go through
  `_assert_writable` in the venue client. Never bypass this — the
  three-layer mode gate (env → execution.py → venue) is the
  difference between safe paper and accidental live.
- **Cap-aware sizing**: never trust Kelly alone. Always clamp to
  `_max_contracts_under_caps` in the runner. The 0.8 safety factor
  is intentional (5s exposure cache slip).

## Files this strategy touches

- `src/strategies/<your_strategy>.py` + `<your_strategy>_config.py`
- `src/live/runner.py` (one or two additions)
- `src/core/kill_criteria.py` (one function)
- `src/backtest/run_<your_strategy>.py`
- `tests/test_<your_strategy>.py`
- `CLAUDE.md` Section B (one line)
- Optionally `src/live/project_dashboard.py` for module-specific UI
