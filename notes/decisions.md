# Module promotion / suspension decisions

Append-only log. The user reviews the weekly report
(`reports/weekly/<week>.md`, generated Sunday 18:00 local by
`src/reports/weekly_report.py`) and records the call here.

Format: one section per decision, dated ISO-8601 (UTC). Reference the
weekly report or backtest JSON that motivated the decision.

---

## 2026-06-21 · FLB size lever REVERTED (SIZING_EDGE_Z 1.0 → 1.96)

Operator: "we keep losing money — pull the plug or change anything?"

Diagnosis (live DB, read-only):
- Last 7d realised **−$63.37**; lifetime live FLB realised crossed to
  **−$28.40** (was ~breakeven a week ago). W25 first negative weekly CLV
  (−$0.0507/ct) after 5 rising weeks (W20–W24). Recent down-days 65–67% hit.
- No bug / no leak / no kill-switch trip. Reconcile drift 0, killcheck 0/3,
  KXTRUMPMENTION-class leak closed (recent fills all clean allowlisted).
  Every loss bounded by the per-event cap. The machinery is sound.
- **Edge is still positive per-market but has HALVED.** Settled allowlisted
  favorite win-rate vs price-implied breakeven: +7.7pp all-time / +7.1pp
  last-4wk / **+2.9pp last-2wk**. CLV (+$68/90d) measures execution, not
  money — FLB holds favorites to settlement, the upset tail (~14% → 0)
  dominates dollar P&L (tiny wins, big losses).

Decision: **do NOT pull the plug; revert the audit-73 size lever.**
Audit-73 pulled `SIZING_EDGE_Z` to 1.0 (≈2× size) on the explicit
precondition n=108 / +$0.127/ct / 5 rising weeks. That precondition has
inverted, so Kelly discipline → size comes back down. `SIZING_EDGE_Z`
1.0 → 1.96 (entry gate was always 1.96σ → same emission set, ~half the
deployed size → ~half the variance; a week like this would be ~−$30 not
−$63). Backtest byte-identical (n_markets=2644, hit 0.9761); 99 FLB
regression tests green; audit-73 pin updated to 1.96.

Deliberately NOT changed (anti-overfitting on a 2-week sample): band
[0.75,0.97]; KXWT20MATCH (−$4.58/62 fills/92% win = upset variance, on
watch); Kelly fraction; entry gate.

Line in the sand: kill clock still 1/3. If W26 is ALSO negative with
sub-85% hit, the call shifts from "tune size" to "stand down" — a
+2.9pp, decaying, capacity-capped edge isn't worth the variance forever.

---

## 2026-06-14 · audit-83 · FLB sizes vs maker fill cost (DEPLOYED) + EV/profitability audit

Operator: is ann-EV the right edge×time metric? optimize ask/quote sizing-basis;
is FLB even mathematically profitable? any overfitting? other issues?
- **SHIPPED + DEPLOYED — Kelly sizes against quote_price (the maker fill cost),
  not fav_ask.** FLB posts a LIMIT at quote_price; a fill happens there exactly,
  so the ~1¢ maker spread-capture IS realised edge that the fav_ask basis dropped
  (audit-67-f7 / Lever-1 second half; gating met n≥100 clean +CLV). Numerically
  confirmed self-consistent: edge@quote + price@quote (old was edge@ask /
  price@quote, inconsistent). Entry gate UNCHANGED (1.96σ vs fav_ask). Backtest
  byte-identical (band-replay, no Kelly). Effect: ~2-3× per-market deployment
  toward the 5% per-event cap (the cap was designed to bind; old sizing
  under-deployed). Bounded by per-event cap + 10% daily kill switch. Operator
  confirmed correct → deployed. audit-73 sizing test fixture moved to a 0.80
  favorite (0.95 now clamps to cap at both z). 1127 tests green.
- **IS FLB PROFITABLE? Statistically YES, not mathematically certain.** Per-market
  bootstrap 95% CI [+$1.05, +$3.89] (excludes 0), t=3.63, 39/41 markets won.
  Caveats: heavy left tail (one ATP upset −$21.9), clean-universe figure partly
  in-sample (allowlist excluded losers; forward CLV is the honest test, holding
  5 rising weeks), n=41 markets solid-not-huge.
- **ANNUALIZED-EV verdict: reasonable, no change.** The 365 is just the
  annualization constant (monotonic → doesn't affect ranking); only the 5%
  threshold matters, and it's a coarse capital-velocity filter. Caveat: linear
  annualization assumes redeployment (slightly over-favors short trades for a
  throughput-constrained strategy). Edge+time both in the system (gate=edge_lo
  +ann-EV; sizing=Kelly+lifecycle/TTR mult).
- **CALIBRATOR is CONSERVATIVE** (under-predicts low-favorite WR: 80% pred vs 97%
  realised n=67) — opposite of the audit-81 fear. Safe (under-sizes); audit-83
  partially compensates. Don't crank up (realised 97% may be in-sample-inflated).
- **OVERFITTING REVIEW:** band-ceiling (n=21) WAS overfitting → retracted audit-82.
  KXPERSONMENTION borderline (standalone n=7 below bar; kept on class-level n=144ct
  + Mitts-Ofir thesis). Elections/discovery/guard/cricket = structural, not fitting.
- **BIG PICTURE:** FLB is a small (+$0.14/ct), statistically-real, heavy-tailed,
  possibly-decaying, throughput-constrained edge. Harvest-don't-scale; build
  market-making for real scale (standing project verdict).

## 2026-06-13 · audit-82 · Band analysis — CORRECTED an overfitting mistake; no band change

Operator challenged my audit-81 claim that "high favourites (0.90+) are net-
negative, lower the 0.97 ceiling" — said the research has FLB edge INCREASING
toward 0.97, contradicting me. They were RIGHT. Deep 4-source analysis:
- **Calibrator (the live gate):** edge_pt INCREASES 0.72→0.95 (+0.007→+0.015),
  slight decline at 0.97. (Matches the operator's recollection.)
- **Backtest (Becker real outcomes, n≈1828/band):** edge DECREASES with price
  (+14¢@0.75 → +2¢@0.97) but POSITIVE throughout; win rate rises 89%→99%.
- **Bürgi band table:** positive, ~flat, slight decline at the top.
- **Live realised (n=21 at 0.90-0.95):** 81% win, Wilson CI [60%, 92%] — the
  calibrator's 93% is barely outside; n=21 is NOISE, contradicted by the n=1828
  backtest + calibrator.
- **CONCLUSION:** my "high band negative" was OVERFITTING to n=21. All four
  sources AGREE the edge is POSITIVE across the whole 0.75-0.97 band; they
  disagree only on where it peaks → NO basis to trim either end. **Band stays
  [0.75, 0.97].** The 0.70-floor backtest gain (audit-81) is real but live-thin
  + adds variance → defer. Two WATCH items (act only at n≥100 with a CI that
  excludes the null): high-band CLV, low-floor trial.
- **SHIPPED `notes/strategy_tuning_discipline.md`** — anti-overfitting + bias
  checklist + the bar for changing a live-money parameter (thesis-first, Wilson
  CI excludes null, multi-source agreement weighted by sample size, Section J,
  one-variable, out-of-sample). Created specifically because of this mistake.
  No code/config change (config verified still 0.75/0.25).

## 2026-06-13 · audit-81 · Allowlist contradiction fixed + all-category coverage verified + sports framing corrected

Operator: KXPERSONMENTION is in both lists (fix + prevent); is sports really
research-backed?; reconsider finance/tech/econ/culture/politics binaries + spreads;
re-check ALL categories for missed chunks. Done; 1127 green, backtest byte-identical.
- **CONTRADICTION FIXED:** KXPERSONMENTION REMOVED from ALLOWED_SERIES_PREFIXES (+
  from UNDERCONFIDENT list) — it lives in EXCLUDED only now. Unlike KXTRUMPMENTION
  (kept allowed so the hyphenated `KXTRUMPMENTION-` denylist spares the positive
  sibling KXTRUMPMENTIONB), KXPERSONMENTION has no sibling → pure contradiction.
  New invariant test `test_no_allow_deny_contradiction` forbids any exact string
  in both lists (the KXTRUMPMENTION hyphen design is distinct strings → passes).
- **SPORTS framing CORRECTED:** sports is RESEARCH-backed, not "merely empirical" —
  the favourite-longshot bias was DISCOVERED in + is most-documented in sports/
  racing (classic FLB lit, Griffith 1949 on); Bürgi confirms binary-market scope.
  The Le caveat is only that SHORT-horizon Kalshi sports is near-calibrated (thin
  edge <48h), which our live profit bears out. Corrected the GATE-4 comment.
- **SPREADS/TOTALS** excluded by GATE-1 (structural), not arbitrarily: a spread is
  set ~50/50 → no heavy favourite to be under-priced → no FLB structure. Documented.
- **ALL 18 CATEGORIES SCANNED** (authoritative category from GET /series; no chunk
  missed). Clean-binary by category: Elections (210 allow / 87 miss — KX-form +
  field-residue), Sports (11 allow / 85 miss = foreign draw-risk leagues + props/
  spreads), **Politics 93 miss / 0 allow** (clean single-binary EVENTS — Le's
  strongest domain, but episodic + informed-flow + TTR-gated → paper-test), Finance
  25 / Econ 9 / Tech 4 / Companies 5 miss (Le-NEUTRAL/uncovered → paper-test),
  Entertainment 48 miss (Le-INVERTED → correctly excluded — adding = −EV).
- **PAPER-TEST broadened (consistency):** SPECULATIVE_OBSERVE_SERIES 25→~55 to
  comprehensively cover the speculative clean-binary classes (politics-events,
  finance, econ, tech, companies) so the framework's "paper-test first" verdict is
  actually exercised, not just asserted. Fields (maxlegs>2) omitted.
- **Verdict: no category missed; the framework is consistent + research-grounded** —
  research-edge (politics/sports) → live (proven) or paper (unproven); Le-neutral
  (finance/econ/tech) → paper-test; Le-inverted (culture/weather) → exclude.
- **MARKET SCANNING OPTIMIZED (live-verified safe):** the per-series discovery probe
  is now the AUTHORITATIVE tail coverage — (1) the exact-series probe PAGINATES (3
  pages) so a large series (KXHOUSERACE near an election) isn't truncated at 200;
  (2) the legacy generic open-market scan reduced 20→10 pages (it was redundant for
  the Bürgi low-volume tail, which the per-series probe now covers whole) — kept as a
  high-volume backstop against a catalog-enumeration gap. **Live dry-run proved the
  full discovery (exact+family) covers 100% of the tradeable allowlisted universe
  (in-band, clean-binary, <30d): 31/31, 0 missed.** Updated the
  test_flb_pagination test to pin the NEW invariant (per-series authoritative +
  paginated + backstop) instead of the old "generic scan ≥20 pages". The broad
  KX-prefixes do over-match a few margin ladders (KXHOUSEPOPVOTEMARGIN /
  KXSENATEDEMLEAD) — harmless: the partition guard blocks them (multi-outcome).

## 2026-06-13 · audit-80 · Implemented the deferred plan (discovery + structural guard + speculative paper-test)

Operator: implement the audit-79 deferred plan, make the allowlist + everything
correct/sound, build it right. All shipped, tested (1126 green), FLB backtest
byte-identical (n=2644, hit 0.9761), readiness GO, each live-verified. Full record:
`notes/flb_universe_recalibration_2026-06-13.md` §11.
- **STRUCTURAL GATE-1 guard** (`partition_event_fn`): FLB refuses multi-outcome
  PARTITION/FIELD events (≥4 legs, Σ yes-mids ≤1.3) — enforces "clean binary only"
  structurally so a field can't leak through a broad prefix. Live-verified:
  KXFLPRIMARY (14-leg field) flagged; 2-leg races/games + 14-leg mention events
  (Σ≫1) correctly NOT flagged. Byte-identical for the current allowlist.
- **DISCOVERY enumeration**: FLB probe expands prefixes to real child series via
  GET /series (cached) — fixes the audit-78 exact-match bug that made
  SENATE/HOUSE/GOVPARTY undiscoverable. Classify by match-count; adaptive 6h/1h
  backoff for the long-horizon election families. Live-verified races discovered.
- **KX-form election variants** added (allowlist 39→45), collision-safe under the
  guard. **Cricket** KXWT20MATCH added (no-draw sister of KXT20MATCH).
- **SPECULATIVE paper-test path completed**: `sweep_speculative_series` observes 25
  speculative series → price_history; with the audit-79 orphan-filter fix they now
  settle → shadow CLV. The "paper-test first" framework path now actually works.
- Still TTR-gated: elections >470d out won't trade until ~30d pre-election; the
  pipeline is now built + discoverable + structurally-safe, awaiting the calendar.

## 2026-06-13 · audit-79 · Autonomous deep audit (4 agents): paper-test fix shipped + bugs found in audit-78

Operator: think autonomously, don't miss edge, verify allowlist soundness, rethink+
enforce thesis, make speculative paper-tests work, optimize scanning. 4 read-only
agents. Full record: `notes/flb_universe_recalibration_2026-06-13.md` §10.
- **SHIPPED — shadow forward-test unlock (the keystone, well-scoped):** the
  settlements orphan filter (`settlements.py`) + `prune_orphan_resolutions`
  (`db.py`) only kept resolutions for TRADED tickers, so the shadow forward-test
  (493k observed markets, 71k shadow_signals) was settlement-STARVED (only 119
  settled, all already-traded) → inert for discovery. Relaxed BOTH symmetrically
  to also accept `shadow_signals` tickers (PK-indexed). Now the broad observed
  universe settles → shadow CLV works as a discovery tool. +2 tests; 1125 green.
- **FOUND but DEFERRED (multi-part, live-path, NOT urgent — audit-78 elections are
  >470 days from trading):**
  - The audit-78 election prefixes are UNDISCOVERABLE: Kalshi `series_ticker` is
    EXACT-match but SENATE/HOUSE/GOVPARTY are prefix-families → the runner probe
    returns 0 → never subscribed. Gate is correct (startswith), discovery isn't.
    Also a KX-form gap (KXSENATEALD not matched). Config comment made HONEST about
    both; full fix = GET /series enumeration, planned for audit-80.
  - FLB has NO structural backstop — only prefix-curation + band. A future broad-
    prefix FIELD collision (frontrunner >0.75) would leak (band protects 2-way, not
    fields). A ≤N-leg guard is the fix but is nuanced (must keep KXHOUSERACE 3-way
    D/R/Independent) → careful design in audit-80.
  - Speculative classes (Co/Econ/Tech): now SETTLE once observed, but still need an
    observe-probe (sweep truncates the tail) → audit-80 P1.
- **Thesis re-confirmed:** the 4-gate framework holds; sweep found no missed edge
  CLASS. flb_underconfident is a CONFIRMED paper negative (CLV −$0.12/ct, mention-
  heavy) — the paper test working; do not promote.

## 2026-06-13 · audit-78 · CORRECTION: universe is NOT ~12 — Elections class added

Operator pushed back on audit-77's "~12 markets / finance-tech-econ have no
binaries" — and was RIGHT. audit-77's scan capped at 12,000 markets but **Kalshi
has ~64,708 open** (cap truncated 80%, incl. the low-vol tail Bürgi says has the
highest residual). Full re-scan (324 pages, 7,869 events, 600 clean-binary
series):
- **Elections: 281 clean-binary series, only KXHOUSERACE was allowlisted.** ADDED
  the D-vs-R general-election class (SENATE, HOUSE, GOVPARTY, CONTROLH/S,
  KXATTYGEN, KXSTATELEG, KXPRESPARTY, KXPAHOUSE) — same class as KXHOUSERACE,
  Le's STRONGEST domain, verified 2-leg + band-self-protected (rare 3-way like
  KXHOUSERACE). PRIMARIES excluded (multi-candidate fields ≤24 legs);
  KXSECSTATE/KXLTGOV rejected (collide w/ VISIT/nomination fields).
- **The real blocker was the 30-DAY TTR CAP, not the allowlist.** All
  election/politics/companies/econ clean-binaries are LONG-horizon (TTR
  201-963d) → filtered by P5 capital-lockup until ~30d pre-resolution. The
  edge-universe is BIFURCATED: short-horizon SMALL (~8-23 concurrent, sports —
  audit-77's "~12" was THIS, mislabeled) + long-horizon LARGE (hundreds of
  elections, TTR-gated). Adding elections sets up the per-cycle pipeline.
- **Companies/Economics/Science&Tech/Finance single-binary EVENTS** (KXFEDMEET,
  KXRATECUT, KXTESLACAR, KXACQANNOUNCE, KXDEFAULT): clean binaries BUT Le-NEUTRAL
  domain (no research edge) + informed-flow + TTR-blocked → SPECULATIVE →
  paper-test first, NOT added live (framework-consistent). Culture/entertainment
  still excluded (Le inverted).
- `pmq flb-discover` page cap raised 60→400 (no longer truncates). FLB backtest
  byte-identical (n=2644, hit 0.9761); 1123 tests green. Full record:
  `notes/flb_universe_recalibration_2026-06-13.md` §9.

## 2026-06-13 · audit-77 · FLB universe recalibration + scanning audit + discovery tool

Operator asked to recalibrate/improve the allowlist (research-grounded) and the
market scanning, "don't miss any markets with real FLB edge," with capital
SCALING + a future market-making move in mind. Full analysis:
`notes/flb_universe_recalibration_2026-06-13.md`. Decisions:

- **WNBA ≫ MLB is STRUCTURAL, not a scanning bug.** MLB is fully scanned (probed
  every refresh) but its favorites sit at 0.93 (thin Bürgi residual) vs WNBA's
  0.78–0.82 (the FLB sweet spot), and far-dated MLB games have empty REST books.
  FLB correctly prefers WNBA. No change. Filtering metrics ($20 vol floor, 5¢
  spread, 30d TTR) all reviewed → KEEP (operator agreed "structural is good").
- **KXPERSONMENTION EXCLUDED** (denylist) for consistency with its structural
  twin KXTRUMPMENTION — both the toxic "person says word X" saying-class, both
  ~−$0.076/ct. Empirical-within-class curation (exclude proven-negative saying
  series, keep proven-positive KXTRUMPMENTIONB/HEARING/LASTWORD). Overrides the
  audit-73/76 "keep on watch to ~12–15 markets" call: the structural+sign match
  with the already-excluded sibling is decisive. Allowed-universe CLV
  +$0.1254 → **+$0.1431/ct** after exclusion (`pmq readiness`).
- **NO allowlist ADDITIONS.** A full 12k-market structural scan (new
  `pmq flb-discover`) confirmed the clean-binary universe is essentially fully
  covered: every missed in-band clean-binary series is correctly out-of-scope
  (esports/in-play-props/golf-field/entertainment/saying-mention), and no
  clean-binary politics-EVENT series is missed (they're episodic + already
  allowlisted). Foreign-league GAME candidates (KBO/NPB baseball, AFL, rugby)
  surfaced but ALL carry unverifiable DRAW-RISK — KXISLGAME (known 3-way soccer,
  removed audit-61) ALSO shows as 2-leg in the snapshot, proving leg-count can't
  detect a TIE leg. None safely addable without manual settlement-rule review.
- **CAPACITY/SCALING (load-bearing):** FLB's edge universe is STRUCTURALLY SMALL
  and can't be widened by editing the allowlist (Kalshi doesn't list more clean
  binaries). The lucrative-at-scale lever is **MARKET MAKING (lip_mm)** + the
  underconfident politics band (paper) + (capital-gated) relaxing the 30d TTR
  cap — NOT allowlist expansion. Roadmap in the note.
- **Shipped:** `pmq flb-discover` (read-only discovery tool, the SAFE substitute
  for a live auto-classifier — which we deliberately do NOT build, since
  structure can't detect informed-flow or draw-risk); `_is_flb_eligible` now
  applies the denylist (defense-in-depth); design principle codified in
  flb_config. FLB backtest byte-identical (n=2644, hit 0.9785); 1121 tests green.
  OPERATOR: `pmq restart` to load (exclusion is forward-only; open
  KXPERSONMENTION positions settle normally).
- **Follow-up (operator wants CLASS-level consistency):** codified a single
  4-gate FLB-edge framework in `flb_config.py` (STRUCTURE → DOMAIN → TOXICITY →
  EDGE-exists[research|empirical|speculative]). Confirms the consistency:
  KXPERSONMENTION stays excluded as a member of the no-edge "open-window
  utterance-mention" CLASS (combined w/ KXTRUMPMENTION = −$0.075/ct over n=144ct,
  both negative + Mitts-Ofir informed-flow); scheduled-event mentions
  (HEARING/LASTWORD/MENTIONB) are a DIFFERENT class, kept on empirical edge.
  Sports is included on EMPIRICAL profit (Le finds short-horizon sports
  near-calibrated — NOT paper-backed), consistent with "true/speculative edge."
- **Ordering re-verified flawless:** 4 resting maker orders reconcile EXACTLY
  with Kalshi `/portfolio/orders` (all koids match, 0 zombies, 0 orphans);
  hours-old resting is correct post-only GTC maker behaviour, not stuck.
- **Universe re-measured across ALL categories (12k-market by-category scan):**
  clean-binary in-band = 70 events / 119 markets = Sports 69 + Entertainment 1;
  ZERO in Politics(now)/Economics/Financials/Tech/Crypto. Finance/econ/tech are
  structural threshold LADDERS (no binary favourite) + Le-neutral; culture is
  Le-inverted; elections=politics already covered (episodic). Concurrent
  tradeable ≈ 8 events (~16–23 markets). Confirms FLB capacity is structurally
  small → market-making is the scale lever, not allowlist expansion.

## 2026-06-13 · audit-76 · Edge-by-divider analysis → NO tuning changes (anti-overfitting); >30d not opened

Operator asked: based on per-series / category / hold-time edges, should we
adjust FLB — without overfitting? **Decision: NO changes.** The data does not
robustly support any adjustment, and tuning on it would be overfitting.

- **Per-series (by MARKETS, not contracts):** only KXATPMATCH (15 mkts, +$0.085
  CLV/ct, 86%) and KXWNBAGAME (8 mkts, +$0.176, 100%) have meaningful samples —
  both positive. Every other series is ≤3 settled markets (the +$0.20–0.36 /
  100%-win figures are small-sample luck, indistinguishable from variance). Acting
  on them = textbook overfitting.
- **KXPERSONMENTION −$0.157/ct (only negative):** 3 settled markets, 2 won / 1 lost
  — the loss is ONE favorite-upset (WEAT-26JUN09, settled 'yes'). Variance, not
  toxicity. KEEP on watch; re-judge past ~12–15 markets (standing rule). Excluding
  on n=3/one-upset would be overfitting to a tail event.
- **Category (realised):** sports +$0.037 (n=161), other ~$0 (n=62), politics
  −$0.024 (n=64, 89% win = win-small/lose-big upset profile), macro −$0.177 (n=8,
  too small). The mild politics/other negatives are upset-driven on high win
  rates; not actionable (and politics is Le's strongest domain + the mention
  markets are CLV-positive). No change.
- **Hold-time (realised):** 1-3d +$0.168 (n=80, carries the profit) vs 3-7d
  −$0.183 (n=30, 75% win) and 7-30d −$0.074 (n=38). Striking, BUT: the 3-7d 75%
  win vs the ~85% baseline is within binomial noise at n=30 (~3-market diff), and
  a TTR-weighting change would contradict the research prior (Della Vedova: long-
  TTR is the FLB sweet spot; the lifecycle_multiplier already biases that way).
  FLAG for monitoring; do NOT tune on a moderate, prior-contradicting sample.
- **CLV (per-series, positive) vs realised (category/hold-time, mixed)** at this n
  means the FORWARD edge is real but realization is noisy → the right response is
  keep proving (n=108 → more), not tune. Consistent with audit-73b one-variable.

**>30d hold-time NOT opened** (and the bucket is hidden on the dashboard): longer
TTR has more Bürgi residual edge but lower annualised ROIC (30–90d capital lockup
throttles a throughput-constrained book), it's UNPROVEN for FLB (0 settled >30d),
and extending the live entry gate violates one-variable-at-a-time while n=108 is
still proving. Revisit only with a deliberate, gated test.

Dashboard: removed the duplicate per-series table + the per-module sparklines
(operator); added by-category + by-hold-time edge tables; opened the detail
sections.

---

## 2026-06-13 · audit-76 · Funding added; capital now opportunity-bound (don't add more); tax/legal documented

**Deposits (CORRECTED framing — do NOT conflate cash / risk-capital-base /
deposits):** operator added ~$160 via ACH ($40 tranches) + completed KYC. The
three distinct numbers: **cash ~$411 → ~$558** (start → now; ACH deposits minus
collateral deployed/trading), **risk_capital_base ~$655** (cash + cost-basis
collateral = the CAP basis), **equity ~$662** (cash + positions MTM). $655 is NOT
a deposit total — it's the cap basis. Verified clean: caps = exact 5/15/25% of the
live basis, recomputed real-time, 0 breaches; balance feed healthy (Kalshi/PM
tracked separately, no NULL/poisoning); audit-72 fail-closed guard confirmed
working against live ConnectTimeout balance-fetch failures (no fake $0 / no $1000
default). A 35-ct WNBA position grew 29→35 because the deposit raised the per-event
cap ~$24→$33 — scaling working, within cap.

**Decision — STOP adding capital for now.** At ~$655 risk-capital-base FLB flipped
from capital-constrained to OPPORTUNITY-constrained: rejected_cap fell from ~620
(2wk at ~$411 cash) to ~0–1/hr; today it deployed only ~$17 across 3 events vs a
$164 module cap. More capital would largely sit idle. **Do NOT pay the ~2% card
fee.** If
adding more later, use free ACH post-KYC. **Re-add signal:** rejected_cap climbs
again on busy sports days (then caps bind and capital helps).

**Tax/legal flagged + documented** in `notes/tax_legal_reference.md`: must report
net trading income even with NO 1099-B from Kalshi; ordinary-income treatment is
the simple/defensible path (<~$5k), §1256 60/40 is aggressive/unsettled; the
bot's `fills` table IS the tax record; federally legal (CFTC DCM), state sports
restrictions auto-geofenced. Consult a CPA if profits get material.

---

## 2026-06-13 · audit-75 · Sports game-start cutoff hardened (fail-CLOSED category fallback); 12h kept; drawdown artifact corrected

**Cutoff exists + KEEP 12h.** `CATEGORY_MIN_TTR_MINUTES = {Sports: 12h, Mentions:
4h}` already blocks quoting within 12h of a sports match start (the toxic pre-event
info window; raised 6h→12h in audit-34). Decision: keep 12h — no data contradicts
it (live median hold ~26h, the floor rarely binds; +5min adverse drift positive).
Re-optimising the VALUE needs per-fill deadline instrumentation we don't store;
deferred as a data task.

**FIXED a fail-OPEN gap (the real issue).** The 12h floor only applied if Kalshi's
`m.category` hydrated as "Sports"; hydration is fail-open (transient /v2/events
failure → category None cached for the process life), silently dropping a sports
market to the 60-min global floor. NEW `flb_config.inferred_event_category()`
infers Sports/Mentions from the allowlisted series prefix when category is missing
— fail-CLOSED (can only raise the floor). Window mentions (KXTRUMPMENTION/PERSON)
deliberately NOT inferred (no pre-event window). Wired into both floor sites in
flb_residual. Section-J: FLB backtest byte-identical (n_markets=2644, hit 0.9785);
1109 tests (+8).

**Drawdown stat CORRECTED (operator caught it).** audit-74's "deep-drawdown sports
fills won 100% (n=3)" was a measurement artifact: `price_history` stops tracking a
market before settlement, so a losing favorite's collapse to 0 isn't captured —
deep price_history drawdowns are dominated by winners-that-recovered. Honest
picture: 9/80 settled sports fills lost (~11%, favorite-upsets, bounded by the
per-event cap). Negative mean/median mark-drawdown is EXPECTED + benign (maker buys,
price dips, holds to settlement); the real cost is the 11% upset tail, net-positive
across the book (+$0.13/ct). Truth metric = realised settlement P&L / CLV, not
price_history drawdown.

---

## 2026-06-13 · audit-74 · FLB drawdown is benign; no entry-path change; deep-project-audit workflow removed

**Operator observation:** FLB rarely buys the local low, and odds don't
steadily converge to the favorite (lots of intra-event volatility) — is this
correct/accounted for, and is adverse selection trackable/solvable?

**Finding (measured on `price_history`, 63 recent live FLB fills):** the
drawdown is EXPECTED and benign. FLB is a maker, hold-to-settlement capture of
the static favorite-longshot mispricing — not a convergence trade — so realised
P&L = settlement − entry − fees and the intra-trade path is mark-to-market
noise. 72% of sports fills (44% politics) cheapen after entry; max DD mean
−4.8¢/median −1.5¢ (sports). The one path-cost that matters, adverse selection,
is currently ABSENT: +5-min post-fill drift is POSITIVE (sports +0.45¢, politics
+1.06¢) — healthy-maker signature, not toxic fills. Already tracked
(`AdverseSelectionTracker` rolling 50-fill, widens spread per P1) and the
settlement CLV is the long-horizon truth metric. Drawdowns don't trip
caps/kill-switch (audit-70 cash basis).

**Decision 1 — NO change to the live FLB entry path.** Data shows no toxicity
to fix; FLB is the proven alpha (Section J). A sports game-start entry cutoff
(à la sports_model audit-67-f5) would trim the heavy-tailed sports DD variance
but is held as an evidence-gated future change, not done on a hunch.

**Decision 2 — REMOVED the `deep-project-audit` workflow** (`.claude/workflows/
deep-project-audit.js`). 8-auditor fan-out + adversarial verify reliably fails
to finish within budget at this project's size; targeted manual audits complete
for a fraction of the tokens. Recoverable from git.

**Also:** trade-correctness check CLEAN (only flb_residual live; all post-
denylist fills on allowlisted series; 0 active leaks); CLAUDE.md changelog
trimmed −830 lines; ~21 MB stale logs reclaimed. 1103 tests green.

---

## 2026-06-13 · audit-73b · cap sizing reviewed → NO CHANGE; forward Sharpe surfaced; db-compact

**Cap decision (operator asked "optimize caps now"): DO NOTHING — deliberate.**
Basis today (CORRECTED 06-13 after operator challenge — the original entry
under-counted short collateral and put the kill switch on the wrong basis):
risk_capital_base = $495.75 (cash $428.08 + cost-collateral $67.67) →
per-event $24.79 / per-category $74.36 / per-module $123.94. Daily-loss
kill = $42.81 (10% of CASH/dynamic_bankroll, deliberately NOT the cap
basis — see below). Facts: FLB uses ~29% of its module
cap; post-Lever-1 orders ($10–15) fit under per-event; caps bind only on
accumulation in the best markets (their job — the outlier bound that capped
every historical tail loss). The audit-32 re-widen gate (proven n≥100) is
now technically MET, but:
1. **One variable at a time.** Lever 1 (2× sizing) shipped 2026-06-12; its
   falsification test is post-lever CLV. Widening caps simultaneously would
   confound attribution if CLV degrades.
2. **Caps aren't the constraint.** The edge_lo sizer + bankroll are. Widening
   per-module/category moves ~$0 at 29% utilization; widening per-event only
   raises the tail.
3. **Bankroll is the superior lever** (documented since the capital-scaling
   plan): a deposit raises every cap proportionally without touching tail
   geometry.
**Revisit trigger:** Sunday review after ≥30 post-lever settled clean fills
with CLV ≥ +$0.10/ct AND evidence the per-event cap truncates high-edge
accumulation (rejected_cap clustering on high-edge_lo markets) → then
consider per_event 5%→6% as the first step, NOT the 5/20/35 jump.

**Forward Sharpe: verified calculated + tracked, now displayed.** The metrics
suite has always computed `sharpe_annualized` on settlement-day realized P&L
(clean-universe scope for FLB since audit-66j) and it flows to the dashboard
+ weekly/daily reports — but STATE.md computed it without displaying it.
Added the "30d Sharpe" column. Current read: 30d Sharpe 9.57 / Sortino 5.92 /
hit 90.1% (n=112). NOTE the 90d window shows Sharpe ~176 with Sortino None —
genuinely zero net-negative settlement days in 90d, so the ratio is
degenerate; at ~90% hit rates with rare large losses, Sharpe/Sortino are
small-n-unstable and CLV/contract remains the primary edge metric (this is
why metrics_decision.md chose Sortino as primary and the backtest Sharpe 26
is a labeled per-market artifact no decision consumes).

**db-compact:** 2481.7 → 1869.1 MB (25%; pruned 667k stale signals, 38k
resolved orders). Clean stop → compact → detached start, zero incidents.

## 2026-06-12 · audit-73 · FLB n≥100 PROVEN → Lever 1 (sizing z) pulled; ops/start hardening

Full-project audit (single-context, resumed the interrupted 8-domain
workflow's findings log). FLB on the CURRENT clean allowlist:
**n=108 settled live fills / 41 markets / +$92.13 / +$0.1266 per ct /
38-of-41 markets / weekly P&L rising 5 straight weeks (W20 $5.68 →
W24 $35.77)** — the audit-67-f7 Lever-1 trigger ("n≥100-clean +
positive CLV") fired.

**Decisions:**
1. **Lever 1 pulled HALF-WAY: `SIZING_EDGE_Z = 1.0`** (flb_config.py).
   Kelly sizes off the 1.0σ (~84% one-sided) edge; the ENTRY GATE stays
   at the 1.96σ CI-lower edge — same trades, ~2× the size, caps still
   bind on top. J-protocol: backtest trade set/hit/P&L byte-identical
   (only the time-annualized Sharpe drifted with period_end); 1103 tests green; +2 regression pins. The sizing-BASIS half (ask/quote
   consistency + FILL_REALISATION_HAIRCUT) is DEFERRED to a dedicated
   calibration session — it needs the haircut fitted to reproduce
   current sizes before relaxing.
2. **KXPERSONMENTION stays ON WATCH (not excluded).** Only negative
   allowlisted series (−$6.28) but n=3 markets / 2 wins; the net is one
   favorite-upset (WEAT −$12.16) — inherent FLB tail, not the
   KXTRUMPMENTION documented win-often/lose-big pattern (n=24).
   Re-judge at ~12-15 markets per the KXBOXING watch rule.
3. **CLI `pmq start` now DETACHES by default** (+ new CLI `pmq restart`;
   supervisor handles SIGBREAK; STATE.md carries a staleness contract +
   final STOPPED render). Closes the 2026-06-11 bot-death class (CLI
   foreground start dying with the shell). `--foreground` opt-in kept.
4. **Operator actions outstanding**: elevated install-autostart.ps1 +
   Enable-ScheduledTask (task is DISABLED w/ pre-audit-71 credential-less
   action); install-health-probe.ps1 (never scheduled — no out-of-band
   dead-bot push exists).

## 2026-06-11 · audit-72 · cap-breach TRUE root cause: balance-feed poisoning

Operator caught two NEW live cap breaches (50 ct & 46 ct vs ~27-ct cap)
after audits 69/70 — those fixed real but different (exposure-side) bugs;
the basis-side leak survived. Root cause: failed Kalshi balance fetches
were recorded as $0 heartbeats → `dynamic_bankroll`'s `> 0` test silently
swapped in the $1000 env default → the cap basis DOUBLED ($540→$1120) →
caps oscillated $27↔$56 with the good/poisoned heartbeat alternation.
Proof: every breach order fired ≤2 min after a zero-balance heartbeat.

**Decisions:**
1. **Live bankroll fails CLOSED, never open.** Balance unknown → last-good
   process value, else $1 floor (blocks new risk + CRITICAL alert after 5
   straight failures). The $1000 cold-start substitute is GONE from every
   live path (dynamic_bankroll, _dynamic_bankroll_for, enforce_caps).
   Rationale: a sizing basis must never exceed what the venue last
   confirmed; halting new risk is always cheaper than doubling caps.
2. **Failure ≠ zero, everywhere.** Only the WRITER knows whether $0 is
   real: get_balance raises on malformed bodies; the heartbeat writes
   None on failure; a venue-confirmed $0 floors the bankroll to $1
   (empty account = no new risk).
3. **One basis-independent backstop.** FLB absolute contract clamps
   tightened (60/ticker, 400 aggregate) since every other layer
   multiplies the same bankroll number. Operator raises these
   deliberately as bankroll grows.
4. **Breach positions left to settle** (both 26JUN11 markets resolve in
   hours; trimming costs > bounded residual tail on 0.88-0.90 favorites).

1098 tests green (+10, incl. an end-to-end pin of the incident's exact
poisoned-heartbeat shape). FLB backtest byte-identical (2644 / 0.9761).

---

## 2026-06-11 · audit-71 · startup-repair false-block fix + autostart cred fix

Operator found the bot STOPPED and refusing to restart. Root cause: a
1-contract fractional-rounding drift (audit-69c) on today's WNBA market was
hard-blocking `startup_repair` (rc=86 / STOP_FOR_USER.md), and the forensic
repair tool had nothing to fix (no missing fill — pure round-each-vs-round-sum
off-by-one, ~$0.20).

**Decisions:**
1. **Tolerate rounding-scale open-market drift in `startup_repair`** (env
   `PMQ_STARTUP_DRIFT_TOLERANCE_CONTRACTS`, default 1). Benign only when the
   bot HOLDS a position (`b != 0`) and `abs(k-b) <= tol`; still BLOCKS on a
   flat-bot missed position (`b == 0`) or a larger magnitude. Rationale: a
   sub-dollar rounding diff must not wedge the whole live bot down, but a
   genuinely-missed position (blind exposure) must still force investigation.
2. **Fix the autostart credential gap.** The `pmq supervisor` scheduled task
   launched the supervisor with NO credentials (logon tasks don't source the
   interactive `$PROFILE` that loads `.env.master`). New self-sufficient
   launcher `scripts/run-supervisor.ps1` + repointed `install-autostart.ps1`.
   **ACTION FOR OPERATOR: run `scripts/install-autostart.ps1` in an ELEVATED
   PowerShell once** (re-registering the `RunLevel Highest` task needs admin)
   to adopt the launcher — until then autostart still uses the old cred-less
   action.
3. **Brought the bot up DETACHED** via `Start-Process` of the launcher (not a
   foreground `pmq start`, which dies with its shell). Verified authenticated,
   WS up on both venues, drift tolerated, STATE = All systems normal.

Changes are on `main`, working tree only (not committed) — the running bot
loaded them at process start. Recommend committing.

---

## 2026-06-08 · audit-68 · de-risk FLB, park sports_model, fix PM classifier

The audit-68 direction (leave the dashboard, work on the edge). Three calls:

**1. FLB — EXCLUDE KXTRUMPMENTION.** Denylisted via the hyphenated prefix
`KXTRUMPMENTION-` (spares the structurally-distinct POSITIVE sibling
`KXTRUMPMENTIONB`, +$1.42).
- **Why (stat)**: `pmq flb-health` — KXTRUMPMENTION is the **ONLY** negative-CLV
  allowlisted series and the largest-n politics-mention series: net **−$6.05 /
  −$0.0747 per ct over n=24 fills / 81 ct, 88% win**. Classic win-often /
  lose-big TOXIC profile.
- **Why (logic)**: FLB buys the favorite-NO; when the mention does NOT happen
  as priced, the favorite loses big = informed adverse selection on what Trump
  will/won't say. Matches the research verdict that FLB's politics thesis is
  empirically dead. The other mention series (KXLASTWORDMENTION /
  KXHEARINGMENTION / KXVOTEHUBTRUMPUPDOWN / KXTRUMPTIME / KXTRUMPMENTIONB) are
  all positive but small-n → stay allowlisted ON WATCH.
- FLB backtest unaffected (allowlist is a live-universe gate, not a backtest
  input). +regression test pinning the prefix boundary.

**2. sports_model — PARK (`default_enabled=False`).** The go/no-go call, now
that the premise read is HONEST (the audit-68 MIN-as_of pre-game fix).
- **Why**: pre-game, the de-vigged sharp line ≈ the market on the clean
  major-league universe (median |fair−mid| = **0.0068**; `pmq sports-premise`
  Brier_fair **0.263** vs Brier_mid **0.257**; fair-better **50%**, n=26). The
  only large divergences (15.5% of snapshots clear the 4¢ floor) are **in-play**
  — correctly blocked by the game-start gate (the −$1,197 stale-odds class). So
  the modeled universe has NO tradeable pre-game tail, and the only place a thin
  tail might live (lower-tier ITF/Challenger tennis) is correctly excluded for
  integrity. Net: no edge, 0 settled tradeable fills.
- **Re-enable condition**: a validated medium-liquidity clean universe with a
  non-efficient pre-game premise (Brier_fair < Brier_mid on ≥30 settled). Code
  + prefetcher preserved.

**3. PM forward-test (PARITY) — fix the classifier, NOT the allowlist.** A PM
universe audit (PM_ALLOWED_SERIES_PREFIXES had only 2 entries vs ~599 liquid PM
markets) found the static allowlist is the WRONG lever: FLB-on-PM already has a
**runtime binary classifier** (`pm_binary_event_tickers`) that correctly admits
the research-backed binary universe (**60 binary tickers** live: D-vs-R
Senate/Gov generals, NBA/NHL finals, ATP final, LA mayor, House control).
Expanding the prefix allowlist would be redundant AND dangerous (the same
election prefix mixes 2-leg and 3-leg events — e.g. `ewc-usse-ne` is a 3-way
race → the audit-61 multi-outcome leak). **DECISION: leave the allowlist; the
classifier is the correct gate.**
- **Fixed a real (paper) classifier bug**: `pm_event_key` stripped a trailing
  pure-digit DATE token as if it were an outcome leg, merging two different
  game DATES of the same matchup (`aec-nhl-...-06-06` + `…-06-09`) into a
  phantom 2-leg event that passed the sum-to-1 gate. Now a digit-trailing slug
  is its own (single-leg) event → correctly rejected; the real finals binary
  still comes through the proper multi-leg series (`tec-nhl-scw`). +regression
  test.
- **Accrual state**: FLB-on-PM is functioning (60 binaries classified, 524
  fresh mids/1h, actively quoting — 8 submitted / 5 cancelled / 2 paper fills).
  Accrual is opportunity-limited (paper maker fills need retail to trade
  through a resting quote), NOT a config gap. PM stays paper; gate not flipped.

---

## 2026-06-07 · audit-67-followup-5 · remove integrity-risk tennis from FLB allowlist

- **Decision**: REMOVE the lower-tier integrity-risk tennis (KXITFMATCH,
  KXITFWMATCH, KXATPCHALLENGERMATCH, KXWTACHALLENGERMATCH) from the FLB
  allowlist and denylist them (allowlist 31→27). Keep main-tour KXATPMATCH.
- **Why (logic)**: ITF World Tour + ATP/WTA Challenger are the documented
  match-fixing tiers (ITIA alerts concentrate there; rare on main tour). FLB
  BUYS THE FAVORITE, so a fixed match (favorite thrown) is *informed* adverse
  selection against a favorite-buyer — the fat negative tail a win-often/
  lose-big strategy cannot absorb and a ~25-market positive sample cannot
  disprove.
- **Why (stat)**: on settled live fills the CLEAN universe (ex these) is
  **+$52.92 / 96% market-win ($1.96/mkt)** vs the integrity tier **+$17.60 /
  88% ($0.70/mkt; Challenger weakest at 82%)**. The edge is NOT carried by the
  toxic tier — removing it RAISES average quality and makes the n≥100
  prove-or-bury verdict trustworthy.
- **Volume**: integrity-tennis was ~85% of the available tennis universe, but
  at the current ~$460 bankroll the per-module cap (≈5 concurrent events) binds
  before market count, so DEPLOYED volume barely changes. A universe scan found
  NO clean binary head-to-head replacement (NBA/NHL/NFL game-winners aren't
  listed; everything else is props/multi-outcome/soccer-3-way). Accept
  less-but-clean over busy-but-toxic for a thin, decaying edge. Never re-add
  toxic volume — add MORE clean binary series instead if bankroll ever makes
  market count the binding constraint.
- **Safety**: flb_residual.py (strategy) byte-identical; only flb_config.py
  allowlist/denylist data changed; FLB backtest byte-identical (universe-
  agnostic). Also fixed sports_model (paper) game-start gate this session (was
  trading in-play on stale pre-game odds, −$1,197 paper). 1026 tests green.

---

## 2026-05-09 · audit-22 · 6-agent pre-live audit + 7-phase fix wave + B1 unblock

- **Decision**: Run a comprehensive pre-live audit (6 parallel agents
  covering money/mode safety, strategy correctness, ops/persistence,
  PM live readiness, test coverage, forward-looking risk), then fix
  every P0 + P1 + selected P2 finding the prior session-19/20/21
  waves missed. Implement B1 (PM private-WS user-fill ingestion),
  the single biggest live-readiness blocker.
- **Outcome**: ~25 distinct fixes / 7 phases / 29 new tests
  (402 → 431 passing). PM live mode no longer hard-refused; gated on
  PMQ_PM_B1_READY=1 operator ack. New `pmq readiness --mode=live`
  CLI runs ~80% of the GO/NO-GO checklist in under 5 seconds.
- **Most material fix**: PM `_handle_order_update` correctly tracks
  per-order filledQuantity high-water marks and emits delta callbacks
  to risk.record_fill — the path that was missing for 3 sessions and
  blocked PM live trading.
- **Most subtle fix**: `signal_aggregator.is_le_opposite_direction_bias_category`
  was using exact-set membership on the lowercased category string,
  so Kalshi's "Climate" → "climate" did NOT match {"weather",
  "entertainment", "weather_climate"} and FLB silently emitted on
  weather markets despite Le 2026 §3 saying skip. Fixed via substring
  match.
- **Operational hardening**: supervisor PID lockfile prevents double-
  start; rc=86 ("operator action required") makes config-fatal exits
  halt the supervisor immediately instead of restart-looping; alert
  push throttle (5 min per code, CRITICAL bypass) prevents
  notification fatigue.
- **Promotion impact**: Kalshi live-mode gate is unchanged in spirit
  but tightened: a session log only counts toward the 30-day clock
  if it has ≥1 engagement record (signal/fill/public_trade) AND is
  ≥512 bytes. Empty/touched/heartbeat-only logs no longer inflate
  the clock.

## 2026-05-06 · all modules · paper-mode launch

- **Decision**: Start paper-mode runs for `lip_mm`, `flb_residual`, `cme_macro`.
- **Rationale**: Initial backtests (`logs/backtest_*_20260506T*.json`) all
  green per their respective DoD criteria. CLAUDE.md P6.c 30-day paper
  countdown begins.
- **CME Macro caveat**: backtest n_trades=0 (blocker=true, missing CME
  FedWatch CSV). Module starts in paper but will not generate signals
  until data is supplied. See T6 in `notes/sessions/`.

## 2026-05-06 · session 5 · backtest metric correctness

- **Decision**: Adopt `ann_return_on_locked_capital_pct` as the
  authoritative FLB kill-criterion metric over Sharpe.
- **Rationale**: Sharpe is per-market and inflated by `markets_per_year`
  annualization. The CLAUDE.md Section I kill criterion is
  `ann_return_on_locked_capital_pct < 1%/week` — the backtest now
  reports the same number the criterion enforces.
- **Result on Becker queue-prio**: 4.67% — well above the 1% floor.

## Template — copy / fill / append

```
## YYYY-MM-DD · <module_id> · <action: promote | suspend | retune | freeze>

- **Decision**: <one sentence>
- **Source**: <reports/weekly/.. or notes/.. or logs/backtest_..>
- **Metric snapshot**: <Sortino, hit_rate, ann_ret_cap, n_fills, etc.>
- **Risk rationale**: <why now is the right time / what would unwind it>
- **Effective at**: <runner restart, next week, immediately, etc.>
- **Reviewer**: <user>
```


## 2026-05-07 · session 12 · IFF disable + FLB reallocation + limit-price fix

- **Decision A — IFF**: Set `informed_flow_fader.capital_allocation = 0.0`.
  Strategy stays loaded so `on_trade` runs, signals persist, and MZ
  diagnostic accumulates — but the aggregator gives 0 weight, so no
  orders are placed.
- **Rationale**: Session-12 IFF backtest harness (after the pre_mid bug
  fix) ran clean on a 1-day Becker slice and produced Sortino=-30.83,
  hit_rate=7%. The Akey 2026 "fade small-clip retail" thesis is inverted
  for Kalshi's 2024 corpus — Becker shows 57% of clips below $5 (so the
  data IS retail-rich), but fading them loses money: retail is
  directionally CORRECT in this corpus. Burden of proof is on the
  strategy; until forward data contradicts the backtest, capital sleeps.
- **Decision B — FLB**: raise `flb_residual.capital_allocation` 0.10 → 0.20.
  Absorbing the IFF allocation since FLB is the project's only validated
  alpha (Bürgi 4.67% ann return on locked capital, queue-prio backtest).
- **Decision C — limit-price**: Fix the canonical pmq bug — strategies
  emit `Signal.fair_value` at MAKER QUOTE PRICE (yes_bid + 1¢ for FLB
  favorite, yes_bid for FLB longshot, bid_price/ask_price for LIP MM)
  instead of at the calibrator's predicted win rate. Previously orders
  sat off-book at calibrated value (e.g. 0.91 when market yes_ask=0.85);
  155k orders accumulated with 0 fills. Match kalshi-flb's working
  pattern: `post_price = bid + 1¢` (kalshi-flb/src/trader.py:271).
- **Reactivation criteria for IFF**: capital_allocation > 0 when (a)
  ≥30 days of live paper signals show MZ-clean calibration AND (b)
  trial backtest on a more recent Becker slice (or live paper-fill
  data) shows Sortino > 0.
- **Effective at**: next runner restart.
- **Reviewer**: operator (autonomous decision per project mandate).

---

## 2026-05-09 (session 19+20+21 audit cycle): pre-live-deployment fix waves

Three audit cycles completed in sequence:

**Session 19 (correctness audit)**: ~10 bugs in fee math, P&L attribution,
risk caps, position display, strategy direction. 360→362 tests; 6 new
dashboard sections. See CLAUDE.md changelog session 19.

**Session 20 (24 P0s + ~30 P1s)**: 5-agent parallel audit found 130+
issues. Fixed 24 P0 blockers + ~30 P1s + hygiene. 365→401 tests across
7 phases. Highlights:
- All kill switches now ACTUALLY kill (cancel orders + halt).
- Live `_on_fill` records to DB (was logger.info only).
- NewsKillswitch wired into runner.
- Kill criteria auto-disable persisted to disabled_modules.json.
- RiskManager MTM in YES-equivalent units.
- Cross-venue cap collateral-aware.
- WS gap-resync `_ticker_sid` populated.
- PM cancel-all on graceful shutdown.
- Daily backups + clock-drift check + WAL checkpoint + log rotation.

**Session 21 (this session) — pre-live integration audit**:
5-agent re-audit caught issues that the session-20 wave missed.
Fixed across 7 phases (401→402 tests):

- **P1.1**: `_max_contracts_under_caps` now collateral-aware — was
  sizing SELLs at `n=budget/p` while `evaluate()` enforced `(1-p)·qty`.
  Sells were over-rejected on cheap markets.
- **P1.2**: `_outcome_position_usd` rebuilt from position book on each
  fill (not delta-based). Pre-fix every SELL was a close-out — opening
  shorts registered 0, cross-venue lock never fired on shorts.
- **P1.3**: `pmq morning` daily_pnl query had `WHERE mode = ?` but the
  table has no mode column. Always returned $0. Now derives from fills
  + market_resolutions.
- **P1.4**: aggregator groups by `(side, action)` not action — opposite-
  side BUYs from different strategies no longer collapse into wrong
  weighted-avg.
- **P1.5**: live `_on_fill` on uncached market hydrates from REST or
  synthetic Market — never silently drops a real-money fill.
- **P1.6**: near-expiry filter fail-CLOSED on missing expiration_time
  (falls back to close_time, refuses if both missing). Sports-prop
  adverse-selection class can't recur on data quirks.
- **P1.7**: LIP MM near-expiry flatten uses `abs(qty_held)` not capped
  at inventory_cap — emergency close means EVERYTHING.

**Phase 2 — Polymarket live**: PM live mode HARD-REFUSED until private-
WS user-fill ingestion (B1) is implemented. PM `tif` enum corrected to
`TIME_IN_FORCE_*` (B2). PM `clientOrderId` fictional — `_post_no_retry`
for create_order so we don't double-submit (B3). Tighter clock-drift
threshold (15s/25s) when `polymarket_mode=live` per PM's 30s window
(B4).

**Phase 3 — Performance**:
- `(status, ts)` index on orders → 5000× speedup on hot-path query.
- `update_order_status` wired so orders.status actually flips on fill.
- Orphan filter on `apply_lifecycle_settlement` drops 99.97% of
  broadcast traffic.
- `prune_old_signals` and `prune_old_orders` (30d retention, supervisor
  daily). signals stays bounded at ~3M rows.

**Phase 4 — Persistence**:
- SQLite `busy_timeout=5000`.
- `disabled_modules.json` corruption fail-CLOSED (was fail-OPEN —
  re-enabled broken strategies silently).
- `zero_fill_streak.json` corruption quarantines + starts fresh.
- Hourly periodic clock-drift check.

**Phase 5 — Safety**:
- Per-position 3%-of-bankroll stop-loss WARN alert (operator decides
  manual flatten).
- First-live-order CRITICAL alert per venue (one-shot per process).
- Cold-start synchronous balance read seeds `latest_live_balance_usd`.
- Bankroll-vs-actual ≥5× now SystemExits in live (was warn-only).

**Phase 6 — Backtest parity**:
- FLB backtest now emits BUY NO for the longshot side (was SELL YES) —
  matches the live "always BUY favorite side" canonical form. P6.c
  gate now validates the actual live strategy.
- `_settle_pnl` extended for BUY NO branch.

**Phase 7 — Hygiene**:
- New `domain.yes_equivalent_price` and `yes_equivalent_signed_qty`
  helpers — single source of truth for the YES-axis math previously
  duplicated in `positions.py` and `risk_manager.py`.

**Decision**: do not flip `KALSHI_MODE=live` until at least 30 days of
clean paper running post these fixes. Polymarket live remains BLOCKED
until B1 (user-fill ingestion via /v1/ws/private) is implemented.

**Verifications**:
- 402 tests pass in ~52s.
- `pmq morning` shows real numbers ('paper today \$+65.65 (46 fills)').
- Dashboard shows zero stale-mid spans, zero critical alerts after the
  session-20 critical-fix restart.

---

## 2026-05-15 · audit-25 · disable 4 dormant modules + dashboard polish

- **Decision**: Disable 4 modules that have no realistic path to live
  trading at current project state. Keeps the registry intact (so the
  modules remain documented and re-enablable via `pmq enable-module`)
  but removes them from the runner instantiation path and the active
  /strategies table.
- **Modules disabled**:
  - `informed_flow_fader` — thesis inverted on Kalshi 2024 corpus
    (session-12 finding). capital=0, observe-only, no realistic
    re-enable path absent a major rework using PM data.
  - `cross_venue_lead_lag` — blocked on empty
    `config/outcome_mappings.yaml` (Stage 2 deferred per session-13).
    enabled=False inside the strategy class.
  - `cross_venue_retail_fade` — same blocker as lead_lag.
  - `cross_venue_calibration_residual` — same blocker.
- **Modules kept active**: `flb_residual` (the alpha, LIVE) +
  `cme_macro` (FOMC-event-driven, sparse but real).
- **Outcome**: 5 of 7 registered modules now show DISABLED in
  `pmq strategies`. Dashboard tabs (/overview, /performance,
  /analyze, /strategies) no longer paint "no data" / "$+0.00"
  cards for dormant modules — they collapse into a separate
  Inactive section or footer pill.
- **Re-enable criteria**:
  - `informed_flow_fader`: re-enable when PM private-WS data has
    matured (n>=30 settled PM fills) AND the calibrator has been
    re-fit on PM retail-flow signatures. Run `pmq backtest
    informed_flow_fader` first on the new dataset.
  - `cross_venue_*`: re-enable when `config/outcome_mappings.yaml`
    has >= 20 verified entries AND PM is post-B1.
- **Reference**: CLAUDE.md §J (audit-24 P3 manifest workflow);
  `pmq disable-module` writes `logs/disabled_modules.json`.

### Audit-25 dashboard fixes (same session)
- Fixed phantom reconciliation drift WARN (uncapped-mode internal
  balance was $1000 fallback vs venue $425 → phantom $540 drift
  every reconcile cycle). Root-caused at `runner._balance_fn`:
  returns `None` in uncapped mode so reconcile_balance records a
  baseline row without alerting.
- Suppressed phantom LIP shadow rebate display when `lip_mm` is
  disabled (the rebate accumulator was painting a 7d total of
  $26 of stale quote-seconds).
- /risk now displays caps as `% × equity` (cash + MTM) instead of
  `% × bankroll` (cash only). Matches what the engine actually uses
  per audit-24 P7 — positions that looked "over cap" against cash
  were sized correctly against equity at order-emit time. Added
  a new Equity KPI card alongside Bankroll.
- /alerts rewrite: rollup KPIs (total / CRITICAL / WARNING / INFO),
  severity chip-strip filter, by-code group view (so "19 alerts"
  shows as "1 unique code ×19" not 19 separate incidents), time-
  window selector (1h / 24h / 7d).
- /strategies split into Active + Disabled tables (Disabled in
  collapsed `<details>`).
- /system: added runner uptime banner; reconciliation table flags
  baseline rows visually so they're not confused with drift.
- Added bankroll-over-time line chart on /risk (7d, 30-min binned
  from heartbeats). Overlaid cumulative-P&L line on the existing
  daily-P&L bar chart so per-day swing + running total are both
  visible at a glance.
- Symmetric FLB longshot band: imports `TUNED_LONGSHOT_MIN_PRICE`
  (= 1 − `TUNED_FAVORITE_MAX_PRICE` = 0.03) in both
  `flb_residual.py` and the runner's universe selector — was
  literal `0.01` which structurally negative-EV per Bürgi Table 4.
- Fixed 5 baseline kill_criteria test failures (day-of-week ISO-
  week-straddle in seed helpers; snap base to Monday). **571
  tests passing, 0 failures.**


---

## 2026-06-01 (audit-57 / audit-58) — operator decisions

**FLB universe: denylist → ALLOWLIST (decision, not yet implemented).**
Live FLB realised −$40.64 = 6 out-of-scope outlier markets (golf outright,
exact-score conjunction, spot ladders, Fed mention, WTA upset). Ex-outliers
+$63.85 / 83%%. Research (Bürgi favorite-longshot is BINARY-only; Le: politics
underconfident, weather/entertainment reversed) says FLB should trade a
structure-based ALLOWLIST of binary politics + binary sports MATCH, not chase a
denylist. Category alone insufficient (KXWTAMATCH & KXATPMATCH both "Sports").
Plan: notes/flb_universe_decision_2026-06-01.md. Bot STOPPED until it lands.

**cme_macro → paper (decision).** It was a live, forward-test-ungated
autonomous order path (dormant only by sparse FOMC). Paper-overridden until it
has a FOMC track record. ONLY flb_residual now trades real money.

**weather_ensemble stays paper** — first settlements (+$76.69) were all ONE
weather day ≈ 1 sample. Promotion now also gated on ≥10 distinct settlement
days (audit-57). YES-leg conservatism shipped (1.5x edge floor + half-Kelly).

**Operational hardening (audit-58):** Windows graceful stop (CTRL_BREAK),
lockfile PID-reuse + stale-sweep, STATE.md STOPPED detection, ALERTS.md
rotation, tree-kill. HUMAN to validate a live start/stop cycle.

---

## 2026-06-01 — audit-59 (implementation of the audit-58 FLB fix + Phase 2)

Branch `audit-59` (off `main`). Bot remains STOPPED; restart gated on the
human start/stop validation (`notes/start_stop_validation_2026-06-01.md`).
Suite 927 passing.

**FLB universe allowlist — IMPLEMENTED (was "decision, not yet implemented").**
`ALLOWED_SERIES_PREFIXES` + `is_allowed_series()` in flb_config.py; gated at
`_is_flb_eligible` + `on_orderbook` (Kalshi-scoped); denylist still wins.
Omitted 3 seed entries that are denylisted money-losers with non-binary
structure (KXTRUTHSOCIAL stock ladder, KXTRUMPPHOTO conjunction, KXNBA1HWINNER
in-play) — the forensic doc's KXTRUTHSOCIAL "+$5.83 winner" was an error vs
the −$8.94 reality in the live denylist. Backtest baseline byte-identical;
+14 regression tests.

**Risk caps reverted 5/20/35 → 5/15/25 (operator decision, 2026-06-01).**
audit-32's widening assumed FLB was a proven edge; it's net-negative live and
now allowlist-constrained, so revert to the conservative P9.1 aggregates.
per_event 5% unchanged. Re-widen only with proven net-positive FLB edge over
n≥100 settled live.

**A9 per-venue kill-switch cap (latent).** Kalshi path byte-identical; PM
branch needs human review before PM-live. **B4** explicit disable `source`
field (operator vs kill_criterion) replaces the brittle readiness heuristic.

**Deferred (documented):** B1/B2/B5 (live-money sizing/aggregator refactors,
clarity-only), B3/A4 (start/stop CLI — validate audit-58 fixes first), C
verify-first dead-code, B12 dashboard atomization.

---

## 2026-06-01 — audit-59 cleanup pass (cme removal + streamlining)

After the FLB allowlist + Phase-2 safety, a 13-agent read-only assessment
drove a thorough cleanup. **No correctness bugs found** (FLB allowlist sound,
strategies sound, start/stop code correct, suite healthy).

**cme_macro (Module 3) DELETED** (operator instruction). It was a live,
forward-test-ungated FOMC-arb order path (dormant only by sparse FOMC),
paper-gated audit-58. Clean removal: 5 files + data csv + orphan .pyc;
unwired from registry/runner/kill_criteria/readiness/state_writer/dashboard/
reports/cli/module_modes; test refs updated across 6 files. DESIGN_DECISIONS
D7-7 marked SUPERSEDED. No shared primitives; FLB untouched. ROADMAP §3:
do not rebuild FOMC arb without a demonstrated edge.

**news_killswitch KEPT** (operator listed "news" for deletion, but the
assessment found it is a LOAD-BEARING live safety net — Mitts-Ofir insider-
flow defense, fail-open, on FLB's critical order path, defending exactly
FLB's politics-mention + sports-match universe). Deleting it would raise FLB
live risk; surfaced to operator rather than silently removed. Reversible if
the operator confirms.

**KEPT (assessment: research-backed + sound, not stale):** lip_mm (disabled),
triangular_arb (paper diversifier), weather_ensemble (paper Tier-1),
cross_venue 7/8/9 scaffolds, retail_flow/iff_config (Module 8 primitives),
risk_manager/signal_aggregator.

**Streamlining:** removed orphan .pyc + stale pytest cache + dead log
artifacts + empty logs/{backtest,demo}; archived superseded 2026-06-01
forensic/handoff notes → notes/archive/; doc references updated; live state
truth is now `pmq status`/`pmq strategies` + CLAUDE.md §J (not stale snapshot
docs). Suite 915 passing.

**DEFERRED (documented, not bugs):** B1/B2/B5 live-money refactors, B3/A4
start/stop CLI consolidation (validate audit-58 fixes first), C verify-first
dead-code, B12 dashboard atomization.

## 2026-06-01 — audit-59 operational command fixes

Operator-reported: pmq start/restart won't start, stop does nothing,
strategies shows "mixed", violations stale. Root causes + fixes:
- **Start deadlock**: bot stopped across settlements → settled positions
  (Kalshi K=0) lingered as phantom drift → startup-repair rc=86 refused
  → start failed forever (stopped bot never ingests the settlements that
  clear it). Fixed: startup_repair ingests settlements first + only blocks
  on genuine open-market drift (K≠0). Settled drift (K=0) is non-blocking.
  Cleared the live state (ingested settlements; 10→8 open positions).
- **Process-match false positive** (audit-53 class): _list_supervisor_pids
  matched any cmdline containing the module names → pmq stop killed unrelated
  shells. Fixed to require `python* -m src.live.supervisor|runner`.
- pmq stop says "already STOPPED" instantly when nothing runs.
- pmq strategies shows `K:<mode>/PM:<mode>` for cross_venue (not "mixed").
- metrics/report "errors" were just argparse usage prompts (need a
  positional arg) — not bugs.

## 2026-06-01 — audit-59 VALIDATED + MERGED to main

- **Human start/stop validation CONFIRMED** by the operator (the A1/A2/A5
  Windows graceful-stop / lockfile / tree-kill fixes — the one gate that
  couldn't be proven in tests). Checklist archived to notes/archive/.
- **audit-59 merged to `main`** (fast-forward; 17 commits): FLB structural
  allowlist, caps reverted 5/20/35→5/15/25, A9 per-venue kill-cap, B4
  disable-source, cme_macro REMOVED, B1 (core/sizing) + B2 + B5, operational
  command fixes (start-deadlock / process-match / stop UX), dead-code removal,
  clarity docs (docs/ARCHITECTURE.md), changelog rotation, + a 6-agent
  verification sweep. 917 tests passing, 0 skips.
- Bot remains STOPPED; ready to restart (`pmq start`) at operator discretion.
  REMINDER: FLB is near the kill-criteria wire on historical weeks — the
  allowlist prevents NEW out-of-scope losses but can't erase recorded ones, so
  it may still auto-disable on its next weekly eval (expected).

## 2026-06-02 — audits 60–65 (post-restart wave)

- **FLB allowlist COMPLETED** (audit-60): added every verified binary
  head-to-head series in the live universe (KXNCAABBGAME [142 tickers],
  KXMLBGAME, KXIIHFGAME, KXNCAASBGAME, KXVBAGAME, KXGBLGAME, KXT20MATCH,
  KXATPDOUBLES, KXWTADOUBLES, KXCHESSMATCH, KXBOXING) + binary politics
  KXHOUSERACE. Each verified 2-leg-per-event.
- **3-way soccer REMOVED from allowlist** (audit-61, CRITICAL): KXCONMEBOLLIBGAME
  + KXINTLFRIENDLYGAME (audit-59 mislabels) + KXISLGAME (audit-60 add) are
  home/away/TIE markets — a draw settles the favorite leg to 0, breaking the
  Bürgi binary residual. The exact multi-outcome leak the allowlist exists to
  close. Only re-add a soccer series after confirming a draw-free knockout
  2-leg structure.
- **KXWTAMATCH stays DELIBERATELY EXCLUDED** (audit-60, operator-delegated to
  Claude): live settled 3/5 (60%) hit / −$18.99; women's main-tour upset
  variance + documented loss → not re-admitted (ITF women's KXITFWMATCH stays).
- **triangular_arb REMOVED** (audit-64, operator decision): 0 signals EVER — the
  Σ yes_ask<1 thesis structurally never holds on Kalshi; its probe wasted ~758
  subscriptions/refresh. Clean removal (cme_macro pattern). Was previously
  listed KEPT (audit-59) — superseded.
- **weather_ensemble stays PAPER** — EMOS dispersion calibration (audit-60) +
  isotonic recalibration infra (audit-62, no-op until ≥200 settled pairs) fixed
  the severe under-dispersion (predicted EV was ~19× realized); settled paper
  net +$39.74 but ~97% pre-calibration + only 3 correlated days. Edge UNPROVEN;
  forward-test gate needs ≥10 settlement days. Roadmap: notes/weather_roadmap.md.
- **CLV reporting** (audit-64): `pmq readiness` now shows FLB's allowed-universe
  CLV (+$0.14/ct — the real forward edge) vs the contaminated full-history.
- **Project cleanup** (audit-65): removed triangular/cme_macro doc-drift + dead
  code + orphan artifacts + the unused yfinance dependency chain. Sound build,
  zero FLB-path bugs. FLB byte-identical throughout audits 60–65.

## 2026-06-04 — weather_ensemble CUT (audit-66h)
DECISION: disable weather_ensemble (forecast-only). Was paper-active (highest-
churn module: 9,528 emissions). Evidence over 1,147 settled paper fills / 4
settlement days: realised **−$32.80**, **50% win**, **CLV −$0.0099/ct** — and the
reliability curve is FLAT (~0.35–0.54 actual-YES regardless of prediction; 0.05-
predictions realise 0.34, 0.95 realise 0.60) = near-zero discriminating power, so
the isotonic recalibration (still NO-OP at 138/200 pairs) has no signal to remap.
Confirms the standing "market beats our forecast (DM=4.17), forecast-only weather
is a commodity" verdict — upgrades it from deprioritize to CUT. Day-by-day was
wildly volatile (+$76.69 / −$46.53 / −$68.17 / +$5.21); the one positive day was
the pre-calibration over-confident regime, i.e. the "edge" was a miscalibration
artifact that vanished once calibration was fixed.
RE-ENABLE CRITERIA: a VALIDATED calibration breakthrough (a settlement-aligned
datum like ASOS DSM/CF6 + NBM anchor that yields a non-flat reliability curve and
positive settled CLV over ≥10 days). Not before. Cross-venue/lip_mm stay disabled
as-is. FLB live + flb_underconfident paper untouched.

## 2026-06-05 — KXHOUSERACE kept live (audit-66j A3)
DECISION: KEEP KXHOUSERACE on the FLB live allowlist (operator delegated the
call). Data: FLB has **0 fills / 0 orders** on it (never actually traded — sparse,
mostly Nov-settling), so no direct evidence. Kept on RESEARCH + STRUCTURE:
(1) Le 2026 makes politics FLB's STRONGEST domain — D-vs-R favorites are the
canonical favorite-longshot, the highest-confidence prior in the thesis;
(2) the audit-66j finding that a few races are 3-way (D/R/third-party, e.g. CA06
D 0.93 / 5% third) is immaterial — the [0.75,0.97] band self-protects (a leg
reaches 0.75+ only when the race is effectively binary; a genuinely-contested
3-way never enters) and the third party (~5%) is negligible vs a soccer draw's
structural ~25%; (3) per-event cap bounds any loss. Demoting would drop FLB's
only live politics exposure on zero contrary evidence against the strongest prior.
EXCLUSION TRIGGER (the "test it" the operator asked for): it is tracked in
`pmq flb-shadow` / `flb-health`; EXCLUDE if net-negative over >=8 settled
KXHOUSERACE markets, or if a third-party House win against a >=0.75 favorite
ever occurs. Until then it stays live + monitored.

## 2026-06-05 — sports_model PARKED (audit-66j systems audit #6)
DECISION: park the `sports_model` engine (default_enabled=False, no FIDE/ratings
feed). It was BUILT this session (model-vs-market maker, chess Elo) at the
operator's request, but the 15-agent systems audit caught that niche binary-sports
outcome modeling was already REJECTED in STRATEGY_STATUS.md (committed 2026-06-03):
liquid niche lines are de-vigged sharp-consensus mirrors (unbeatable); soft lines
are soft due to insider/match-fixing asymmetry against an outsider model. Chess
doesn't escape this (efficient top-boards / thin-manipulable obscure events) and
KXCHESSMATCH overlaps FLB's allowlist. The model-vs-market ARCHITECTURE is sound,
clean, tested, paper-gated — KEPT as a reusable seam for a future model-beatable,
non-overlapping target (none identified). RE-EVALUATE THE TARGET before any
reactivation; the architecture needs no change. Lesson logged: reconcile a new
strategy against STRATEGY_STATUS.md BEFORE building. The next build is A3-PM
(verified-binary PM sports for FLB-on-PM forward-test volume) and the observe-only
universe broadening the shadow-promotion pipeline depends on — NOT the chess feed.

## 2026-06-06 — sharp-anchored sports MM BUILT (audit-67), re-targets sports_model
DECISION: build the decoded Reddit strategy (Pinnacle-de-vig sharp consensus as
fair value → maker on Kalshi/PM divergence) by RE-TARGETING the parked sports_model
architecture from chess/Elo to sharp-odds MAJOR sports. Justified: it's EXECUTION
(P1) using the sharp book, not FORECASTING niche sports (the rejected thing) —
notes/sharp_anchored_sports_mm_analysis_2026-06-06.md. Built in 4 tested layers
(src/data/odds/{devig,provider,fair_value,event_map} → src/live/sports_odds_prefetcher
→ re-targeted src/strategies/sports_model). v1 = WNBA (only clean/major/in-season/
mappable Kalshi head-to-head right now; major US pro game-winners not currently
listed; tennis lower-tier/integrity-risk; NCAA custom codes). Event mapping is
SAFE-ON-MISS (alias/date mismatch → no trade, not a bad trade). LIVE-VALIDATED:
ODDS_API_KEY already present; matched real WNBA WSH@ATL (sharp ATL 0.801 vs market
0.78). Re-enabled (default_enabled=True) but PAPER (module_modes) + forward_test_gated.
Removed the superseded chess prefetcher (src/live/sports_prefetcher.py + test).
Runner runs the odds prefetch every 90 min (credit-conscious). NEXT: let the paper
forward-test accrue; verify the 6 best-guess WNBA codes; extend leagues as they list;
relax REQUIRE_MODEL_FAVORITE + tune EDGE_FLOOR after the edge is confirmed; add PM.

## 2026-06-10 — live FLB cap-breach class fixed (audit-70)
DECISION: root-cause + fix the recurring per-event cap breach (operator caught
KXATPMATCH-26JUN08GRIVAN-VAN at 60 ct / ~$54 vs ~$18 cap = 3.6×; 13 ≥1.5×
breaches/3 days). THREE compounding defects, all fixed + deployed:
 (1) INVISIBLE held exposure — the cached `_exposure_usd` rebuilt from
     list_positions() silently swallowed DB errors under WAL contention, so a
     held event's per-event bucket read ~$0 and the cap gave full headroom.
     Fix: `_apply_inmemory_exposure_floor` (re-arms event/module/category from
     the in-memory net_yes book) + retry/log instead of silent return + sizer
     refresh parity.
 (2) PROCYCLICAL cap basis — caps were % of dynamic_equity (incl. UNREALISED),
     so a winning favorite inflated its own cap. Fix: `risk_capital_base()` =
     cash + cost-collateral (NO unrealised), applied to the 3 cap methods +
     reconcile sweep + dashboard/cli display. Operator endorsed the math (Kelly
     mark-to-market is correct only for a LIQUID book; FLB is hold-to-settlement
     + negatively-skewed, so the redeployable/realised base is correct, and a
     per-event cap must not be inflated by that event's own paper gain).
 (3) GATE/SWEEP basis mismatch — sweep on cash, gate on equity → false-flag
     churn. Fix: sweep now uses cash + total_collateral == risk_capital_base.
DEEP AUDIT of the fix (6 subagents total): SOUND, 0 breaches since restart, no
HIGH/CRITICAL introduced, dynamic_equity byte-identical. Two residual holes in
the new floor found + fixed same-PR: cold-cache event key (restart window) and
module/category buckets unfloored — both closed by carrying venue/event/module/
category metadata on the in-memory `_Position` (record_fill + hydrate) and
flooring all three buckets, operating-book-only.
CLEANUP: deleted 3 phantom fills (subagent repro harness wrote to the live DB).
FOLLOW-UPS (latent, FLB-only-live, NOT breach-critical, deliberately deferred):
 - per-category rollup-write-key vs evaluate-read-key (uncategorized↔Sports).
 - migrate FLB/weather/lip `bankroll_fn` dynamic_equity → risk_capital_base
   (coherence only; cap already clamps, ~$6 effect today).
 - floor `<= 0` trigger misses a stale-LOW (non-empty under-count) bucket;
   kept <=0 to keep the normal path byte-identical.
 - stale NULL-id 'submitted' order rows are all PAPER (sims never get a
   kalshi_order_id) → not a live overhang gap; runner owns their lifecycle.

---

## audit-85 (2026-06-16) — FLB allowlist integrity sweep: pull KXT20MATCH + KXVBAGAME

Operator hit recurring "big losses." Diagnosis: the FLB tail (buy-favorite,
win-often/lose-big) is structural + the recent pain is favorite-upsets in a
freshly-added series. On the CLEAN allowlisted universe FLB is +$66.67 / 91% over
34 settled markets; the full-history −$11.85 is dragged by OLD now-excluded leak.

Two series PULLED (research + structural evidence, 0 settled live fills each):
- **KXT20MATCH** (men's domestic/club T20) — ICC-ACU's #1 documented match-fixing
  tier (ECL/ECN/ECS pop-up + micro Indian leagues; fixing aimed at favorites
  losing = informed adverse selection vs a favorite-buyer) + fake-leagues-for-
  betting + correlated rain-void. KXWT20MATCH (women's INTERNATIONALS) KEPT (clean
  top tier; the −$29 there was one normal favorite upset, n=2).
- **KXVBAGAME** — was MISLABELED "volleyball"; actually Vietnam Basketball Assoc.
  (team codes = Vietnamese cities). Minor SEA league = integrity-risk (Sportradar:
  Asia #1 fixing region, basketball #2 sport) + thin/coin-flippy.

Full 33-series research verdict (axes: structure / integrity / favorite-premise):
- CLEAN (top tier): KXNCAAFGAME, KXATPMATCH, KXWNBAGAME, KXNBAGAME (monitor the
  contained Oct-2025 ring), KXNHLGAME, KXMLBGAME (both sparse favorite-band by
  sport variance), KXIIHFGAME (scope top division), KXGBLGAME (Greek Basket
  League, top-tier), and politics control/up-down (KXHOUSE/KXCONTROLH/KXCONTROLS/
  KXVOTEHUBTRUMPUPDOWN/KXHOUSERACE 2-leg).
- WATCH / verify-on-listing (NOT excluded — rare-tail or calibration, not a
  base-rate residual break; over-pruning theoretical tails = overfitting):
  * KXATPDOUBLES / KXWTADOUBLES — integrity fine; format variance (no-ad +
    10-pt super-tiebreak) makes doubles favorites coin-flippier. Wider edge
    floor / validate CLV before scaling.
  * KXIPLFINALS / KXIPLPLAYOFF — structurally safe (reserve day + Super Over +
    table backstop), clean post-2013, but single-elim T20 knockout = thin
    favorite edge.
  * KXNCAASBGAME (softball) — NCAA halted-game tie is a rare $0.50-void residual
    break; not listed now → verify Kalshi tie-settlement before it trades.
  * KXCHESSMATCH — fine IF best-of-N match (forced winner); a single classical
    GAME draws 58–75% = base-rate break. CLAUDE.md says "verified 2-leg"; confirm
    per-market before trusting broadly. Online engine-cheating favors underdogs.
  * KXNFLGAME tie (~0.1%) — already documented/accepted (= favorite loss).
  * KXWT20MATCH washout/no-result may settle $0.50 (partial loss) — minor known
    tail; trade heavy favorites in dry-venue fixtures.
  * GOVPARTY/PRESPARTY/ATTYGEN — NOT listed (0 events); an independent winner
    settles the party-favorite leg to a normal loss (not a $0.50 void) = rare
    upset, not a soccer-style break → not excluded. Re-verify if they list.
  * "KXSENATE" prefix also matches "KXSENATECONFIRM" (confirmation votes) —
    possible scope creep into single-agent-discretionary process; operator review.
- One observation: even clean ATP/WTA occasionally settle "scalar" 75/25 on
  retirements — the normal rare tennis tail, bounded by the per-event cap. Not
  a reason to touch the lane.

Both commits on main: 29a8e9d (cricket), 4d448b1 (VBA). FLB backtest byte-identical
(n_markets=2644, hit 0.976072) both times; 1129 tests; bot restarted live each time.

### audit-85 addendum (2026-06-16) — non-sports / whole-universe clean-binary sweep

Reviewed ALL 445 distinct Kalshi series (every category, not just sports) for
clean-binary FLB eligibility. Method: bucket by structure (leg-count per event:
1-leg yes/no + 2-leg D-vs-R = clean binary; 3+ = multi-outcome partition) × Le
domain × integrity.

VERDICT — the clean-binary FLB universe = sports head-to-head + political
ELECTION/party-control/approval markets. BOTH already allowlisted. No new adds.

The other ~410 series are correctly OUT:
- Multi-outcome / scalar / strike-ladder (92 props + 29 crypto/index/commodity +
  rate-decision ladders KXFEDDECISION/KXCBDECISION* + primaries [multi-candidate]
  + foreign multi-candidate elections KXPERUPRES/KXCOLOMBIAPRES/KX*PARLI) —
  structure breaks the binary residual.
- Weather (15) + Entertainment (49) — Le opposite-direction bias (favorites
  OVER-priced) → FLB loses by construction.
- Speech-act / utterance-mention (denylisted a84); single-agent-discretionary
  endorse/dropout/resign/fire/acquire/IPO (denylisted a84b — insider-informed).
- Esports (10) — integrity + multi-map.
- Policy / legislative / geopolitical event binaries (KXGOVTSHUTDOWN, KXFISAEXTEND,
  KXDEFAULT, KXSAVEACT, KXTRUMPIRAN, KXUKRAINEEU, KXSUPREMECOURTCHARGE, etc.):
  clean STRUCTURE but FAIL the FLB premise — informed/news-driven (not retail-
  longshot), idiosyncratic one-offs (no statistical N), often long-horizon (poor
  annualized EV = the dominant PM cost), adverse selection. NOT Le's election
  domain. Deliberately NOT added.

ONE hygiene fix: KXSENATECONFIRM (Senate confirmation votes) was caught only by
accident via the broad "KXSENATE" prefix (intended for Senate RACES). Insider-
informed legislative process, not a retail election → denylisted (denylist wins;
KXSENATEGAR race stays). 0 live fills. Commit d1d69c3.

NOTES:
- Non-sports politics allowlist is correctly populated but currently near-dormant
  (only KXVOTEHUBTRUMPUPDOWN approval has live fills; races are far-dated/in
  primary phase). General-election 2-leg markets populate closer to Nov 2026.
- Lowercase series (paccc/ewc/enwc/...) are POLYMARKET, handled by the separate PM
  binary classifier (pm_binary_event_tickers) — same election domain, not the
  Kalshi allowlist.
- Considered + rejected adds: KXGOVCA (CA jungle/top-two = same-party risk),
  KXBLUEIOWA (single-state flip, idiosyncratic long-horizon), foreign presidential
  (multi-candidate). Generic GOVPARTY*/SENATE*/HOUSE*/CONTROL* already cover the
  clean election universe.


---

## 2026-06-17 — Deep edge-research pass + live speech-act residue check

**Research (full dossier `notes/research/edge_landscape_2026-06-16.md`, plan
`notes/PLAN_2026-06-17.md`, memory `edge_landscape_research_2026`).** 5-agent pass
(10-paper corpus + ~100 web sources). Verdict: FLB real but DECAYING (Bürgi coef
0.048->0.021 2024->2025) — harvest, prove to n>=200, DON'T scale capital. Durable
solo edge = maker + selection + adverse-selection avoidance, NOT forecasting/arb.
Edge is capacity-capped not capital-capped. Top NEW leads to paper-test: (A)
options-implied basis trade via IBKR MCP [unique data moat]; (B) intra-venue
logical-consistency / term-structure (DISTINCT from removed triangular); (C) FLB ->
flow-selection engine (Bartlett-O'Hara behavioral surplus). All gated DATA-FIRST.

**Live "Trump late-night post" positions (operator asked: allowlisted? big leaks?).**
The market is KXTRUMPTIME-26JUN20 ("what hour will Trump post"), live flb_residual:
- KXTRUMPTIME-26JUN20-H3: NO 6 ct, cost $4.83, yes_mid 0.995 -> mark ~$0.03,
  unrealised ~ -$4.80 (LOST — favorite NO upset; Trump posted that hour).
- KXTRUMPTIME-26JUN20-H4: NO 15 ct, cost $12.15, yes_mid 0.125 -> mark ~$13.12,
  currently ~+$1 (marking positive at last mid; same toxic class).
- KXTRUMPKENNEDYNAME-26-26JUL01: YES 27 ct, cost $24.35 (resolves Jul 1; far-dated).

VERDICT: **NOT allowlisted — explicitly EXCLUDED.** is_allowed_series=False,
is_excluded_series=True for the entire KXTRUMPTIME / KXTRUMP*MENTION /
KXTRUMPKENNEDYNAME speech-act/utterance-mention class (denylisted audit-84,
commit c313efc 2026-06-15 09:42 UTC). These positions were opened 2026-06-14 (and
06-05..06-12 for KENNEDYNAME) — BEFORE the denylist landed, so they are
forward-filter RESIDUE (the allowlist is a forward filter; it stops new entries,
does not flatten existing). **Confirmed NOT an active leak:** ZERO live speech-act
fills after 06-14; running bot (PID 3452, started ~06-16 21:40 UTC, after audit-85)
is on current code and cannot reopen the class.

"BIG LEAKS" EXPLAINED: this speech-act class is EXACTLY what audit-84 removed and is
the canonical toxic universe — FLB buys the favorite (NO ~$0.80 "he won't post/say
X"), wins often but loses big on the upset, and the upset is INFORMED adverse
selection (Trump posts constantly late at night / insiders know topics). Matches
this session's research (Liu 18.5c/$ maker bleed in insider markets; Mitts-Ofir
toxic-flow signature) and project history (KXTRUMPMENTION/KXPERSONMENTION the
negative-CLV series; "politics FLB dead"). Per-event 5% cap bounded each loss
(H3 only -$4.80; historically this class also produced the KXTRUMPMENTIONB cap-breach
outliers, audit-72). ACTION: leave to settle (crossing the spread costs more than the
bounded residual tail). The fix already shipped — the universe is denylisted.


## 2026-06-17 (later) — KXWT20MATCH consistency review -> KEEP ON WATCH (not excluded)

Operator flagged (via push-alert review) a stop-loss breach on KXWT20MATCH and asked
for a consistency call vs the audit-85 men's KXT20MATCH exclusion ("want consistency
but don't want to miss edge; you decide").

DATA (settled live flb_residual, settlement-aware realised P&L):
- KXWT20MATCH: 8 markets, 7 won (88%), 149 ct, net -$20.06, CLV -$0.135/ct.
  The ENTIRE loss is ONE market: KXWT20MATCH-SRINZL-SRI -$29.14 (Sri Lanka/NZ, BOTH
  full ICC members = a normal favorite-upset, not a fixing signature). Other 7 markets
  all small wins (~+$9 total).
- Clean baseline (allowlisted ex-cricket): 35 mkts, 33 won (94%), 718 ct, +$101.38,
  +$0.141/ct.
- KXT20MATCH (men's, excluded a85): 94 mkts listed, 0 live fills ever (excluded on the
  TIER LABEL, no data).

DECISION = KEEP allowlisted, ON WATCH (do NOT exclude). Reasons:
1. CONSISTENCY actually points to KEEP. The project's tier principle (post-a85) is
   "international/top-tier = clean = keep; domestic/club/lower-tier = integrity = cut"
   (ATP main STAYS / ITF+Challenger OUT; men's domestic KXT20MATCH OUT). KXWT20MATCH =
   women's INTERNATIONALS (national teams, ICC-sanctioned) = the clean side of that
   line. a85 already reasoned this explicitly and kept it. Excluding would BREAK the
   principle + flip-flop a 1-day-old reasoned call.
2. The -$20 is n=8 with ONE outlier on a full-member matchup = normal FLB bounded tail,
   NOT proof of a toxic tier (strategy_tuning_discipline: high bar, "overfit to n=21
   once"). The clean book also has losers (2/35).
3. "Don't miss edge": cutting forfeits a possibly-real World-Cup-window clean edge on
   thin evidence; the asymmetry doesn't favor cutting a CLEAN-tier series the way it did
   for the integrity-flagged men's/tennis tiers.

RE-JUDGE TRIGGER: exclude if (a) n>=15 settled markets AND CLV still negative, OR (b) a
2nd single-market loss > $15 (a clustered-tail / fixing pattern, not isolated upset).
Until then it trades on the clean-international-tier classification.

NOTE: KXWT20TEAMTOTAL (6 mkts, scalar team-runs LADDER = multi-outcome) is correctly
NOT allowlisted (doesn't match the KXWT20MATCH prefix). Leave out.

ALERTS-SYSTEM verdict (same session): push noise FIXED (a76 working — benign 1-ct
rounding -> WARNING reconciliation_rounding_drift, not pushed). Only 2 legit CRITICAL
pushes in 4 days; today's WNBA Δ-9 was transient fill-ingestion lag, self-healed
(drift=0). Watch reconciliation_fill_backfilled for repeats (would mean a real WS
user_fills gap). No kill-switch/crash/bankroll-mismatch alerts.

---

## audit-86 (2026-06-18) — deep audit + whole-plan breakdown + WS-B/C1 execution

Operator: "deep project audit, verify FLB built right, check all strategies + data,
decide what to do next." Then: "decide the best way to move forward with the entire
plan, break it down so each part gets focus, then execute."

### Audit verdict: SOUND
- 1138 tests pass (+8 new). FLB backtest healthy (94.5% hit / 524k mkts; the
  byte-identical regression guards stay green). `readiness` GO (allowed-universe
  n=138 @ +$0.1016/ct), `killcheck` 0/3, reconcile clean (benign ≤1ct rounding +
  settlement-lag only). Live path clean: last 24h fills 100% allowlisted; denylist
  holding post-restart (audit-84/85). Only flb_residual + manual_flatten touch real
  money in 30d. The 06-17 WNBA Δ-9 critical self-healed; the 06-16 SRINZL stop-loss
  alert was the cap-bounded upset below.

### FLB (live): healthy, decaying, on track
- Allowed-universe +$93/90d, +$0.1016/ct. WNBA +$61 (100%), ATP +$29. Weekly decay
  slope −0.02/wk (W25 ≈ flat) — harvest-not-scale, as the research said. Racing to n≥200.

### KXWT20MATCH (−$20.06, flagged NEG): WATCH, do NOT exclude
- It is ONE upset (SRINZL −$29.14); the other 7 of 8 settled markets won + were
  positive (+$9). Structural win-often/lose-big FLB tail, not toxicity. Excluding on
  n=8 markets / 1 upset violates the anti-overfitting bar ([[strategy_tuning_discipline]]).
  Re-judge at ~15-20 settled markets. (This was the operator's "recurring big losses"
  — it's the bounded tail, not a leak.)

### flb_underconfident (paper): DISABLED
- 0 fills EVER on its intended clean universe (KXVOTEHUBTRUMPUPDOWN/KXHOUSERACE) —
  mid-band [0.55,0.75) politics is too thin until midterm season. Entire history
  (−$61.81 / 40 mkts) is now-denylisted speech-act leak (KXTRUMPMENTIONB −$58). It
  produced false −35208% Sortino noise on operator surfaces. Disabled (paper,
  reversible). RE-ENABLE near Nov-2026 midterms when KXHOUSERACE lists in-band.

### Plan breakdown → `notes/EXECUTION_PLAN_2026-06-18.md`
Sequenced the PLAN_2026-06-17 queue into focused workstreams (WS-A..E) with explicit
GO/NO-GO gates; data-first spikes gate every build; FLB live path untouched.

### WS-B (P2 logical-consistency): EXECUTED → NO-GO
- Built `src/research/consistency_scan.py`. Found cumulative-ladder inversions are a
  locked atomic arb, scanned `price_history` with three rigor filters (Σ-YES
  bucket-vs-cumulative discriminator — killed a KXCOPPERD false GO; 90s simultaneity;
  ≥2-snapshot persistence). Result: 8 capturable locks, ALL in zero-capacity thin
  exotics (Creed/fragrance/Brazil-inflation); **0 in any liquid index/crypto ladder**
  (KXINXMAXMM/S&P well-arbed). NO-GO — consistent with the triangular_arb removal.
  Reusable if the index universe is ever subscribed with depth.

### WS-C1 (P1 options-basis foundation): EXECUTED
- Built `src/research/options_basis/breeden_litzenberger.py` — risk-neutral digital
  P(S_T>L)=−e^{rT}∂C/∂K, pure-Python, validated vs analytic Black-Scholes N(d2)
  (8 tests). IBKR MCP confirmed working (SPX 416904 CBOE) but interactive-only
  (C3's logger needs a direct IBKR client). **Settlement-matching refinement:** only
  compare options digitals to Kalshi TERMINAL-close binaries; KXINXMAXMM is a
  period-MAX/barrier payoff, NOT comparable. Live divergence logging (C2) starts next
  US RTH (markets closed overnight this session).

### Next: WS-C2 (live options-basis log) → WS-D (FLB flow-selection) → WS-E.

---

## audit-86 cont. (2026-06-18) — WS-C2 options-basis harness built (P1)

Started WS-C2 (the live half of the options-implied basis spike). Markets closed
overnight, so built + validated the measurement harness; live logging starts next RTH.

- **Target verified live = KXINXU** ("S&P 500 above K at 4pm EDT", greater_or_equal
  ladder, settles on the official 4pm close). LIQUID (ATM 7500 = 38k vol/37k OI),
  `quadratic` fee → $0 MAKER fee, clean monotone CDF. The deep capacity P1 wants.
  MAX/MIN siblings EXCLUDED (barrier payoffs, not B-L-comparable).
- **Options match = SPXW (PM-settled)** matching expiry. SPX=IBKR 416904 CBOE.
- **IBKR MCP gives underlying only** (spot + implied_vol_underlying), NO chain, and is
  interactive-only → v1 = single-vol BS digital (me-fed spot+IV at RTH); v2 production =
  direct IBKR client → full chain → Breeden-Litzenberger.
- Built `src/research/options_basis/basis_monitor.py` (autonomous Kalshi fetch + pure
  compute + JSONL log + stale-spot rail) + 3 tests. Dry-run validated end-to-end; the
  stale-spot rail correctly flagged the overnight is_close (7420 vs Kalshi ATM 7500).
- **Accounted for** (full dossier `notes/research/options_basis_ws_c2_2026-06-18.md`):
  apples-to-apples risk-neutral (gap = real mispricing, no risk-premium adj); IV-horizon
  bias (30D≠0DTE → trust mean-reversion/lead-lag not static gap); skew (near-ATM only in
  v1); forward/dividends; maker cost = spread+AS not fee.
- **GO/NO-GO recipe:** near-ATM over several RTH sessions — (a) |gap| > maker cost,
  (b) Kalshi follows options (fade-able) vs options follows Kalshi (toxic), (c) sim maker
  CLV > 0. GO → paper module (audit-24 P3, direct IBKR client).
- **NEXT: at the next US RTH (13:30 UTC)** run the basis_monitor with a live SPX
  snapshot, repeat across the session, then analyze the log.

1141 tests green. Live money path untouched (research only).

---

## audit-86 cont. (2026-06-18 RTH) — WS-C2 live run → P1 SHELVED

Ran the options-basis monitor live at the US open. The data-first spike did its job:
for ~zero cost it established that P1 is not a cheap win and pulls toward the wrong lane.

Findings:
1. First live snapshot exposed 2 bugs (fixed/committed): event selection grabbed the
   thin 11am hourly (now max-volume event); T annualized in CALENDAR not TRADING time
   (~2.3x sigma error intraday → fake gaps). Added `_trading_time_years`.
2. **IBKR SPX feed is 15-min DELAYED** (snapshot last.ts 16.2 min behind wall-clock).
   A 15-min-stale spot cannot measure a sub-1% intraday basis; the 20pt "divergence" was
   just the SPX move over the delay. Added a `--asof-epoch` feed-lag guard (refuses to
   log >3min stale).
3. No free salvage: weekly/monthly S&P terminal binaries (KXINXM/W/B/EOYCLOSE) have 0
   open markets; the only liquid Kalshi S&P terminal contract is the same-day 0DTE
   (KXINXU 124k vol), which REQUIRES real-time data.
4. The one delay-aligned snapshot showed near-ATM EFFICIENCY (Kalshi ~ options within
   maker cost); tail gaps were the flat-vol model missing skew. Mild evidence against a
   large basis.

VERDICT: **P1 SHELVED.** Testing it needs paid real-time SPX + real-time SPXW chain + a
direct IBKR client, and the only-liquid contract is 0DTE index — a fast, data-armed,
HFT-adjacent lane opposite to our proven slow/patient maker-selection edge. Gate P1 on a
deliberate paid-data decision. The B-L + monitor + analyzer harness is built/tested/ready
if real-time data is ever obtained.

NEXT: **WS-D (FLB flow-selection)** becomes the top NEW-work priority — squarely in our
wheelhouse. Measure on accumulated data first (read-only), then wire into FLB via
Section-J. Keep harvesting FLB (WS-A).

---

## audit-86 cont. (2026-06-18) — WS-D FLB flow-selection (data-first) → DATA-BLOCKED

Built `src/research/flb_flow_selection.py` (read-only): per-series ADVERSE-SELECTION
proxy = post-fill drift of the favorite's yes-eq mid (from price_history) vs realized
CLV — testing whether a LEADING flow-quality signal could let FLB quote more where flow
is benign / withdraw where toxic (Bartlett-O'Hara), beyond the reactive allowlist.

Result — UNDERPOWERED / DATA-BLOCKED:
- price_history retention is ~5 days, so post-fill drift exists for only the last ~5d of
  fills → 7 series with drift coverage. corr(drift, CLV) swung +0.31 → -0.42 just from a
  CLV sign-convention fix → noise-dominated, confounded by domain composition (mention
  markets happen to have negative drift + high CLV at n=7). Cannot conclude.
- Fixed a CLV sign bug en route (must use flb_shadow's action/side-aware edge, not a
  naive favorite-buy assumption); pinned with a regression test (yes- and no-side
  favorites bought at 0.90 both score +0.10/ct).

VERDICT: flow-selection is NOT buildable yet — we lack post-fill drift HISTORY. The
binding constraint is price_history's 5-day retention. NEXT ACTION (own change, touches
runner/db so do it carefully): instrument a targeted longer-horizon post-fill drift
capture for FLB-filled tickers (keep their price path ~30-60min post-fill, or a small
dedicated table), accumulate ~3-4 weeks, then re-run flb_flow_selection. Do NOT build the
flow-selection layer on 7 confounded series. The measurement harness is ready for re-run.

1147 tests green. Read-only; FLB live path untouched.

---

## 2026-07-04 · PROJECT SHUT DOWN — FLB killed by its own criteria, all positions flat, funds withdrawn

Operator: stopped the bot after continued losses; instructed flatten +
shutdown. Asked for a verdict: **AGREE** — this is the pre-agreed
stand-down, not a judgment call.

Why this is the criteria-driven outcome:
- **flb_residual BREACHED its kill criteria on 2026-07-04T00:02Z**
  (3 consecutive weeks: hit_rate < 85% AND weekly Sortino < 0 AND
  ann_return_on_locked_capital < 1%) and was auto-disabled
  (`logs/disabled_modules.json`, source=kill_criterion).
- The 2026-06-21 decision above set the explicit tripwire: "if W26 is
  also negative + sub-85% → STAND DOWN." It was. The edge decay flagged
  in audit-65a/68 (harvest-don't-scale) completed.
- audit-86 had already concluded the new-edge hunt was exhausted (all
  three spike workstreams negative/blocked). With FLB dead there is
  nothing left to run; every other module was already disabled/parked.

Shutdown actions (2026-07-04, this session):
- Flattened all 4 remaining live positions. KXATPMATCH-26JUL05SAFDJO-SAF
  closed via `pmq flatten --live` (buy-back 27 @ $0.16 vs $0.18 entry);
  KXWNBAGAME-26JUL03CHILV + KXATPMATCH-26JUL04FRISON settled on their own
  (games already played); KXPLATNERDROPOUT-26 closed via a manual 3¢ IOC
  (35 ct filled at the 2.1¢ ask; entry 6.33¢ short — profit).
  NOTE (bug, if ever revived): `cli.cmd_flatten` quantizes the limit to
  $0.01 ticks, so a sub-cent ask (2.1¢) rounds DOWN to 2¢ and the IOC
  misses. Fix before reusing on sub-cent books.
- **Kalshi verified ALL FLAT, 0 resting orders. Final cash $563.35**,
  withdrawable. Polymarket.US was paper-only throughout (no real money).
- Killed infrastructure: scheduled tasks "pmq supervisor" (autostart) and
  "pmq health probe" DISABLED (not deleted — reversible; the probe would
  otherwise push stale-heartbeat alerts forever); both stray dashboard
  processes stopped; stale `logs/_runner.pid` removed; no python
  processes remain.
- **Fail-safe: project `.env` set `KALSHI_MODE=paper`** (was live). Even
  an accidental `pmq start` now cannot place real orders — P6 gates every
  write on mode, and no MODE var exists in `.env.master`/shell env to
  override it.

Standing obligations / re-entry notes:
- **KEEP the repo + `db/pmq.sqlite`: the `fills` table is the tax record**
  (net trading income is reportable even with no 1099-B — see
  `notes/tax_legal_reference.md`).
- Re-entry hooks if ever revisited: flb_underconfident near the Nov-2026
  midterms (KXHOUSERACE in-band); WS-C options-implied basis if paid
  real-time SPX data is ever obtained. To resume live: revert
  KALSHI_MODE, re-enable modules deliberately, re-run the P6.c
  forward-test gate from scratch — treat all pre-shutdown forward-test
  history as expired.
