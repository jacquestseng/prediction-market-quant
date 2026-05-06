# CME FedWatch data procurement (Module 3 = `cme_macro`)

Status: **shelved** as of session 5 (2026-05-06). Module code is intact;
strategy emits no signals while the CSV is missing.

## What's needed

Historical CME FedWatch implied probabilities at FOMC meetings. Schema
expected by `src/data/cme_fedwatch.load_implied_probs_from_csv`:
```
date, meeting_date, prob_25bp_cut, prob_25bp_hike, prob_no_change, ...
```

## Why it's blocked

Per the May-2026 backtest blocker note:

> The CME FedWatch tool is JS-rendered and the JSON endpoint
> (`/CmeWS/mvc/Volume/Details/F/41/G`) returns futures volumes only —
> historical implied probabilities require manual snapshots.

There is no free public endpoint that returns implied probabilities.

## Paths to revive

1. **Manual snapshots**: visit FedWatch the morning of each FOMC, save
   the implied probabilities as a CSV row. ~8 snapshots/year. Lowest
   cost, lowest effort, but fragile (you have to remember).
2. **CME paid subscription**: CME Group sells historical FedWatch data.
   Reach out to CME for licensing.
3. **Reconstruct from Fed Funds futures**: front-month vs deferred-month
   futures imply rate-cut/hike probabilities. Requires a futures data
   feed (Polygon, IBKR, etc.) and the standard probability formula.
4. **Mirror Polymarket FOMC markets**: Polymarket runs FOMC outcome
   markets; their implied probabilities are a noisy proxy. Only useful
   as a directional check, not a fair-value source.

## Recommendation (for future sessions)

Path 3 (Fed Funds futures reconstruction) — uses data we likely have
access to via existing API keys (Polygon is in `.env.example`).
Implementation: `src/data/fed_funds_futures.py` that pulls front + back
month and computes the standard CME formula.

For now, accept that Module 3 contributes 0 signals. Module 0 + Module
5 together provide the alpha; CME Macro adds 8 trades/year on top of
that — not the foundation.
