# FLB universe recalibration + scanning audit (2026-06-13, audit-77)

Operator asked: recalibrate/improve the allowlist (research-grounded — which
sports are supported? why only some KXTRUMP?), investigate market scanning
(WNBA traded ≫ MLB despite more MLB games), and "don't miss any markets with
real FLB edge," with an eye to CAPITAL SCALING and a future market-making move.

## 1. Trade correctness + order lifecycle — CLEAN
- All live trading is `flb_residual` (Kalshi) + one operator `manual_flatten`.
- Convention correct (buy-favorite via `yes sell` on underdog leg / `yes buy` on
  favorite leg). 0 zombie orders, 0 duplicate trade_ids, reconcile drift 0.
- Denylisted-series fills in the DB all PREDATE their denylist dates (residue).

## 2. WNBA ≫ MLB — ROOT-CAUSED: structural, not a scanning bug
Hypotheses tested and the evidence:
- Scanner probes MLB fully (every allowlisted series by `series_ticker`, 10-min
  refresh). MLB is NOT under-scanned (38 tickers in market_mids; probe adds it).
- MLB emits ZERO signals/orders → rejected at the STRATEGY gate, not the scanner.
- NOT edge (calibrator gives MLB-at-0.93 a positive edge_lo +0.0047 > floor),
  NOT spread (1¢ median), NOT the 12h sports floor (all MLB TTR 70–125h).
- TRUE cause = two structural facts:
  1. **MLB favorites sit at 0.93 median vs WNBA 0.78–0.82.** WNBA is the
     Bürgi/FLB sweet spot (fattest residual); MLB near the 0.97 ceiling (thin
     residual; the calibrated edge is real but tiny). So FLB *correctly* quotes
     WNBA more — the research working as intended.
  2. **Far-dated MLB games have empty REST books** (`yes_bid/ask = None`) so
     they're not watchlist-eligible until ~game-time; WNBA games are liquid 2
     weeks out (358h). MLB's tradeable window is compressed; WNBA's is huge.
- VERDICT: leave it. FLB preferring WNBA's sweet spot over MLB's thin-edge
  extreme favorites is the research working. (Operator agreed "structural is good.")

## 3. Filtering metrics — reviewed, KEEP ALL
- `$20/24h` vol floor: culls dead far-dated books a maker can't fill anyway.
  Lowering it admits non-fillable markets + weakens an adverse-selection defense.
- `5¢` spread cap: not binding on the good markets (sports favorites 1¢ spread).
- `30-day` TTR cap: capital-lockup guard (P5); the annualized-EV gate already
  optimizes lockup-vs-edge. A scale-up lever (relax for high-edge long-horizon
  politics, where Le's underconfidence is strongest) but UNCHANGED now.
- Favorite band [0.75,0.97]: core FLB band; the [0.55,0.75) underconfident
  politics extension lives in the paper `flb_underconfident` module.

## 4. Allowlist recalibration — research + a full structural scan

### Research grounding (papers + Le domain decomposition)
- FLB is a BINARY-market phenomenon (Bürgi). At the SPORT level the only
  research-grounded filter is STRUCTURE: clean 2-leg head-to-head, no draw/tie,
  no multi-outcome field. The per-SPORT empirics (MLB-good, boxing-33%) are
  small-n project data, NOT research.
- Le domain decomposition: **Politics strongly UNDERCONFIDENT (δ=+0.151, buy
  favorite — the strongest FLB domain). Sports near-calibrated short-horizon
  (b≈1.0 at 0–48h; thin edge; underconfident only >1 month). Weather +
  Entertainment OVERCONFIDENT (FLB INVERTS — never trade).** Crypto/finance
  neutral.
- Mention/politics adverse-selection is real (Mitts-Ofir $143M insider flow) —
  the domain-level research does NOT model it; the project's own mention data
  shows it (see §5).

### Comprehensive structural scan (`pmq flb-discover`, NEW)
Scanned 12,000 open Kalshi markets, classified every event by leg structure
(single_binary / complementary_binary / multi_outcome / independent_binaries /
ladder), cross-referenced the allowlist. Findings:
- **The clean-binary in-band universe is essentially fully covered.** The only
  non-allowlisted clean-binary IN-BAND series are all correctly out-of-scope:
  esports (KXCOD/LOL/CS2/R6 — integrity+variance), in-play set/OT/extra-innings
  PROPS, golf field/top-N, entertainment (Le opposite-bias), and the toxic
  saying/mention class.
- **No clean-binary POLITICS-EVENT series are being missed** — they're EPISODIC
  (list briefly around news, 0 open most days); the proven ones are allowlisted.
- Sports SISTERS surfaced (KXKBOGAME, KXNPBGAME baseball; KXAFLGAME; KXRUGBY*;
  basketball leagues) — see §6: ALL carry unverifiable DRAW-RISK or integrity
  risk, so none can be auto-added.

### "Why only some KXTRUMP?"
Most unlisted KXTRUMP are MULTI-OUTCOME ladders/fields (KXTRUMPENDORSEMENTS,
KXTRUMPPARDONS, KXTRUMPAPPROVALBELOW, KXTRUMPMEET) — correctly excluded; they'd
re-open the leak. The clean-binary politics-EVENT ones (KXTRUMPRESIGN/IRAN/…)
are episodic + unproven + informed-flow-risky. The proven politics set is
ALREADY allowlisted and performing (+$9.78 KXTRUMPMENTIONB, +$4.99 HEARING,
+$3.12 LASTWORD, +$2.65 KENNEDYNAME, +$1.93 VOTEHUB, +$1.64 TIME, +$1.25 APOLOGY).

## 5. KXPERSONMENTION EXCLUDED (consistency + data)
KXPERSONMENTION was the ONLY negative effectively-traded series (−$4.80,
−$0.076/ct, 4 markets) and is the same structural class ("person says word X")
as the already-excluded KXTRUMPMENTION (−$0.075/ct). Denylisted via
`EXCLUDED_SERIES_PREFIXES` for consistency. Empirical-within-class curation:
exclude the proven-NEGATIVE saying-class series (KXTRUMPMENTION, KXPERSONMENTION),
keep the proven-POSITIVE ones (KXTRUMPMENTIONB, HEARING, LASTWORD). Effect:
allowed-universe CLV rose +$0.1254 → **+$0.1431/ct** (`pmq readiness`).

## 6. Why NO immediate sports additions (the draw-risk trap)
`flb-discover` surfaced foreign-league GAME candidates (KBO/NPB baseball, AFL,
rugby Top-14, basketball leagues). They show as 2-leg `complementary_binary` in
the live snapshot — BUT **snapshot leg-count cannot detect draw-risk**:
- KXISLGAME (a KNOWN 3-way soccer, home/away/TIE, removed audit-61) ALSO shows
  as 2-leg right now because its TIE leg isn't open. Proof the heuristic
  under-detects ties.
- KBO/NPB baseball can END IN A TIE (12-inning rule). AFL + rugby can draw.
  Any TIE leg = the exact soccer-3-way leak the allowlist exists to close.
→ None safely addable from a snapshot. Each needs manual SETTLEMENT-RULE review
(does the league draw? how does a draw settle?) — exactly what `pmq flb-discover`
flags for operator review. This conclusively VALIDATES safe-by-default.

## 7. CAPACITY / SCALING — the load-bearing conclusion
**FLB's edge universe is STRUCTURALLY SMALL** (~tens of concurrent in-band
markets, mostly thin-edge sports + a few politics) and cannot be widened
materially by editing the allowlist — Kalshi simply doesn't list more clean
binaries. Evidence the politics CATEGORY breadth binds FIRST: live order log
shows single politics events saturating their per-EVENT cap (KXTRUMPKENNEDYNAME
153 rejected_cap, KXTRUMPMENTIONB 87) while sports spread across more events.

Therefore, **the lucrative-at-scale capacity lever is NOT allowlist expansion.**
Ranked roadmap for capital scaling:
1. **MARKET MAKING (Module 0 lip_mm)** — the operator's own stated intent. LIP
   rebate income (P4) + maker spread scale with capital and provide the VOLUME
   to deploy across category/total caps that directional FLB cannot. Currently
   disabled (earned $0 LIP rebate at small bankroll — LIP needs scale). This is
   the genuine capacity play; re-evaluate at the bankroll where LIP qualifies.
2. **Le underconfident politics band [0.55,0.75)** — `flb_underconfident` (paper);
   Le's largest politics edge is here, non-overlapping with live FLB [0.75,0.97].
   Validate to ≥30 settled + positive CLV, then promote (more politics breadth).
3. **Relax the 30-day TTR cap for high-edge long-horizon politics** — Le's
   underconfidence is strongest at long horizon; gate strictly by the
   annualized-EV floor so lockup is paid for. Capital-gated.
4. **`pmq flb-discover` operator review** — re-run periodically; add each
   verified draw-free / clean-integrity candidate (KBO/NPB after tie-rule check,
   etc.). Incremental breadth without flipping to permissive-by-default.

DO NOT ship a live structural auto-classifier: structure rejects the
multi-outcome leak but CANNOT detect informed adverse selection (match-fixing
tiers + toxic mention are structurally identical to clean) NOR draw-risk
reliably (the KXISLGAME snapshot proves it). Safe-by-default + the discovery
tool is the right architecture.

## 8. CONSISTENT CLASS-LEVEL EDGE FRAMEWORK (operator follow-up)

Operator: "I want consistency at the CLASS level on whether there's FLB edge —
if a class has research-backed OR true (maybe speculative) edge, don't miss it.
Sports is profitable here but isn't paper-backed (right?)." Correct — sports is
EMPIRICAL, not Bürgi/Le (Le finds short-horizon sports near-calibrated). Codified
a single 4-gate rule (see `flb_config.py` "CONSISTENT CLASS-LEVEL FLB-EDGE
FRAMEWORK"). A class is INCLUDED iff it passes ALL of:
- GATE 1 STRUCTURE — clean binary (1-leg or 2-leg complementary). Fails: ALL
  finance/economics/crypto (threshold ladders), fields/3-way, in-play/props.
- GATE 2 DOMAIN — not Le-overconfident. Fails: weather, entertainment/culture.
- GATE 3 TOXICITY — no strong informed-flow thesis even if small-sample +.
  Fails: match-fixing tennis tiers, combat, generic open-window utterance mentions.
- GATE 4 EDGE EXISTS — research (politics events, Le δ=+0.151) OR empirical
  (clean sports H2H; scheduled-event mentions) OR (speculative analogy →
  PAPER-TEST first, e.g. tech/world deadline events — NOT live on speculation).

**This resolves KXPERSONMENTION consistently:** the decision unit is the CLASS.
The generic open-window utterance-mention class ("person says arbitrary word
today") has NO edge — combined KXTRUMPMENTION (n=24) + KXPERSONMENTION (n=7) =
−$10.85 / 144 ct / −$0.0753/ct, BOTH members negative — + the Mitts-Ofir
informed-flow thesis. So exclude the whole class (both). KEPT excluded. The
positive mention series are a DIFFERENT class (SCHEDULED-event: hearing/show/the
MENTIONB variant — bounded speakers+topic, +$0.17–0.24/ct), included on empirical
edge. Not cherry-picking: open-window-arbitrary vs scheduled-bounded is a real
informed-flow distinction.

**Empirical answer to "is it really ~12 markets / what about finance/tech/etc.":**
A by-category scan of all 12k open markets found the clean-binary IN-BAND universe
= 70 events / 119 markets, of which **Sports 69 + Entertainment 1, and ZERO in
Politics(now)/Economics/Financials/Tech/Crypto**. Finance/econ/tech are
structurally threshold LADDERS (GATE 1 fail) — empirically zero clean binaries —
AND Le-neutral; culture is GATE-2 inverted; elections=politics ARE allowlisted
(episodic, 0 in-band at the snapshot). Concurrent TRADEABLE = ~8 allowlisted
events (~16–23 markets), matching the live watchlist log; ~50–100 distinct
markets flow per week. The small universe is REAL and consistent across the whole
exchange — which is why MARKET MAKING (not allowlist expansion) is the scale lever.

## 9. CORRECTION (audit-78): the universe is NOT ~12 — the 12k scan was truncated

Operator pushed back ("I almost don't believe only ~12 markets have edge; what
about finance/tech/economics/culture/elections; don't miss any"). They were
RIGHT and audit-77's scan was WRONG: it capped at 12,000 markets, but **Kalshi
has ~64,708 open markets** (the cap truncated 80% of the exchange — exactly the
low-volume tail Bürgi says has the HIGHEST residual). Full re-scan (324 pages):

- **7,869 events; 600 clean-binary series.** By category (clean-binary series):
  Elections 281, Politics 107, Sports ~109, Entertainment 51, Companies 17,
  Financials 12, Economics 8, Science&Tech 4, Mentions, etc.
- **The big miss = Elections.** 281 clean-binary Elections series, only
  KXHOUSERACE allowlisted. The rest are the D-vs-R GENERAL-ELECTION winners
  (SENATE 63, GOVPARTY 44, KXATTYGEN 28, KXSTATELEG 22, HOUSExx ~60, CONTROLH/S,
  KXPRESPARTY, KXPAHOUSE) — the SAME class as KXHOUSERACE, **Le's STRONGEST FLB
  domain**. ADDED to the allowlist (audit-78), verified 2-leg + band-self-
  protected (rare 3-way handled like KXHOUSERACE); PRIMARIES excluded (multi-
  candidate fields ≤24 legs); KXSECSTATE/KXLTGOV bare prefixes rejected
  (collide with VISIT/nomination fields).

- **WHY they weren't trading isn't the allowlist — it's the 30-DAY TTR CAP.**
  Every election/politics/companies/econ clean-binary is LONG-horizon (TTR
  201–963 days). The 30-day MAX_TTR cap (P5 capital-lockup) filters them until
  ~30d pre-resolution. So the FLB edge-universe is BIFURCATED:
    - SHORT-horizon (<30d): SMALL (~8–23 concurrent), sports-dominated — what
      we trade now. (My audit-77 "~12-23" was THIS set, mislabeled as the whole.)
    - LONG-horizon (>30d): LARGE (hundreds of elections/politics) — gated by TTR.
  Adding the election class sets up the pipeline: each race becomes tradeable in
  its final ~30 days (where the annualized-EV gate also clears — short remaining
  lockup). The 30-day cap stays (locking capital for years is P5-bad; Le's
  long-horizon underconfidence doesn't beat the annualized-EV floor at 500d).

- **Companies / Economics / Science&Tech / Finance single-binary EVENTS**
  (KXFEDMEET, KXRATECUT, KXTESLACAR, KXACQANNOUNCE*, KXDEFAULT): clean binaries,
  but Le says these domains are **NEUTRAL (no FLB edge)** + they carry M&A/Fed
  informed-flow risk + they're TTR-blocked. Per the framework these are
  SPECULATIVE-analogy → **paper-test first, NOT live**. Not added. (Honest: the
  edge here is unproven and research-neutral, unlike elections which are
  research-BACKED.) Finance/Economics THRESHOLD markets remain GATE-1 ladders.
- **Culture/Entertainment** (51 clean binaries): Le OVERCONFIDENT → still excluded.

CORRECTED scaling picture: the lucrative levers are now (1) the ELECTION
pipeline (added — activates each cycle), (2) MARKET MAKING (capacity), (3) the
underconfident politics band (paper), (4) possibly a TTR-cap relaxation for
high-edge long-horizon politics (gated by annualized-EV; capital-gated). The
`pmq flb-discover` cap was raised so it no longer truncates.

## 10. AUTONOMOUS DEEP AUDIT (audit-79) — 4 parallel investigations

Operator: "think autonomously, don't miss any edge market, verify the allowlist
changes are sound, rethink + enforce the thesis, make speculative paper-tests
actually work, optimize scanning." Ran 4 read-only agents. Findings + disposition:

### A. Exhaustive edge sweep (full 63.5k universe) — confirms no missed CLASS
2,690 series / 381 missing clean-binary. Every missed in-FLB-domain series is
correctly out-of-scope (esports/in-play-props/golf-field/entertainment/utterance-
mentions) OR draw-risk foreign leagues needing settlement-rule review (KBO/NPB
baseball ties, AFL/rugby draws, KXISLGAME 3-way soccer — snapshot CANNOT prove
draw-free) OR speculative (Companies/Econ/Tech/World events → paper-test). The
ONE near-term clean sports candidate: KXWT20MATCH / KXODIMATCH (women's/ODI
cricket, sisters of KXT20MATCH) — verify super-over/no-draw then INCLUDE. No
missed edge CLASS; the curated allowlist is structurally complete.

### B. Allowlist soundness — SOUND today, but NO structural backstop
Every audit-78 prefix matches only Elections 2-way or band-protected 3-way races
(no field collisions in the current universe). BUT FLB enforces structure ONLY by
prefix-curation + price-band — there is NO leg-count guard. A future broad-prefix
collision with a multi-candidate FIELD whose frontrunner is >0.75 WOULD leak (the
band protects 2-way races, NOT field-frontrunners — the golf-outright loss class).
→ A ≤N-leg structural guard is the durable fix BUT is nuanced: a strict ≤2 would
reject the band-protected D/R/Independent 3-way races we WANT (KXHOUSERACE). Needs
a careful design (≤3, or "favorite + ≤2 others summing small"). DEFERRED to a
focused session (see plan) — not rushed on the proven FLB path.

### C. Paper-test pipeline — one real GAP, now FIXED (the keystone)
- flb_underconfident (paper): HEALTHY/accruing (168 fills, 122 settled) but a
  CONFIRMED NEGATIVE — CLV −$0.1201/ct on its mention-heavy universe. The pipeline
  works; the strategy fails its test (the Le-underconfident-band-on-mentions thesis
  is empirically falsified on the available short-horizon politics). DO NOT promote;
  candidate to disable to stop wasting sim cycles (harmless either way).
- Shadow forward-test: ALIVE (price_history 493k mkts/24h, 71k shadow_signals) but
  was SETTLEMENT-STARVED → inert for discovery (only 119 settled, all already-
  traded). **ROOT CAUSE + FIX (audit-79, SHIPPED):** the settlements orphan filter
  (`settlements.py`) + `prune_orphan_resolutions` (`db.py`) only kept resolutions
  for traded tickers, dropping every settlement for the 493k OBSERVED-but-not-traded
  markets. Relaxed BOTH (symmetric) to also accept tickers in `shadow_signals`
  (PK-indexed lookup). Now the broad shadow universe SETTLES → the shadow forward-
  test becomes a working discovery tool. +2 regression tests.
- Speculative event classes (Companies/Econ/Tech): the orphan-filter fix lets them
  settle ONCE OBSERVED, but they're still mostly UNobserved (sweep truncates the
  tail). Remaining half = a speculative-series observe-probe (plan item P2).

### D. Universe scanning — CRITICAL latent bug + sweep truncation
- **The audit-78 election prefixes are UNDISCOVERABLE** (the bug I introduced):
  Kalshi `series_ticker` is EXACT-match, and the runner probes
  `get_markets(series_ticker=PREFIX)` per allowlist entry — so prefix-families
  (SENATE/HOUSE/GOVPARTY/KXATTYGEN) return 0 and are never subscribed. The gate
  admits them (startswith) but discovery never surfaces them. Latent (>470 days
  until any election is within the 30d TTR window) but pre-loaded to fail. The
  runner.py:786-795 "discovery is complete" comment is FALSE for prefix-families.
- universe_sweep `DEFAULT_MAX_PAGES=60` (12k) truncates ~81% of the 63.5k universe
  (the low-volume tail) for the shadow test. Intentional (DB cost) but undermined
  by the prefix-bug for the families.

### PRIORITIZED PLAN (the deferred, multi-part live-path fixes — do in a focused
### "audit-80 election-pipeline + structure-guard" session; none are urgent):
- **P0 Discovery enumeration:** split the allowlist into EXACT-series vs
  PREFIX-FAMILIES; for families, enumerate real child series via `GET /series`
  (cached) and probe each by exact series_ticker. Add a startup/CI assertion that
  every allowlist entry is reachable by discovery (would have caught audit-78).
  Correct the runner.py:786-795 comment.
- **P0 ≤N-leg structural guard:** add an `event_leg_count_fn` money-gate backstop
  (runner builds event→legcount from flb_candidates; fail-OPEN on incomplete data;
  carve out the band-protected 3-way race like KXHOUSERACE). Enforces thesis GATE 1
  structurally instead of by curation; makes ALL prefixes (incl. KX-form elections)
  safe. THEN add KX-form election variants (KXSENATE/KXHOUSE/KXGOVPARTY).
- **P1 speculative observe-probe:** add a small speculative-series list
  (KXFEDMEET/KXCPI/KXACQ/KXTESLA…) to the universe sweep (probe by series_ticker)
  so they enter price_history → shadow_signals → (now) settle → CLV. Completes the
  speculative paper-test path.
- **P2 election-aware sweep cap:** keep DEFAULT_MAX_PAGES=60 routine, add a targeted
  family/allowlist prefix sweep so the markets that WILL trade ~30d out have price
  history. (Don't globally raise — DB cost is real.)
- **P3 (low):** KXWT20MATCH/KXODIMATCH after super-over/no-draw verification.

## 11. AUDIT-80 — the deferred plan, IMPLEMENTED + live-verified

All audit-79 §10 plan items built, tested (1126 green), FLB backtest byte-identical
(n=2644, hit 0.9761), readiness GO. Live-verified each against the real API.

- **P0b STRUCTURAL GATE-1 guard (the soundness fix):** FLB now refuses any event
  that is a multi-outcome PARTITION/FIELD — `partition_event_fn` (runner builds the
  set each watchlist from probed legs: ≥4 legs AND Σ yes-mids ≤1.3). Enforces the
  allowlist's "clean binary only" intent STRUCTURALLY, so a multi-candidate field
  can never leak even through a broad prefix. LIVE-VERIFIED: KXFLPRIMARY (14-leg
  field, Σ=1.02) → flagged/rejected; GOVPARTYCA/KXMLBGAME (2-leg) → allowed;
  KXPERSONMENTION (14 independent legs, Σ=4.22) → allowed (mention class preserved;
  Σ≫1 ≠ partition). Byte-identical for the current clean allowlist (no field
  currently leaks); purely adds forward protection. Wired into both flb_residual
  + flb_underconfident. Fail-OPEN on unknown events.
- **P0 DISCOVERY enumeration:** the FLB probe now expands each allowlist prefix to
  its REAL child series via GET /series (one cached call, ~10.8k series) and probes
  each by exact series_ticker (`runner._flb_discover_series`). Fixes the audit-78
  bug (Kalshi series_ticker is EXACT-match → prefix-families SENATE/HOUSE/GOVPARTY
  returned 0 → undiscoverable). Classify by MATCH-COUNT (≤1 = exact/fast-probe;
  >1 = family/throttled) — NOT "prefix in catalog" (SENATE is itself an empty
  catalog series, which broke the first attempt). LIVE-VERIFIED: SENATEMT/SENATEAZ/
  HOUSECA13/GOVPARTYCA/KXSENATEALD all discovered. ADAPTIVE BACKOFF: the ~381
  long-horizon election children re-probe every 6h while far-dated, tightening to
  1h once any is within 60d — bounds read cost for the >470-day-latent pipeline.
  Fail-OPEN to the raw prefixes if /series is down. Corrected the false
  runner.py:786 "discovery is complete" claim.
- **KX-FORM election variants ADDED** (KXSENATE/KXHOUSE/KXGOVPARTY/KXCONTROLH/
  KXCONTROLS) — collision-safe under the partition guard (KXGOVSHUTLENGTH verified
  NOT matched; KXGOVPARTY is specific). Allowlist 39→45.
- **P1 SPECULATIVE observe-probe:** `universe_sweep.sweep_speculative_series` probes
  25 speculative "paper-test first" series (KXFEDMEET/KXRATECUT/KXACQ*/KXTESLACAR/
  KXTRUMPRESIGN/KXUKRAINEEU/… all verified present in the catalog) by exact
  series_ticker → price_history, wired into the 30-min sweep loop. With the audit-79
  orphan-filter fix, these now: observed → shadow_signals → settle → CLV. Completes
  the speculative paper-test path (was NO-PATH).
- **P3 cricket:** KXWT20MATCH (women's T20, super-over → no draw, sister of
  KXT20MATCH) added. KXODIMATCH/KXCOUNTYCHAMP held (ODI rain-void / multi-day-draw
  nuance — verify first).
- **P2 sweep cap:** left DEFAULT_MAX_PAGES=60 (DB cost real); the family-discovery
  enumeration + speculative probe cover the tail markets that matter, so a global
  raise isn't needed.

## Changes shipped
- `flb_config.py`: KXPERSONMENTION → denylist; codified the design principle +
  completeness/scaling note in the allowlist header.
- `flb_residual.py`: `_is_flb_eligible` now also applies the denylist
  (defense-in-depth; deny-only, byte-identical backtest).
- `src/research/flb_universe_scan.py` + `pmq flb-discover`: READ-ONLY structural
  discovery tool (the safe substitute for a live classifier).
- Tests: +classifier taxonomy, +KXPERSONMENTION exclusion, +eligibility deny;
  fixed 5 incidental fixtures that used the (now-denylisted) KXTRUMPMENTION.
- Section J: FLB backtest byte-identical (n_markets=2644, hit 0.9785); 1121 green.
- OPERATOR: `pmq restart` to load (live runner is on pre-audit-77 code; the 2
  open KXPERSONMENTION positions settle normally — exclusion is forward-only).
