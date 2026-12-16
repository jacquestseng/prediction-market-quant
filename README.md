# prediction-market-quant

An automated trading system for the Kalshi and Polymarket.US prediction markets, built and operated solo from May to July 2026.
It traded real capital on Kalshi (a few hundred dollars, one strategy), and it shut itself down: on 2026-07-04 the live strategy breached its pre-written kill criteria, was auto-disabled, and the project was decommissioned.
No durable edge was found. The one strategy that looked profitable decayed to zero, and every other idea tested came back negative or untestable.

**Status: decommissioned.** Nothing here is running. See [`SHUTDOWN.md`](SHUTDOWN.md).

## What happened

- **One strategy traded real money**: `flb_residual`, a maker-only favorite-longshot-bias strategy on Kalshi (`src/strategies/flb_residual.py`). Polymarket.US was paper-only throughout.
- **It looked like it worked, then stopped working.** The edge was positive over its first ~100 settled live fills, then decayed. Position size was cut on 2026-06-21 with an explicit stand-down tripwire. The record is in [`notes/decisions.md`](notes/decisions.md).
- **The kill criteria fired as designed.** Three consecutive weeks of hit rate below 85%, negative Sortino, and annualized return on locked capital below 1% (`src/core/kill_criteria.py`). All positions were flattened and the bot was stopped.
- **Everything else was cut on the evidence**: a weather-ensemble model, a sportsbook-anchored market maker, a liquidity-rebate market maker, a triangular arbitrage and a macro arbitrage were each paper-tested or backtested and then disabled or deleted. The changelog in [`CLAUDE.md`](CLAUDE.md) records why.

## What is in the repo

- `src/` holds the system: venue clients, risk manager, execution layer, strategies, backtests, the live runner and supervisor, and a monitoring dashboard. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) is the map.
- `tests/` holds the test suite (`pytest tests/ -q`). It runs offline with no credentials: the fixtures generate a throwaway key, and the one test that calls the live Kalshi API is skipped.
- [`notes/decisions.md`](notes/decisions.md) is the dated decision log, including the losing ones.
- [`CLAUDE.md`](CLAUDE.md) holds the design principles, risk caps, kill criteria and a changelog of each audit. The code was written with Claude Code, and that file is the standing instruction set it worked from.
- [`OPERATIONS.md`](OPERATIONS.md) is the runbook.
- [`research/SOURCES.md`](research/SOURCES.md) lists the papers and exchange documents the strategies were based on. The documents themselves are not included, so `research/papers/...`, `research/kalshi_docs/...` and `research/polymarket_us_docs/...` paths cited in code comments point to files that are not in this repository.

Real-money trading was gated: every venue defaults to paper mode, and live mode required a forward-test pass per strategy (CLAUDE.md, principle P6).

## Running it

The sections below are the operator notes from when the bot was live. They are kept as written. Running anything against a venue needs your own API credentials; `STATE.md` and the SQLite database are runtime files and are not in the repository.

## Quickstart

```powershell
pmq doctor                 # bot alive? mode? open positions?
pmq morning                # daily snapshot: CLV, LIP edge, kill criteria
pmq open                   # → http://127.0.0.1:8765 dashboard
```

## Common operations

```powershell
pmq watch                  # foreground supervisor (Ctrl+C stops)
pmq start                  # background supervisor
pmq stop                   # graceful shutdown
pmq panic-stop             # cancel all + halt-no-restart
pmq readiness --mode=live  # live-promotion gate
pmq strategies             # registered modules + mode + status
pmq violations             # cap-breaching positions
pmq trace <TICKER>         # signal/order/fill history
pmq flatten <TICKER>       # close one position
pmq help                   # full command list
```

## Tests + DB

```powershell
venv/Scripts/python.exe -m pytest tests/ -q    # full suite (~55s)
pmq stop && pmq db-compact && pmq start        # weekly DB cleanup
```

## Strategy modules

`docs/ARCHITECTURE.md` is the system map (layers, modules, what-relies-on-what,
current live/paper/disabled state). `CLAUDE.md` Section B has the detailed
roster, gates, and risk caps. Adding a new strategy: `docs/ADD_STRATEGY.md`
(manifest workflow — no runner.py edits, paper-mode override protects FLB).

## License

No open-source license has been chosen. The code is published for reading; all rights reserved.
