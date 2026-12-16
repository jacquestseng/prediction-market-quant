# WS-C2 — Options-Implied Basis: research dossier & execution recipe (2026-06-18)

Everything researched/accounted-for for the P1 options-implied basis spike, plus the
RTH execution procedure and GO/NO-GO recipe. Built this session (audit-86):
`src/research/options_basis/{breeden_litzenberger,basis_monitor}.py` (+ tests).

## The trade (P1, restated)
SPX options price a continuously-updated **risk-neutral** distribution of the S&P
close. A Kalshi terminal-close binary (`KXINXU`) prices the **same** close but
reprices slower with retail noise. Quote KXINXU as a maker anchored to the
options-implied probability; fade divergences back toward the options anchor.
**Execution/better-prior edge (P1), NOT out-forecasting options.**

## Target market — KXINXU (verified live this session)
- "Will the S&P 500 be above **K** on **D** at 4pm EDT?" `strike_type=greater_or_equal`,
  25-pt strike ladder, settles on the **official S&P-500 4pm close** (`close_time`
  = 20:00Z; `settlement_timer_seconds=60`).
- **Liquid + scalable**: today's event ATM strike (7500) had **38,200 volume / 37k OI**;
  the 7400–7575 band is all 600–5,800 vol. This is the CAPACITY P1 needs (contrast the
  WS-B exotics).
- **Fee: `quadratic` → MAKER FEE = $0** (taker ~0.9¢ ATM). As a maker the fee hurdle is
  ~zero; the real cost is half-spread (~1–2¢) + adverse selection.
- Implied CDF is clean & monotone (P(≥7400)=0.92 … P(≥7600)=0.025) — a usable
  risk-neutral distribution of the close on its own.
- Siblings (also terminal, B-L-comparable, currently thinner/seasonal): `KXINXAB`,
  `KXINXW`/`KXINX`/`KXINXB`/`KXINXM` (range buckets), `KXINXEOYCLOSE`, `KXNASDAQ100U`.
- **EXCLUDED (NOT B-L-comparable — barrier/lookback):** KXINXMAXMM/MAXY/MINW/MINY etc.

## Options side
- SPX index = IBKR contract_id **416904 (CBOE)**, has an OPT section; XSP (137851301)
  = 1/10-size Mini-SPX, also PM-settled (cleaner sizing).
- **Settlement match:** KXINXU settles on the 4pm close ⇒ match **SPXW (PM-settled)**
  options of the matching expiry (0DTE for same-day, weeklies otherwise). NOT AM-settled
  SPX (SET = open print).
- **IBKR MCP LIMIT (load-bearing):** the MCP gives the UNDERLYING (`last`,
  `implied_vol_underlying`, `dividend_yield`, `historical_vol`) but **no option-chain
  enumeration** (no per-strike option contract_ids). And the MCP is **interactive-only**
  (absent in the headless runner). ⇒ two-tier design:
  - **v1 spike (now-feasible):** single-vol Black-Scholes digital P(close≥K)=N(d2) from
    SPX **spot + `implied_vol_underlying`**, fed by me from an MCP snapshot at RTH.
  - **v2 production (C3):** a **direct IBKR API client** (ib_insync `reqSecDefOptParams`
    + `reqMktData`) → full SPXW call curve → **Breeden-Litzenberger** (`bl.digital_prob_above`,
    smile-aware). The B-L module is built + validated vs analytic N(d2) (8 tests) and is
    the production path.

## Correctness / things accounted for
1. **Apples-to-apples (KEY):** a Kalshi binary's no-arb price ≈ a risk-neutral prob;
   the options digital is risk-neutral. Same measure ⇒ a persistent gap is a genuine
   mispricing, **not a risk premium**. No risk-premium adjustment needed.
2. **Forward/dividends:** use F = S·e^{(r−q)T} (q = SPX div yield from the MCP).
   Negligible for 0DTE; matters multi-week. v1 uses spot (0DTE) — fine same-day.
3. **IV horizon:** `implied_vol_underlying` is a ~30D IV; the 0DTE term point differs.
   So the **static** gap level is biased by IV-horizon mismatch. The **robust** GO
   signal is therefore NOT the static gap but **mean-reversion / lead-lag** (does Kalshi
   move toward options after a gap opens?), which is invariant to a constant IV bias.
   For a cleaner static read, pick a KXINXU event whose horizon ~ matches 30D, or use
   true 0DTE ATM IV in C3.
4. **Skew:** single-vol misses the smile (tails). Read v1 only on the **near-ATM band
   (≈ ±2 strikes / 7450–7550)** where skew is small; tails need the chain (C3).
5. **Stale-spot rail:** `spot_atm_divergence` = spot − Kalshi-50/50-strike. Must be
   ≈0 at RTH; a large value ⇒ stale spot (the overnight dry-run showed −79.9 from the
   `is_close` 7420 vs Kalshi ATM 7500, producing a FALSE +0.58 "edge" — correctly
   flagged). **Always use the LIVE `last` (not `is_close`) at RTH.**
6. **Cost model:** maker fee $0 (quadratic). GO threshold for a maker ≈ gap >
   half-spread + adverse-selection estimate. The monitor's `edge_after_fee` uses 2×
   TAKER fee = a conservative floor.
7. **Capacity:** KXINXU ATM 38k vol/day = real depth (vs WS-B's zero-capacity exotics).

## RTH execution procedure (the actual measurement)
US option market opens **13:30 UTC**. Then, every ~few minutes for a few sessions:
1. MCP: `get_price_snapshot(416904, CBOE, ["last","implied_vol_underlying","dividend_yield"])`.
   Take `last.price` (must NOT be `is_close`) and `implied_vol_underlying.annual_iv`.
2. `python -m src.research.options_basis.basis_monitor --spot <last> --iv <annual_iv>`
   → fetches the live KXINXU ladder, computes per-strike (kalshi_mid, options_P, gap,
   edge), logs one row to `data/options_basis/divergence_log.jsonl`.
3. Sanity: `spot_atm_divergence` ≈ 0 (else spot stale → discard).

## GO / NO-GO recipe (from the accumulated log)
On the **near-ATM** strikes, over several RTH sessions:
- **(a) Magnitude:** is |gap| regularly > maker cost (half-spread + AS)? A few cents,
  not a fraction of a cent.
- **(b) Direction (the real test):** after a gap opens at t, within N minutes does the
  **Kalshi mid move toward the options prob** (mean-reversion ⇒ options lead, fade-able)
  or does the **options prob move toward Kalshi** (binary leads ⇒ informed flow, toxic)?
- **(c) Simulated maker CLV:** of resting a KXINXU maker quote at the options-anchored
  fair when |gap| > threshold, vs the realized close.
- **GO** only if (a) holds AND (b) shows Kalshi-follows-options AND (c) CLV > 0 after
  maker cost. Then build the paper module (audit-24 P3) on a **direct IBKR client**
  (B-L anchor). **NO-GO** if gaps are within cost, or the binary leads (we'd be run over).

## Status
v1 harness BUILT + tested + dry-run-validated (incl. the stale-spot rail). Awaiting
the **next RTH** to begin live divergence logging (markets were closed overnight).
