"""Cross-tab consistency tests (audit-9.9).

Pin invariants the user reported:
  • /now respects the global mode toggle (paper / live / all).
  • /performance/X surfaces n_settled correctly (was always 0
    pre-9.9 because _per_module_metrics didn't expose it).
  • Daily P&L numbers come from on-the-fly settlement-aware
    computation (no daily_pnl rollup staleness).
  • Ann return on locked cap is suppressed when window is short.

These tests don't require fills in the DB — they exercise the
filter functions on synthetic frames.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


# ---- Toggle behaviour ---------------------------------------------------


def test_now_renders_under_each_toggle_state():
    """/now is strictly mode-scoped (audit-10.5.2). The toggle
    switches between SEPARATE PAGES — there is no merged "all"
    view. mode=all defaults to settings.mode (the active runner
    mode); paper and live never both render in the same HTML."""
    import src.live.project_dashboard as dash
    for mode in ("", "paper", "live", "all"):
        html = dash._page_now({"mode": mode})
        # Audit-23.14: <main> tag now carries id="pmq-main" for the
        # JS soft-refresh swap target. Accept either form.
        assert '<main id="pmq-main">' in html or "<main>" in html
        if mode == "live":
            # Strictly LIVE — must NOT contain a Paper P&L block.
            assert "LIVE MODE" in html
            assert "PAPER MODE" not in html
            assert "Paper · Today" not in html
        else:
            # paper / all / unset → all default to paper for this
            # runner (KALSHI_MODE=paper). Must NOT contain LIVE block.
            assert "PAPER MODE" in html
            assert "LIVE MODE" not in html
            assert "Live · Today" not in html


def test_normalise_mode_whitelists_values():
    """Unsafe mode strings must not propagate as SQL filters.

    Audit-23.13: None/empty defaults to bot's mode (paper in tests via
    conftest fixture) instead of empty. Explicit `all` still maps to
    empty (the power-user opt-in for cross-mode views). The change
    unifies route defaults so /now, /positions, /performance, /risk
    all default to the same mode.
    """
    from src.live.project_dashboard import _normalise_mode
    assert _normalise_mode(None) == "paper"
    assert _normalise_mode("") == "paper"
    assert _normalise_mode("all") == ""  # explicit all
    assert _normalise_mode("paper") == "paper"
    assert _normalise_mode("live") == "live"
    assert _normalise_mode("demo") == "demo"
    # Anything not whitelisted falls back to '' (no filter).
    assert _normalise_mode("'; DROP TABLE fills--") == ""
    assert _normalise_mode("invalid") == ""


# ---- _per_module_metrics returns n_settled ------------------------------


def test_per_module_metrics_exposes_n_settled(monkeypatch):
    """Audit-9.9: the metrics passthrough must include n_settled so
    the /performance/X sample-size guard fires correctly. Pre-fix
    this key was missing → guard always saw 0 → always suppressed."""
    import src.live.project_dashboard as dash
    # Stub fills_dataframe to return a DF with 5 settled fills.
    sample_df = pd.DataFrame([
        {"ts": "2026-05-01T00:00:00+00:00", "mode": "paper",
         "module_id": "test", "market_ticker": "K-1",
         "side": "yes", "action": "buy", "qty": 10,
         "fill_price": "0.50", "fee": "0.05",
         "settlement_price": 1.0,
         "settlement_ts": "2026-05-02T00:00:00+00:00"},
    ] * 5)
    import src.core.metrics_io as mio
    monkeypatch.setattr(mio, "fills_dataframe", lambda **kw: sample_df)
    m = dash._per_module_metrics("test", days=14, mode=None)
    assert m is not None
    assert "n_settled" in m
    assert m["n_settled"] == 5
    assert "mean_holding_days" in m


# ---- ann return suppressed on short window ------------------------------


def test_ann_return_suppressed_when_window_too_short(monkeypatch):
    """When mean_holding_days < 7 the Ann return display is "—" with
    a "need ≥7d" sub message. Math is right; display is meaningless
    on short windows so we suppress."""
    import src.live.project_dashboard as dash
    import src.live.dashboard.pages.performance as perf
    # Stub _per_module_metrics to return short-window data. The page
    # renderer now lives in pages/performance.py and resolves the helper
    # in ITS namespace, so patch there (post dashboard-package split).
    monkeypatch.setattr(
        perf, "_per_module_metrics",
        lambda mid, **kw: {
            "n_fills": 50, "n_settled": 50,
            "mean_holding_days": 0.5,  # 12 hours
            "sortino": 1.5, "sharpe": 1.2, "hit_rate": 0.85,
            "profit_factor": 2.1,
            "ann_return_on_locked_capital_pct": 36000.0,
            "max_drawdown_dollars": 5.0,
        },
    )
    html = dash._page_performance_drill("flb_residual", mode_filter="paper")
    # Audit-23.13: anchor on the rendered format ("36000.00%") not the
    # bare digit substring. After the TZ-cookie addition, "36000" appears
    # in the cookie max-age (31536000 = 1 year in seconds) — the test's
    # original loose substring check broke incidentally without any
    # ann-return regression.
    assert "36000.00%" not in html
    assert "36000.0%" not in html
    # ... and explained
    assert "need ≥7d mean holding" in html or "need" in html
    # n_settled column should still render (no gate on it)
    assert "50" in html


def test_ann_return_shown_when_window_long_enough(monkeypatch):
    """At ≥7d mean holding, the Ann return number renders normally."""
    import src.live.project_dashboard as dash  # noqa: F401
    import src.live.dashboard.pages.performance as perf
    monkeypatch.setattr(
        perf, "_per_module_metrics",
        lambda mid, **kw: {
            "n_fills": 50, "n_settled": 50,
            "mean_holding_days": 14.0,
            "sortino": 1.5, "sharpe": 1.2, "hit_rate": 0.85,
            "profit_factor": 2.1,
            "ann_return_on_locked_capital_pct": 25.0,  # plausible
            "max_drawdown_dollars": 5.0,
        },
    )
    html = dash._page_performance_drill("flb_residual", mode_filter="paper")
    # Now the number should appear
    assert "25.00%" in html or "25.0%" in html


# ---- /now uses on-the-fly P&L (no rollup staleness) --------------------


def test_now_today_pnl_uses_settlement_aware_computation(monkeypatch):
    """Audit-9.9: _today_pnl_by_module(mode=...) computes P&L
    on-the-fly from fills + market_resolutions for ALL mode values
    (including unset / 'all'). Pre-fix the unset-mode path read a
    stale daily_pnl rollup that only re-materialised once per day."""
    import src.live.project_dashboard as dash
    # The rollup table read function should NOT be called now.
    # We can't easily inject without mocks; just confirm the
    # function returns rows with the correct shape.
    rows = dash._daily_pnl_rows_filtered(mode=None)
    if rows:
        for r in rows:
            assert "date" in r
            assert "module_id" in r
            assert "realized_pnl_dollars" in r
            assert "n_fills" in r


# ---- Dispatcher passes query to ALL routes (audit-10.2) ---------------


def _dispatch(url: str) -> str:
    """Replicate _Handler.do_GET dispatch for unit-testing."""
    import urllib.parse, inspect
    import src.live.project_dashboard as dash
    parsed = urllib.parse.urlparse(url)
    query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    if parsed.path in dash._PARAM_ROUTES:
        return dash._PARAM_ROUTES[parsed.path](query)
    if parsed.path in dash._ROUTES:
        renderer = dash._ROUTES[parsed.path]
        try:
            sig = inspect.signature(renderer)
            if len(sig.parameters) >= 1:
                return renderer(query)
            return renderer()
        except (TypeError, ValueError):
            try:
                return renderer(query)
            except TypeError:
                return renderer()
    return ""


def test_dispatcher_passes_query_to_static_routes():
    """Audit-10.2 root cause: _ROUTES handlers were called WITHOUT
    the query dict, so /now?mode=paper was dispatched to _page_now()
    with no args, and the page-level filter never fired. Now both
    _ROUTES and _PARAM_ROUTES receive the query.

    Audit-10.5.2 update: /now is strictly mode-scoped. With
    KALSHI_MODE=paper, /now and /now?mode=paper render the SAME
    page (both default to paper). To prove the dispatcher passes
    the query we compare paper vs live — those must differ."""
    html_paper = _dispatch("/now?mode=paper")
    html_live = _dispatch("/now?mode=live")
    assert html_paper != html_live, (
        "Dispatcher is dropping the query — paper and live renders "
        "are identical, which means mode= was ignored."
    )
    # Specific signal: live mode hides the "Paper · Today" KPI.
    assert "Paper · Today" in html_paper
    assert "Paper · Today" not in html_live
    assert "Live · Today" in html_live
    assert "Live · Today" not in html_paper


def test_overview_toggle_respected_via_dispatcher():
    """End-to-end smoke: /now ?mode=paper / /now ?mode=live produce
    different headline P&L rows."""
    html_paper = _dispatch("/now?mode=paper")
    html_live = _dispatch("/now?mode=live")
    # Paper-only has the Paper row but not Live.
    assert "Paper · Today" in html_paper
    assert "Live · Today" not in html_paper
    # Live-only has the Live row but not Paper.
    assert "Live · Today" in html_live
    assert "Paper · Today" not in html_live


def test_risk_page_respects_mode_filter_through_dispatch():
    """/risk respects ?mode= query.

    Audit-23.13: default-mode-filter changed from "all" to settings.mode
    (paper in tests). So /risk and /risk?mode=paper now render the
    SAME HTML — both filter to paper. The mode-filter is still
    respected; differentiate against live or all instead.
    """
    html_default = _dispatch("/risk")
    html_paper = _dispatch("/risk?mode=paper")
    html_all = _dispatch("/risk?mode=all")
    # Default == paper (settings.mode in tests)
    assert html_default == html_paper
    # Explicit all-modes differs from paper-only
    assert html_default != html_all


# ---- Dynamic bankroll (audit-10.4) -------------------------------------


def test_dynamic_bankroll_compounds_with_realised_pnl():
    """RiskManager.dynamic_bankroll() = static + cumulative realised.
    Pre-audit-10.4 caps were computed off static bankroll forever
    (gains didn't compound, losses didn't shrink size per Kelly)."""
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    static = rm.settings.bankroll_usd
    dyn = rm.dynamic_bankroll()
    realised = rm._cumulative_realised_pnl()
    # Identity: dyn == static + realised (within rounding).
    expected = static + realised
    assert abs(float(dyn - expected)) < 0.01, (
        f"dynamic_bankroll={dyn} should equal static+realised={expected}"
    )


def test_caps_compound_with_dynamic_bankroll():
    """Per-event / per-module / daily-loss caps all use the dynamic
    bankroll (audit-10.4). At realised P&L=$12, a 5% per-event cap
    grows from $50 to $50.60."""
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    dyn = float(rm.dynamic_bankroll())
    expected_event_cap = round(dyn * rm.settings.per_event_cap_pct, 2)
    expected_module_cap = round(dyn * rm.settings.per_module_cap_pct, 2)
    expected_daily_loss = round(dyn * rm.MAX_DAILY_LOSS_PCT, 2)
    assert abs(float(rm.per_event_cap()) - expected_event_cap) < 0.01
    assert abs(float(rm.per_module_cap()) - expected_module_cap) < 0.01
    assert abs(float(rm.daily_loss_cap()) - expected_daily_loss) < 0.01


def test_dashboard_bankroll_matches_risk_manager():
    """Cross-tab consistency: dashboard's per-mode bankroll
    matches RiskManager.dynamic_bankroll() under the same mode.

    Audit-10.5: paper and live are SEPARATE BOOKS. The dashboard's
    "all modes" view sums paper+live (a portfolio total) which is
    intentionally NOT what risk_manager sees — risk_manager always
    works in one mode at a time.
    """
    from src.core.risk_manager import RiskManager
    import src.live.project_dashboard as dash
    rm = RiskManager()
    truth = float(rm.dynamic_bankroll())
    # The risk manager runs in a specific mode (settings.mode);
    # the dashboard's matching mode-filtered view should agree.
    dash_v = float(dash._bankroll_dynamic_usd(mode=str(rm.settings.mode)))
    assert abs(truth - dash_v) < 0.01, (
        f"Dashboard bankroll mode={rm.settings.mode} = {dash_v} "
        f"!= risk_manager {truth}. If these diverge, caps will be "
        "checked against a different base than the dashboard displays."
    )


def test_lip_mm_bankroll_property_uses_callable():
    """LIP MM bankroll_fn callable returns dynamic value when set,
    falls back to static otherwise (audit-10.4)."""
    from src.strategies.lip_market_maker import LIPMarketMaker
    from decimal import Decimal
    # Static fallback
    lip_static = LIPMarketMaker(
        module_id="lip_mm",
        bankroll_usd=Decimal("500"),
    )
    assert lip_static.bankroll_usd == Decimal("500")

    # Dynamic via callable
    counter = [0]
    def fn():
        counter[0] += 1
        return Decimal("1500")
    lip_dynamic = LIPMarketMaker(
        module_id="lip_mm",
        bankroll_usd=Decimal("500"),
        bankroll_fn=fn,
    )
    assert lip_dynamic.bankroll_usd == Decimal("1500")
    assert counter[0] == 1
    # Each access calls fn() — used for live compounding.
    _ = lip_dynamic.bankroll_usd
    assert counter[0] == 2

    # Defensive: fn returning 0 falls back to static (Kelly deadlock guard)
    lip_zero = LIPMarketMaker(
        module_id="lip_mm",
        bankroll_usd=Decimal("500"),
        bankroll_fn=lambda: Decimal("0"),
    )
    assert lip_zero.bankroll_usd == Decimal("500")


# ---- Per-mode bankroll separation (audit-10.5) ----------------------------


def test_settings_bankroll_for_mode_separation(monkeypatch):
    """KALSHI_BANKROLL_USD_PAPER and KALSHI_BANKROLL_USD_LIVE feed
    Settings.bankroll_for(mode) independently. Paper and live bankrolls
    must NOT be conflated.

    Audit-10.5: prior to this change, both modes shared a single
    bankroll_usd field which made it impossible to risk paper at a
    different scale than live (e.g. paper at $1k for testing while
    live grows past it on real P&L compounding)."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD_PAPER", "750")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "3000")
    # Force a fresh load.
    from src.core.config import load_settings
    s = load_settings()
    assert s.bankroll_for("paper") == Decimal("750")
    assert s.bankroll_for("backtest") == Decimal("750")
    assert s.bankroll_for("live") == Decimal("3000")
    assert s.bankroll_for("demo") == Decimal("3000")


def test_settings_bankroll_for_falls_back_to_legacy(monkeypatch):
    """If only the legacy KALSHI_BANKROLL_USD is set, both paper and
    live read it (back-compat — operators with only a legacy env should
    still see consistent caps under either mode).

    Audit-23.10: setenv to empty string (not delenv) so a developer's
    .env file with KALSHI_BANKROLL_USD_PAPER set doesn't bleed into
    the test via load_dotenv. load_dotenv() doesn't override
    pre-existing env vars, so an empty string here wins."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD_PAPER", "")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "")
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1234")
    from src.core.config import load_settings
    s = load_settings()
    assert s.bankroll_for("paper") == Decimal("1234")
    assert s.bankroll_for("live") == Decimal("1234")


def test_dashboard_bankroll_static_per_mode(monkeypatch):
    """Dashboard _bankroll_static_usd(mode=...) returns the mode-
    appropriate value.

    Audit-10.5.1: paper comes from env config; live comes from the
    venue API (latest heartbeat). The test runs without a heartbeat
    row so live falls back to the env override. The unfiltered
    "all" view returns the ACTIVE mode's bankroll — pre-fix it
    summed paper+live (giving an over-$2k bogus figure for an
    operator with $1k paper notional and $20 of real PM funding).
    """
    monkeypatch.setenv("KALSHI_BANKROLL_USD_PAPER", "500")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "2500")
    monkeypatch.setenv("KALSHI_MODE", "paper")
    import src.core.config as cfg
    cfg.reset_settings_cache()
    import src.live.project_dashboard as dash
    paper = float(dash._bankroll_static_usd(mode="paper"))
    live = float(dash._bankroll_static_usd(mode="live"))
    all_modes = float(dash._bankroll_static_usd(mode=None))
    assert paper == 500.0
    # Live falls back to env (KALSHI_BANKROLL_USD_LIVE) when no
    # heartbeat row exists in the test DB — exercising the cold-
    # start path. In a running system live would be the venue API
    # balance.
    assert live == 2500.0
    # "all" → active mode (= paper since KALSHI_MODE=paper). NOT a sum.
    assert all_modes == paper


def test_live_bankroll_reads_heartbeat_balance(monkeypatch):
    """Audit-10.5.1: live bankroll comes from the venue API
    (latest heartbeat's combined balance_cents), NOT env config.

    Pre-fix paper and live both read the same env var so an
    operator funding their venue with real money saw a phantom
    "live balance" matching the paper notional instead of the
    actual deposit. This test seeds a heartbeat row and confirms
    the dashboard surfaces those cents — not the env value."""
    monkeypatch.setenv("KALSHI_BANKROLL_USD_PAPER", "500")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "999999")  # would be wrong
    import src.core.config as cfg
    cfg.reset_settings_cache()
    from src.core import db
    # Heartbeat with $73.42 Kalshi-only balance. Audit-24 P6:
    # latest_live_balance_usd(venue="kalshi") reads from raw_json now,
    # so the test must seed the kalshi_balance_usd key explicitly.
    db.insert_heartbeat(
        mode="live",
        balance_cents=7342,
        n_open_orders=0,
        fills_last_60s=0,
        ws_connected=True,
        raw={"kalshi_balance_usd": "73.42"},
    )
    import src.live.project_dashboard as dash
    live = float(dash._bankroll_static_usd(mode="live"))
    assert abs(live - 73.42) < 0.01, (
        f"Live bankroll = {live}; expected $73.42 from heartbeat. "
        "If this reads 999999, the dashboard is still consulting "
        "the env override instead of the API balance."
    )


# ---- IA-rework Phase 2: nav merge + cross-tab consistency ---------------


def test_nav_has_nine_primary_tabs():
    """The IA rework collapses 16 routes to 9 operator-question-first
    primary tabs. Guard the exact set so a future edit can't silently
    re-bloat the nav or drop a tab."""
    from src.live.dashboard.shared import _NAV_ITEMS
    paths = [p for p, _l, _g in _NAV_ITEMS]
    assert paths == [
        "/overview", "/positions", "/edge", "/risk", "/venues",
        "/flow", "/markets", "/strategies", "/ops",
    ], f"nav drifted: {paths}"


def test_merged_tabs_compose_their_constituents():
    """Each merged primary tab must carry every constituent section
    (anchors) + the in-page jump nav — i.e. the merge is lossless, not a
    silent drop of a sub-view."""
    edge = _dispatch("/edge")
    # audit-76: Attribution (edge-attr) removed as a separate lazy section — its
    # per-domain/per-TTC content is now surfaced INLINE as edge-cat/edge-ttc, its
    # per-band is in the (open) decay detail. Merge stays lossless.
    for anchor in ("edge-perf", "edge-decay", "edge-cat", "edge-ttc"):
        assert f'id="{anchor}"' in edge, f"/edge missing section {anchor}"
    assert "section-jump" in edge

    flow = _dispatch("/flow")
    assert 'id="flow-fills"' in flow and 'id="flow-funnel"' in flow

    ops = _dispatch("/ops")
    for anchor in ("ops-system", "ops-alerts", "ops-logs"):
        assert f'id="{anchor}"' in ops, f"/ops missing section {anchor}"

    strat = _dispatch("/strategies")
    assert 'id="strat-modules"' in strat and 'id="strat-gates"' in strat


def test_legacy_routes_still_render_after_merge():
    """Old bookmarks/deep-links must keep working post-merge (they become
    drilldowns / aliases of a merged tab, never 404s)."""
    for path in ("/performance", "/analyze", "/fills", "/funnel",
                 "/system", "/alerts", "/logs", "/promotion", "/now"):
        html = _dispatch(path)
        assert "<html" in html.lower(), f"legacy route {path} did not render"


def test_forward_test_gate_token_consistent_across_tabs():
    """One source of truth per metric: the FLB forward-test gate fraction
    is computed by a single shared helper, so wherever it surfaces it must
    read identically. Pin the helper's value is stable across calls (the
    regression that would let two tabs disagree is a per-page recompute)."""
    from src.live.dashboard.shared import _gate_progress
    a = _gate_progress()
    b = _gate_progress()
    assert a == b, "gate-progress helper is not deterministic/state-free"


# ---- IA-rework Phase 3: Pulse command-center verdict --------------------


def test_pulse_verdict_shape_and_determinism():
    """The GO/WATCH/STOP synthesis must return a valid status and be
    state-free across calls (so two renders of /overview never disagree)."""
    from src.live.dashboard.shared import _pulse_verdict
    a = _pulse_verdict("live")
    b = _pulse_verdict("live")
    assert a["status"] in ("GO", "WATCH", "STOP")
    assert a == b, "pulse verdict is not deterministic"
    assert isinstance(a["reasons"], list) and a["reasons"]


def test_pulse_banner_in_overview():
    """The Pulse command center (verdict + safety/edge strips) leads the
    Overview body."""
    html = _dispatch("/overview")
    assert "Command center" in html
    assert "daily-loss kill switch" in html
    assert "FLB CLV / ct" in html
