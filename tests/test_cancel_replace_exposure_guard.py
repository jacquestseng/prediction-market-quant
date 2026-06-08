"""Regression pins for the cancel-replace exposure-erasure fix (2026-06-08).

ROOT CAUSE of the KXWNBAGAME-26JUN08SEALV 53-contract breach (2.5x the
per-event cap on a LIVE FLB market): the smart cancel-before-replace path
called ``cancel_order`` then UNCONDITIONALLY marked the order
``status='cancelled'`` locally. When a resting FLB maker order had already
FILLED on Kalshi but its fill WS message had not yet arrived, marking it
'cancelled' erased its contracts from BOTH the outstanding-order count
(no longer 'submitted') and — until the lagged fill landed — the filled
rollup. The very next order then sized against phantom headroom and blew
past the per-event cap.

The fix:
  * ``KalshiClient.cancel_order`` RETURNS the V2 response
    ``{order_id, client_order_id, reduced_by}``.
  * The runner marks an order 'cancelled' ONLY when ``reduced_by >= qty``
    (a clean full cancel). reduced_by < qty (already (partly) filled) or
    an unknown/ambiguous response → leave 'submitted' so its exposure
    keeps counting until the fill is recorded (fail-safe / conservative).
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import load_settings, reset_settings_cache  # noqa: E402


def test_cancel_order_returns_reduced_by_response():
    """cancel_order must return the venue response dict so the caller can
    read reduced_by. Pre-fix it returned None (response discarded)."""
    reset_settings_cache()
    from src.core.kalshi_api import KalshiClient

    client = KalshiClient(settings=load_settings(override_mode="demo"))  # type: ignore[arg-type]

    async def _fake_delete(path, *a, **k):
        assert path == "/portfolio/events/orders/ord-xyz"
        return {"order_id": "ord-xyz", "client_order_id": "c1", "reduced_by": 0}

    client.delete = _fake_delete  # type: ignore[assignment]
    resp = asyncio.run(client.cancel_order("ord-xyz"))
    assert isinstance(resp, dict)
    assert resp.get("reduced_by") == 0


def test_cancel_order_non_dict_response_coerced_to_dict():
    """A non-dict / None response must coerce to {} (callers do .get())."""
    reset_settings_cache()
    from src.core.kalshi_api import KalshiClient

    client = KalshiClient(settings=load_settings(override_mode="demo"))  # type: ignore[arg-type]

    async def _fake_delete(path, *a, **k):
        return None

    client.delete = _fake_delete  # type: ignore[assignment]
    resp = asyncio.run(client.cancel_order("ord-xyz"))
    assert resp == {}


def test_runner_cancel_replace_gates_status_on_reduced_by():
    """The cancel-replace path must compare Kalshi's reduced_by against the
    order qty and only mark 'cancelled' on a confirmed FULL cancel."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    assert "_fully_cancelled" in src, (
        "cancel-replace exposure guard removed: the runner must gate the "
        "status='cancelled' write on a confirmed full cancel (reduced_by)."
    )
    assert "_reduced >= _oqty" in src, (
        "the full-cancel test (reduced_by >= ordered qty) is missing — "
        "without it a just-filled order is erased from the cap accounting "
        "(the KXWNBAGAME 53-ct breach)."
    )
    assert "cancel_before_replace_order_already_filling" in src, (
        "the 'kept submitted because already filling' telemetry is missing "
        "— the operator needs visibility into the fail-safe path."
    )


def test_runner_cancel_replace_does_not_unconditionally_cancel():
    """Pin that the status='cancelled' UPDATE is inside the _fully_cancelled
    branch, not executed for every cancel call."""
    src = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(
        encoding="utf-8"
    )
    idx_guard = src.find("if _fully_cancelled:")
    idx_update = src.find("UPDATE orders SET status='cancelled' ", idx_guard)
    assert idx_guard != -1 and idx_update != -1 and idx_update > idx_guard, (
        "the cancel-replace 'cancelled' write must sit inside the "
        "if _fully_cancelled: branch."
    )
