"""Audit-72 regression tests — the cap-basis poisoning behind the
recurring live cap breaches (2026-06-11: 46-ct and 50-ct positions vs a
~27-ct per-event cap).

ROOT CAUSE CHAIN (each layer pinned here):
  1. The heartbeat loop recorded a FAILED Kalshi balance fetch as a real
     $0 (`except: bal_k = Decimal("0")` → `kalshi_balance_usd: "0"`).
  2. db.latest_live_balance_usd returned that 0 verbatim (its lookback
     only fired on a MISSING key, not a garbage value).
  3. risk_manager.dynamic_bankroll's `live_bal > 0` test then silently
     substituted settings.bankroll_usd ($1000 default) — a fail-OPEN
     fallback that DOUBLED the cap basis on a ~$300 account. Every cap
     (per-event/module/category), the FLB per-ticker contract cap, AND
     Kelly all multiply this one number, so no layer was independent.
     Every breach order fired within ~2 min of a zero-balance heartbeat.

THE FIX (fail CLOSED, layered):
  * get_balance raises on a malformed body instead of fabricating $0.
  * The heartbeat writes None (NULL balance_cents) on fetch failure so
    failure rows are invisible to latest_live_balance_usd.
  * latest_live_balance_usd treats negative garbage as missing.
  * dynamic_bankroll: balance unknown → last-good value, else $1 floor
    (new risk blocked) — NEVER an env-configured constant.
  * enforce_caps skips its sweep cycle when the balance is unknown.
  * FLB's absolute contract clamps (60/ticker, 400 aggregate) no longer
    scale with a possibly-poisoned basis.
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal
from typing import Optional

import pytest

PROJECT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir)
)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db  # noqa: E402


def _live_settings(monkeypatch):
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    monkeypatch.setenv("KALSHI_MODE", "live")
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    from src.core.config import reset_settings_cache
    reset_settings_cache()


def _good_heartbeat(balance_usd: str):
    cents = int(Decimal(balance_usd) * 100)
    db.insert_heartbeat(
        mode="live", balance_cents=cents,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": balance_usd},
    )


def _failure_heartbeat():
    """Post-audit-72 failure write: balance_cents NULL, venue key None."""
    db.insert_heartbeat(
        mode="live", balance_cents=None,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": None, "polymarket_balance_usd": "70.00"},
    )


def _legacy_poison_heartbeat():
    """Pre-audit-72 poison write: the exact incident shape — combined
    balance_cents=7000 (PM $70), kalshi_balance_usd '0' from the
    swallowed fetch failure."""
    db.insert_heartbeat(
        mode="live", balance_cents=7000,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": "0", "polymarket_balance_usd": "70.00"},
    )


# ---- 1. get_balance source truthfulness ------------------------------


def test_get_balance_raises_on_malformed_body():
    """A 2xx body with neither balance field must RAISE — a fabricated
    $0 is indistinguishable from an empty account downstream."""
    from src.core.venues.kalshi import KalshiClient

    client = object.__new__(KalshiClient)

    async def _fake_get(path, *, params=None):
        return {"unexpected": "shape"}
    client.get = _fake_get

    with pytest.raises(ValueError, match="balance"):
        asyncio.run(KalshiClient.get_balance(client))


def test_get_balance_returns_genuine_zero():
    """A well-formed body reporting 0 cents is a REAL $0 — returned."""
    from src.core.venues.kalshi import KalshiClient

    client = object.__new__(KalshiClient)

    async def _fake_get(path, *, params=None):
        return {"balance": 0}
    client.get = _fake_get

    assert asyncio.run(KalshiClient.get_balance(client)) == Decimal("0")


# ---- 2. latest_live_balance_usd row hygiene ---------------------------


def test_failure_heartbeat_row_invisible_to_balance_read(monkeypatch):
    """A failure row (balance_cents NULL) must be skipped entirely —
    the read returns the most recent GOOD row's value."""
    _live_settings(monkeypatch)
    _good_heartbeat("418.23")
    _failure_heartbeat()  # newest row — must be invisible
    v = db.latest_live_balance_usd(venue="kalshi")
    assert v == Decimal("418.23"), f"expected last GOOD balance; got {v}"


def test_negative_garbage_balance_falls_to_lookback(monkeypatch):
    """A negative venue value is garbage, not a balance — the read must
    fall back to the previous good row, not return it."""
    _live_settings(monkeypatch)
    _good_heartbeat("400.00")
    db.insert_heartbeat(
        mode="live", balance_cents=100,
        bankroll_util_pct=0.0, n_open_orders=0,
        ws_connected=True, n_msgs_last_60s=10,
        raw={"kalshi_balance_usd": "-5.00"},
    )
    v = db.latest_live_balance_usd(venue="kalshi")
    assert v == Decimal("400.00"), f"expected lookback to good row; got {v}"


# ---- 3. dynamic_bankroll fail-closed ---------------------------------


def test_dynamic_bankroll_no_balance_floors_to_1_not_1000(monkeypatch):
    """THE core fail-closed pin: live mode, NO balance rows at all, and
    KALSHI_BANKROLL_USD=1000 in env — dynamic_bankroll must return the
    $1 floor (new risk blocked), NOT the $1000 config default that
    inflated every cap during the incident."""
    _live_settings(monkeypatch)
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    b = rm.dynamic_bankroll()
    assert b == Decimal("1"), (
        f"balance-unknown must fail closed to $1, got {b} — a value of "
        f"1000 means the fail-OPEN env-default fallback is back"
    )


def test_dynamic_bankroll_uses_last_good_on_feed_loss(monkeypatch):
    """Once a good balance has been seen this process, losing the feed
    keeps sizing on the last-good value (not $1, not $1000)."""
    _live_settings(monkeypatch)
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    _good_heartbeat("418.23")
    assert rm.dynamic_bankroll() == Decimal("418.23")
    # Feed loss: all rows gone (conftest-truncate-style) + cache bust.
    with db.cursor() as c:
        c.execute("DELETE FROM heartbeats")
    rm._bankroll_cache = None
    b = rm.dynamic_bankroll()
    assert b == Decimal("418.23"), (
        f"feed loss must fall back to last-good process value; got {b}"
    )


def test_dynamic_bankroll_genuine_zero_floors_to_1(monkeypatch):
    """A venue-confirmed $0 (empty / fully-deployed account) floors to
    $1 — no new risk — and must NOT inflate to the config default."""
    _live_settings(monkeypatch)
    _good_heartbeat("0.00")
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    b = rm.dynamic_bankroll()
    assert b == Decimal("1"), f"genuine $0 must floor to $1; got {b}"


# ---- 4. THE incident pin ---------------------------------------------


def test_incident_zero_balance_heartbeat_must_not_inflate_caps(monkeypatch):
    """End-to-end pin of the 2026-06-11 breach: a legacy-style poisoned
    heartbeat (kalshi_balance_usd '0') landing AFTER a good one must
    never RAISE the per-event cap. Pre-fix: cap jumped ~$21 → ~$50
    (5% × $1000 fallback) and a 46-ct/$38.64 order passed."""
    _live_settings(monkeypatch)
    from src.core.risk_manager import RiskManager
    rm = RiskManager()
    _good_heartbeat("418.23")
    cap_good = rm.per_event_cap()
    assert cap_good < Decimal("38.64"), (
        "fixture sanity: the breach order must exceed the honest cap"
    )

    _legacy_poison_heartbeat()  # the incident's exact row shape
    rm._bankroll_cache = None
    rm._equity_cache = None
    rm._cap_base_cache = None
    cap_poisoned = rm.per_event_cap()
    assert cap_poisoned <= cap_good, (
        f"poisoned $0-balance heartbeat INFLATED the cap "
        f"{cap_good} -> {cap_poisoned}; the $1000 fail-open fallback "
        f"is back — this is the exact breach mechanism"
    )
    # And specifically: the breach order must not fit.
    assert cap_poisoned < Decimal("38.64"), (
        f"a 46-ct @ $0.84 order (the real breach) would pass cap "
        f"{cap_poisoned}"
    )


# ---- 5. enforce_caps sweep skip --------------------------------------


def test_enforce_caps_skips_when_balance_unknown(monkeypatch):
    """The breach sweep must SKIP (return 0, cancel nothing) when the
    balance is unknown — not act on the $1000 env default."""
    _live_settings(monkeypatch)
    from src.core.reconcile import enforce_caps

    cancelled: list[str] = []

    class _Client:
        async def get(self, path, *, params=None):
            if path == "/portfolio/orders":
                return {"orders": [{
                    "order_id": "kal-ec-1", "ticker": "KXEC-1",
                    "remaining_count": 10, "side": "no", "action": "buy",
                    "no_price_dollars": "0.84",
                }]}
            raise AssertionError(f"unexpected path {path}")

        async def cancel_order(self, order_id):
            cancelled.append(order_id)

    n = asyncio.run(enforce_caps(_Client()))
    assert n == 0
    assert cancelled == [], "sweep must not act on an unknown balance"


# ---- 6. FLB absolute clamps ------------------------------------------


def test_flb_clamps_bound_poisoned_bankroll():
    """The FLB per-ticker/aggregate caps derive from the SAME bankroll
    basis as every other layer — the absolute clamps are the only
    basis-independent bound. A poisoned $10,000 bankroll_fn must clamp
    at 60/ticker and 400 aggregate."""
    from src.strategies.flb_residual import FLBResidualStrategy

    s = FLBResidualStrategy(
        bankroll_fn=lambda: Decimal("10000"),
        per_event_cap_pct=0.05,
        per_module_cap_pct=0.25,
    )
    assert s._per_ticker_cap_contracts() == 60, (
        "per-ticker absolute clamp must bind on a runaway bankroll"
    )
    assert s._aggregate_cap_contracts() == 400, (
        "aggregate absolute clamp must bind on a runaway bankroll"
    )
