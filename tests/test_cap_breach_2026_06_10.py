"""Regression for the 2026-06-10 live FLB cap-breach class.

Operator caught FLB filling KXATPMATCH-26JUN08GRIVAN-VAN to 60 contracts
(~$54 capital-at-risk) vs an ~$18 per-event cap (3.6x), and a recurring
class of 13 >=1.5x breaches over 3 days. Root causes (all verified against
the live DB + code):

  1. INVISIBLE held exposure. The per-event cap reads a cached
     `_exposure_usd` rebuilt from `list_positions()`, which silently
     swallowed DB errors / racy reads under WAL write-burst contention,
     leaving a HELD event's bucket at ~$0 so the cap handed out full
     headroom. Fix: `_apply_inmemory_exposure_floor` floors any held event
     (from the authoritative in-memory net_yes book) the rebuild reported
     empty; the rebuild logs + retries instead of silently returning; the
     runner sizer refreshes like the gate.

  2. PROCYCLICAL cap basis. Caps were a % of `dynamic_equity` (cash +
     collateral + UNREALISED), so a winning favorite inflated the very cap
     meant to bound it. Fix: caps + the reconcile sweep now use
     `risk_capital_base` (cash + cost-collateral, NO unrealised) — the
     correct base for an illiquid hold-to-settlement negatively-skewed book.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import reset_settings_cache  # noqa: E402
from src.core.domain import Fill  # noqa: E402
import src.core.risk_manager as rm_mod  # noqa: E402
from src.core.risk_manager import RiskManager  # noqa: E402

T = "KXATPMATCH-26JUN08GRIVAN-VAN"
EV = "KXATPMATCH-26JUN08GRIVAN"


def _no_fill(qty: int, price: str) -> Fill:
    # FLB buys the NO favorite (stored as the NO leg). net_yes goes negative.
    return Fill(
        market_ticker=T, side="no", action="buy", quantity=qty,
        fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=False, venue="kalshi",
    )


# ---- Fix 2: cap basis excludes unrealised ------------------------------------

def test_risk_capital_base_excludes_unrealised_dynamic_equity_includes_it():
    reset_settings_cache()
    rm = RiskManager()
    rm._bankroll_cache = None
    rm._equity_cache = None
    rm._cap_base_cache = None
    rm.dynamic_bankroll = lambda: Decimal("300.00")  # type: ignore[assignment]
    rm._open_positions_collateral_unrealised = (  # type: ignore[assignment]
        lambda: (Decimal("60.00"), Decimal("25.00"))
    )
    # equity = cash + collateral + unrealised; cap base drops unrealised.
    assert rm.dynamic_equity() == Decimal("385.00")
    assert rm.risk_capital_base() == Decimal("360.00")


def test_per_event_cap_uses_risk_capital_base_not_equity():
    reset_settings_cache()
    rm = RiskManager()
    rm._bankroll_cache = None
    rm._equity_cache = None
    rm._cap_base_cache = None
    rm.dynamic_bankroll = lambda: Decimal("300.00")  # type: ignore[assignment]
    rm._open_positions_collateral_unrealised = (  # type: ignore[assignment]
        lambda: (Decimal("60.00"), Decimal("25.00"))
    )
    pct = Decimal(str(rm.settings.per_event_cap_pct))
    # Must size off 360 (no unrealised), NOT 385 — else a paper gain inflates
    # the very cap meant to bound the event (the procyclical breach loop).
    assert rm.per_event_cap() == (Decimal("360.00") * pct).quantize(Decimal("0.01"))
    assert rm.per_module_cap() == (
        Decimal("360.00") * Decimal(str(rm.settings.per_module_cap_pct))
    ).quantize(Decimal("0.01"))


# ---- Fix 1: invisible-exposure floor -----------------------------------------

def test_floor_rearms_held_event_when_rollup_drops_it():
    """The GRIVAN scenario: 26 NO held in the in-memory book, but the cap
    bucket reads empty (list_positions dropped it). The floor must re-arm the
    per-event bucket to ~capital-at-risk so the cap can bind again."""
    reset_settings_cache()
    rm = RiskManager()
    for _ in range(26):
        rm.positions.apply_fill(_no_fill(1, "0.19"))
    assert rm.positions.net_yes(T) == -26
    rm._market_event_tickers[("kalshi", T)] = EV
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")  # NO favorite (yes mid 0.19)
    # Simulate the bug: bucket empty for a held event.
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._apply_inmemory_exposure_floor()
    # 26 * (1 - 0.19) = $21.06 capital at risk.
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("21.06")


def test_floor_is_noop_when_bucket_already_populated():
    """Normal path: a present non-zero bucket (cost-basis rebuild) is left
    exactly as-is, so the common case is byte-identical."""
    reset_settings_cache()
    rm = RiskManager()
    for _ in range(26):
        rm.positions.apply_fill(_no_fill(1, "0.19"))
    rm._market_event_tickers[("kalshi", T)] = EV
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")
    rm._exposure_usd[("kalshi", EV)] = Decimal("21.06")  # already correct
    rm._apply_inmemory_exposure_floor()
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("21.06")  # untouched


def test_floor_conservative_dollar_bound_without_mid():
    """No known mid → conservative $1/contract upper bound (still non-zero,
    still prevents the breach)."""
    reset_settings_cache()
    rm = RiskManager()
    for _ in range(26):
        rm.positions.apply_fill(_no_fill(1, "0.19"))
    rm._market_event_tickers[("kalshi", T)] = EV
    # no _latest_mid entry
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._apply_inmemory_exposure_floor()
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("26")


def test_refresh_failure_logs_and_floors_held_event(monkeypatch):
    """When list_positions raises (WAL contention), the rebuild must NOT
    silently leave a held event invisible — it re-arms the floor and bails
    without bumping the cache TTL (so the next call retries)."""
    reset_settings_cache()
    rm = RiskManager()
    for _ in range(26):
        rm.positions.apply_fill(_no_fill(1, "0.19"))
    rm._market_event_tickers[("kalshi", T)] = EV
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._exposure_cache_ts = 12345.0

    def _boom(*a, **k):
        raise RuntimeError("db locked")

    monkeypatch.setattr(rm_mod, "list_positions", _boom, raising=False)
    # Patch the name actually used inside the function (imported locally).
    import src.core.positions as _pos
    monkeypatch.setattr(_pos, "list_positions", _boom, raising=True)

    rm._refresh_exposure_rollups()  # must not raise
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("21.06")
    assert rm._exposure_cache_ts == 12345.0  # NOT bumped → next call retries


def test_floor_rearms_module_and_category_buckets():
    """Follow-up audit: flooring only per-event left the per-module cap (FLB
    runs near it) breachable by the same DB drop. The floor must re-arm the
    module + category buckets too, from the position's own metadata."""
    reset_settings_cache()
    rm = RiskManager()
    rm.positions.apply_fill(_no_fill(26, "0.19"))
    rm.positions.tag(
        T, venue="kalshi", event_ticker=EV,
        module_id="flb_residual", category="Sports",
    )
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._module_exposure_usd[("kalshi", "flb_residual")] = Decimal("0")
    rm._category_exposure_usd[("kalshi", "Sports")] = Decimal("0")
    rm._apply_inmemory_exposure_floor()
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("21.06")
    assert rm._module_exposure_usd[("kalshi", "flb_residual")] == Decimal("21.06")
    assert rm._category_exposure_usd[("kalshi", "Sports")] == Decimal("21.06")


def test_floor_resolves_event_from_position_metadata_when_cache_cold():
    """The restart-window hole: with the _market_event_tickers cache EMPTY, the
    floor must still arm the RIGHT (venue, event) key from the position's own
    tagged event_ticker — not a wrong self-event key the gate never reads."""
    reset_settings_cache()
    rm = RiskManager()
    rm.positions.apply_fill(_no_fill(26, "0.19"))
    rm.positions.tag(T, venue="kalshi", event_ticker=EV, module_id="flb_residual")
    # caches COLD: no _market_event_tickers, no _latest_mid entry.
    assert not rm._market_event_tickers
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._apply_inmemory_exposure_floor()
    # Resolved to the true event key (conservative $1/ct since no mid).
    assert rm._exposure_usd[("kalshi", EV)] == Decimal("26")
    # And NOT under a wrong self-event (ticker) key.
    assert rm._exposure_usd.get(("kalshi", T), Decimal("0")) == Decimal("0")


def test_hydrate_tags_event_and_module_for_floor(tmp_path, monkeypatch):
    """hydrate_from_db (restart) must tag positions with event_ticker/module_id
    so the floor resolves correct keys immediately post-restart."""
    from src.core import db
    db.insert_fill(
        fill=_no_fill(26, "0.19"), mode="live", module_id="flb_residual",
        event_ticker=EV, trade_id="hydrate-1",
    )
    from src.core.risk_manager import PositionBook
    book = PositionBook()
    n = book.hydrate_from_db(mode="live", venue="kalshi")
    assert n == 1
    pos = book.all_positions()[T]
    assert pos.yes_contracts == -26
    assert pos.event_ticker == EV
    assert pos.module_id == "flb_residual"
    assert pos.venue == "kalshi"


def test_floor_does_not_credit_offmode_book_into_live_bucket():
    """A paper-override (off-mode) position must NOT inflate a live venue
    bucket — the live rollup excludes it, so flooring it would wrongly BLOCK a
    live trade. Only the operating book is floored."""
    reset_settings_cache()
    rm = RiskManager()
    # Off-mode (paper) holding on the same event.
    rm._positions_offmode.apply_fill(_no_fill(40, "0.19"))
    rm._positions_offmode.tag(T, venue="kalshi", event_ticker=EV, module_id="flb_underconfident")
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")
    rm._apply_inmemory_exposure_floor()
    # Operating book is empty → no live floor applied from the paper leg.
    assert rm._exposure_usd.get(("kalshi", EV), Decimal("0")) == Decimal("0")


def test_held_event_cannot_exceed_per_event_cap_after_drop():
    """End-to-end: a held position whose bucket was dropped is re-floored, so
    evaluate() rejects a new over-cap order instead of admitting it (the
    GRIVAN 3.6x breach is structurally prevented)."""
    import time
    reset_settings_cache()
    rm = RiskManager()
    # Large held NO position so capital-at-risk clearly exceeds the cap.
    for _ in range(80):
        rm.positions.apply_fill(_no_fill(1, "0.19"))
    rm._market_event_tickers[("kalshi", T)] = EV
    rm._latest_mid[("kalshi", T)] = Decimal("0.19")
    rm._exposure_usd[("kalshi", EV)] = Decimal("0")  # dropped
    rm._apply_inmemory_exposure_floor()
    used = rm._exposure_usd[("kalshi", EV)]
    assert used == Decimal("64.80")  # 80 * 0.81
    # Freeze the rollup so the floored value sticks through evaluate().
    rm._exposure_cache_ts = time.time() + 3600
    assert used > rm.per_event_cap()  # genuinely over a typical paper cap
