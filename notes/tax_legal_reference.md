# Tax & legal reference (operator)

**Researched 2026-06-13 (audit-76). NOT tax/legal advice — general orientation
from current public sources. With real money, consult a CPA before your first
filing and if profits get material. Sources at the bottom.**

## The one thing that matters
You must **report your net trading income to the IRS even though Kalshi will NOT
send a form covering your event-contract trades.** "No 1099" ≠ "no tax owed."
SSN entry is normal (KYC + tax reporting), not a red flag.

## What Kalshi issues (and doesn't)
- **1099-INT** — interest on cash balance (≥ $10).
- **1099-MISC** — referral bonuses / credits / rewards (≥ $600).
- **1099-B / 1099-DA** — crypto / digital-asset transfers only (N/A for us — no crypto).
- **NO comprehensive 1099-B for event-contract trading P&L.** You likely receive
  **no form** covering FLB's actual gains — but must still report them.

## How to report event-contract gains (IRS has not formally ruled — 3 options)
1. **Ordinary income** (most common/conservative, simplest for smaller amounts):
   net profit on Schedule 1, Line 8z "Other Income," taxed at marginal rate.
2. **Capital gains**: Form 8949 / Schedule D; net losses capped at $3,000/yr.
3. **Section 1256 (60/40)** — lowest rate but AGGRESSIVE/unsettled. Kalshi is a
   CFTC-regulated DCM and appears on some §1256 exchange lists, but the IRS has
   NOT ruled event contracts qualify. If taken, file Form 8275 disclosure;
   higher audit risk. Do not default to it.
- Practical: < ~$5k profit → ordinary income is the easy, defensible path;
  above that, get a CPA.

## Record-keeping (you are the source of truth)
Kalshi won't hand you a clean P&L, so **keep your own records**. The bot's SQLite
DB (`db/pmq.sqlite`, `fills` table) logs every fill — that IS your tax record.
Also export Kalshi trade history as a backup. **Taxed on NET** (winnings −
losses − fees), not gross.

## Other tax notes
- **Trader status**: at this scale you're an ordinary investor/hobby — do NOT
  pursue Trader Tax Status (for large, full-time operations).
- **Estimated quarterly taxes** (Form 1040-ES): if profits grow with no
  withholding, the IRS expects quarterly estimates to avoid an underpayment
  penalty. Irrelevant at current tiny profit; revisit as the account grows.
- **State income tax** also applies — report on your state return.

## Legal status
- **Federally legal**: Kalshi is a CFTC-licensed Designated Contract Market
  (2020). Trading on it — including via API/bot, which Kalshi permits — is legal.
- **State wrinkle (mostly SPORTS contracts)**: active 2026 litigation. Courts
  largely side with Kalshi (3rd Cir. federal preemption); some states restrict
  (NV injunction; **MN banning prediction markets 2026-08-01**; AZ/OH/MI/MD/MA
  challenges). **Kalshi geofences restricted contracts by state automatically** —
  restricted markets simply won't appear (the bot won't trade them). The legal
  risk is to Kalshi's offerings, **not to you as a trader**. Check your own
  state's status. FLB trades sports + politics, so a restricted state may have
  those geofenced off.

## Funding mechanics (observed)
- **KYC trigger**: unverified accounts get a tiny rolling ACH allowance (~$40 ×
  ~4) because ACH is reversible; crossing the cumulative/attempt cap triggers
  mandatory government-ID KYC. Completing it unlocks higher, free ACH.
- **"In-flight bank deposit limit"**: a rolling cap on PENDING/uncleared ACH
  deposits (anti-fraud). Frees up once current deposits clear (~1–5 business
  days); rises with account history. Not a problem — just wait.
- **Card deposits carry a ~2% fee** — avoid; use free ACH. No urgency to rush
  capital in (see capital-scaling note below).

## Sources
- Kalshi Help Center — Tax Documentation: https://help.kalshi.com/en/articles/13823849-what-tax-documentation-does-kalshi-provide
- Keeper Tax — Filing Taxes on Kalshi & Polymarket (2025–2026): https://www.keepertax.com/posts/how-to-file-taxes-on-kalshi-and-polymarket
- Monaco CPA — Prediction Market Taxes 2026: https://www.monacocpa.cpa/post/prediction-market-taxes-kalshi-polymarket-robinhood
- Camuso CPA — What Your 1099 Leaves Out: https://camusocpa.com/kalshi-tax-reporting/
- Holland & Knight — CFTC jurisdiction over sports event contracts (2026): https://www.hklaw.com/en/insights/publications/2026/04/federal-appeals-court-cftc-jurisdiction-over-sports-event-contracts
- Winners & Whiners — Is Kalshi Legal? State-by-State (2026): https://winnersandwhiners.com/reviews/kalshi/legal-guide
