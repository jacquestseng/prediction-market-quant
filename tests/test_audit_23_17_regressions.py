"""Audit-23.17 regressions:
  1. Env-pollution defense for KALSHI_MODE / POLYMARKET_MODE.
     A shell-set $env:KALSHI_MODE=paper was silently overriding
     `.env`'s KALSHI_MODE=live because python-dotenv's load_dotenv()
     does NOT override existing env vars. Operator restarted via
     `pmq start` expecting live mode, got paper, 22.6h of unintended
     paper fills. CLAUDE.md P6.d says mode confusion deserves the
     same defense as KALSHI_ENV got in the original audit.
  2. LIP MM `lip_net_edge_summary` — CLV is the wrong metric for a
     market maker (penalises healthy round-trips that capture spread
     regardless of where the contract settles). Replace with
     realised P&L + shadow rebate, per contract.

See CLAUDE.md changelog audit-23.17.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from src.core import db


# ---- 1. Env-pollution defense ----------------------------------------


def test_kalshi_mode_pop_runs_outside_pytest(monkeypatch, tmp_path):
    """Outside pytest, a shell-set KALSHI_MODE must be popped before
    load_dotenv() so .env wins. We simulate the non-pytest condition
    by clearing PYTEST_CURRENT_TEST, then invoke _resolve_settings.
    """
    from src.core import config as cfg

    # Simulate operator running `pmq start` from a shell with
    # $env:KALSHI_MODE=paper set but .env containing KALSHI_MODE=live.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "paper")
    monkeypatch.setenv("POLYMARKET_MODE", "paper")
    monkeypatch.setenv("KALSHI_ENV", "demo")

    # Stub load_dotenv so .env doesn't get read (we just want to
    # verify the pop ran). After the pop, defaults take over:
    # mode='paper', pm_mode='paper', env='prod'.
    captured = {}

    def _fake_load_dotenv(*a, **k):
        captured["mode_after_pop"] = os.environ.get("KALSHI_MODE")
        captured["pm_after_pop"] = os.environ.get("POLYMARKET_MODE")
        captured["env_after_pop"] = os.environ.get("KALSHI_ENV")
        return False

    monkeypatch.setattr("src.core.config.load_dotenv", _fake_load_dotenv)
    # The function reads keys & bankroll from env — provide minimal
    # values so it doesn't fail validation before our assertion path.
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setattr(
        cfg,
        "_resolve_keys",
        lambda env_name: ("test-key", tmp_path / "key.pem"),
    )

    cfg.load_settings()

    # The three safety-critical vars must have been popped BEFORE
    # load_dotenv ran.
    assert captured["mode_after_pop"] is None, (
        "KALSHI_MODE was not popped before load_dotenv — env-pollution "
        "defense for mode is broken; shell value would override .env."
    )
    assert captured["pm_after_pop"] is None, (
        "POLYMARKET_MODE was not popped before load_dotenv — env-"
        "pollution defense for PM mode is broken."
    )
    assert captured["env_after_pop"] is None, (
        "KALSHI_ENV was not popped before load_dotenv — original audit "
        "defense regressed."
    )


def test_pytest_bypass_keeps_monkeypatched_mode(monkeypatch, tmp_path):
    """Inside pytest (PYTEST_CURRENT_TEST set, which pytest does
    automatically), the pop is skipped so tests can drive mode via
    monkeypatch.setenv as they always have. This is the same path
    every existing test relies on.
    """
    from src.core import config as cfg

    # PYTEST_CURRENT_TEST is set by pytest itself during this test —
    # don't clear it. We just verify that the env var survives the
    # resolve call.
    assert os.environ.get("PYTEST_CURRENT_TEST"), (
        "Test infrastructure changed — PYTEST_CURRENT_TEST should be "
        "set by pytest during test execution. This test relies on "
        "that to verify the bypass."
    )
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", "100")
    monkeypatch.setattr(
        cfg,
        "_resolve_keys",
        lambda env_name: ("test-key", tmp_path / "key.pem"),
    )

    cfg.reset_settings_cache()
    s = cfg.load_settings()
    assert s.mode == "live", (
        "PYTEST_CURRENT_TEST bypass failed — monkeypatched KALSHI_MODE "
        "got popped in tests, breaking the existing test suite."
    )


# ---- 2. LIP net-edge summary -----------------------------------------


@pytest.fixture(autouse=True)
def _clean_lip_estimates():
    """conftest._clean_volatile_tables doesn't include lip_estimates;
    clean it here so rebate seeds from one test don't leak.
    """
    with db.cursor() as c:
        c.execute("DELETE FROM lip_estimates")
    yield
    with db.cursor() as c:
        c.execute("DELETE FROM lip_estimates")


def _seed_settled_lip_fill(
    *, ticker: str, side: str, action: str, qty: int,
    fill_price: str, fee: str = "0.00", settlement_cents: int = 100,
    mode: str = "paper", ts_offset_min: int = 60,
) -> None:
    """Insert a settled LIP MM fill: fills row + market_resolutions row.
    All in YES-axis (`yes_eq` math handles the rest).
    """
    ts = (
        datetime.now(timezone.utc) - timedelta(minutes=ts_offset_min)
    ).isoformat()
    settled_ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills "
            " (ts, mode, module_id, market_ticker, side, action, qty, "
            "  fill_price, fee, simulated, client_order_id, venue) "
            "VALUES (?, ?, 'lip_mm', ?, ?, ?, ?, ?, ?, 1, ?, 'kalshi')",
            (ts, mode, ticker, side, action, qty, fill_price, fee,
             f"test-{ticker}-{ts}"),
        )
        c.execute(
            "INSERT OR REPLACE INTO market_resolutions "
            " (market_ticker, event_ticker, market_result, "
            "  settlement_value_cents, settled_ts, source, ingested_ts) "
            "VALUES (?, 'TESTEVT', ?, ?, ?, 'test', ?)",
            (ticker,
             "yes" if settlement_cents == 100 else ("no" if settlement_cents == 0 else "void"),
             settlement_cents, settled_ts, settled_ts),
        )


def _seed_lip_rebate(
    *, ticker: str, rebate_usd: str, mode: str = "paper",
    days_ago: int = 0,
) -> None:
    date_str = (
        datetime.now(timezone.utc) - timedelta(days=days_ago)
    ).strftime("%Y-%m-%d")
    ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT OR REPLACE INTO lip_estimates "
            " (date, mode, market_ticker, estimated_rebate_usd, "
            "  n_quote_seconds, last_updated_ts) "
            "VALUES (?, ?, ?, ?, 3600, ?)",
            (date_str, mode, ticker, rebate_usd, ts),
        )


def test_lip_net_edge_summary_combines_pnl_and_rebate():
    """A winning LIP round-trip (buy YES @ 0.45, settles YES @ 1.00)
    should show positive realised P&L AND credit the shadow rebate.
    Net edge per contract = ($1.00 − $0.45) + rebate_per_contract.
    """
    from src.core.analytics import lip_net_edge_summary

    _seed_settled_lip_fill(
        ticker="KX-LIPNET-WIN", side="yes", action="buy",
        qty=10, fill_price="0.45", settlement_cents=100,
    )
    _seed_lip_rebate(ticker="KX-LIPNET-WIN", rebate_usd="2.00")

    info = lip_net_edge_summary(mode="paper", days=30)
    assert info is not None, "no settled LIP fills should not happen here"
    assert info["n_fills"] == 1
    assert info["total_qty"] == 10
    # Realised P&L = (1.00 - 0.45) * 10 - 0 = 5.50
    assert info["realised_pnl_dollars"] == pytest.approx(5.50, abs=1e-3)
    # Rebate = 2.00 (from lip_estimates seed)
    assert info["rebate_dollars"] == pytest.approx(2.00, abs=1e-3)
    # Per-contract spread = 0.55, per-contract rebate = 0.20
    assert info["realised_pnl_per_contract"] == pytest.approx(0.55, abs=1e-3)
    assert info["rebate_per_contract"] == pytest.approx(0.20, abs=1e-3)
    assert info["net_edge_per_contract"] == pytest.approx(0.75, abs=1e-3)
    assert info["win_rate"] == pytest.approx(1.0, abs=1e-6)


def test_lip_net_edge_summary_returns_none_with_no_fills():
    """Empty window → None (the dashboard renders an em-dash card)."""
    from src.core.analytics import lip_net_edge_summary

    info = lip_net_edge_summary(mode="paper", days=30)
    assert info is None


def test_lip_net_edge_summary_loser_shows_negative_spread():
    """A LIP fill that settles on the losing side: realised P&L is
    negative, rebate (if any) partially offsets — net edge can still
    be negative. Verifies the formula doesn't double-count fees or
    flip sign on losers.
    """
    from src.core.analytics import lip_net_edge_summary

    # Buy YES @ 0.70, settles NO → lose 0.70/contract.
    _seed_settled_lip_fill(
        ticker="KX-LIPNET-LOSS", side="yes", action="buy",
        qty=5, fill_price="0.70", settlement_cents=0,
    )
    info = lip_net_edge_summary(mode="paper", days=30)
    assert info is not None
    # Realised P&L = (0.00 - 0.70) * 5 = -3.50
    assert info["realised_pnl_dollars"] == pytest.approx(-3.50, abs=1e-3)
    assert info["rebate_dollars"] == pytest.approx(0.0, abs=1e-3)
    assert info["net_edge_per_contract"] < 0
    assert info["win_rate"] == 0.0


def test_lip_net_edge_summary_mode_filter():
    """Filter by mode='live' must exclude paper fills (and vice
    versa). The audit-23.17 motivating bug was inadvertent paper
    fills polluting what the operator expected to be a live view.
    """
    from src.core.analytics import lip_net_edge_summary

    _seed_settled_lip_fill(
        ticker="KX-LIPNET-PAPER", side="yes", action="buy",
        qty=10, fill_price="0.40", settlement_cents=100, mode="paper",
    )
    _seed_settled_lip_fill(
        ticker="KX-LIPNET-LIVE", side="yes", action="buy",
        qty=5, fill_price="0.60", settlement_cents=100, mode="live",
    )
    paper = lip_net_edge_summary(mode="paper", days=30)
    live = lip_net_edge_summary(mode="live", days=30)
    assert paper is not None and live is not None
    assert paper["total_qty"] == 10
    assert live["total_qty"] == 5
    # Paper: (1.00 - 0.40) * 10 = 6.00; live: (1.00 - 0.60) * 5 = 2.00
    assert paper["realised_pnl_dollars"] == pytest.approx(6.0, abs=1e-3)
    assert live["realised_pnl_dollars"] == pytest.approx(2.0, abs=1e-3)
