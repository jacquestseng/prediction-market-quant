# Multi-outcome edge plan + PM forward-test expansion (2026-06-04, audit-66)

Four deliverables this session, all SHIPPED + green (924 tests). FLB Kalshi
live path byte-identical (backtest unchanged). Weather untouched.

## 1. PM/Kalshi separation — AUDITED, sound (+ pinned)
Confirmed FLB-on-PM is fully isolated from Kalshi live:
- **Mode:** execution routes by `order.venue` → `polymarket_mode` (paper) vs
  `mode` (live), independently (P6). PM write in non-live mode = ModeViolation
  (paper ⇒ simulated only). Fills stamped `venue='polymarket'`, `mode='paper'`.
- **Risk:** audit-56c per-venue envelope — `_open_position`, kill switch,
  daily-PnL all keyed by venue. A PM-paper FLB fill lands in the PM (paper)
  books; the Kalshi live kill switch/caps never see it. Pinned by
  `tests/test_flb_pm_isolation.py`.
- **Universe / forward-test gate / calibrator:** all per-venue (PM allowlist
  separate from Kalshi; `_forward_test_summary(venue='polymarket')`; the Burgi
  calibrator warns once on PM use, recalibrates after ≥30d pm_trades).

## 2. PM allowlist EXPANDED for volume — the "do it right" way
The live PM universe is **multi-outcome-heavy** (offseason futures: `tec-mlb-
champ` 30 legs, `tec-fifa-wc-winner` 9 legs, award trophies). The only clean
binaries are politics (static allowlist) + championship FINALS (2 teams) +
2-way races — and FLB's favorite-band gate does NOT protect against
multi-outcome legs (a 0.13 longshot's NO-complement at 0.87 is in-band). So
prefix-guessing is unsafe. Shipped instead a **runtime structural classifier**
(`pm_binary_event_tickers`): a PM event is binary iff **exactly 2 legs, no
draw/tie leg** (soccer 3-way protection, audit-61 lesson), **and the two legs'
MID prices sum to ≈1.0** (the decisive test — robust to a partial pull: two
longshot legs of an N-way field sum to ≪1). Computed each `_build_pm_watchlist`
from the FULL ~500-market pull; wired to FLB's money gate via
`pm_binary_ticker_fn`. FLB-on-PM eligible = static allowlist OR runtime-binary.
- **Honest caveat:** right now (June, offseason) the runtime yield is low —
  the clean binaries are mostly the politics markets. It auto-lights-up in
  season when binary GAME markets list. This is correct (volume follows real
  binary supply, never the multi-outcome leak). PM stays POLYMARKET_MODE=paper;
  promotion needs its own P6.c gate (n≥30 PM settled paper + positive CLV).

## 3. World/Media maker-NO extension — CONFIRMED right, then shipped
Confirmed on live settled data: the maker-NO favorite-longshot harvest is
**already profitable in Media/World** — KXTRUMPMENTION +$3.50 (16/16 wins),
KXLASTWORDMENTION +$3.12, KXVOTEHUBTRUMPUPDOWN +$1.93, KXNBAAPOLOGY +$1.25,
KXTRUMPTIME +$1.08 (~+$12.5 total, ~97% win on the allowed universe). Extended
the Kalshi allowlist with 5 verified-binary World/politics event series
(structural siblings of the proven winners): **KXPERSONMENTION, KXTRUMPAPOLOGY,
KXTRUMPKENNEDYNAME, KXMURKOWSKIENDORSE, KXPLATNERDROPOUT**. Entertainment is
DELIBERATELY excluded (Le 2026 opposite-direction bias — the domain_filter
already blocks category=='Entertainment'); the multi-outcome time-ladder
KXEVENTTIMES excluded by construction.

## 4. Novel edges — DECISION + SCAFFOLD (think-ahead)
The genuinely-novel non-saturated edges all live in MULTI-OUTCOME markets.
**Decision — true-alpha ranking:**
1. **Cross-sectional longshot-leg basket (TOP).** Directly generalises the
   proven binary Burgi residual to the n-outcome field; PM's universe IS these
   futures (perfect substrate). This is why naive Σ<1 arb found nothing
   (audit-64) — the edge is the cross-sectional leg MISPRICING, not a sum-to-1.
2. **Partition dependence** (+0.15-0.20 PNAS) — higher ceiling but needs the
   same underlying in coarse+fine partitions simultaneously (rarer condition).
3. **Temporal monotonicity** — needs a cross-event dependency graph (later).

**Scaffold SHIPPED:** `src/research/multi_outcome.py` (read-only, NOT in the
live path) — reconstructs settled multi-outcome events from market_mids +
market_resolutions and runs the three model-independent tests:
`longshot_leg_calibration`, `partition_inflation`, `basket_backtest`.

**Preliminary measurement (27 incidental Kalshi multi-outcome events, NOT a
clean sample):** longshot legs (5¢ bucket) realize **2.08% vs 5% implied**
(overpriced — research direction CONFIRMED), BUT the traded longshot-fade
basket is **−$0.008/contract @ 98% win** — the small overpricing doesn't yet
beat the tail loss when a longshot wins. Partition mean +0.14 but **median
≈1.005** (outlier-driven, not robust). PM = 0 events (no PM settlements
collected). **Verdict: directionally consistent, NOT yet profitable on
incidental data → do NOT build the strategy yet.**

**Next step (the gating build):** a **multi-outcome collector** — subscribe to
+ snapshot PM/Kalshi multi-outcome events' per-leg prices and ingest their
settlements into market_resolutions (PM settlements especially — currently
zero). Accumulate a clean sample (target ≥100 events), re-run the scaffold,
and ONLY build the basket strategy if `basket_backtest` is robustly positive
net of PM fees + spread. The scaffold is the measuring instrument; the
collector is the data tap; the strategy is gated on a positive, representative
read. Same discipline that killed the round-number phantom.

---

## AUDIT-66b VERDICT (2026-06-04): cross-sectional longshot basket = RULED OUT

Did the deep investigation BEFORE building the collector (good — saved the
build). 2 independent research sweeps + an economic model + a re-examination
of our own data all converge: **REAL bias, but NOT a worthwhile/capturable
strategy — PHANTOM in exactly the multi-outcome fields it targets. DO NOT
BUILD.**

**Our own data couldn't even test it** — the "27 multi-outcome events" were
**19 weather temperature-BAND markets** (mutually-exclusive bands at 0.99/0.01
where the 0.01 tails realize ~0% because they genuinely ARE ~1% — correct
pricing, not overpricing) + **KXFOXNEWSMENTION** (5 INDEPENDENT mention markets
summing to 4.71 — not a partition). After excluding weather + independent sets:
**ZERO genuine-uncertainty multi-outcome FLB-target events.** The −$0.008
basket and +0.14 partition signals were 100% artifacts (hardened the scaffold
with `genuine_fields_only` so it can't fabricate them again).

**The five killers (priority order):**
1. **WRONG SIGN where it matters.** Le 2026 (we already cite it): politics /
   multi-candidate elections — the canonical n-outcome field — show
   UNDERCONFIDENCE (favorites UNDER-priced, prices compressed to 0.5, intercept
   +0.151), the OPPOSITE of longshot overpricing. Iowa Electronic Market = NO
   longshot bias. Fading longshots in election/award/championship fields trades
   AGAINST the documented bias.
2. **The capturable side is the FAVORITE, not the longshot.** Whelan (300k
   Kalshi contracts): the only net-positive MAKER return is the favorite leg
   (≥50¢, +1.9% net); makers buying CHEAP longshot contracts still LOSE ~10%
   (spread + adverse selection). The overpricing lives in the ASK (a cost), not
   the mid (capturable). Economic model agrees: TAKER net edge is NEGATIVE at
   the 5–10¢ longshots (half-spread 8–10¢ > 2.5–3¢ overpricing); only ~20¢
   legs are +EV as a taker (+2.5¢).
3. **Capital-lockup tax.** ~3¢ edge on ~$0.90 locked over MONTHS (championship/
   award futures) = ~5–14% annualized on locked capital — the P5 killer, WORSE
   than FLB's days-long sports lockups (FLB ann is ~10–100× higher because TTR
   is days).
4. **Negative skew + illusory diversification.** Mutually-exclusive legs make
   the "basket" one concentrated short-upset bet PER EVENT; need 100+
   independent EVENTS to prove edge (FLB itself unproven at n≈90).
5. **Saturation tell + decay.** The multi-outcome overround money ($29M = 73%
   of all PM arb) is a sub-100ms BOT game (window collapsed 12.3s→2.7s in a
   year); the directional fade is uncrowded BECAUSE its capital-locked return
   is poor; and the bias is shrinking over time.

**It collapses into "buy the underpriced favorite" = what flb_residual already
does, but worse (longer lockups, wrong domains).** The evidence positively
re-affirms the existing direction: keep FLB on BINARY, SHORT-DATED, casual-
money SPORTS favorites (where Le shows the bias + lockups are short) + the
audit-66 binary World/Media extension; do NOT wrap it into multi-outcome
futures. (Binary politics favorite-BUYING — KXHOUSERACE, PM D-vs-R — stays
correct: Le's +0.151 underconfidence means the binary favorite is underpriced,
so buy it. The problem is specifically FADING LONGSHOTS in MULTI-outcome
fields.)

**Next steps:** (1) DROP the longshot-basket + its collector. (2) Partition
dependence (a DISTINCT bias) stays PARKED low-priority — same lockup + NegRisk-
bot headwinds; revisit only if a cheap coarse-vs-fine partition pair is spotted
opportunistically. (3) Redirect effort to the proven path: prove FLB to n≥100,
get PM binary forward-test volume (audit-66, in-season), grow bankroll. The
multi-outcome program is, on the evidence, a dead end for a small solo.
