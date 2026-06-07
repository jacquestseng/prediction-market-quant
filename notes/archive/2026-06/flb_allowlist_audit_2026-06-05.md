# FLB allowlist consistency audit (2026-06-05, audit-66j A3)

Operator ask: add thin-sports series, and verify the allowlist + what's-not-on-it
is research-backed and consistent. Method: structural verification against LIVE
`market_mids` (the audit-59/60/61 discipline — never trust the label, count the
legs), plus a **leg-sum classifier** to separate mutually-exclusive multi-outcome
markets (leak) from independent YES/NO binaries.

## Verification method

For each series, group live tickers by EVENT and inspect the legs:
- **2 legs** → clean head-to-head binary (Bürgi favorite-longshot applies). ✓
- **3+ legs, YES-mids sum ≈ 1.0** → MUTUALLY-EXCLUSIVE multi-outcome (one wins,
  the rest settle 0). The favorite-longshot residual is undefined → LEAK (this is
  the audit-61 soccer home/away/TIE class). ✗
- **3+ legs, YES-mids sum ≫ 1.0** → INDEPENDENT binaries (each leg its own YES/NO,
  not mutually exclusive). Per-leg favorite-longshot is valid. ✓

## Findings — the allowlist is SOUND

- **Head-to-head sports (2-leg)** — tennis (ATP/ITF/WTA challenger + doubles),
  NCAA basketball/softball, WNBA, IIHF, T20, chess, boxing: all verified 2-leg
  in live data. ✓ **Boxing is structurally binary** (2-leg bout winner, no draw
  leg in the live markets) — its negative CLV (`pmq flb-health`: −$0.51, 0/6) is
  small-n variance, NOT a structure leak. Watch via the decay monitor; exclude if
  it stays negative past ~n=12.
- **Mention/event markets** (TRUMPMENTION/HEARINGMENTION/LASTWORDMENTION/
  PERSONMENTION): leg YES-mids sum to 16.7 / 5.7 / 5.3 / 2.7 → **INDEPENDENT
  binaries**, NOT a multi-outcome partition. Each "will X be mentioned" is a clean
  YES/NO. Valid per-leg FLB; empirically positive (KXTRUMPMENTION +$3.75). ✓
- **KXHOUSERACE** — most events are 2-leg D-vs-R, but a few are **3-way**
  (D/R/third-party, e.g. CA06 D 0.93 / R 0.01 / KKIL 0.05). Kept, on this
  reasoning: a US third-party is immaterial (~5%) vs a soccer draw's structural
  ~15-28%, AND the FLB **[0.75, 0.97] favorite band is self-protecting** — a leg
  only reaches 0.75+ when the race is effectively binary (one dominant candidate),
  so a genuinely-contested 3-way never enters. Comment in `flb_config` corrected
  from the inaccurate "clean 2-way verified." Re-audit if third-party House wins
  stop being rare.

## No clean thin-sports ADDS available in the current live universe

Every non-allowlisted sport-like candidate fails the research-backed-binary bar:
- Primaries / TOP3 / MOV / turnout (KXCAPRIMARY, KXVOTEPRIMARY, …) = multi-candidate, not head-to-head.
- KXATPEXACTMATCH = exact-set-score (multi-outcome; the audit-58 exact-score loss class).
- KXINTLFRIENDLYGAME = soccer with a TIE leg (the audit-61 leak class; already guarded by `test_three_way_soccer_game_series_not_allowlisted`).
- KXNBA*/KXNFL* = props / totals / spreads / series-outcome / next-team (the denylist class).
- KXWNBATOTAL = team total (over/under), not a winner.
- KXWTAMATCH = **deliberately excluded** (audit-60 negative evidence: 60% hit / −$18.99).
- KXCODGAME = esports head-to-head (2-leg) but match-fixing integrity risk + n=1 — possible FUTURE add pending more data, not now.

Forcing any of these would VIOLATE the principle the operator asked to preserve.

## Future-cadence adds (verify-when-live)

Major head-to-head leagues NOT on the allowlist — **NBA / NHL / NFL game-winners**
— are off-season or absent as clean game-winner series right now, so their live
2-leg structure can't be verified (audit-60/61 require live verification before an
add). Add them in-season once `pmq`-side `market_mids` confirms 2-leg-per-event.
The allowlist already carries the seasonal sports it has verified (MLB/VBA/GBL/IPL/
IIHF), so the lane is structurally complete for what's verifiable today.

## Net

The allowlist is consistent and research-backed as-is. The audit produced: (1) the
KXHOUSERACE comment correction, (2) this record, (3) the per-series decay monitor
(`pmq flb-health`) for ongoing watch. No series added (none qualify now); none
removed (all current entries verified sound).
