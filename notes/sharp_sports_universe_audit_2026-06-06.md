# Sharp sports MM — universe + rate-limit + confidence audit (2026-06-06)

Follow-up to the operator's challenge: "Kalshi and PM should list MUCH more sports
than that. Find and solve. Work around Odds-API limiting + all other API limiting.
How confident are you this Reddit strategy has an edge? What else to worry about?
Audit for strategic/operational/thesis issues."

## 1. The universe bug — FOUND + SOLVED

**My earlier claim "Kalshi doesn't list major-league game-winners" was FLATLY
WRONG** (and the FLB allowlist already disproved it — KXMLBGAME/KXNCAABBGAME were
right there). The real cause was a discovery mistake I will not repeat:

- **Mistake A — I read the wrong source.** The prefetcher read `market_mids`
  (SUBSCRIBED markets only, ~56k tickers dominated by ONE 163k-row esports
  series), not the Kalshi universe. The league config only had WNBA+tennis, so
  WNBA was the only thing reachable.
- **Mistake B — paging all markets to "discover" is broken.** `get_markets(status=
  open)` is starved by the giant esports series (200k cap consumed before reaching
  the real sports). The RIGHT discovery call is **`GET /series?category=Sports`**
  → **2,139 sports series**, including KXMLBGAME (38 live events), KXNBAGAME,
  KXNHLGAME, KXNFLGAME, 49 basketball / 87 soccer / 17 tennis / etc.

**The fix (shipped):**
1. **Runner sports universe probe** (mirrors the weather probe): for each modeled
   series, `GET /markets?series_ticker=X` → subscribe its near-dated game markets
   → WS books → `market_mids` → the prefetcher now SEES them. VERIFIED LIVE:
   `sports_universe_probed n_tickers=76`, 76 MLB markets now in market_mids,
   probs.json populated with 36 MLB legs (sharp fair values summing to 1.0/game).
2. **League config expanded** to the mappable 2-WAY head-to-head leagues:
   **MLB + NFL (all team codes CROSS-VERIFIED both ways against live data),
   NBA + NHL (canonical, live-verified where a game was live), + WNBA + ATP/WTA.**
3. **General lesson encoded** in event_map docstring: discover via `/series`, not
   market paging; never trust `market_mids` as "the universe."

**Deferred (documented, NOT "missing"):**
- **Soccer (87 series)** — 3-WAY (home/draw/away); our de-vig + 2-leg model are
  2-way; a draw settles the favorite leg to 0 (the audit-61 leak). Needs 3-way
  support. This is the single biggest remaining breadth lever.
- **NPB / KBO baseball** (live now) — need to verify Japanese/Korean team codes
  against a full slate first (safe-on-miss, but build it right). High-value next.
- Doubles / exact-score / totals / spreads / NCAA custom codes — not binary winner.

## 2. Rate limiting — WORKED AROUND (Odds API + Kalshi)

The Odds API free tier is ~500 credits/MONTH (≈16/day). The old provider logged
`x-requests-remaining` but enforced NOTHING — a 90-min loop over ~7 leagues would
have exhausted it in days. Now every credit-spending call goes through a
**persistent, restart-safe** guard (`data/odds/odds_state.json` + per-sport cache):

- **RESERVE** (`ODDS_MIN_REMAINING`, default 50): once remaining ≤ reserve, NO
  network calls — serve cache, log CRITICAL. Degrades to no-trade, NEVER overage.
- **PER-SPORT THROTTLE** (`ODDS_REFETCH_MIN_SECONDS`, default 6h): a league's odds
  refetch at most this often; cache served in between (a pre-game sharp line a few
  hours old is still a sound maker fair value). Bounds spend regardless of loop
  frequency. VERIFIED: re-running the prefetch spent **0 new credits** (448→448).
- **/sports CACHE** (`ODDS_SPORTS_TTL_SECONDS`, default 6h): tennis tournament
  discovery reuses one cached list instead of paying per prefix.
- **LOOKAHEAD** (`ODDS_LOOKAHEAD_HOURS`, default 30h): only spend a credit on a
  league with an IMMINENT game — so NFL-in-June (games in Sept) costs 0 until the
  season nears. This is what keeps daily spend near the budget.
- The strategy staleness gate was raised to 7h to match the throttle (honest
  `as_of` = real odds time, stamped from the provider cache).

**Net:** with the lookahead pruning out-of-season leagues, in-season usage is ~the
free budget; the RESERVE makes exhaustion impossible (worst case: stop trading, not
overage). For full multi-league breadth the operator should get a paid Odds plan —
the guard protects either way. **Kalshi:** the new probe adds ~7 `get_markets`
calls per watchlist refresh (negligible vs the token-bucket budget; the client
already handles 429s); the runner's existing refresh cadence is unchanged.

## 3. How confident am I this has an edge? — LOW-to-MODERATE, and honest

I am **far more confident the MACHINERY is correct than that the EDGE clears costs
net.** Reasoning:
- **For it:** P1 (execution > forecasting) + P3 (trust sharp de-vig) are
  well-grounded; the sharp consensus is the best public fair value; retail on
  Kalshi/PM genuinely misprices vs it; maker + LIP rebate stacks income.
- **Against it:** (a) liquid markets are EFFICIENT — the live WNBA check was 2.1¢
  (below the 4¢ floor), and Kalshi increasingly tracks the sharp line; the edge is
  only in less-liquid / new-listing / pre-convergence moments. (b) **Adverse
  selection is the maker's core enemy** — you get filled precisely when the line
  moves against your quote (injury news, a sharp move you haven't ingested). (c)
  It's a KNOWN, somewhat crowded play (de-vig-Pinnacle bots exist). (d) The Reddit
  user's "thousands of orders/day" VOLUME almost certainly leans on the
  integrity-toxic ITF/Challenger tennis we EXCLUDE on principle — so we may be
  keeping the discipline but forfeiting the volume that made it pay for them.
- **My estimate:** ~30-45% that the CLEAN universe (majors + main-tour tennis)
  produces positive net CLV after adverse selection over n≥30 settled paper fills.
  This is a genuine, FALSIFIABLE paper test — exactly what P6 is for. If the
  forward-test CLV is flat, the honest verdict is "the clean subset is efficient;
  the edge needed the toxic volume we won't take," and we stop. No capital risk
  either way (PAPER + forward-test-gated).

## 4. What else to worry about / do (the real risk list)

1. **Adverse selection monitoring** — extend the LIP-MM adverse-selection tracker
   (fill_price vs mid_t+5min) to sports_model so we SEE if fills cluster on
   line-moves-against-us. The single most important diagnostic for a maker.
2. **Settlement-rule alignment per league** — KXMLBGAME (full game) ↔ Odds h2h
   moneyline = aligned; but verify postponed/suspended (Kalshi may void), F5-vs-
   full, tennis retirement (Kalshi → advancer; Odds → match winner). A mismatch
   = a "right fair value, wrong settlement" loss. Audit before any live.
3. **Doubleheaders** — same teams + same date, 2 games; our codes+date match can't
   tell them apart. The uniqueness guard makes it SAFE (2 odds events same date →
   ambiguous → no trade), but if odds lists only one, both DH Kalshi events get
   it. Monitor via `sports_fair_odds`.
4. **Event-mapping residual** — the asymmetric date window killed the gross
   series over-match (30→18 on a 15-game slate), but a ±1-day-forward
   ambiguity remains for a Kalshi event whose same-day odds aren't listed. The
   `sports_fair_odds` table + unmatched-event logging are the monitoring surface.
5. **Postponements** — a postponed Kalshi market with a resting paper quote; the
   staleness gate (7h) + hold-to-settle + the runner's settle/cancel reconcile
   bound it. Watch.
6. **Premise validation FIRST, fills second** — read `sports_fair_odds`: is our
   de-vigged fair value actually PREDICTIVE of settlement (calibration)? If the
   sharp consensus doesn't predict Kalshi settlement, the whole thesis is void —
   check this before reading any CLV.

## 5. Strategic / operational / thesis verdict

- **Strategic:** scope is now CORRECT (the mappable major 2-way universe, clean
  flow) and the architecture SCALES to any added league (config + probe). Do NOT
  scale capital before the edge is proven on n≥30 settled (same discipline as the
  FLB-edge-shrinking verdict). Soccer (3-way) is the next breadth build; NPB/KBO
  the next quick add.
- **Operational:** PAPER + forward-test-gated + budget-guarded + safe-on-miss +
  staleness-gated; the runner probe is gated on sports_model-enabled; **FLB
  live-money path untouched, backtest byte-identical; 1000 tests green.** Sound.
- **Thesis:** HONEST and falsifiable. The clean universe may be too efficient to
  pay; we've deliberately excluded the toxic volume that likely funds the Reddit
  user. The paper forward test + premise validation decide it. The machine is
  built right; whether the edge exists net is the empirical question we now test.
