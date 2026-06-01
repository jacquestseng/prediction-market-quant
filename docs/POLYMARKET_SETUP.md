# Polymarket.US setup checklist

## Important — which Polymarket?

This project integrates **Polymarket.US**, the **CFTC-regulated DCM**
operated by **QCX, LLC** (DCM #49571, dual-registered as DCM + DCO,
acquired by Polymarket Holdings in July 2025 for $112M as part of the
QCEX acquisition). It is **not** the international `polymarket.com`
platform.

| | Polymarket.US (this project) | Polymarket.com (NOT used) |
|---|---|---|
| Currency | USD fiat | USDC on Polygon |
| Funding | Apple Pay, ACH, debit, wire | USDC bridged to Polygon wallet |
| Auth | API key + Ed25519 secret | EIP-712 wallet signatures |
| Hosts | `api.polymarket.us`, `gateway.polymarket.us` | `clob.polymarket.com`, `gamma-api.polymarket.com` |
| Regulator | CFTC (DCM #49571) | None US-recognized; non-US service |
| Account UX | iOS app + browser | Web app |
| Settlement | Off-chain, instant | On-chain (Polygon, UMA oracle) |

If you funded your account with **Apple Pay or a bank transfer**, you
have a **Polymarket.US** account — that's what this project supports.

You do NOT need:
- A MetaMask wallet
- USDC anywhere
- MATIC for gas
- A Polygon address
- Any cryptocurrency

You DO need:
- Funded Polymarket.US account (you've already done this)
- A computer with a browser to mint API credentials at
  https://polymarket.us/developer
- ~5 minutes

---

## Step 1 — Confirm your account is ready

- [ ] Open the Polymarket app on iPhone. Confirm:
      * KYC is complete (no banner asking you to finish identity verification)
      * Your USD balance is non-zero (you mentioned Apple Pay / bank deposit)
      * You can browse markets and the Trade button is active
- [ ] Note the email address associated with the account; you'll sign
      in with it on the developer portal next.

## Step 2 — Mint API credentials at the developer portal

- [ ] Open https://polymarket.us/developer in your browser (any
      desktop browser; this part is NOT mobile-only).
- [ ] Sign in with the same email/password you use on the iOS app.
      You may need to confirm a 2FA challenge.
- [ ] Click "Create API key" (or equivalent). Polymarket.US will:
      1. Generate a Key ID (alphanumeric, ~20 chars).
      2. Show you an Ed25519 secret as a base64 string. **This is
         shown ONCE.** If you lose it you have to mint a new one and
         the old one becomes invalid.
- [ ] **Save both immediately.** Recommended:
      ```
      mkdir C:\dev\keys
      ```
      then create `C:\dev\keys\polymarket_us_pmq_secret.txt` containing
      ONLY the base64 secret (no leading/trailing whitespace, no
      "secret:" prefix, no trailing newline if the file UI adds one).

      The secret is the entire base64 string Polymarket showed you —
      we'll base64-decode it inside the bot and take the first 32
      bytes as the Ed25519 seed (per
      `research/polymarket_us_docs/api_reference/authentication.md`).

## Step 3 — Add credentials to `.env`

Edit your project `.env` (NOT `.env.example` — the example is a
template; your secrets go in the gitignored `.env`):

```
POLYMARKET_MODE=paper
POLYMARKET_API_KEY_ID=<paste the Key ID from step 2>
POLYMARKET_API_SECRET_PATH=C:\dev\keys\polymarket_us_pmq_secret.txt

# Optional — defaults to KALSHI_BANKROLL_USD if unset
# POLYMARKET_BANKROLL_USD=500
```

The runner reads `POLYMARKET_MODE` independently from `KALSHI_MODE`.
Each venue gets its own 30-day P6.c paper-mode gate. Until you
explicitly flip `POLYMARKET_MODE=live`, this project never sends a
write to Polymarket.US.

## Step 4 — Verify (paper mode, no orders sent)

After Stage 2 lands (the runner-side wiring + cross-venue strategies):

- [ ] `pmq state` shows two-venue overview. KALSHI_MODE=paper,
      POLYMARKET_MODE=paper, both with separate paper-day counters.
- [ ] `pmq universe --venue polymarket` returns a non-empty list of
      Polymarket.US slugs (NFL/NBA/MLB/politics, etc.).
- [ ] `pmq trace <some-pm-slug>` works.
- [ ] No write attempts in `logs/paper/*.jsonl` — every order line
      will say `mode_field=paper` and `simulated=true`.

## Step 5 — Promote to live (much later, NEVER skip)

Per CLAUDE.md P6.c, the same 30-day-paper + positive-backtest gate
applies to Polymarket.US, separately from Kalshi:

- [ ] 30 days of clean Polymarket.US paper logs in `logs/paper/`
      with venue=polymarket. Each counted day's session log must be
      ≥512 bytes AND contain at least one engagement record
      (`signal_emit` / `fill_recorded` / `paper_fill` /
      `pm_fill_recorded` / `public_trade`). Audit-22 hardened the
      paper-log gate against empty/touched JSONL files.
- [ ] Positive-Sortino backtest for every PM-active module
      (FLB-residual, informed-flow-fader)
- [ ] Manual decision recorded in `notes/decisions.md`
- [ ] You've reviewed the PM-side risk plumbing: there's NO server-side
      circuit-breaker primitive on Polymarket.US (Kalshi has Order
      Groups; PM does not). Confirm the runner's client-side watchdog
      is calling `cancel-all-open-orders` on heartbeat loss.
- [ ] **Audit-22 B1**: PM private-WS user-fill ingestion is wired and
      tested end-to-end. Verify by running a paper-mode session,
      stimulating an order-update message via the private WS, and
      confirming `pm_fill_recorded` appears in logs alongside an
      updated `risk._open_position` entry. The contract is exercised
      by `tests/test_pm_private_ws.py` (snapshot suppression, delta
      emission, idempotency, multi-partial fills).

Only then:

1. Set `PMQ_PM_B1_READY=1` in `.env` — your operator acknowledgement
   that the previous bullet was actually done. Without this flag the
   bot exits with rc=86 ("operator action required") and the
   supervisor halts immediately.
2. Set `POLYMARKET_MODE=live` in `.env`.
3. Run `pmq readiness --mode=live` — every PM-related check should
   pass.
4. `pmq stop && pmq start`. The first PM live order will fire its
   own CRITICAL alert per venue.

---

## Risk checklist before flipping to live

- [ ] You've reviewed `RiskManager.cross_venue_outcome_lock` is
      enforcing the same-outcome rule per revised P5
- [ ] Polymarket.US per-venue bankroll cap is set
      (`POLYMARKET_BANKROLL_USD` in `.env`)
- [ ] `STATE.md` shows green health for ≥7 consecutive days post-paper
- [ ] You've confirmed there is no overlapping market with a Kalshi
      open position above the cross_venue_per_outcome_cap (default 7%)
- [ ] You're aware of the **Thursday 06:00–08:00 ET maintenance window**
      — during it, expect Polymarket.US WS reconnects and 5xx on REST.
      The runner should retry, not exit.

## Gotchas

1. The Ed25519 secret base64-decodes to 64 bytes (seed + public key
   concatenation, in some encodings). Our loader takes the first 32
   bytes per `authentication.md`. If signing fails with 401, the
   most likely cause is whitespace/newlines in the secret file.
2. `X-PM-Timestamp` is in **milliseconds**, not seconds. Off-by-1000
   bugs are common when ported from Kalshi (which is also ms but
   easy to confuse).
3. The signed message is `{ts}{METHOD}{path}` — note no separator,
   no body, METHOD must be uppercase, path includes the leading slash.
4. No order group / circuit breaker. If the bot crashes mid-fill, your
   resting orders stay on the book until you manually cancel. The
   runner's graceful-shutdown handler must call `cancel-all-open-orders`
   in live mode.
5. Polymarket.US has a **Thursday 06:00–08:00 ET maintenance window** —
   plan around it. Kalshi does not have a corresponding window.
