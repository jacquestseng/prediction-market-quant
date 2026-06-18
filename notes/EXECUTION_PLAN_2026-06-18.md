# Master Execution Plan — 2026-06-18 (audit-86)

How the `PLAN_2026-06-17` priority queue is broken into **focused workstreams** so
each gets real attention instead of all advancing shallowly. Supersedes nothing in
the plan — it sequences it. Read `PLAN_2026-06-17.md` for the *why*; this is the *how*.

## Operating principle (why this breakdown)

Each workstream is a **single-concern unit** with: (a) an entry condition, (b) a
bounded deliverable, (c) an explicit **GO/NO-GO gate**, (d) a fixed place in the
sequence so they don't compete for focus. Rails that bind every workstream:

- **Data-first spikes gate every build.** Measure the edge exists *before* writing a
  trading module. Most of this plan is measurement, not modules.
- **FLB live path is never touched** without the Section-J protocol (backtest
  byte-identical check + full suite). FLB harvest is the one thing already proven; we
  protect it, we don't risk it for a speculative new lane.
- **Paper-first** (P6) + **audit-24 P3 manifest** for any new module.
- One workstream is "active focus" at a time; the rest are staged with clear entry
  gates. A workstream only starts when its predecessor hits its exit gate.

## Workstreams (sequence order)

### WS-A — FLB harvest & prove (P0) · STANDING, no build
- **Deliverable:** race FLB to **n≥200 clean settled** (at n=138 now). Universe
  hygiene continues.
- **This session (done):** disabled the inert `flb_underconfident` paper module
  (0 clean-universe fills ever; leak-noise only — see decisions 2026-06-18).
  KXWT20MATCH stays **WATCH, not excluded** (one upset = the structural tail, not
  toxicity; n=8 markets too small — anti-overfitting bar).
- **Exit gate:** n≥200 clean → prove-or-bury verdict + the staged sizing levers
  (`notes/flb_recalibration_plan_2026-06-07.md`). Re-judge KXWT20MATCH at ~15-20 mkts.
- **Status: autopilot.** No further build effort until the gate or a hygiene flag.

### WS-B — P2 intra-venue logical-consistency scan · ✅ DONE → NO-GO (qualified)
- **Built:** `src/research/consistency_scan.py` (read-only). Scans `price_history`
  (dense, universe-sweep-fed) for cumulative strike-ladder inversions
  (`bid_yes(K2) > ask_yes(K1)` for K1<K2 — a locked atomic arb: buy YES(K1)+NO(K2),
  guaranteed ≥$1 payout). Rigor: **Σ-YES discriminator** (buckets sum ~1, cumulative
  ladders ≫1 — killed the KXCOPPERD/KXMLBTOTAL false positives), **simultaneity**
  (legs within 90s), **persistence** (a capturable lock must hold ≥2 snapshots — time
  to rest both maker legs; filters thin-market repricing blips).
- **Result (30d, last run):** 18 cumulative families; **8 capturable locks, ALL in
  thin exotics** (KXCREED 3, KXFRAGRANCE 3, KXBRAZILINF 1, KXTRUMPACT 1 — no capacity,
  transient repricing). **0 in any liquid index/crypto ladder** — KXINXMAXMM (S&P,
  160 snaps) is well-arbed (0 fee-surviving). **VERDICT: NO-GO** — matches the
  removed-`triangular_arb` lesson + the price-implied-benchmark thesis.
- **Reusable:** re-run `python -m src.research.consistency_scan --source price_history`
  if the index universe is ever subscribed with **depth** data (the one caveat — this
  is price-LEVEL only). A liquid capturable lock would flip it to GO; don't expect it.

### WS-C — P1 options-implied basis trade · STANDOUT, staged
- **C1 — foundation · ✅ DONE (math core; market-hours-independent):**
  - `src/research/options_basis/breeden_litzenberger.py` — risk-neutral digital
    `P(S_T>L) = -e^{rT}·∂C/∂K` from a call-price curve. Pure-Python (stdlib only),
    **validated against analytic Black-Scholes N(d2)** (`tests/test_breeden_litzenberger.py`,
    8 tests).
  - **IBKR feasibility CONFIRMED:** MCP `search_contracts`/`get_price_snapshot` work
    (SPX = contract_id 416904, CBOE; live snapshot returned). **Constraint:** MCP is
    interactive-only — absent in the headless runner, so C3's production logger needs
    a direct IBKR client (ib_insync / Client Portal API), not the MCP.
  - **REFINEMENT (audit-86, load-bearing): settlement-matching.** Vanilla options
    price the TERMINAL level S_T. Only compare against Kalshi binaries that settle on
    the **terminal close** at a matching date. **KXINXMAXMM (the only S&P ladder in our
    DB) is a period-MAX / barrier payoff — NOT B-L-comparable.** C2 must REST-inventory
    Kalshi *terminal-close* index/econ binaries (they aren't subscribed today, so not
    in `price_history`).
- **C2 — measure · HARNESS BUILT (audit-86); live logging awaits next RTH.**
  Built `src/research/options_basis/basis_monitor.py` (+3 tests) — autonomous Kalshi
  fetch + pure compute + JSONL log; dry-run validated incl. the stale-spot rail. Full
  dossier: `notes/research/options_basis_ws_c2_2026-06-18.md`. Key findings:
  - **Target = KXINXU** ("S&P above K at 4pm EDT") — verified live: LIQUID (ATM 7500 =
    38k vol/37k OI; 7400-7575 band deep), `quadratic` fee ⇒ **$0 maker fee**, clean
    monotone CDF, settles on the 4pm close. The capacity P1 wants. (MAX/MIN siblings
    EXCLUDED = barrier payoffs, not B-L-comparable.)
  - **Options match = SPXW (PM-settled)** of the matching expiry (0DTE same-day).
  - **IBKR MCP gives the UNDERLYING only** (spot + `implied_vol_underlying`), **no
    chain**, and is **interactive-only** ⇒ v1 = single-vol BS digital (me-fed spot+IV at
    RTH); v2/production = direct IBKR client → full chain → B-L.
  - **Accounted for:** apples-to-apples (both risk-neutral ⇒ a persistent gap is real
    mispricing, no risk-premium adj); IV-horizon bias (30D IV ≠ 0DTE ⇒ trust
    mean-reversion/lead-lag, not the static gap); skew (read near-ATM only in v1);
    forward/dividends; stale-spot rail; maker cost = spread+AS not fee.
  - **RTH recipe:** MCP snapshot SPX `last`(not is_close)+`annual_iv` →
    `python -m src.research.options_basis.basis_monitor --spot S --iv IV` → repeat a few
    sessions → analyze the log.
  - **GO/NO-GO:** near-ATM, over several sessions — (a) |gap| regularly > maker cost,
    (b) Kalshi moves TOWARD options after a gap (fade-able) not options→Kalshi (toxic),
    (c) simulated maker CLV > 0. GO ⇒ paper module (audit-24 P3, direct IBKR client).
- **C3 — build (only if C2 = GO):** direct IBKR API client (non-MCP) → runner; paper
  maker module via audit-24 P3.
- **GO/NO-GO (at C2):** |divergence| regularly > round-trip cost AND mean-reverts to
  the options anchor (noise we fade) rather than the binary *leading* (info we'd be
  run over by). Measure CLV of fading Kalshi toward the B-L digital.

#### C2 LIVE RUN RESULT (2026-06-18) → **BLOCKED / shelve P1** (data + fit)
Ran the monitor live at the open. Decisive findings:
1. **First live snapshot exposed 2 bugs** (fixed + committed): event selection grabbed
   the thin 11am hourly (now picks max-volume event); T was annualized in CALENDAR time
   but vol scales in TRADING time (~2.3× σ error intraday — now `_trading_time_years`).
2. **The IBKR SPX feed is 15-min DELAYED** (snapshot `last.ts` = 16.2 min behind
   wall-clock). A 15-min-stale spot CANNOT measure a sub-1% intraday basis — the index
   moves more than the basis within the delay (the observed 20pt "divergence" was just
   the SPX move over 16 min). The stale-spot rail caught it; added a feed-lag guard
   (`--asof-epoch`) that refuses to log a >3-min-stale feed.
3. **No free salvage:** the delay is negligible only for WEEKLY/MONTHLY horizons, but
   those S&P terminal binaries (KXINXM/W/B/EOYCLOSE) have **0 open markets** — the ONLY
   liquid Kalshi S&P terminal contract is the **same-day 0DTE** (KXINXU 124k vol),
   which REQUIRES real-time data.
4. **The one delay-aligned snapshot** (spot momentarily ≈ Kalshi median) showed
   **near-ATM EFFICIENCY** (Kalshi ≈ options, gaps within maker cost); apparent tail
   gaps were the flat-vol model missing skew. Mild evidence AGAINST a large basis.
- **VERDICT:** P1 on Kalshi S&P needs **paid real-time SPX + real-time SPXW chain** +
  a direct IBKR client just to TEST — and the only-liquid contract is **0DTE index**, a
  fast, data-armed, HFT-adjacent lane that is the OPPOSITE of our proven slow/patient
  maker-selection edge. **Recommend SHELVE P1** (gate on a deliberate paid-data decision)
  and refocus on **FLB harvest + WS-D**. The B-L + monitor + analyzer harness is built,
  tested, and ready IF real-time data is ever obtained.

### WS-D — P3 deepen FLB into a flow-selection engine · AFTER WS-B/C verdicts
- **Deliverable:** per-candidate-market score = (behavioral-surplus proxy:
  per-series YES-overbet × historical NO-settle rate) − (adverse-selection proxy:
  realized post-fill drift). Quote where surplus dominates; widen/withdraw where
  drift turns toxic. Mostly wiring on existing plumbing (AS tracker, band logic,
  `market_resolutions`). Section-J protocol applies (it touches FLB).
- **Entry gate:** WS-B and WS-C2 have returned verdicts (so focus isn't split).

### WS-E — Tier-2 paper experiments · LOWEST, one-variable, gated
- Longer-horizon early-maker entry (raise TTR cap in clean low-toxicity domains).
- New-listing cold-start LIP capture (first maker in a fresh market).
- Short-horizon weather-overconfidence fade (Le −0.09; paper-only).
- **Entry gate:** only when WS-B/C/D are settled. Each is one variable, paper, gated
  by domain + toxic-flow.

## This session's execution (audit-86) — DONE
1. ✅ WS-A hygiene: disabled `flb_underconfident` (inert/leak-noise); KXWT20MATCH
   = WATCH-not-exclude (one upset, anti-overfitting).
2. ✅ WS-B: built + ran the consistency scanner → **NO-GO** (liquid ladders
   well-arbed; capturable locks only in zero-capacity thin exotics).
3. ✅ WS-C1: Breeden-Litzenberger digital core, validated vs Black-Scholes (8 tests).
   IBKR MCP feasibility confirmed; settlement-matching refinement documented.

## Next session (in priority order) — UPDATED after the C2 live run
1. ~~WS-C2 (P1)~~ **DONE → P1 SHELVED** (needs paid real-time data; only-liquid
   contract is 0DTE index = wrong lane for our edge). Harness ready if data is obtained.
2. **WS-D (P3) — now the top NEW-work priority:** FLB flow-selection scoring
   (behavioral-surplus − adverse-selection), measured on accumulated data FIRST
   (read-only research, like consistency_scan) BEFORE any FLB wiring. This is squarely
   in our proven maker-selection wheelhouse, unlike P1. Section-J protocol when it
   eventually touches FLB.
3. **WS-E (Tier-2):** only after WS-D.
4. **WS-A standing:** keep harvesting FLB to n≥200; re-judge KXWT20MATCH at ~15-20
   settled markets; re-enable flb_underconfident near the midterm listing season.
