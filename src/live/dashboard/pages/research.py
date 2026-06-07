from __future__ import annotations
# Auto-split from project_dashboard.py (dashboard pages package).
# Pulls the shared infrastructure layer + cross-page helpers.
from src.live.dashboard.shared import *  # noqa: F401,F403
from src.live.dashboard.pages._common import *  # noqa: F401,F403

def _page_research(_query: dict | None = None) -> str:
    research_root = PROJECT_ROOT / "research"
    body = '<div class="section-title">Research papers <span class="caption">academic</span></div>'
    papers = [
        {"file": "papers/dellavedova_2026_execution_not_information.pdf", "principle": "P1",
         "modules": "all", "claim": "Execution edge dominates forecasting edge.",
         "code": "src/core/domain.py (Signal.urgency)"},
        {"file": "papers/yang_2026_skilled_liquidity_provision.pdf", "principle": "P2",
         "modules": "lip_mm, flb_residual", "claim": "A-S half-spread + skew.",
         "code": "src/core/risk_manager.py (avellaneda_stoikov_*)"},
        {"file": "papers/le_2026_decomposing_crowd_wisdom.pdf", "principle": "P3",
         "modules": "flb_residual, signal_aggregator",
         "claim": "Domain priors: politics +0.15α, weather/entertainment -0.09α.",
         "code": "src/core/bayesian_calibration.py (LE_DOMAIN_ALPHA)"},
        {"file": "papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf", "principle": "F3",
         "modules": "flb_residual", "claim": "Favorite-longshot bias on Kalshi (Bürgi prior).",
         "code": "src/core/bayesian_calibration.py (BURGI_*)"},
        {"file": "papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf", "principle": "P2 supporting",
         "modules": "cross_venue_retail_fade (deferred)",
         "claim": "Identifying informed flow on prediction markets.",
         "code": "src/strategies/retail_flow.py + src/strategies/cross_venue.py"},
        {"file": "papers/mitts_ofir_2026_iran_taylor_swift_informed_trading.pdf", "principle": "S1",
         "modules": "news_killswitch", "claim": "Insider profit pre-news; killswitch is the EV-positive defense.",
         "code": "src/live/news_killswitch.py"},
        {"file": "papers/liu_2026_wisdom_insider_sybil.pdf", "principle": "S2 (planned)",
         "modules": "cross_venue_retail_fade (deferred)",
         "claim": "Sybil signatures on prediction markets.",
         "code": "src/strategies/retail_flow.py (has_sybil_cluster)"},
        {"file": "papers/feng_2026_minority_report_earnings_drift.pdf", "principle": "S4 (planned)",
         "modules": "(future news_drift module)",
         "claim": "Post-news drift in event markets.",
         "code": "(deferred)"},
    ]
    rows = []
    for p in papers:
        f = research_root / p["file"]
        flag = "✅" if f.exists() else "⚠"
        rows.append([
            f'{flag} <code class="text-xs">{html.escape(p["file"])}</code>',
            f'<span class="pill muted">{html.escape(p["principle"])}</span>',
            f'<span class="mono text-xs">{html.escape(p["modules"])}</span>',
            html.escape(p["claim"]),
            f'<code class="text-xs">{html.escape(p["code"])}</code>',
        ])
    body += _table(rows, ["paper", "principle", "modules", "claim", "code"])

    body += '<div class="section-title">Kalshi docs <span class="caption">authoritative reference</span></div>'
    docs = [
        ("specs/openapi.yaml", "OpenAPI spec — endpoint + schema ground truth"),
        ("specs/asyncapi.yaml", "WebSocket spec"),
        ("getting_started/api_keys.md", "RSA-PSS auth scheme"),
        ("getting_started/orderbook_responses.md", "Bids-only orderbook; derived asks"),
        ("getting_started/fixed_point_migration.md", "V2 fixed-point dollars"),
        ("getting_started/fee_rounding.md", "Centicent rounding model"),
        ("getting_started/rate_limits.md", "Token-bucket rate limits"),
        ("api_reference/create_order_v2.md", "POST /portfolio/events/orders"),
        ("api_reference/create_order_group.md", "Server-side circuit breaker"),
        ("api_reference/get_incentives.md", "/incentive_programs"),
        ("websockets/orderbook_updates.md", "snapshot + delta + seq"),
        ("incentive_programs/kalshi_lip_scoring_formula.md", "LIP score formula"),
        ("kalshi_fee_formula.md", "Worked-example fee table"),
        ("changelog.md", "Reread on every session"),
    ]
    docs_root = research_root / "kalshi_docs"
    rows = [[
        f'{"✅" if (docs_root / p).exists() else "⚠"} '
        f'<code class="text-xs">research/kalshi_docs/{html.escape(p)}</code>',
        html.escape(d),
    ] for p, d in docs]
    body += _table(rows, ["doc", "what it tells us"])
    return _layout("Research", body, active_path="/research")


# Audit-58 C: _page_kalshi_flb removed — dead route handler. The /kalshi-flb
# route maps to _page_performance_drill("flb_residual") (see the route table),
# not this function; nothing referenced it.






# Export underscore-prefixed names so `from <mod> import *` re-exports
# them (page renderers + helpers are all underscore-prefixed).
__all__ = [_n for _n in dict(globals()) if not _n.startswith('__')]
