# Research

Authoritative source of all third-party research the strategy code is
built on. Three parts:

- `papers/` — academic PDFs (Bürgi, Yang, Le, Della Vedova, etc.)
- `kalshi_docs/` — mirror of Kalshi's official API/WebSocket docs.
  Always grep this directory before asserting any Kalshi-specific
  fact (training data on Kalshi is unreliable).
- `polymarket_us_docs/` — mirror of Polymarket.US (`api.polymarket.us`,
  CFTC DCM operated by QCX LLC) official docs. Same role as
  `kalshi_docs/` — grep before asserting any PM.US fact. Note: this
  is **NOT** Polymarket.com (the international USDC/Polygon platform);
  see `notes/polymarket_setup.md` for the distinction.

The dashboard `/research` page renders this same index live.

## Paper → module index

Every active module's logic ties to a peer-reviewed source. Code that
implements a paper's claim cites the file path in a header comment.

The status column in the table below is the authoritative ground
truth — verified against `ls research/papers/` in session 7
(2026-05-07). When adding a paper, append a row here and a header
comment at the citation site.

| Paper | Status | Principle | Module(s) | Code citation |
|---|---|---|---|---|
| `papers/dellavedova_2026_execution_not_information.pdf` | acquired | P1 (execution > forecasting) | all | `src/core/domain.py` (Signal.urgency) |
| `papers/yang_2026_skilled_liquidity_provision.pdf` | acquired | P2 (maker-first, role-flexible) | lip_mm, flb_residual | `src/core/risk_manager.py` (avellaneda_stoikov_*) |
| `papers/le_2026_decomposing_crowd_wisdom.pdf` | acquired | P3 (domain priors) | flb_residual, signal_aggregator, cross_venue_*, weather_ensemble | `src/core/bayesian_calibration.py` (LE_DOMAIN_ALPHA); `src/strategies/weather_config.py` (LE_WEATHER_SLOPE_SHORT_HORIZON) |
| `papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf` | acquired | F3 (FLB on Kalshi) + cross-venue calibration residual | flb_residual, cross_venue_calibration_residual | `src/core/bayesian_calibration.py` (BURGI_*); `src/strategies/cross_venue.py:513` |
| `papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf` | acquired | macro/FOMC trading | _(no active strategy — cme_macro REMOVED audit-59; paper kept for reference)_ | — |
| `papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf` | acquired | retail informed-flow filter | cross_venue_retail_fade (deferred), risk_manager (adv-sel budget) | `src/strategies/cross_venue.py:408`; `src/core/risk_manager.py` (AdverseSelectionTracker). Module 6 informed_flow_fader removed audit-49 (thesis inverted on Kalshi 2024). |
| `papers/liu_2026_wisdom_insider_sybil.pdf` | acquired | sybil-cluster guard on retail-flow signals | cross_venue_retail_fade (deferred) | `src/strategies/retail_flow.py` (has_sybil_cluster); `src/strategies/cross_venue.py:23` (docstring) |
| `papers/mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf` | acquired | defensive — news-window kill switch (insider trading detection) | news_killswitch | `src/live/news_killswitch.py:18` |
| `papers/ng_peng_tao_zhou_2025_price_discovery.pdf` | acquired | PM leads Kalshi (5–30s lead-lag) | cross_venue_lead_lag | `src/strategies/cross_venue.py:21,196` |
| `papers/feng_2026_minority_report_earnings_drift.pdf` | acquired, **NOT MAPPED — context only** | post-earnings drift on equities | (none — see Decision below) | n/a |

### Feng 2026 — context only, no module

Decision (session 7, see `DESIGN_DECISIONS.md`): Feng's
"minority-report" earnings-drift signal is post-earnings price drift
in the underlying equity, monetized via equity short-positioning.
Kalshi's corporate-earnings markets (`KXEARN-*`) have insufficient
volume to absorb a meaningful position, and the bot's mandate is
prediction-market trading only — it does not trade equities. Feng is
retained as a **context paper** for understanding how informed-flow
priors should adjust around earnings windows but is not the basis of
any module. If a future Module 10 wants to trade KXEARN-* with an
events-around-earnings signal, this paper would ground the
mechanism — but that's deferred indefinitely under current scope.

### Sanity check (session 7)

Files actually present in `papers/` (`ls research/papers/`):
- akey_gregoire_harvie_martineau_2026_who_wins.pdf
- burgi_deng_whelan_2025_makers_takers_kalshi.pdf
- dellavedova_2026_execution_not_information.pdf
- diercks_katz_wright_2026_kalshi_macro_markets.pdf
- feng_2026_minority_report_earnings_drift.pdf
- le_2026_decomposing_crowd_wisdom.pdf
- liu_2026_wisdom_insider_sybil.pdf
- mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf
- yang_2026_skilled_liquidity_provision.pdf
- (Ng 2025 acquired)

Every file maps to either a module (✓) or a context-only retirement
(Feng). The Ng paper is the only citation pointing at a missing
file — flagged with a `_PENDING_DOWNLOAD.md` placeholder so the
operator can complete the acquisition.

The `tools/drift_check.py` script verifies the must-be-present claims
against current source on every supervisor restart.

## Kalshi docs

Authoritative for everything API-shaped. Highlights:

| File | Why |
|---|---|
| `kalshi_docs/specs/openapi.yaml` | Endpoint + schema ground truth |
| `kalshi_docs/specs/asyncapi.yaml` | WebSocket spec |
| `kalshi_docs/getting_started/api_keys.md` | RSA-PSS auth scheme |
| `kalshi_docs/getting_started/orderbook_responses.md` | Bids-only orderbook; derive asks via `1 - best_no_bid` |
| `kalshi_docs/getting_started/fixed_point_migration.md` | V2 fixed-point dollars |
| `kalshi_docs/getting_started/fee_rounding.md` | Centicent rounding (current) |
| `kalshi_docs/getting_started/rate_limits.md` | Token-bucket rate limits |
| `kalshi_docs/getting_started/historical_data.md` | `/historical/*` split |
| `kalshi_docs/api_reference/create_order_v2.md` | `POST /portfolio/events/orders` |
| `kalshi_docs/api_reference/create_order_group.md` | Server-side circuit breaker |
| `kalshi_docs/api_reference/get_incentives.md` | LIP/VIP eligibility |
| `kalshi_docs/api_reference/get_settlements.md` | Settlement ingest source (session 4) |
| `kalshi_docs/websockets/orderbook_updates.md` | snapshot + delta + seq |
| `kalshi_docs/websockets/market_event_lifecycle.md` | `determined` / `settled` events (session 4) |
| `kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md` | LIP score formula |
| `kalshi_docs/kalshi_fee_formula.md` | Worked-example fee table |
| `kalshi_docs/changelog.md` | Reread on every session |

## Polymarket.US docs

Mirror of `docs.polymarket.us`, vendored session 6.5. All API-shaped
claims about the .US venue should be verified against this directory
before writing code. Highlights (mapped to file paths under
`research/polymarket_us_docs/`):

| File | Why |
|---|---|
| `getting_started/what_is_polymarket_us.md` | Legal entity, scope, distinction from .com |
| `api_reference/authentication.md` | Ed25519 signed `ts + method + path` (analog to Kalshi RSA-PSS) |
| `api_reference/markets/get-markets.md` | Listing endpoint (`gateway.polymarket.us/v1/markets`) |
| `api_reference/markets/get-market-book.md` | Two-sided orderbook (bids + asks both returned, simpler than Kalshi) |
| `api_reference/orders/` | Order placement / modify / cancel — single-call flow, no on-chain step |
| `api_reference/order_book/get-best-bidoffer.md` | BBO endpoint for cheap polling |
| `api_reference/incentives/get-incentive-programs.md` | PM has no LIP equivalent yet (incentive programs exist but smaller scale) |
| `api_reference/rate_limits.md` | PM rate-limit policy |
| `api_reference/websocket/` | WS subscribe model — channels MARKET_DATA, TRADE |
| `fees.md` | Uniform Θ × C × p × (1−p) fee model (taker +0.05, maker −0.0125 rebate); banker's-rounded to $0.01 |
| `incentives/overview.md` | PM incentive structure (no LIP-equivalent rewards as of 2026-05) |
| `incentives/liquidity.md` | PM liquidity programs |
| `oapi-schemas/` | Machine-readable OpenAPI specs (most authoritative for field names) |
| `changelog.md` | Reread on every session — PM API churns more than Kalshi |
| `llms.txt` | Compact index of all PM doc pages |

## Datasets

`datasets/becker/` — third-party prediction-market dataset (Kalshi +
Polymarket.com trades). Vendored; not part of our build. Used by
`src/backtest/becker_loader.py`.

Becker's Polymarket data is `.com` (the international platform), not
`.US`. Cross-venue backtests using this dataset are a **proxy** for
.US retail-flow patterns; they are not directly research-backed for
the .US venue. Re-calibration against ≥30 days of .US trade data
(via `src/data/polymarket_us_ingest.py`, session 7) is required
before any PM-side strategy gets promoted past paper.
