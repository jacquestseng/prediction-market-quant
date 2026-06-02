# FLB universe: denylist → allowlist decision (research-grounded, 2026-06-01)

> **IMPLEMENTED audit-59.** The structure-based allowlist is now live in
> `flb_config.py` (`ALLOWED_SERIES_PREFIXES` / `is_allowed_series()`). Note:
> the seed list below had 3 wrong entries (KXTRUTHSOCIAL stock ladder,
> KXTRUMPPHOTO conjunction, KXNBA1HWINNER in-play) that are actually
> denylisted non-binary money-losers — they were caught and omitted on
> implementation.

**Decision: ALLOWLIST, but STRUCTURE-based (series-family), not category-based.**
A pure category allowlist does NOT work (proven below). Keep the denylist as a
secondary safety net. Rationale is grounded in Bürgi 2025 + Le 2026, not vibes.

## What the research actually says (read this session)

**Bürgi 2025 (favorite-longshot on Kalshi):** "contracts with prices above 50c
earn a small positive rate of return ... a clear favorite–longshot bias:
low-price contracts win far less often than break-even, while high-price
contracts win more often and yield small positive returns." Holds across
"a wide range of categories," but **the average Kalshi contract returns −20%**
— the edge is thin and lives specifically in BUYING the high-priced FAVORITE of
a BINARY market. The bias "worsens with time to expiration."

**Le 2026 (domain decomposition) — the load-bearing filter:**
- **Politics**: persistent UNDERconfidence, prices compressed toward 50% →
  favorites UNDERpriced → BUY favorites. ✅ Strongest FLB domain.
- **Sports**: well-calibrated at short–medium horizons (slope 0.90–1.10),
  UNDERconfident beyond 1 month (slope 1.74) → favorite-longshot edge present
  but THIN short-horizon; better at longer horizons. ⚠️ Binary MATCH only.
- **Weather & Entertainment**: OPPOSITE pattern (overconfident, prices too
  extreme, slopes 0.69–0.97) → FLB thesis REVERSES. ❌ Never trade in FLB.
  (already filtered via `is_le_opposite_direction_bias_category`.)
- Favorite-longshot is a BINARY-market phenomenon (horse-race origin: one
  favorite vs a field of longshots). A multi-outcome "field" market priced at
  0.84 for one entrant is the LONGSHOT-overpriced side, not a binary favorite.

## Why CATEGORY alone fails (proven via live Kalshi this session)
Same category, opposite outcomes:
| market | category | result |
|---|---|---|
| KXWTAMATCH (loser −$24) vs KXATPMATCH (winner +$10) | both **Sports** | — |
| KXPGATOUR golf outright (loser −$22) vs KXIPLFINALS (winner) | both **Sports** | — |
| KXFEDGOVMENTION (loser −$6.5) vs KXTRUMPMENTION (winner +$3.5) | both **Mentions** | — |
| KXAPRPOTUS ladder (loser −$17.5) vs KXTRUTHSOCIAL (winner) | both **Politics** | — |
The discriminator is **market STRUCTURE** (binary head-to-head vs
multi-outcome field/ladder/conjunction), which Kalshi's `category` does not
encode. So the allowlist must be at the SERIES-FAMILY level.

## The design (for next session to implement)

**Hybrid gate, in order:**
1. **Le-domain block** (already exists): skip weather/climate/entertainment.
2. **NEW structural allowlist** `ALLOWED_SERIES_PREFIXES` — FLB trades a series
   ONLY if its prefix is on this list. Seed from research + the empirical
   winners (83% hit on these):
   - Politics binary: `KXTRUMPMENTION`, `KXTRUMPMENTIONB`, `KXLASTWORDMENTION`,
     `KXHEARINGMENTION`, `KXTRUTHSOCIAL`, `KXTRUMPPHOTO`, `KXTRUMPTIME`,
     `KXVOTEHUBTRUMPUPDOWN`, `KXNBAAPOLOGY` (binary mention-style).
   - Sports BINARY head-to-head MATCH: `KXATPMATCH`, `KXATPCHALLENGERMATCH`,
     `KXITFMATCH`, `KXITFWMATCH`, `KXWTACHALLENGERMATCH`, `KXIPLFINALS`,
     `KXIPLPLAYOFF`, `KXCONMEBOLLIBGAME`, `KXNBA1HWINNER`, `KXINTLFRIENDLYGAME`,
     `KXWNBAGAME`.  (binary game/match winner only)
   - NOTE: deliberately EXCLUDE from the allowlist: KXWTAMATCH (empirically
     the worst tennis upset magnet — WTA has higher upset variance than ATP;
     net −$24 on 4 markets; revisit with more data), all outrights/fields
     (golf KXPGATOUR, NASCAR), exact-score conjunctions (KXNBASERIESSCORE),
     spot-price ladders (KXTRUEV/KXINXU/KXAPRPOTUS-ladder), Fed-speak
     (KXFEDGOVMENTION), props/spreads/totals (already in denylist).
3. **Denylist stays** as defense-in-depth: even if a series is allowlisted,
   an excluded prefix still blocks (catches a mislabeled sub-series).
4. **Per-event 5% cap stays** — it bounded every one of the 6 losers to
   ≤$24, which is exactly its job.

**Why keep BOTH lists:** the allowlist prevents NEW unknown series from ever
trading real money unvetted (the actual leak); the denylist is a belt-and-
suspenders for a known-bad sub-series that shares an allowlisted prefix.

**Opportunity cost (operator's concern "don't want to miss opportunities"):**
the allowlist is conservative by design — it WILL skip some genuinely-edged new
series until vetted. Mitigation: a new series shows up in the dashboard's
universe-scan as "seen but not allowlisted" so you can review + add it
deliberately (a known, surfaced decision — not a silent miss). This trades a
small amount of upside for eliminating the −$104 tail. Given FLB is unproven at
n=65 and bleeding on the tail, that's the right trade until edge is proven.

## Implementation checklist (next session, follow CLAUDE.md §J)
1. `pmq backtest flb_residual` → capture baseline metrics FIRST.
2. Add `ALLOWED_SERIES_PREFIXES` + `is_allowed_series()` to flb_config.py.
3. Gate the FLB universe in flb_residual.py: `if not is_allowed_series(series)
   or is_excluded_series(series): skip`. Place AFTER the Le-domain block.
4. Add regression tests: allowlisted series trades; non-allowlisted skips;
   denylisted-but-allowlisted still skips; the 6 historical losers all skip.
5. Re-run backtest + full suite; compare flb_band_breakdown on /analyze.
6. Surface "seen-but-not-allowlisted series" in the universe-scan dashboard
   so opportunities are reviewable, not silently dropped.
7. Promote with `pmq` per §J; FLB stays the only live module.
