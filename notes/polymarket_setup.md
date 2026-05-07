# Polymarket setup checklist (Stage 3 prerequisite)

The pmq runner can read live Polymarket data with no setup (gamma-api
and CLOB orderbook endpoints are public). Writing orders requires a
Polygon wallet, USDC balance, and an EIP-712-derived API key. This
doc walks you through it. The user executes each step manually — pmq
does NOT auto-create a wallet or move funds.

**Estimated time**: 30–60 minutes including bridging delays.
**Estimated cost**: $5–$15 of MATIC for gas + however much USDC you
want to fund.

Until you complete this, leave `POLYMARKET_MODE=paper` in `.env`.
The Stage-3 PR will wire EIP-712 signing into
`src/core/venues/polymarket.py`; promotion to `live` then follows the
same P6.c gate as Kalshi (30-day paper log + positive backtests).

---

## 1. Polymarket account verification

You said you got off the waitlist. Confirm:

- [ ] Sign in at https://polymarket.com — your account has access to
      the deposit + trade flows (no "waitlist" banner).
- [ ] Click the wallet icon (top-right). You should see a Polygon
      address Polymarket auto-generated for you (the "proxy address",
      sometimes called "Polymarket address" in the UI).
- [ ] Note the proxy address — you'll need it for the `.env` file.

## 2. Wallet for signing

Polymarket's CLOB orders are signed via EIP-712 with a Polygon wallet
key. You can either:

**(a) Use a fresh dedicated wallet (recommended for the bot).**
Don't use a wallet that holds significant other assets. Bot keys can
leak through process inspection, log accidents, or compromised CI.

- [ ] Install MetaMask (https://metamask.io) if you don't already
      have it.
- [ ] Create a NEW account (Settings → Accounts → Create account).
      Label it "pmq-bot" so it's never confused with your personal
      wallet.
- [ ] Reveal the private key for that account (Settings → Security →
      Reveal Private Key). You'll see a 64-character hex string.
- [ ] Save it to a file OUTSIDE the project tree — e.g.,
      `C:\dev\keys\polymarket_pmq_private_key.txt` — chmod 600 on
      Unix or set Properties → Security → Deny Read for non-admins on
      Windows.
- [ ] **Never commit this file.** `.gitignore` excludes
      `C:\dev\keys\` already (it's outside the repo).

**(b) Use an existing wallet (faster but riskier).**
If you have an existing Polygon wallet, you can use its private key
the same way. Skip to step 3.

## 3. Approve Polymarket on the new wallet

Polymarket needs the wallet to sign a one-time approval allowing the
CTF Exchange contract to spend USDC + CTF tokens.

- [ ] In Polymarket UI, click "Trade" with a tiny test amount on any
      market — the UI will prompt for the approval signatures.
- [ ] Approve the USDC allowance and the CTF allowance.
- [ ] Confirm the prompts in MetaMask. This will cost ~$0.05 in MATIC.

## 4. Fund the wallet

You need three things on the wallet's Polygon address:

- [ ] **MATIC for gas** — bridge ~$5 worth from Coinbase /
      Binance / a centralized exchange that supports Polygon-native
      MATIC withdrawals. Or buy directly via MetaMask's swap.
- [ ] **USDC for trading** — bridge whatever capital you want to
      deploy. Polymarket uses **native USDC on Polygon** (sometimes
      labeled USDC, NOT USDC.e, which is a different token). Use
      https://wallet.polygon.technology or the Polymarket deposit UI.
- [ ] Wait for confirmations. Both bridges typically take 5-20 min.

## 5. Derive the L2 API key

Polymarket's CLOB requires a per-wallet API key derived by signing a
fixed challenge string with the wallet. The official py-clob-client
library handles this: https://github.com/Polymarket/py-clob-client

When Stage 3 lands, the procedure will be:

```bash
cd C:\dev\projects\prediction-market-quant
venv/Scripts/pip install py-clob-client
venv/Scripts/python -m src.tools.derive_polymarket_api_key \
  --private-key-path C:\dev\keys\polymarket_pmq_private_key.txt
```

This will print three values you paste into `.env`:
- `POLYMARKET_API_KEY` — the derived key id
- `POLYMARKET_API_SECRET` — the derived secret
- `POLYMARKET_API_PASSPHRASE` — the derived passphrase

For now, you can skip this step. The paper-mode flow doesn't sign anything.

## 6. Add to `.env`

Once steps 1–4 are done, edit `.env`:

```
POLYMARKET_MODE=paper
POLYMARKET_PROXY_ADDRESS=0x<your-Polymarket-proxy-address>
POLYMARKET_WALLET_PATH=C:\dev\keys\polymarket_pmq_private_key.txt
# Stage 3 only — leave blank until you derive the L2 API key:
POLYMARKET_API_KEY=
POLYMARKET_API_SECRET=
POLYMARKET_API_PASSPHRASE=
```

`.env.example` has these as placeholders. Run:

```
pmq cd
pmq state
```

— if both succeed without import errors, the path is read correctly.

## 7. Verify (paper mode)

Once Stage 3 lands and the runner has a Polymarket watcher:

- [ ] `pmq universe --venue polymarket` shows non-empty PM markets
- [ ] `pmq state` shows mode=paper for both venues, paper-day counters
      for each
- [ ] `pmq trace <pm_condition_id>` traces signals/orders/fills on PM

## 8. Promote to live (NEVER skip this)

Per CLAUDE.md P6.c, identical gating to Kalshi:

- [ ] 30 days of clean Polymarket paper logs in `logs/paper/pm_*`
- [ ] Positive-Sortino backtest for every PM-active module
- [ ] Manual decision recorded in `notes/decisions.md`

Only then flip `POLYMARKET_MODE=live` in `.env`.

---

## Risk checklist before flipping to live

- [ ] Wallet private key stored at a path with restricted permissions
- [ ] Wallet has NO assets other than what you're willing to lose to
      a bot bug or key compromise
- [ ] You've verified `RiskManager.cross_venue_outcome_lock` is
      enforcing the same-outcome rule (test passes)
- [ ] You've decided on a per-venue bankroll cap (separate from
      Kalshi's; PM positions can lock capital for weeks)
- [ ] You've reviewed `STATE.md` shows green health for ≥7 consecutive
      days post-paper
