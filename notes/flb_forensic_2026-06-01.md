# FLB forensic — why did equity drop? (2026-06-01)

**Operator question:** "Portfolio at ~$426 equity, FLB lost ~$75, I'm confused
— FLB worked fine in testing and in kalshi-flb with MZ regression. Is the
research wrong / is FLB just losing money?"

**Short answer:** FLB is **not** broken and the research is **not** wrong.
FLB's realised loss is **−$40.64**, and **100%+ of it is 6 outlier markets**
on series the Bürgi/Le research never backed. Strip those 6 and FLB is
**+$63.85** on the other 59 markets. The thesis is intact; the leak was the
**universe** (which markets FLB was allowed to trade), not the edge.

Two other things inflated the drawdown you saw and are NOT FLB:
- **lip_mm traded live and lost −$21.76** (it was supposed to be paper/disabled).
- **manual_flatten −$12.76** (your own manual closes).

---

## 1. The numbers (authoritative, via `src/core/pnl.py:realised_pnl_per_fill`)

**Balance history (Kalshi heartbeats):** start $550.04 (2026-05-11) → $571.04
peak → **$384.62 now** (2026-06-01). True drawdown ≈ **−$165 from start**,
−$186 from peak. (Your "$426 / −$75" was an earlier snapshot; it has bled
further since, and 10 FLB markets are still open/unsettled.)

**Settled live realised P&L by module:**

| module | settled fills | realised |
|---|---|---|
| flb_residual | 160 | **−$40.64** |
| lip_mm | 64 | **−$21.76** |
| manual_flatten | 8 | −$12.76 |
| unknown | 5 | +$16.60 |
| **TOTAL settled** | | **−$58.56** |

The gap between −$58.56 settled and −$165 balance drop = open/unsettled
positions' MTM + the lip_mm/manual losses already in cash + fees. The
**settled** number is the honest "what has actually resolved" figure.

---

## 2. FLB loss is 6 markets. Full loser list (11 of 65 markets):

| market | qty | P&L | series in research scope? |
|---|---|---|---|
| KXWTAMATCH-26MAY14SWISVI | 32 | −$24.38 | NO — WTA tennis upset, not a Bürgi favorite-band |
| KXTRUEV-26MAY15-T1266.85 | 29 | −$23.84 | NO — Truth-Social spot-price ladder (excluded after the fact) |
| KXPGATOUR-CHSC26-RHEN | 23 | −$21.94 | NO — golf outright, longshot field |
| KXAPRPOTUS-26MAY29-39.7 | 24 | −$17.52 | NO — POTUS approval-rating ladder (excluded after) |
| KXNBASERIESSCORE-26CLENYKECF | 12 | −$10.32 | NO — exact-series-score conjunction |
| KXFEDGOVMENTION-26MAY27-BUBB | 8 | −$6.49 | NO — Fed-speak word mention, news-driven |
| KXATPCHALLENGERMATCH (×2) | | −$3.43 | tennis, profitable class overall (+ net) |
| 4 others | | ~−$3 | noise |

- **Top 6 losers = −$104.49.** Other 5 losers = −$7.03.
- **All 54 winners = +$70.88.** Market hit rate **83% (54/65).**
- **Counterfactual: net WITHOUT the 6 outliers = +$63.85.**

This IS the Bürgi favorite-longshot profile: win often (83%), lose rarely
but big when a heavy favorite upsets. The MZ-regression edge in kalshi-flb
was measured on a CLEAN universe (politics/sports favorites in the 75–97¢
band with bounded horizons). Live, FLB was allowed to quote series the
research never covered — golf outrights, exact-score conjunctions, spot-price
ladders, word-mention markets — where there is no favorite-longshot edge and
the tail is fat.

---

## 3. Why testing/kalshi-flb looked fine but live bled

The edge is real **on the researched universe**. The live universe selector
admitted out-of-scope series whose ticker happened to land in the favorite
band (e.g. a 0.84-priced golfer is a "favorite" by price but the field has 100+
longshots — the opposite of a binary politics favorite). The exclusion list
(`EXCLUDED_SERIES_PREFIXES`, now 124 prefixes) is a **forward filter** —
KXTRUEV / KXAPRPOTUS / KXNBASERIESSCORE were each added AFTER they lost, so
their historical losses are baked in but they can't recur. The same
whack-a-mole has played out across audits 25/26/30/48/49/51/54.

**The structural fix is the inverse of the current approach:** FLB should be
an **allowlist** of research-backed series (politics favorites, de-vigged
sports MATCH markets, mention markets that have shown positive expectancy),
NOT a denylist that chases each new bad series after it loses money.

---

## 4. Three still-live series that lost and are NOT yet excluded

(forward-filterable right now — same one-line pattern as audit-51)
- **KXWTAMATCH** −$24.04 / 4 markets — WTA match upsets (biggest still-live drag)
- **KXPGATOUR** −$21.94 — golf outright (longshot field, anti-FLB)
- **KXFEDGOVMENTION** −$6.49 — Fed word-mention (news-driven)

KXBOXING (−$0.51) is marginal. Tennis MATCH markets (ATP/ITF, +$12 net) and
mention markets (KXTRUMPMENTION +$3.50, KXTRUTHSOCIAL +$5.83) are PROFITABLE
classes — leave enabled.

---

## 5. lip_mm — the OTHER live loss (−$21.76)

`logs/disabled_modules.json` shows lip_mm disabled since 2026-05-14 ("0 LIP
rebate actual vs ~$21 shadow; −$2.47 realised; 25% hit. Structural"). Its 72
live fills are all 2026-05-11→05-14, i.e. BEFORE it was disabled. So it's not
trading now — but it contributed −$21.76 to the drawdown you're seeing, and
it is correctly off. Nothing to fix; just don't attribute its loss to FLB.

---

## VERDICT

- **FLB research is correct.** Edge holds on the researched universe (+$63.85
  ex-outliers, 83% hit). It is NOT "straight up losing money."
- **The loss is a universe-control bug, not an edge bug.** 6 out-of-scope
  markets account for the entire realised loss.
- **Profitability is unproven at this n** (65 settled markets, edge swamped by
  6 tails). Bürgi predicts exactly this variance at small N — but the
  honest statement is "not yet proven profitable live," not "proven
  unprofitable."

See `notes/flb_continue_here.md` for the decision + next-session actions.
