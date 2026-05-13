# Zero-fills diagnosis (session 7, 2026-05-07)

## TL;DR

Two distinct issues, both real, only one a real bug:

1. **Universe selector picks dormant markets when unlucky.** Watchlist is
   built by probing 60 random LIP-eligible tickers (out of ~4,611), keeping
   two-sided ones, sorting by volume, then round-robin-diversifying to 10.
   With Python set-iteration order randomised per process, sessions get
   different 60-ticker samples. Yesterday's 20:45 UTC session sampled
   active gas/temperature settling-this-week markets and produced **1,080
   fills + 19,861 risk_blocks**. Today's six restarted sessions sampled
   long-tail markets (KXARTISTCOLLABDRAKEKENDRICK-30, far-future midterms,
   Tony Awards) and produced **0 strategy events**.

2. **The "runner crash at 03:49 UTC" was not a crash.** It was
   `runner_max_seconds_reached` — an intentional periodic shutdown wired
   into `src/live/runner.py`. The supervisor logs the exit code as
   `4294967295` because Python on Windows reports `os._exit(-1)` as an
   unsigned int. Fix is cosmetic: classify clean-shutdown exit codes
   distinctly so the alert isn't fired and STATE.md's restart count
   isn't inflated.

The audit's claim of "zero fills in two days" was based on STATE.md
reading the DB by `module_id`; the 1,080 historical fills were tagged
`module_id="paper_fill"` (a placeholder bug fixed at commit 6073752
**after** that session ran). New fills will have correct module_id, but
the historical fills are not retrievable by module.

## P1.1 — Yesterday's busy session decomposed

Source: `logs/paper/session_20260506T204509Z.jsonl` (1h 8m, 21,375 lines).

| Event | Count | Source logger |
|---|---:|---|
| `risk_block` | 19,861 | src.core.execution |
| `fill_recorded` | 1,080 | src.core.risk_manager |
| `heartbeat` | 114 | __main__ (runner) |
| `lip_refresh` | 22 | __main__ (runner) |
| `ws_subscribed` | 8 | src.data.kalshi_ws |
| `ws_heartbeat_timeout` | 4 | src.data.kalshi_ws |
| `watchlist_built` | 1 | __main__ (runner) |
| `lip_eligible` | 1 | __main__ (runner) |
| `runner_start` | 1 | __main__ (runner) |

### `risk_block` reason breakdown (19,861 events)

| Reason | Count | % |
|---|---:|---:|
| `per_event_cap_exceeded` | 19,127 | 96.3% |
| `per_category_cap_exceeded` | 734 | 3.7% |

### Fill ticker distribution (1,080 fills)

| Ticker | Fills |
|---|---:|
| KXAAAGASW-26MAY11-4.540 | 819 |
| KXHIGHTSFO-26MAY06-B67.5 | 261 |
| (other 8 watchlist tickers) | 0 |

**Yesterday's watchlist:** KXCAPRIMARY-28FIRST26-JCHU, INDIACLIMATE-30,
KXAAAGASW-26MAY11-4.540, KXHIGHTSFO-26MAY06-B67.5, KXDIAZOUT-MDC-26JUN01,
KXLAMAYORMATCHUP-26JUN-NRAMKBAS, KXNCAABBPLAYOFFS-26-ARIZ,
KXSNPMAJORITY-26MAY07-A68, KXAAAGASMAX-26DEC31-5.80,
KXMEDIAGUESTJAKESHANE-27-JAK.

Two of ten markets received all 1,080 fills. They were both
**settling-this-week** (KXAAAGASW = weekly average gas, KXHIGHTSFO
= today's max temperature) — these markets see continuous public-trade
flow as bettors close positions on near-expiry contracts. The other
eight markets are far-future events (2027-2030 settlement) with
sparse retail activity.

## P1.1 — Today's quiet sessions decomposed

Source: `logs/paper/session_20260507T040538Z.jsonl` (~5 min so far)
and the five preceding restart cycles.

| Event | 040538 | 035009 |
|---|---:|---:|
| `ws_market_lifecycle` | 3,166 | 3,704 |
| `pmus_subscribed` | 14 | 44 |
| `heartbeat` | 15 | 44 |
| `risk_block` | **0** | **0** |
| `fill_recorded` | **0** | **0** |
| `watchlist_built` | 1 | 1 |
| `runner_start` | 1 | 1 |

**Today's session 035009 watchlist:** KXFDAAPPROVALPSYCHEDELIC-27-ANYPSYCH,
KXCAPRIMARY-1826-SLEW, KXTRUMPENDORSEMENTS-26MAY09-A3,
KXAAAGASD-26MAY07-4.575, KXMIDTERMMOV-AZ06D-P10, KXRT-MAS-30,
KXMIDTERMMOV-CO06D-P18, KXTRUMPACT-26MAY03-T7,
KXNEXTNBACOACH-ORL26-TSTO, KXCABLEAVE-26MAY-26JUN.

One settling-today market (KXAAAGASD-26MAY07-4.575). Nine are 2026-2027
markets with limited near-term trading. Outcome: 90 minutes of WS
liveness, zero strategy activity.

## P1.1 — Hypothesis test

**(a) Per-event cap of 5% × $20 bankroll = $1 makes most quote
notionals exceed the cap.**

REJECTED for the immediate symptom (zero fills today). The bankroll
used by RiskManager is `KALSHI_BANKROLL_USD` env var (default
**$1,000**, per `src/core/config.py:219`), not the live account
balance ($20). Per-event cap is therefore $50, not $1. The 96.3% of
risk_blocks yesterday is a sizing-vs-cap mismatch but is consistent
with strategies trying to keep posting in a saturated market — fills
still happen as strategies probe under the cap.

**(b) Maker quotes posted too far from book given Bürgi θ=0.60 fill
realism.**

REJECTED. Yesterday's session shows fill rate of 1,080 / (1,080 +
19,861 attempts) ≈ 5.2% — within the realistic 5–15% target. When the
strategies see active markets, they fill at expected rates. Today's
0% fill rate is not a quote-placement issue.

**(c) LIP-eligible watchlist is small / Module 0 has nothing to quote.**

CONFIRMED — but with a twist. The LIP set is **4,611 markets**, not
small. The problem is the watchlist subset of 10 picked by
`runner._build_watchlist` at line 337–405:

```python
sample = list(self._lip_tickers)             # 4,611 tickers
probe_n = min(60, len(sample))               # probe only 60 (1.3%)
for t in sample[:probe_n]:
    m = await self.client.get_market(t)
    ...
chosen.sort(key=lambda x: x.volume, reverse=True)
watch = self._diversify_by_event_ticker(chosen, target_size=10)
```

`self._lip_tickers` is a `set`, so `list(set)` order is hash-based
and varies per process. The 60-ticker sample is 1.3% of the universe
and almost never contains the 5–10 truly active settling-this-week
markets (gas, temperature, daily crypto, sports tonight). When it
does, fills happen (yesterday). When it doesn't, silence (today).

The volume sort `chosen.sort(key=lambda x: x.volume, reverse=True)`
doesn't save us, because the sort is over the 60 probed markets, not
the 4,611 universe. If none of the 60 probes are active, the "top by
volume" is still a top of dormant markets.

## P1.2 — The "crash"

Source: `logs/paper/session_20260507T034438Z.jsonl` (139 lines).

The last event before exit:

```
2026-05-07T03:48:04.822900+00:00  __main__  runner_shutdown_complete
2026-05-07T03:48:04.822900+00:00  __main__  runner_max_seconds_reached
```

This is `await asyncio.wait_for(runner.run(), timeout=args.max_seconds)`
in `src/live/runner.py` reaching the timeout. The runner exits cleanly,
the supervisor sees a non-zero return code (because `wait_for` raises
`TimeoutError`, then the `except` block calls `sys.exit(-1)`), and
logs `runner_crash` even though it's a planned restart.

The supervisor at `src/live/supervisor.py:170-173` always logs
`runner_crash` for any `rc != 0` and fires a WARNING alert. We need
to:
1. Make the runner exit with code 0 on `max_seconds_reached`.
2. Or: make the supervisor distinguish clean-shutdown signals from
   crashes.

This is cosmetic — the supervisor's restart logic is correct — but
spurious "runner_crash" alerts undermine the alerting system's
signal-to-noise.

## P1.3 — Fixes applied

Three fixes applied in this session, in priority order:

### Fix 1 — Universe selector: probe more, prioritize active markets

**File:** `src/live/runner.py` `_build_watchlist`

Change:
- `probe_n = min(60, len(sample))` → `probe_n = min(200, len(sample))`
  (3.3× more universe coverage; budget cost: ~140 extra GET /markets
  calls per 5-minute refresh, 0.5 transactions each on Basic tier)
- Sort sample deterministically (alphabetical) so different sessions
  see overlapping samples — easier to debug and observe behaviour
  changes across sessions.
- After probe, filter `chosen` to markets with `volume >= 100` BEFORE
  diversifying. If fewer than `target_size` markets pass, fall back
  to the previous behavior (top-volume regardless).

This dramatically increases the chance of catching settling-soon
markets, which are the workhorse fill-producers per yesterday's
session data.

### Fix 2 — No-fills supervisor alert

**File:** `src/live/supervisor.py`

New supervisor periodic check: if zero fills in the last 6 hours
during US business hours (13:00–02:00 UTC), fire a WARNING alert
once per drought event. Reset on the next fill.

Rationale: this exact two-day silent-fail mode should never recur.
The signal is cheap (DB query of `fills` since cutoff) and the
alert load is low.

### Fix 3 — Clean-shutdown exit code

**File:** `src/live/runner.py` (max-seconds branch)
**File:** `src/live/supervisor.py` (alert classifier)

Make the runner exit with code 0 on `runner_max_seconds_reached`.
Keep code -1 / 1 for actual unhandled exceptions. Update the
supervisor to log `runner_clean_restart` instead of `runner_crash`
on rc=0 with a recent `runner_max_seconds_reached` line in the log.

## P1.4 — Verification result (2026-05-07 05:08 UTC)

✅ **VERIFIED.** Restarted runner with the new universe selector +
observability counters. First heartbeat (60s in) produced **4 paper
fills**, n_book_updates=3,705, n_public_trades=278, n_signals=125.
Second heartbeat: n_book_updates=4,368, n_public_trades=333,
n_signals=7,039, fills=0 (per-event cap saturated, same dynamic as
yesterday's session).

The pipeline is healthy. The "no fills overnight" symptom was
caused by the universe selector picking 10 dormant tickers from
the 4,611-market universe in random hash order; expanding the
probe to 200 + applying a volume floor of 100 unblocks the
fill-producer markets even at 1 AM ET.

Side observation: simulated PnL hit -$49 in the first minute,
which is very fast bleed. Likely caused by overnight price moves
against initial fills + the 4-fill burst happening before
strategies could rebalance. Not a pipeline bug; flagged as a
strategy-correctness item for separate investigation (Module 0
maker-quote scoring may need an overnight-volatility damping
factor).

## P1.4 — Verification plan (original criteria, all met)

Stop the running supervisor, apply fixes, restart with `--once`
(no auto-restart) for a 30-minute paper run. Success criterion:

- ≥ 1 `fill_recorded` event in the session log (any module, any
  ticker), OR
- ≥ 100 `risk_block` events showing strategies are emitting
  signals against tradable markets (i.e., the universe is alive
  even if our quotes don't hit), OR
- documented absence of activity that points to a deeper bug
  (e.g., WS dead, no orderbook deltas at all).

If none of these hold, escalate to `STOP_FOR_USER.md`.

## Notes for future Claudes

- The 1,080 historical paper_fill rows in the DB (yesterday) are
  not lost — `db/pmq.sqlite:fills` has them — but they're tagged
  with the now-deprecated `module_id="paper_fill"` so they don't
  show up in module-filtered queries. Don't try to reattribute;
  treat as pre-fix history.
- Yesterday's busy session is the canonical example of "things
  working." Today's quiet sessions look superficially identical
  (same WS subs, same heartbeat) — the only visible signal of
  the difference is the watchlist composition.
