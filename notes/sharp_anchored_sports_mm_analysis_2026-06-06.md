# Deciphering the Reddit "profitable strategy" — sharp-anchored sports market-making

Operator handed a Reddit thread (a trader of 2 years seeking a dev, profit-share)
and asked: decipher it / research where the edge could be / decide bogus-vs-real.

## The spec, decoded

| Clue (their words) | What it means |
|---|---|
| "NOT high frequency / low latency not a factor" | NOT a latency/taker arb. **Maker.** |
| "thousands of orders/day … scale fast" | **Breadth** — many markets, re-quoted; small edge × volume. |
| "very precise in mapping correct events" | **Event mapping** = match the SAME event across the odds source ↔ the prediction market. The hard part = the **moat**. |
| "external API for initial fair odds **as new matches get listed**" | An **external sportsbook-odds API** (sharp line), pulled at **listing** time. "matches" = **sports**. |
| "edge and profit offsets" + "checking order book for action" | Post **limit (maker) orders at fair_value ± offset**, wait for fills. |

**Decoded strategy:** *Pinnacle-de-vig-anchored MAKER market-making on Kalshi +
Polymarket SPORTS markets, at breadth (thousands of small orders), NOT
latency-sensitive.* Get the sharp consensus (Pinnacle/PS3838 de-vigged = the best
public proxy for true probability), map each new sports market to it, and POST
maker quotes at (fair ± offset) across many markets — harvesting the prediction
market's deviation from the sharp line + the maker spread, filled by uninformed
retail flow. Manage adverse selection with the offset/edge floor.

## Research findings (independent)

1. **The strategy is documented + real.** The standard prediction-market edge IS
   "de-vig Pinnacle → compare to Kalshi/PM price → trade when the market offers
   2–3%+ edge" (clawarbs, oddspapi, sports-ai). Pinnacle ~2% margin; after
   de-vig it's the closest public proxy to true probability.
2. **Two VARIANTS — and the Reddit user is doing the LESS-crowded one.** Public
   playbooks describe the **taker/latency** variant ("edges close in 15–30s; if
   you're not executing in milliseconds you're not capturing anything") — a
   crowded HFT race solos lose. The Reddit user EXPLICITLY rejects latency →
   they're doing the **MAKER** variant (post the fair price, let flow come to
   you). Latency is irrelevant to a liquidity PROVIDER. This is the key
   distinction and why it can work for a non-HFT solo.
3. **The edge lives in the LONG TAIL, not the head.** "Retail-heavy mispricings
   that make these markets valuable exist in the long tail, not at the head."
   On LIQUID games Kalshi often *beats* Pinnacle (negative edge — the
   "de-vigged mirror"); on the TAIL retail mis-prices but the spread can be
   5–10¢ (eats edge). So the opportunity is a **narrow band: medium-liquidity,
   tail/new sports markets** — exactly the "thousands of small markets" breadth play.
4. **THREE stacked income legs (this is the kicker):** (a) the retail-vs-sharp
   directional edge, (b) the maker spread, and (c) **Kalshi's LIP rebate** —
   daily $10–$1,000/market pools for tight limit orders, running through Sept
   2026. A maker-at-breadth is LIP-eligible, so the **rebate alone** can carry it.
5. **Adverse selection is real + measured** (Stanford, 41.6M trades) — the
   maker's defense is the profit offset/edge floor (only fill when edge > AS cost).

## Verdict: NOT bogus — the strongest, most principle-aligned lead yet

This strategy aligns with EVERY one of this project's own founding principles —
it is practically what P1–P4 were written for:
- **P1 (execution > forecasting):** it does NOT try to out-forecast the sharp
  book; it USES the sharp consensus as fair value and harvests the prediction
  market's EXECUTION deviation. Pure execution edge.
- **P2 (maker-first):** maker, by construction.
- **P3 ("Sports: trust Pinnacle de-vig as fair value"):** *literally this.*
- **P4 (LIP rebates are first-class income):** the maker earns LIP.

**It RECONCILES with the STRATEGY_STATUS.md rejection** (which I respected by
parking `sports_model`). The rejection killed niche-sports **FORECASTING** ("any
liquid niche line is a de-vigged sharp mirror you can't beat; soft lines are
insider-toxic"). This strategy is the OPPOSITE posture: don't beat the sharp
book — *use* it, and play MAJOR sports (clean retail flow, NOT toxic niche) as a
MAKER. The rejection's own logic ("the line already = sharp consensus") is the
PREMISE that makes this work. Different edge, sound grounds.

**And we already own ~80% of the infrastructure:** FLB's maker order path +
adverse-selection budget + edge-floor gating; the LIP-MM machinery (P4); the
`sports_model` model-vs-market architecture I built+parked (the RIGHT vehicle —
just swap the "model" from chess/Elo to **de-vigged sharp odds**); both venue
clients; the per-venue risk envelope; the paper forward-test gate.

## The honest risks (eyes open)

1. **The tradeable band is narrow** — liquid head is sharper than us (no edge);
   illiquid tail has edge-eating spreads. Needs a real liquidity-selection gate.
2. **Event mapping is the moat AND the failure mode** — a mis-map = a confidently
   wrong trade. Robust team/time/league matching (odds API ↔ Kalshi ↔ PM) is the
   core engineering risk; the Reddit user stresses "very precise" for good reason.
3. **External API cost** (The Odds API etc. ~$30–100+/mo; "don't exhaust credits").
4. **Adverse selection / "death spiral"** on manipulable sports → stick to MAJOR
   sports (NBA/NFL/MLB/NHL/major soccer/ATP-WTA/UFC), avoid niche/fixing-prone.
5. **LIP dependency** (program ends Sept 2026; rebate could shrink) — but the
   directional + spread legs survive without it.
6. **The claim is unverified** — 2 years of profit is anecdotal; "seeking a dev /
   leap of faith / profit-share" could mean they have the *strategy* but not the
   *execution*, or it's incomplete. Our discipline (paper-test before live) makes
   this irrelevant to our risk.

## Recommended path (PAPER first — cheap to validate)

1. **Pick a sharp-odds source** + de-vig (The Odds API: free tier covers majors,
   returns Pinnacle + consensus). Compute true prob per match.
2. **Build event mapping** — the moat. Match odds-API events → Kalshi `KX...GAME/
   MATCH` + PM sports markets (league + team-alias + start-time fuzzy match), with
   a CONFIDENCE score; trade only high-confidence maps (a wrong map is a bad trade).
3. **Re-target `sports_model`** — the parked architecture is exactly this: the
   `ModelProbProvider` becomes a **sharp-odds prefetcher** (odds API → de-vig →
   map → per-ticker fair prob). Swap chess/Elo out. Maker-only at fair ± offset,
   edge floor (AS defense), MAJOR sports only, LIP-eligible.
4. **Liquidity-selection gate** — skip the liquid head (Kalshi sharper) and the
   too-thin tail (spread eats edge); target the medium band.
5. **PAPER forward-test on BOTH venues** → measure CLV per contract → promote only
   on the P6.c gate (≥30 settled + positive CLV). This is ALSO the best concrete
   first PM strategy beyond FLB (it's venue-agnostic).

**This is worth doing.** It's the rare lead that is research-backed, principle-
aligned, infra-ready, paper-safe, and works on BOTH venues — i.e. it folds the
PM-development goal INTO a single high-conviction strategy. Build it as a focused
paper module; don't rush it live (event-mapping correctness is the gate).

Sources: clawarbs.com/prediction-markets · oddspapi.io developer guide ·
law.stanford.edu (adverse selection in Kalshi) · sports-ai.dev · xclsvmedia.com.
