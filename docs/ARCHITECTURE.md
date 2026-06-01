# ARCHITECTURE — prediction-market-quant (the one map)

**Purpose:** the single place to understand *what exists, why, and what relies
on what* — so adding a strategy or changing the system is fast and safe.
Read this + `CLAUDE.md` Sections A–J. Live/paper/disabled truth is always
`pmq strategies` + `pmq status` (not a static doc). Last updated: audit-59.

---

## 1. Layers (strict dependency direction: top depends on bottom)

```
live/      runner, supervisor, news_killswitch, weather_prefetcher,
           dashboard/, project_dashboard, state_writer, readiness_check
  │  (wires everything; the only layer that runs long-lived processes)
  ▼
strategies/  flb_residual, lip_market_maker, triangular_arb,
             weather_ensemble, cross_venue, + *_config.py, registry, base
  │  (depend ONLY on core/ + data/; same code runs in backtest and live)
  ▼
backtest/   run_flb, run_lip_mm, run_weather_ensemble (replay over Becker)
  │
data/       kalshi REST/WS, polymarket REST/WS, open_meteo_ensemble,
  │         nws_observations, ensemble_forecast, cme_* (REMOVED audit-59)
  ▼
core/       domain (Market/Order/Fill/Signal + price math), sizing (Kelly),
           fees, risk_manager, signal_aggregator, execution, positions,
           pnl, reconcile, settlements, kill_criteria, metrics,
           bayesian_calibration, config, db, venues/, singleton_lock
```

**Rule:** push logic into `core/` whenever both backtest and live use it.
The bug class to avoid is "works in backtest but diverges live."

## 2. The live data → order pipeline (one request's path)

```
Kalshi WS/REST ─► runner._markets / orderbook mirror
   ─► Strategy.on_orderbook(snap, market)  → emits Signal(s)
   ─► SignalAggregator.aggregate()         → QuoteRequest per (ticker,side,action)
   ─► runner._handle_quote_request:
        sizing: desired_size (strategy, via core/sizing.kelly_contracts)
                else runner Kelly (risk.kelly_size)        ← audit-59 B2
        clamp:  RiskManager caps (per-event/category/module, collateral-aware)
        gates:  kill-switch, mode (P6), post-only cross, stale-book
   ─► ExecutionLayer.place()  (mode-gated: real order ONLY if live/demo)
   ─► db.insert_order/insert_fill ; reconcile loop keeps DB ↔ venue in sync
```

## 3. Strategies (the modules) — current state

| module | file | venue | state (audit-59) | thesis / research |
|---|---|---|---|---|
| **flb_residual** | `strategies/flb_residual.py` | Kalshi | **LIVE** (only real money) | Bürgi favorite-longshot; **structural allowlist** universe |
| weather_ensemble | `strategies/weather_ensemble.py` | Kalshi | paper (forward-test) | Le 2026 weather α; 143-member ensemble vs market |
| triangular_arb | `strategies/triangular_arb.py` | Kalshi | paper (idle) | multi-outcome simplex residual |
| lip_mm | `strategies/lip_market_maker.py` | Kalshi | DISABLED | LIP rebate maker (capital-diffusion failure at small bankroll) |
| cross_venue_* (×3) | `strategies/cross_venue.py` | K+PM | DISABLED (Stage 2) | lead-lag / retail-fade / calibration; need outcome_mappings.yaml |
| ~~cme_macro~~ | — | — | **REMOVED audit-59** | FOMC arb (live+ungated; dropped) |

Each strategy: a `Strategy` subclass + `_make_<name>(runner)` factory +
`MANIFEST: StrategyManifest`, registered by ONE line in
`strategies/registry.py` (`ALL_MANIFESTS`). The runner builds strategies
ONLY from the registry (`test_runner_init_uses_registry` guards this).

## 4. What relies on what (the load-bearing edges)

- **`core/sizing.kelly_contracts`** ← flb_residual, triangular_arb,
  weather_ensemble (the ONE Kelly formula; golden-test-pinned).
- **`core/risk_manager`** ← runner (caps + per-venue kill switch + dynamic
  equity). Reads `core/pnl.realised_pnl_per_fill` (the ONE realised-P&L formula).
- **`core/positions.list_positions`** ← risk_manager, dashboard, reconcile,
  startup_repair (positions are RECONSTRUCTED from fills + market_resolutions;
  a settled market drops out of the open book).
- **`strategies/registry.ALL_MANIFESTS`** ← runner, readiness_check,
  state_writer, dashboard, kill_criteria (the single module list).
- **`core/kill_criteria.CHECKS`** ← supervisor daily evaluate; auto-disables
  a breached module (writes `logs/disabled_modules.json`).
- **`core/config.load_settings`** ← everything (modes, caps, bankroll). Caps
  default + env fallback + `tests/conftest` must stay in lockstep (audit-33).

## 5. State & config files (runtime truth)

| file | what | who writes |
|---|---|---|
| `logs/disabled_modules.json` | disabled modules + `source` (operator\|kill_criterion) | `pmq disable-module`, kill_criteria |
| `logs/module_modes.json` | per-module mode override (e.g. paper under KALSHI_MODE=live) | `pmq set-module-mode` |
| `db/pmq.sqlite` | fills/orders/positions/resolutions/heartbeats/… (16 tables) | runner, reconcile, settlements |
| `health.json` | supervisor heartbeat (stale >180s ⇒ STOPPED) | supervisor |
| `logs/_supervisor.pid` / `_runner.pid` | single-instance locks | supervisor / runner |
| `.env` | ONLY `KALSHI_ENV`, `KALSHI_MODE`, `POLYMARKET_MODE` | operator (secrets live in `C:\dev\keys\.env.master`) |

## 6. To add a strategy (the fast path)

1. `strategies/<name>.py`: `Strategy` subclass + `_make_<name>(runner)` + `MANIFEST`.
2. (optional) `strategies/<name>_config.py` for tunables.
3. One line in `strategies/registry.py` → `ALL_MANIFESTS`.
4. (optional) a `check_<name>` in `core/kill_criteria.py` + `CHECKS` entry.
5. `pmq set-module-mode <name> paper` BEFORE restart (protects FLB).
6. `tests/test_<name>.py`. Run `venv/Scripts/python.exe -m pytest tests/ -q`.
7. Promote with `pmq clear-module-mode <name>` after ≥30 settled paper fills +
   positive CLV (forward-test gate, P6.c). Full recipe: `docs/ADD_STRATEGY.md`.

**Never edit `runner._init_strategies` directly** — go through the registry.

## 7. Invariants that must not break

- FLB is the only live-money module; its allowlist gates (`_is_flb_eligible` +
  `on_orderbook`) and `test_flb_allowlist.py` are load-bearing.
- Every venue WRITE is mode-gated (real order only if live/demo) — defense in
  depth in `execution.py` + the venue clients.
- Realised P&L has ONE source (`core/pnl`); Kelly sizing has ONE source
  (`core/sizing`); the module list has ONE source (`registry`).
- `mode` appears in every structured log line (P6.d).

## 8. Glossary (the abbreviations used everywhere)

| term | meaning |
|---|---|
| **P1–P6** | the six governing principles in CLAUDE.md §A (P1 execution edge, P5 cross-venue, P6 mode discipline, …) |
| **audit-N** | a dated work-session label; the CLAUDE.md changelog is keyed by these |
| **FLB** | favorite-longshot bias (Module 5, `flb_residual`) — the live edge |
| **LIP** | Kalshi Liquidity Incentive Program (maker rebates; Module 0 `lip_mm`) |
| **CLV** | closing-line value — fill price vs the eventual settlement; the execution-edge metric |
| **TTR / TTC** | time-to-resolution / time-to-close of a market |
| **Kelly / f\*** | fractional-Kelly position sizing; f\* = edge/(1−price) (see `core/sizing`) |
| **Sortino** | downside-only risk-adjusted return; the kill-criteria metric (`notes/metrics_decision.md`) |
| **mode** | `backtest` \| `paper` \| `demo` \| `live` — per venue (KALSHI_MODE / POLYMARKET_MODE), P6 |
| **forward-test gate** | P6.c: ≥30 settled paper fills + positive CLV before a module goes live |
| **Becker** | the vendored historical Kalshi/PM dataset under `research/datasets/becker/` (backtests) |
| **Bürgi / Le / Della Vedova / Yang** | the research papers in `research/papers/` the strategies cite |
```
