# Next-strategy scoping (2026-06-02, audit-65a)

Produced by a read-only planning pass; conclusions cross-checked against the FLB
significance + capital analyses (same session) and verified file references.

## TL;DR recommendation

**Build nothing genuinely new yet. The correct next "strategy" is a refinement:
prove FLB on the clean allowlisted universe (→ ~75–90 settled markets) and push
weather across its settlement-day gate.** Both are already live/paper and one
forward-test decision from a verdict; that has far higher EV than opening a
fourth front on a ~$380 bankroll.

**If a new module is non-negotiable**, the single defensible choice is the
**Yang-2026 Polymarket.US longshot maker** — an FLB-clone on the orthogonal 3–10¢
band on the second venue. It beats the cross-venue modules because it needs no
mapping data, isn't latency-bound, and runs on infra that's already done.

## Candidate field (evaluated, grounded)

**A — Cross-venue lead-lag (Module 7, Ng 2025).** Fully scaffolded
(`src/strategies/cross_venue.py`), but HARD-BLOCKED: `config/outcome_mappings.yaml`
is empty (`mappings: []`), so it emits zero signals by construction. Worse, the
thesis was measured on polymarket**.com**, not the .US DCM you trade (CLAUDE.md
P5.c says so explicitly), and the 5–30s edge needs latency your home internet
can't capture. **Park it.**

**B — Cross-venue retail-fade (Module 8, Akey/Liu 2026).** Scaffolded, reuses the
preserved `retail_flow.py`/`iff_config.py` primitives. Same `outcome_mappings.yaml`
blocker + needs a cross-venue backtest that doesn't exist yet. **Red flag: its
single-venue ancestor (Module 6) was deleted in audit-49 because fading Kalshi
retail produced Sortino −30 — retail was directionally *correct* on the corpus.**
You'd be betting on a thesis your own data inverted. **Park it.**

**C — Yang-2026 PM-US longshot maker (ROADMAP §4.3).** Not built, but a small
clone of the FLB scaffold with the band inverted to 3–10¢, pointed at PM. The PM
client, per-venue risk envelope (audit-56c), and per-venue mode gating already
work. Orthogonal to FLB's favorite band → largely uncorrelated. PM fees are a
maker *rebate* (Θ=−0.0125) — structurally favorable. **The one defensible new
module — but it too sits in paper for weeks behind its own forward-test gate, so
it doesn't beat "finish FLB/weather first."**

**D — A new sports/econ vertical.** Effectively already in flight as
weather_ensemble (Le 2026). The obvious econ verticals were already deprioritized
(FOMC/CPI = parity not edge, cme_macro deleted audit-59; sportsbook lag = sub-100ms
+ $5K cap). "A new vertical" reduces to "finish weather." **Refinement, not a build.**

## Why prove-first, not diversify (grounded)

1. **FLB is genuinely unproven** and just got a structural fix (the audit-59
   allowlist) whose effect is thin (+$43.64 / 44 clean markets, edge z=1.30 — see
   `[[flb_edge_significance_2026-06-02]]`). Resolving promote-or-kill is worth more
   than any new module.
2. **Diversification math doesn't pay at $380.** A second live module splits an
   already-tiny, *throughput-constrained* bankroll (see
   `[[capital_scaling_plan]]`) — the exact capital-diffusion failure that made
   lip_mm earn $0. Stacked-Sharpe breadth needs capital to spread; you don't have
   it yet.
3. **Every new-module candidate has an unresolved prerequisite** (mapping data,
   .US calibration, or a multi-week PM paper gate). The highest-EV paper-test slot
   is the one already accruing fills: weather.

## Build plan IF Yang PM-US longshot maker is approved (audit-24 P3 workflow)

Touches no FLB file, no `runner._init_strategies`.
1. `src/strategies/longshot_maker.py` — clone FLB's Signal/maker-quote structure,
   invert band to 3–10¢, `venue="polymarket"` on every Signal, cite Yang 2026 in
   the header per CLAUDE.md §H.
2. `src/strategies/longshot_maker_config.py` — band edges, Kelly, edge floor,
   exclusions, caps (mirror `flb_config.py`).
3. Factory `_make_longshot_maker(runner)` + `MANIFEST` (`venue_kind="polymarket"`,
   small `default_capital_allocation`, `backtest_supported=False` — Becker PM data
   is .com proxy).
4. One line in `src/strategies/registry.py` appending to `ALL_MANIFESTS`.
5. `tests/test_longshot_maker.py` — band gating, maker-only, venue tag, zero-emit
   when disabled.
6. `pmq set-module-mode longshot_maker paper` BEFORE restart (the load-bearing
   safety step).
7. Restart, `pmq strategies` to confirm `paper*`, FLB still live.
8. Full suite green (any red FLB test = stop, per §J).

**Gate before live (per-venue P6.c):** ≥30 settled PM-US paper fills + positive
avg CLV/contract, `PMQ_PM_B1_READY=1` ack. Promote via `pmq clear-module-mode` +
log in `notes/decisions.md`.

## Bottom line
The binding constraint is **evidence and capital, not code**. Two strategies are
one decision from a verdict and the bankroll is too small for breadth to pay.
Finish proving what's running before opening a new front.
