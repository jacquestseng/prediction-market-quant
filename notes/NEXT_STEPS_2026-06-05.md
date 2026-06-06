# Next steps — plan of record (2026-06-05, audit-66j+)

> **PROGRESS (2026-06-05 session 3):** HOUSERACE kept live + monitored
> (`notes/decisions.md`). **Shadow forward-test SHIPPED** (A2): `shadow_signals`
> table + `src/research/shadow_collector.py` (offline band-entry replay over
> price_history — 435 in-band entries over 691 markets, observe-only, no
> live-path change) + `pmq shadow-sweep` + `flb-shadow --source shadow` +
> supervisor daily wiring. **Sports engine activatable** (B1): `pmq
> sports-prefetch` reports the exact unrated live player codes (AFIR/GDOM/MCAR/
> PRAM/RPRA/VKEY/WSO) — one operator step (drop ratings) starts the forward
> test; deliberately NOT building a fragile FIDE scraper for a thin/possibly-
> efficient/FLB-overlapping target (chess-target concern flagged for the audit).
> Everything pushed (9ade1de). A full multi-agent systems audit is running.
>
> **PROGRESS (2026-06-05 session 2):** operator said "do all of these, simpler
> first, very carefully." Done + committed: **D2** (FLB health metrics →
> allowlisted universe on ALL surfaces; killed the −110974% artifact), **A3**
> (allowlist consistency audit — verified sound; mention markets = independent
> binaries; KXHOUSERACE 3-way kept on band-filter reasoning + comment fixed;
> **NO clean thin-sports adds available now** — all candidates fail the
> research-backed-binary bar; record in `notes/flb_allowlist_audit_2026-06-05.md`),
> **B1** (sports-outcome modeling engine SHIPPED, paper — `sports_model`, Elo/chess,
> orthogonal to FLB, emits nothing until a probs file is populated). Also the
> trades-check (FLB buying boxing/ITF favorites — correct, reconcile clean) +
> FLB decay monitor (`pmq flb-health`, no decay). 953 passing; FLB backtest
> byte-identical throughout. **Remaining: PM expansion (A3-PM), the B1 chess
> prefetcher, future-cadence Kalshi sports adds (in-season), VPS.** The live
> runner (PID 39612) is on pre-session-2 code — a `pmq restart` loads D2/A3/B1.


Operator directive: *"make a plan to do all of these and start where you can.
be careful but thorough."* The four threads below are sequenced by
**risk × value × readiness**. Real-money (FLB-live) changes get max care;
paper/read-only work proceeds freely.

Status legend: ✅ done this session · �» in progress · ⏳ data-gated/waiting ·
🧭 planned (own focused turn) · 👤 needs operator.

---

## Where we stand (the honest frame)

- **FLB is the one validated live edge** and — per this session's rigorous
  read — healthy on its allowlisted universe: **+$63 / 89% fill-win /
  45-of-50 markets (sign-test p≈4e-9) / +$0.146/ct**, and **NOT decaying**
  (weekly CLV slope +0.016/wk, STABLE/UP). The edge concentrates in **thin
  sports** (tennis +$30, cricket/IPL +$15, WNBA) at CLV +0.15–0.27; mention
  markets are weaker (+0.06). See `pmq flb-health`.
- But the adversarial verdict (`flb_edge_shrinking_verdict`) still holds a
  **12–18mo decay clock** + **capacity cap**, and FLB is **throughput-bound,
  not capital-bound** (deploys ~$1.29 vs a $19 cap; 1/44 clips cap out). So:
  **harvest + prove + diversify before the clock runs, don't scale capital.**
- Weather is correctly **cut**; the nowcast taker is **dead** (basis risk).
  Don't reopen either.

---

## Thread A — Press FLB throughput (the binding constraint)

The lever is *more binary opportunities*, not bankroll. Sub-steps:

- ✅ **A1. FLB decay monitor SHIPPED** — `pmq flb-health` (+ `analytics.
  flb_decay_report`, +2 tests). Per-series CLV + weekly trend + decay slope,
  allowlisted-universe only, flags negative-CLV series. **Re-run weekly.**
- 🚩 **A2. KXBOXING is the only negative-CLV series** (−$0.51, 0/6 win, CLV
  −0.02) — and the bot is currently quoting it post-restart. n=6 is too small
  to exclude, but **watch it**: if it stays negative past ~n=12–15, denylist
  it (boxing favorites may be upset-prone, the WTA-class pattern). Tracked by
  `pmq flb-health`.
- 🧭 **A3. Expand the verified-binary universe** (more clips). Two fronts,
  both the established audit-59/60/61 pattern (verify draw-free 2-leg
  structure from `market_mids` BEFORE allowlisting; +regression test; FLB
  backtest must stay byte-identical):
    - **PM (Polymarket.US) sports games** — paper, lower risk; gives
      FLB-on-PM forward-test volume (`is_pm_allowed_series`). Prioritise this.
    - **More Kalshi thin-sports series** (the high-CLV lane) — live-money,
      max care; propose + verify + test, surface for operator review before
      it affects live trading. Bias toward thin sports over liquid politics.
- ⏳ **A4. Bankroll is the LAST lever** — only matters once clips actually cap
  out (they don't yet). Don't add capital until A3 raises clip sizes. 👤

## Thread B — Build a 2nd orthogonal engine

- 🧭 **B1. Niche binary-sports outcome modeling** (chess/Elo first, per
  `weather_commodity_expand_sports`). Orthogonal to FLB (models the *outcome*,
  not the favorite-longshot residual), reuses infra, structural-overround
  edge. Build as a **paper module from day one** via the audit-24 P3 manifest
  workflow (`docs/ADD_STRATEGY.md`): new `src/strategies/<name>.py` + factory
  + MANIFEST + one registry line + `pmq set-module-mode <name> paper` BEFORE
  restart. Validate ≥30 settled paper + positive CLV before any promotion.
  Its own focused turn — do NOT rush onto the live path.
- ✅ **B1 prefetcher SHIPPED** (`src/live/sports_prefetcher.py` + `pmq sports-prefetch`):
  builds the chess probs file from live `market_mids` events + a ratings file
  (Elo). Live run finds 6 chess events (4 two-leg); writes empty until
  `data/sports_model/chess_ratings.json` is populated (keyed by Kalshi leg
  codes). REMAINING: (a) operator drops a ratings file OR (b) build the FIDE-
  feed + market-title→player-name resolution upgrade (behind the same
  `write_probs` seam), then (c) wire `prefetch_chess_probs` into the supervisor
  loop so it refreshes automatically (the weather-prefetcher pattern).

## Thread A2 — Shadow forward-test (observe broadly, trade narrowly) [NEW]

Operator question: should FLB *observe/test* all-or-most markets without trading
them, segment by volume/TTR/category, and promote what proves out (significance)?
**Yes — but with the right mechanism.** Findings:

- ✅ **Segmentation tool SHIPPED** — `pmq flb-shadow` (`src/research/flb_shadow.py`):
  segments FLB's REAL settled fills (allowlisted + excluded universe) by
  universe/domain/TTR/band with MARKET-CLUSTERED significance + a conservative
  (n≥8, |t|≥3, Bonferroni-style) promotion screen. Current read: allowlisted
  +$0.073/ct (t=1.81) vs excluded −$0.169 (t=−1.99); underpowered hypotheses
  (longer-TTR 1-7d > same-day; bands <0.85 > 0.85-0.95); **0 promotable series**
  (consistent with A3 — the data doesn't support adding one yet).
- ⛔ **Why we can't just mine more now:** we only have PRICE data for markets we
  OBSERVED (subscribed). The non-allowlisted settled set we have is ~weather
  (irrelevant to FLB). **To discover NEVER-traded profitable markets you must
  broaden OBSERVATION** — and that's safe because trading stays gated separately.
- 🧭 **The forward build (data-collection):** broaden the observe-only universe
  (FLB's money gate `on_orderbook` already REJECTS non-allowlisted markets, so
  observing more never makes it trade more — the price_history + market_mids
  collectors just record more), let `price_history` accrue, then run the
  segmentation offline over the wider set. Add volume/category once market
  metadata is captured. CAVEAT to bake in: settlement-based shadow CLV is
  OPTIMISTIC (assumes the maker fills; ignores adverse selection) — it's a
  SCREEN, validated in real paper before any allowlist promotion. Two-stage
  pipeline: broad shadow screen → paper validation → allowlist.

## Thread C — Mine the new price-history data

- ✅ **C1. Collector verified working** — `price_history` 143k rows / 762
  tickers, append-only (audit-66e). `src/research/price_dynamics.py` runs.
- ⏳ **C2. Preliminary signal (1 day only — NOT robust):** weak **short-horizon
  reversal** — 5¢+ moves give back ~1.5–1.8¢ within 1h (t≈−2.2 to −2.6),
  decayed by 6h. Marginal after spread+fees. **Re-run `python -m
  src.research.price_dynamics` weekly** as it accrues; needs a few weeks +
  move-size conditioning + cost-adjusted validation before it could graduate
  to a paper strategy. Gated on accrual.

## Thread D — Harden & operationalize

- ✅ **D1. audit-66j committed** (kill-criteria fix) + this turn's decay
  monitor.
- 🧭 **D2. Deferred allowed-universe health-metric pass** — make the
  dashboard `/strategies` + daily/weekly reports filter FLB health metrics to
  the allowlisted universe (consistent with the kill criteria), so the
  full-history −110974% ann-ret artifact stops scaring the operator. Held
  this session to avoid operator-surface divergence; do it as ONE consistent
  pass across all surfaces (the render-all-routes smoke test guards it).
- 🧭 **D3. Dashboard per-tab atomization** — the project's standing deferral
  (organizational only; pattern in `dashboard_refactor_status` memory).
- 👤 **D4. VPS for 24/7 uptime** (audit-49 prep) — needs operator (their
  machine/accounts). The maintenance-window crash class (audit-66f) is fixed,
  so the local bot is stable; VPS is about always-on, not correctness.

---

## Recommended execution order (next turns)

1. **A3-PM** (expand PM verified-binary sports — paper, safe, adds forward
   volume) → **B1** (scaffold the sports-modeling paper module).
2. **A3-Kalshi** (propose thin-sports allowlist adds for operator review).
3. **D2** (health-metric pass) when there's a clean focused window.
4. **Weekly cadence:** `pmq flb-health` + `python -m src.research.price_dynamics`
   → revisit A2 (KXBOXING), C2 (reversal signal), and decay.
