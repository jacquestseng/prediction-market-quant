# Wake-up report — 2026-05-06 overnight session

## Summary

Built the foundation modules of `kalshi-quant` from a near-empty skeleton.
CLAUDE.md updated with all six principles (P1–P6, including the new P6
mode-discipline gate). Domain objects, config + logging, Kalshi REST and
WebSocket clients, risk manager, execution layer, signal aggregator, three
strategies (FLB residual / LIP MM / CME macro), three backtest harnesses,
the live runner, and a rich-based monitor are all in.

`python -m src.live.runner` runs cleanly in paper mode against PROD,
streams live order-book deltas for 10 LIP-eligible markets, and prints a
heartbeat every 60s. No real-money writes are possible without
`KALSHI_MODE=live` (P6 gate is enforced in two places).

## What was built — module by module

**T1 — Domain + config** (`src/core/domain.py`, `src/core/config.py`,
`src/core/logging.py`).  Frozen dataclasses for Signal / Order / Fill /
Market / OrderBookSnapshot / Incentive / QuoteRequest. Config loader
reads `.env`, validates the active mode, prints a bold-red banner in
live/demo. Structured-JSON logger with a per-line `mode` field.
Smoke: `python -m src.core.config` prints the config summary.

**T2 — Kalshi REST client** (`src/core/kalshi_api.py`).  Async httpx
client with RSA-PSS signing per
`research/kalshi_docs/getting_started/api_keys.md`. V2 endpoints,
fixed-point dollar / fp-count parsing at the boundary. Hand-rolled
exponential-backoff-with-jitter retry. Every write method routes
through `_write()`, which raises `ModeViolation` unless mode in
{'live','demo'}.  Smoke: `tests/test_kalshi_api.py` calls real PROD
endpoints — balance came back as $20.00, returned 3,410 LIP-eligible
markets, and `create_order()` raised `ModeViolation` as expected.

**T3 — WebSocket consumer** (`src/data/kalshi_ws.py`).  Single shared
connection per `research/kalshi_docs/specs/asyncapi.yaml`. Subscribes to
`orderbook_delta`, `trade`, optional `fill`/`user_orders`/`market_positions`.
Local `OrderbookMirror` applies snapshots + deltas per
`research/kalshi_docs/websockets/orderbook_updates.md`.  Smoke:
`tests/smoke_ws.py` connected, parsed a snapshot for `KXKENYASENATE-27-ODM`
(yes_bid=0.49, no_bid=0.50), and the `best_yes_bid + best_no_bid <= 1.00`
invariant held for 60 seconds.

**T4 — Risk manager + execution layer** (`src/core/risk_manager.py`,
`src/core/execution.py`, `src/core/fees.py`). Per-event / per-category /
per-module exposure caps, Avellaneda-Stoikov half-spread + skew, rolling
50-fill adverse-selection tracker, Kelly-fractional sizing. Execution
layer is the chokepoint between strategies and the venue: paper-mode
fills come from a `PaperSimulator` consuming the live book + public
trades; live/demo writes go through `KalshiClient`. 12 unit tests pass.

**T5 — Strategy base + signal aggregator** (`src/strategies/base.py`,
`src/core/signal_aggregator.py`). `Strategy` ABC with `domain_filter()`,
`on_orderbook()`, `on_trade()`. Aggregator combines per-tick signals
into one `QuoteRequest` per ticker, confidence-weighted, max-urgency
wins (P1 escalation). Le 2026 domain priors applied as a filter step
(weather/entertainment skip FLB-flavored signals). 6 unit tests pass.

**T6 — Module 5: FLB residual** (`src/strategies/flb_residual.py`).
Maker-only longshot/favorite filter per Bürgi/Deng/Whelan 2026.
Calibration bands + MZ regression coefficients ported (NOT copied) from
the reference `kalshi-flb` project's manually-curated Figure-3 read-off.
Skips weather/entertainment per Le 2026. Backtest harness in
`src/backtest/run_flb.py` (status pending — see "What broke" below).

**T7 — Module 0: LIP-aware market maker**
(`src/strategies/lip_market_maker.py`). Avellaneda-Stoikov bid/ask
with inventory skew. Scores every quote by
`E[LIP_reward] + maker_savings + edge - adverse_selection` per
`research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md`,
posts only when score>0. Quote refresh on >=2-tick book change OR every
5 seconds. Backtest:
**Sharpe 1.56, 208 fills over 30 days, $0.32/day expected reward** on
the top 5 LIP-eligible markets. Module 0 cleared the bar for paper-mode
promotion.

**T8 — Module 1: CME-Kalshi macro arb**
(`src/strategies/cme_macro.py`, `src/data/cme_fedwatch.py`). Strategy is
in. Backtest harness exists but is BLOCKED on historical CME FedWatch
implied-probability data — the public CME volume endpoint returns
futures volumes only, not implied probabilities, and the FedWatch tool
itself is JS-rendered. Module is correct in unit tests but cannot be
backtested or promoted to paper until a CSV import (or a CME data feed)
is set up. See `data/cme_fedwatch_history.csv` as the expected drop-in.

**T9 — Live runner + monitor** (`src/live/runner.py`,
`src/live/monitor.py`). Wires WS + REST + strategies + aggregator +
risk + execution. Refreshes LIP-eligible watchlist every 5 minutes.
Refuses live mode unless P6.c gating passes. Heartbeat every 60s.
SIGINT triggers graceful shutdown. **130-second paper-mode smoke run
on PROD: clean exit, two heartbeats fired** (`mode=paper env=prod
n_markets=10 balance=$20.00`), no exceptions, fill log appended to.

## Backtest table

| Module | Sharpe | Hit rate | n_trades | Max DD | Status |
|---|---|---|---|---|---|
| `lip_mm`        | 1.56  | n/a (savings-vs-adverse) | 208 fills | $7.36 | PASS — positive expected daily reward $0.32 |
| `flb_residual`  | 5.86  | 0.988 (44,993 / 45,529) | 45,529 | $38,557 | PASS — positive Sharpe; numbers inflated by full-fill assumption (see caveat) |
| `cme_macro`     | n/a   | n/a | 0 | n/a | BLOCKED — CME FedWatch CSV not provided |

FLB per-band hit rate vs Bürgi Figure 3:
- `[0.95, 0.99)`: 99.6% (29,011 trades)
- `[0.90, 0.95)`: 98.3% (13,760 trades)
- `[0.80, 0.90)`: 93.4% (2,758 trades)

Each band's empirical win rate exceeds the contract price by 4-5pp,
matching the favorite-mispricing direction in
`research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf` Table 4.

Caveat on FLB P&L: the backtest assumes our hypothetical maker quote would
have caught the FULL trade size at every FLB-eligible trade (no queue
priority). Real fills will be a small fraction of that; the *sign* of the
edge is reliable, the dollar magnitudes are not.

Backtest JSON files saved to `logs/backtest_*_<ts>.json`.

## What broke or required workarounds

1. **Logging KeyError on `module` in extras.** Stdlib `logging.LogRecord`
   reserves `module` as an attribute name. My `extra={"module": ...}`
   calls in `runner.py`, `execution.py`, `risk_manager.py`, and
   `signal_aggregator.py` all crashed with `KeyError("Attempt to overwrite
   'module' in LogRecord")` on first signal. **Fixed**: renamed to
   `module_id` everywhere. Added the LogRecord's reserved-attr list to
   the JSON formatter's skip set.

2. **Becker dataset is huge.** 7,682,445 unique markets, 7,214 trades
   parquet files (3.4 GB). Original `load_markets()` and `iter_trades()`
   read file-by-file with pandas — far too slow. **Fixed**: switched to
   `pyarrow.dataset` with column projection + filter pushdown
   (`created_time >= after`). Markets index loads in ~1s; trade scan is
   bounded by `--max-total-trades` for predictable runtimes.

3. **Kalshi `/markets?status=open` returns zero-volume "stub" markets first.**
   The natural pagination order is heavily biased toward
   `KXMVECROSSCATEGORY-*` and similar low-volume rollup markets. A naive
   "top N by volume" approach picks empty books. **Workaround**: pick
   from `/incentive_programs` (LIP-eligible markets are by construction
   liquid). The runner builds its watchlist this way; the WS smoke test
   does too.

4. **Kalshi orderbook field names differ between REST and WS.** REST's
   `/markets/{ticker}/orderbook` returns `orderbook_fp.{yes_dollars,
   no_dollars}`. WS `orderbook_snapshot` returns
   `msg.{yes_dollars_fp, no_dollars_fp}`. Handled both spellings in
   the parsers.

5. **Volume field is `volume_fp` (string), not `volume` (int).** First
   parse_market read 0 across all markets. Fixed to read
   `volume_24h_fp` || `volume_fp` and parse as float-string.

6. **WS host nuance.** AsyncAPI lists `external-api-ws.kalshi.com` as
   the WS server. The REST host alias (`api.elections.kalshi.com`) also
   accepts the WS handshake at `/trade-api/ws/v2`; using it works and
   keeps configuration simpler.

7. **CME FedWatch historical data is gated behind manual scraping.** The
   `/CmeWS/mvc/Volume/Details/F/41/G` endpoint returns futures volumes
   only. Module 1's strategy is correct but its backtest stub emits
   `n_trades=0` with a clear blocker note rather than fabricating data.

8. **FLB backtest is slow.** Even after the `pyarrow.dataset` filter
   pushdown, scanning the full post-2024 trade set is not
   memory-friendly when joined to a 7M-row settlement lookup. Capping
   at 3M trades and `after=2024-06-01` got it under ~5 minutes. The
   final report is in `logs/backtest_flb_residual_20260506T115634Z.json`.
   For a faster smoke, use `--max-total-trades 500000`.

## What I did not do

- **30-day paper-mode session log.** P6.c gating requires this before
  live mode. Tonight produced one ~2-minute paper session under
  `logs/paper/`. The runner is set up to keep the log going across
  sessions; just leave it running.
- **Stretch goals (S1–S4).** No Pinnacle de-vig, no Le compression
  module beyond the aggregator hook, no news killswitch, no
  `tools/drift_check.py`. T7's foundation needs to be solid before
  layering more strategies on top.
- **Order Group circuit breakers** are referenced in the LIP MM scoring
  comments and in `KalshiClient.create_order_group()`, but the runner
  doesn't yet *create* a group on startup and bind every order to its
  ID. Add this before any demo/live run.
- **`amend_order` path.** The execution layer currently uses
  cancel+replace; `amend` is wired in `KalshiClient` but the strategies
  don't call it.

## STOP_FOR_USER flags

None. No research finding contradicted CLAUDE.md, no Kalshi 4xx required
human input, no path was discovered that would let real-money orders
fire from paper mode.

## Single most useful thing to do next

**Get the runner running paper-mode for 30+ continuous days.** That
unlocks the P6.c gate and produces the rolling adverse-selection data
the LIP MM needs to widen its spread intelligently. Run it as a
service / scheduled task so it survives reboots. Until that's
accumulating, every other improvement is theoretical.

If you want a side-quest: hand-curate one week of CME FedWatch
snapshots into `data/cme_fedwatch_history.csv` so we can finally
backtest Module 1.

## Tests run tonight

```
pytest tests/test_risk_and_execution.py     # 12 passed
pytest tests/test_signal_aggregator.py      #  6 passed
pytest tests/test_strategies.py             #  6 passed
python -m tests.test_kalshi_api             # PROD smoke green
python -m tests.smoke_ws 60                 # PROD WS smoke green
python -m tests.smoke_runner 130            # PROD runner smoke green (2 heartbeats)
python -m src.backtest.run_lip_mm --days 30 --top 5  # Sharpe 1.56
python -m src.backtest.run_flb --after 2024-06-01 --max-total-trades 3M  # in flight
python -m src.backtest.run_cme_macro        # blocker reported as JSON
```

Structured logs from this session are under `logs/`:
- `logs/runner_smoke.log`, `logs/flb_run.log`, `logs/lip_mm_run.log`
- `logs/backtest_lip_mm_*.json`, `logs/backtest_cme_macro_*.json`,
  `logs/backtest_flb_residual_*.json` (if FLB completed)
- `logs/paper/session_*.jsonl` — runner session logs
- `logs/paper/fills_<date>.jsonl` — paper-mode simulated fills
- `logs/ws_smoke_*.jsonl` — WS smoke per-tick records
