# Research

Authoritative source of all third-party research the strategy code is
built on. Two parts:

- `papers/` — academic PDFs (Bürgi, Yang, Le, Della Vedova, etc.)
- `kalshi_docs/` — mirror of Kalshi's official API/WebSocket docs.
  Always grep this directory before asserting any Kalshi-specific
  fact (training data on Kalshi is unreliable).

The dashboard `/research` page renders this same index live.

## Paper → module index

Every active module's logic ties to a peer-reviewed source. Code that
implements a paper's claim cites the file path in a header comment.

| Paper | Principle | Module(s) | Code citation |
|---|---|---|---|
| `papers/dellavedova_2026_execution_not_information.pdf` | P1 (execution > forecasting) | all | `src/core/domain.py` (Signal.urgency) |
| `papers/yang_2026_skilled_liquidity_provision.pdf` | P2 (maker-first, role-flexible) | lip_mm, flb_residual | `src/core/risk_manager.py` (avellaneda_stoikov_*) |
| `papers/le_2026_decomposing_crowd_wisdom.pdf` | P3 (domain priors) | flb_residual, signal_aggregator | `src/core/bayesian_calibration.py` (LE_DOMAIN_ALPHA) |
| `papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf` | F3 (FLB on Kalshi) | flb_residual | `src/core/bayesian_calibration.py` (BURGI_*) |
| `papers/diercks_katz_wright_2026_kalshi_macro_markets.pdf` | — | cme_macro | `src/strategies/cme_macro.py` |
| `papers/akey_gregoire_harvie_harvie_martineau_2026_who_wins.pdf` | P2 (informed-flow filter) | risk_manager (adv-sel budget) | `src/core/risk_manager.py` (AdverseSelectionTracker) |
| `papers/mitts_ofir_2026_insider_trading_in_prediction_markets.pdf` | S1 (defensive) | news_killswitch | `src/live/news_killswitch.py` |
| `papers/ng_et_al_2026_polymarket_leads_kalshi.pdf` | S3 (deferred) | (future Module 3) | n/a |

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

## Datasets

`datasets/becker/` — third-party prediction-market dataset (Kalshi +
Polymarket trades). Vendored; not part of our build. Used by
`src/backtest/becker_loader.py`.
