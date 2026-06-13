# Allowlist thesis framework + PM forward-test audit (2026-06-07)

## Part 1 — The allowlist must be THESIS-driven, not P&L-driven

Operator question: should our realised winners/losers decide what's in the
allowlist? **Answer: no — the allowlist is built on thesis (research +
structure), and our per-series P&L is mostly noise.** Reasoning:

1. Per-series samples are tiny (1–20 markets each). A series at +$20/100%
   on 8 markets is not statistically distinguishable from one at −$5 on 3
   markets given the underlying variance. Including/excluding on that = a
   classic overfit to noise that won't generalise.
2. FLB (favorite-longshot bias) is a STRUCTURAL/behavioural regularity
   documented across thousands of markets (Bürgi/Deng/Whelan 2025; Le 2026
   politics domain). If the thesis says the bias holds for a *family* of
   markets, ALL members of that family belong — regardless of how our 3
   sampled markets happened to settle.
3. Symmetry test: if we won't let +$18 of integrity-tennis P&L include it,
   we also can't let +$20 of ATP-main P&L "prove" ATP-main. Both are IN/OUT
   on the THESIS (clean major-tour sport vs documented-fixing minor tour),
   not the number.

**The one exception** — P&L matters when it FALSIFIES the thesis. FLB
requires the favorite to be genuinely UNDER-priced (win MORE than implied).
A structurally-valid series where the favorite wins far BELOW its implied
probability is a thesis VIOLATION, not variance. (KXBOXING's 3-of-9 / 33%
is that signature — but the *decision* below rests on structure, with the
number only corroborating.)

### Inclusion criteria (thesis)
- **Binary head-to-head structure** — exactly 2 mutually-exclusive outcomes,
  one clear favorite, no draw/tie leg. (Spreads, totals, props, outright
  fields, 3-way soccer, continuous strike ladders → the favorite-longshot
  framing doesn't exist → OUT.)
- **Domain where FLB holds with the RIGHT sign:**
  - Clean, major, competitive SPORTS head-to-head (the classic FLB domain).
  - Binary POLITICS (Le 2026: politics favorites under-priced, strongest in
    the 0.55–0.85 band).
- **Low integrity risk** — the favorite must actually be the favorite.

### Exclusion criteria (thesis)
- Non-binary structure (above).
- Wrong-sign domains: weather, entertainment (Le 2026 opposite-direction).
- Efficient/informed markets: crypto/index/FX/commodity ladders (no
  behavioural FLB; arbitraged).
- **Integrity-compromised**: documented match-fixing or a structurally weak
  favorite premise → informed adverse selection a favorite-buyer can't hedge.

### Decision executed (audit-67-followup-8)
- **REMOVE KXBOXING** (allowlist 31→30; also denylisted). Combat sports break
  the favorite premise — a single KO/punch ends the bout, so even a dominant
  favorite has a much lower + noisier true win prob than a tennis #1 or an MLB
  team — and boxing has documented judging/integrity issues. This is exactly
  why **UFC/MMA/Bellator were already excluded**; KXBOXING being IN was the
  lone combat-sport inconsistency. Removed on the thesis (consistency +
  weak/fat-tailed favorite premise + integrity), NOT the 33% sample.
- **KEEP the integrity-tennis (ITF/Challenger) EXCLUDED**, even though it was
  +$18.9 profitable on our sample — that P&L is exactly the small-sample noise
  the operator said shouldn't factor. ITIA documents fixing concentrated in
  those tiers; a thrown favorite is informed adverse selection. Main-tour
  ATP/WTA stays IN (clean, high-scrutiny — the favorite premise holds).
- **KEEP** all clean major sports (MLB/NBA/NHL/NFL/NCAA/WNBA/IIHF games,
  IPL/T20 cricket, ATP/WTA main+doubles) and binary politics (HOUSERACE +
  the mention/apology/name/endorse/dropout single-event markets — binary,
  Le's domain; softest thesis tier but structurally sound).

### Honest limits
- The audit only covers series the bot has TRADED. Newly-added series
  (NBA/NHL/NFL game winners) have ~0 settled fills; there may be untraded
  thesis-valid series we're missing (e.g. draw-free knockout soccer — needs
  2-leg structural verification before adding, per audit-61).
- "Best list" = best given the thesis + the live universe we can see. It is
  NOT a P&L-optimised list, by design.

## Part 2 — PM forward-test audit: PM is NOT forward-testing (and it's not config)

**Finding: 0 PM activity all-time** — 0 PM fills, 0 PM signals, 0 PM orders,
**0 pm_trades ever**. Yet the PM universe IS viable (14 genuine binary in-band
events: House midterms, NBA-champ-finals, Senate/Gov primaries).

What WORKS (verified from live logs + code):
- PM WS connects + subscribes (`pmus_subscribed`).
- The binary-event classifier works (`pm_binary_events_classified
  n_binary_tickers=64`).
- The PM watchlist is built correctly: `flb_eligible=30, flb_chosen=30`
  — 30 FLB-eligible PM markets (incl. the in-band binaries) are chosen,
  registered in `self._markets`, and subscribed (`pm_ws.add_tickers`).
- `_on_pm_book` dispatches to all strategies (incl. FLB) for subscribed
  tickers; FLB's PM eligibility gate + bands are correct.

So the allowlist/classifier/eligibility/subscription are all CORRECT — this
is **not** a config or allowlist problem, and PM is already wired to trade
the same binary edge as Kalshi.

**The blocker: PM .US WS delivers no market-data or trade messages.**
- `pm_trades = 0` all-time → the PUBLIC-TRADE channel delivers nothing.
- 0 PM tickers updated ≥5× in 2h → the BOOK channel isn't streaming either
  (the 591 PM mids in `market_mids` are from the periodic observe-only
  universe_sweep REST pull, not a live subscribed WS feed).
- Consequence A: FLB's `on_orderbook` rarely fires on fresh PM data → 0
  signals.
- Consequence B (independent): paper maker fills simulate AGAINST public
  trades; with `pm_trades=0` a quoted PM paper order can NEVER fill — so even
  if signals emitted, the forward test couldn't accrue a single fill.

This is a runtime DATA-DELIVERY integration issue (the PM .US public WS isn't
sending data after a "confirmed" subscription), not something fixable by
static config edits — and editing the live PM WS path blind risks breaking
the connection. **Recommended debug (next live session):**
1. Capture raw PM WS frames after `subscribe_market_data()` /
   `subscribe_trades()` — does PM send ANY `market_data` / `trade` frames, or
   only the subscription ACK? (Determines: PM-side silence vs our parser
   dropping frames vs wrong subscription payload.)
2. If PM .US genuinely has near-zero public-trade volume (small regulated
   DCM), the paper-fill model needs a PM-appropriate variant: fill a resting
   maker quote when the BOOK mid crosses it (REST-polled every 60s already
   exists for sanity), not only on a public trade. That unblocks forward-test
   fills without depending on a sparse trade firehose.
3. Verify the WS subscription payload shape against
   `research/polymarket_us_docs/` (subscription_type ints, market_slug list).

Until the PM WS delivers data, **PM cannot forward-test regardless of strategy
config** — the strategy side is correctly configured and PM-aware; the gap is
the live data feed.
