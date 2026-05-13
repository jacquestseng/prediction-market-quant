# prediction-market-quant

Multi-strategy quant trading bot for Kalshi + Polymarket.US.
Live on Kalshi at $100 first-deploy size.

## If you're walking in cold

1. **`PROJECT_STATUS.md`** — what state is the bot in right now, how to resume
2. **`CLAUDE.md`** — codebase rules (six principles + project state)
3. **`OPERATIONS.md`** — runbook ("how do I do X")

## Quickstart

```powershell
# Confirm bot is healthy
pmq doctor

# Daily summary
pmq morning

# Open dashboard
pmq open                   # → http://127.0.0.1:8765
```

## Common operations

```powershell
pmq watch                  # foreground supervisor (Ctrl+C stops)
pmq start                  # background supervisor (close shell OK)
pmq stop                   # graceful shutdown
pmq panic-stop             # cancel all + halt-no-restart
pmq readiness --mode=live  # live-promotion gate
pmq violations             # cap-breaching positions
pmq trace <TICKER>         # signal/order/fill history
pmq flatten <TICKER>       # close one position
pmq help                   # full command list
```

## Tests + DB

```powershell
pmq test                                       # full pytest suite (~50s)
pmq stop && pmq db-compact && pmq start        # weekly DB cleanup
```

## Strategy modules

See `CLAUDE.md` Section B for the current strategy roster, gates,
and risk caps. Strategies live in `src/strategies/`. Add a new one
by inheriting the base class, wiring it into `src/live/runner.py`,
and adding a `kill_criteria` entry.

## License / use

Private project. Not for redistribution.
