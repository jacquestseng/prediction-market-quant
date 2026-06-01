# prediction-market-quant

Multi-strategy quant trading bot for Kalshi + Polymarket.US. CLI is `pmq`.

## If you're walking in cold

1. **`STATE.md`** — current bot state (auto-refreshed every 5 min by supervisor)
2. **`docs/ARCHITECTURE.md`** — the system map: what exists, what relies on what, current build
3. **`CLAUDE.md`** — codebase rules: six principles, project state, future-session protocol
4. **`OPERATIONS.md`** — runbook ("how do I do X")
5. **`docs/ADD_STRATEGY.md`** — adding a new strategy module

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

## License / use

Private project. Not for redistribution.
