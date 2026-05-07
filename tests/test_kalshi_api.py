"""Live read-only smoke test for src.core.kalshi_api.

Hits PROD with the read endpoints. Asserts that paper-mode writes are
blocked by the ModeViolation gate (CLAUDE.md P6.b).

Run:
    venv/Scripts/python.exe -m tests.test_kalshi_api

Pytest:
    venv/Scripts/python.exe -m pytest tests/test_kalshi_api.py -s

Per CLAUDE.md P6.a: KALSHI_MODE defaults to 'paper' so this test will not
place any real orders even by accident.
"""
from __future__ import annotations

import asyncio
import os
import sys
from decimal import Decimal

import pytest

# Make sure project root is on path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import ModeViolation, get_settings, reset_settings_cache
from src.core.domain import Order
from src.core.kalshi_api import KalshiClient


async def _run_smoke() -> None:
    settings = get_settings()
    print(settings.summary())
    assert settings.mode == "paper", f"expected paper-mode default, got {settings.mode!r}"

    async with KalshiClient(settings) as c:
        # 1. Balance (read, auth required)
        bal = await c.get_balance()
        print(f"[1] balance = ${bal:,.2f}")
        assert isinstance(bal, Decimal)

        # 2. Markets — find a high-volume open market we can subscribe to
        markets, _ = await c.get_markets(status="open", limit=200)
        print(f"[2] open markets returned = {len(markets)}")
        assert len(markets) > 0
        # pick the highest-volume one
        markets.sort(key=lambda m: m.volume, reverse=True)
        liquid = next(
            (m for m in markets if m.yes_bid is not None and m.no_bid is not None),
            markets[0],
        )
        print(
            f"    pick: {liquid.ticker}  vol={liquid.volume}  "
            f"yes_bid={liquid.yes_bid} yes_ask={liquid.yes_ask}"
        )

        # 3. Orderbook with derived asks
        ob = await c.get_orderbook(liquid.ticker)
        byb, bnb = ob.best_yes_bid, ob.best_no_bid
        dya, dna = ob.derived_yes_ask, ob.derived_no_ask
        print(
            f"[3] {liquid.ticker} best_yes_bid={byb} best_no_bid={bnb} "
            f"derived_yes_ask={dya} derived_no_ask={dna} spread={ob.spread}"
        )
        # complementary-book invariant: best_yes_bid + best_no_bid <= 1.00
        if byb is not None and bnb is not None:
            assert byb + bnb <= Decimal("1.00") + Decimal("0.001"), (
                f"book invariant violated: {byb} + {bnb} > 1.00"
            )

        # 4. Incentives — count LIP-eligible
        inc = await c.get_incentives()
        n_lip = sum(1 for i in inc if i.program == "LIP")
        n_vip = sum(1 for i in inc if i.program == "VIP")
        print(f"[4] incentives: LIP={n_lip} VIP={n_vip} total={len(inc)}")

        # 5. ModeViolation on write attempt in paper mode
        bogus = Order(
            market_ticker=liquid.ticker,
            side="yes",
            action="buy",
            quantity=1,
            limit_price=Decimal("0.01"),
            time_in_force="immediate_or_cancel",
            client_order_id="pmq-paper-mode-test",
            mode="paper",
        )
        try:
            await c.create_order(bogus)
        except ModeViolation as e:
            print(f"[5] ModeViolation raised as expected: {e}")
        else:
            raise AssertionError("create_order() in paper mode did NOT raise ModeViolation")

        print("\nALL OK.")


def test_kalshi_api_smoke() -> None:
    """Pytest entry point. Skips cleanly if .env is missing."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID not set")
    reset_settings_cache()
    asyncio.run(_run_smoke())


if __name__ == "__main__":
    reset_settings_cache()
    asyncio.run(_run_smoke())
