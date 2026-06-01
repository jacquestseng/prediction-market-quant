# The "$20 drop today" — exact attribution (2026-06-01)

**Pulled from live Kalshi `/portfolio/settlements` (read-only), cost vs revenue.**

## Net realised since 2026-05-31 00:00 = **−$43.58** over 14 settlements
(bigger than the ~$20 you eyeballed; the $20 was the partial you saw, more
resolved after.)

| settled | market | module | NET |
|---|---|---|---|
| 05-31 22:27 | KXPGATOUR-CHSC26-RHEN (golf outright) | **flb_residual** | **−$21.91** |
| 05-31 16:05 | KXAAAGASM-5.00 (AAA gas price) | **lip_mm** (old) | −$9.51 |
| 05-31 16:05 | KXAAAGASM-5.10 (AAA gas price) | **lip_mm** (old) | −$8.30 |
| 05-31 18:43 | KXTOPMONTHLY-JUS | **lip_mm** (old) | −$5.59 |
| 05-31 23:39 | KXTOPMODEL-CLAUT | **lip_mm** (old) | −$3.95 |
| 05-30 18:13 | KXWTAMATCH-GAUPOT (WTA) | flb_residual | −$2.19 |
| ...rest | small wins/losses net positive | | +$7.86 |

## The key finding: this is NOT a new trend of losing big
- **−$17.81 of it (gas) + −$9.54 (top model/monthly) = old lip_mm positions
  opened May 11–13, BEFORE lip_mm was disabled.** They were long-dated
  markets that only just RESOLVED now. lip_mm is off; it placed nothing new.
  These are the tail of already-known-bad trades finally settling.
- **−$21.91 golf (KXPGATOUR)** is the FLB out-of-scope bug already documented
  in the forensic (a "field" outright, anti-FLB per Bürgi). Same root cause.
- The bot is STOPPED — **nothing new is being lost.** What you're seeing is the
  existing book winding down: old lip_mm time-bombs + FLB's out-of-scope tail.

## Remaining open exposure (worst-case if everything settles against you)
- flb_residual: **$126.91 max downside** across 10 open markets — BUT most are
  shorts sitting at 0.005–0.06 yes-mid (near-certain wins; the $22 "downside"
  on KXSPACEXCOUNT-13 is collateral that returns when it settles NO). The REAL
  at-risk longs: KXAIREVIEW $12, KXTRUMPNBAFINALS $13.37, KXINTLFRIENDLY $2.66
  = ~$28 of genuine "could lose the stake" exposure.
- lip_mm: $2.84, manual_flatten: $5.62 — negligible.

## So: is FLB "losing big"? 
On a settled basis FLB is −$40.64, **but it's 6 out-of-scope markets**
(forensic). The recent −$22 golf hit is the SAME bug (field-outright leakage),
not a new failure mode. The lip_mm gas losses are a DIFFERENT, already-disabled
module. **No new/unexplained bleeding. The fix is the FLB allowlist + keeping
lip_mm disabled (both already decided).** No action needed while stopped.
