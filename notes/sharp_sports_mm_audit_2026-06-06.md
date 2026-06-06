# Sharp-anchored sports MM — full audit (2026-06-06, audit-67)

> **CORRECTION (same day):** the "why only WNBA / Kalshi is the bottleneck / major
> US leagues not listed" conclusion in this note was WRONG. Kalshi lists 2,139
> sports series incl. KXMLBGAME (38 live), KXNBAGAME, KXNHLGAME, KXNFLGAME. The
> real cause was reading `market_mids` (subscribed-only) + a WNBA-only config.
> FIXED — see `notes/sharp_sports_universe_audit_2026-06-06.md` (MLB/NFL/NBA/NHL
> added, runner sports probe, Odds-API budget guard). Keep this note for the
> decode/thesis; trust the universe note for the universe facts.

Audit of the built strategy across strategy / config / optimization / build /
thesis, the "why only WNBA" answer, the edge-vs-Reddit comparison, and the backlog.

## Verified facts
- `pmq restart` works (runner PID 21972, WS connected, 0 errors).
- ALL keys SET: ODDS_API_KEY (32 chars, ~463 credits), Kalshi, Polymarket.
- LIVE end-to-end: matched real WNBA WSH@ATL — sharp ATL 0.801 vs market 0.78.

## "Why only WNBA?" — ANSWERED + FIXED (now WNBA + ATP/WTA tennis)
The full 12k-market sweep shows **Kalshi is the bottleneck, not the odds.**
- The Odds API has DEEP coverage (48 sports: MLB/NBA/NHL/NFL/WNBA/tennis/soccer…).
- **Kalshi does NOT list MLB/NBA/NHL/NFL game-winners** at all (only futures/
  exotics). **PM's 2-leg events are mostly POLITICS**, not sports games.
- Kalshi's real head-to-head binary universe = **TENNIS** (~1,900 markets — the
  volume) + thin clean non-tennis (WNBA 12, NCAA 102, boxing 14).
- WNBA was the only clean, non-FLB-overlapping, non-niche team sport I could map
  first. **FIX (this audit): added ATP/WTA MAIN tennis** via an auto-mapper
  (Kalshi code = first-3-of-surname, VERIFIED "Cobolli"→COB, "Zverev"→ZVE), and
  using The Odds API per-tournament keys AUTO-EXCLUDES the integrity-risk ITF/
  Challenger tiers. Tennis is the breadth.

## Is it the Reddit user's edge — or better?
**Same edge, cleaner + safer execution, narrower scope.**
- SAME type: sharp-anchored MAKER MM (de-vigged sharp consensus → maker on
  divergence). SAME data class (de-vig consensus; the standard dev source).
- BETTER: bidirectional (both underpriced sides, not just the favorite); LIP
  rebate auto-credited (P4, 3rd income leg); conservative SELECTION (main-tour
  only — the integrity-toxic ITF/Challenger that likely fuels the Reddit user's
  *volume* is excluded); safe-on-miss mapping; freshness gate.
- NARROWER: no ITF/Challenger (deliberate — integrity), no major US pro
  game-winners (Kalshi doesn't list them). The Reddit user's larger *volume*
  likely comes from the lower-tier tennis we exclude on principle.
- VERDICT: we capture the same edge on the CLEAN subset. Whether that subset has
  enough edge (main-tour tennis + WNBA are fairly efficient) is the open question
  the PAPER forward test answers. We trade safety for scope — the right call for
  a disciplined operator (the integrity "death spiral" is a documented real risk).

## STRATEGY audit — sound
Maker-only at bid+1, hold-to-settlement, bidirectional w/ MIN_SIDE_PROB=0.15 deep-
longshot guard, EDGE_FLOOR 4¢ on the mid (fill-edge is larger: bid+1 + spread +
LIP), MAX_BOOK_SPREAD 0.20, 90-min staleness gate. Overlaps FLB on tennis (both
quote; different edges; per-event cap bounds combined; sports_model also trades
markets FLB skips, e.g. mid-band) — acceptable + complementary.

## CONFIGURATION audit
- Leagues: WNBA (8 verified codes + 6 best-guess, safe-if-wrong), ATP/WTA
  (auto-mapper, no fabrication). NCAA/soccer/PM deferred (custom codes / draws /
  politics-heavy).
- Open: verify the 6 best-guess WNBA codes (GSV/IND/LV/LA/MIN/PHX) — the
  prefetcher logs unmatched events; confirm against a live game with those teams.
- Params are reasonable defaults, all forward-test-tunable.

## OPTIMIZATION audit — credit budget FIXED
- The operator's "don't exhaust credits": with 3 leagues × 90-min, naive usage
  could exceed the free tier (500/mo). **FIX (this audit): only fetch odds for a
  league with an UPCOMING game (date ≥ today)** → most of the day = 0 calls;
  `/sports` discovery is free; net usage tracks actual game days. Tune
  SPORTS_ODDS_REFRESH_SECONDS / leagues to the operator's plan.
- Backlog (post-forward-test): quote-price tuning (bid+1 vs closer-to-fair —
  edge-per-fill vs fill-rate), explicit new-listing prioritisation (the edge is
  largest pre-convergence), Shin/power de-vig if a favorite-side miss shows up.

## BUILD audit — clean
4 layers, one-way-dependency, 30+ tests. Removed the orphaned chess code
(elo_win_prob / build_chess / the chess prefetcher) on the pivot. probs provider
freshness-aware. sports_fair_odds audit table validates the premise independent
of fills. No FLB / live-money path touched; sports_model PAPER + forward_test_gated.

## THESIS audit — honest
The sharp-anchored edge is real but lives in INEFFICIENT markets. The live WNBA
check (2.1¢ on a liquid game) shows the clean HEAD is fairly efficient → the edge
is the TAIL (less-liquid rounds, new listings, pre-convergence moments). Our clean
addressable universe (WNBA + ATP/WTA main) may be too efficient for a large edge;
the bigger edges sit in the lower-tier tennis we exclude on integrity grounds.
**So this is a genuine, falsifiable PAPER test of whether the clean sharp-anchored
edge clears costs.** If the forward-test CLV is flat, the honest read is "the
clean subset is efficient; the Reddit user's edge needed the toxic volume we won't
take" — and we stop. If positive, scale carefully. Either way the discipline holds.

## Next (after paper data accrues)
1. Read the forward-test CLV + the `sports_fair_odds` premise-validation (is our
   fair value predictive of settlement?). 2. Verify the 6 WNBA codes. 3. Tune
   EDGE_FLOOR / quote price. 4. Re-evaluate league scope vs the credit budget.
   Do NOT add ITF/Challenger (integrity) or chase volume before the edge is proven.
