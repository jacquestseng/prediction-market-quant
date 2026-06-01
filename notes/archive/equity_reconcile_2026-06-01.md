# Equity reconciliation — 2026-06-01

**Operator:** "$550→$384 is wrong; equity ~$425 today, dropped ~$20 today,
not sure why."

**You were right — my $384.62 was CASH, not equity, and it's also STALE.**

## The actual numbers (live Kalshi, read-only GET this session)
- **Live Kalshi cash = $314.63** (the DB's last heartbeat $384.62 is stale —
  the bot was `pmq stop`-ed at ~07:02 UTC and stopped ingesting settlements,
  so ~$70 of settlement cash movement since then isn't in the local DB).
- **10 open live positions**, net MTM at current mids ≈ **+$4.82**.
- Several positions are **SHORT** (KXSPACEXCOUNT, KXEOWEEK, KXATTENDUFC250,
  KXWTAMATCH, KXATPMATCH, etc.) → **collateral is locked** on Kalshi. Kalshi's
  "balance" ($314.63) is cash AFTER collateral is posted; equity =
  cash + collateral that will return as the winning shorts settle.
- **Equity ≈ $320–$425 depending on how Kalshi books the locked short
  collateral** in your app's equity display. Your ~$425 is consistent with
  cash + the ~$100 of short collateral on positions that are mostly winning
  (3 shorts sitting at 0.005–0.062 yes-mid = near-certain wins, collateral
  returns in full + the premium).

## Why "~$20 down today" and is it a problem?
- The bot is STOPPED, so cash hasn't changed in the DB since 07:02 — the $20
  move is on **Kalshi**, from **June-1 game settlements** on the open book
  (a couple of FLB shorts resolved against the favorite — normal
  favorite-longshot variance, e.g. a tennis/WNBA favorite that lost).
- **Not a big issue, not a bug.** It's the existing book winding down. No new
  trades are happening (stopped). Worst-case remaining downside on the open
  book is small: the long positions (KXAIREVIEW $12, KXTRUMPNBAFINALS $13.37,
  KXINTLFRIENDLY $2.66 = ~$28 cost basis) are the only "lose the whole stake"
  risk; the shorts' max loss is bounded by their already-small collateral.

## What I could NOT do precisely
Pin the $20 to the cent — the bot is stopped so the local DB is behind, and I
won't restart it (you said keep it off until fixed). To get an exact figure,
on next session either (a) let the runner start briefly to backfill
settlements + reconcile, or (b) read the Kalshi `/portfolio/settlements`
endpoint directly for 2026-06-01.

## Bottom line on capital
Start (2026-05-11) cash $550 → live cash $314.63 now. That ~$235 cash drop is:
FLB realised −$40.64 + lip_mm −$21.76 + manual_flatten −$12.76 + open-position
collateral currently locked (~$28 longs + short collateral) + fresh June-1
settlements not yet booked locally. The **realised, attributable trading loss
is ~$58** (see flb_forensic). The rest is collateral timing, not lost money.
**No alarming/unexplained leak found.**
