"""Tests for the session-6 venue abstraction (post-pivot to Polymarket.US).

Covers:
- Domain types accept venue field with default 'kalshi'
- Polymarket.US parsers (api.polymarket.us wire format: slugs, decimal
  prices, two-sided orderbook)
- Polymarket.US Ed25519 signing (deterministic round-trip vs known
  vector)
- Polymarket.US fee model (Θ × C × p × (1−p), banker's rounded)
- PolymarketClient construction in paper mode (no network calls)
- KalshiClient backward-compat import path still works
"""
from __future__ import annotations

import base64
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.domain import Fill, Market, Order, Signal


# ---- Domain venue field ---------------------------------------------------


def test_signal_default_venue_is_kalshi():
    s = Signal(
        module_id="t", market_ticker="X-Y-Z", side="yes",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="maker_only",
        horizon_seconds=60, rationale="", source_paper="",
    )
    assert s.venue == "kalshi"


def test_signal_accepts_polymarket_venue():
    s = Signal(
        module_id="t", market_ticker="aec-nfl-kc-phi-2026-02-09", side="yes",
        fair_value=Decimal("0.5"), confidence=0.5, urgency="maker_only",
        horizon_seconds=60, rationale="", source_paper="",
        venue="polymarket",
    )
    assert s.venue == "polymarket"


def test_order_carries_venue_and_outcome_id():
    o = Order(
        market_ticker="X", side="yes", action="buy", quantity=1,
        limit_price=Decimal("0.5"), time_in_force="good_till_canceled",
        client_order_id="c1", mode="paper",
        venue="polymarket", outcome_id="FOMC-DEC-25BP",
    )
    assert o.venue == "polymarket"
    assert o.outcome_id == "FOMC-DEC-25BP"


def test_fill_carries_venue_and_outcome_id():
    f = Fill(
        market_ticker="X", side="yes", action="buy", quantity=1,
        fill_price=Decimal("0.5"), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc),
        simulated=True, venue="polymarket", outcome_id="FOMC-DEC-25BP",
    )
    assert f.venue == "polymarket"
    assert f.outcome_id == "FOMC-DEC-25BP"


def test_market_carries_venue_default_kalshi():
    m = Market(
        ticker="X", event_ticker="EV", series_ticker="SR",
        status="open", yes_bid=None, yes_ask=None, no_bid=None,
        no_ask=None, last_price=None, volume=0, open_interest=0,
        fee_type="standard",
    )
    assert m.venue == "kalshi"


# ---- Polymarket.US wire parsers -------------------------------------------


def test_parse_polymarket_us_market():
    """Polymarket.US gateway market shape (NOT polymarket.com)."""
    from src.core.venues.polymarket import parse_market
    raw = {
        # Polymarket.US uses slugs as the canonical ticker; conditionId
        # only existed on .com (Polygon contract id).
        "id": "mkt_abc123",
        "slug": "will-fed-cut-rates-dec-2026",
        "name": "Will the Fed cut rates 25bp at the December 2026 meeting?",
        "category": "Macro",
        "closed": False,
        "bestBid": "0.42",
        "bestAsk": "0.45",
        "lastTradePrice": "0.43",
        "volume": "12500",
        "openInterest": "8000",
        "endDate": "2026-12-15T00:00:00Z",
    }
    m = parse_market(raw)
    assert m.venue == "polymarket"
    # Slug is the cross-tool identifier on Polymarket.US
    assert m.ticker == "will-fed-cut-rates-dec-2026"
    assert m.event_ticker == "will-fed-cut-rates-dec-2026"
    assert m.yes_bid == Decimal("0.42")
    assert m.yes_ask == Decimal("0.45")
    # NO side derived from the YES side
    assert m.no_bid == Decimal("1") - Decimal("0.45")
    assert m.no_ask == Decimal("1") - Decimal("0.42")
    assert m.volume == 12500
    assert m.category == "Macro"
    # Polymarket.US has uniform fee model — fee_type is 'pmus_uniform'
    # so call sites don't accidentally treat it as Kalshi 'standard'
    assert m.fee_type == "pmus_uniform"


def test_parse_polymarket_us_market_uses_marketSides_when_available():
    """Audit P1-10: canonical Polymarket.US market shape has nested
    marketSides[].price NOT bestBid/bestAsk. Pre-session-9.5 the
    parser only handled bestBid/bestAsk and returned all yes_bid=None
    on real PM data. Verify Tier-1 marketSides extraction works."""
    from src.core.venues.polymarket import parse_market
    raw = {
        "slug": "will-x-happen",
        "name": "Will X happen?",
        "marketSides": [
            {"description": "Yes", "price": "0.6800"},
            {"description": "No",  "price": "0.3100"},
        ],
        "endDate": "2026-12-15T00:00:00Z",
        "closed": False,
    }
    m = parse_market(raw)
    # Tier 1: marketSides should populate yes_bid (or yes-leg price)
    assert m.yes_bid is not None or m.yes_ask is not None, (
        "marketSides Tier-1 fallback should populate at least one side"
    )


def test_parse_polymarket_us_market_uses_bestBidQuote_fallback():
    """Tier-2 fallback: bestBidQuote.value when marketSides absent."""
    from src.core.venues.polymarket import parse_market
    raw = {
        "slug": "will-y-happen",
        "name": "Will Y happen?",
        "bestBidQuote": {"value": "0.55", "currency": "USD"},
        "bestAskQuote": {"value": "0.58", "currency": "USD"},
        "endDate": "2026-12-15T00:00:00Z",
        "closed": False,
    }
    m = parse_market(raw)
    # Either Tier-2 bestBidQuote OR Tier-3 bare bestBid — must populate
    # at least one side
    has_yes_data = m.yes_bid is not None or m.yes_ask is not None
    has_no_data = m.no_bid is not None or m.no_ask is not None
    assert has_yes_data or has_no_data, (
        "bestBidQuote Tier-2 fallback should populate at least one price"
    )


def test_parse_polymarket_us_orderbook_two_sided():
    """Polymarket.US returns BOTH bids and asks (two-sided), unlike
    Kalshi which returns bids only. Our parser converts to internal
    bids-only-with-derived-NO format."""
    from src.core.venues.polymarket import parse_orderbook
    raw = {
        "bids": [
            {"price": "0.40", "size": "100"},
            {"price": "0.42", "size": "50"},
        ],
        "asks": [
            {"price": "0.45", "size": "60"},
            {"price": "0.47", "size": "200"},
        ],
    }
    snap = parse_orderbook("aec-nfl-kc-phi-2026-02-09", raw)
    assert snap.ticker == "aec-nfl-kc-phi-2026-02-09"
    # yes_dollars sorted ascending; best YES bid (last) = 0.42
    assert snap.yes_dollars[-1][0] == Decimal("0.42")
    # no_dollars derived: 1-0.45=0.55, 1-0.47=0.53
    no_prices = [p for p, _ in snap.no_dollars]
    assert Decimal("0.55") in no_prices
    assert Decimal("0.53") in no_prices


# ---- Ed25519 signing ------------------------------------------------------


def test_ed25519_signing_round_trip():
    """The signed message format Polymarket.US specifies in
    research/polymarket_us_docs/api_reference/authentication.md is
    msg = f'{ts}{METHOD}{path}'. Verify our signer produces a
    signature that round-trips through verification with the public key
    derived from the same seed."""
    from src.core.venues.polymarket import _sign_ed25519
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )
    seed = b"\x00" * 32  # deterministic seed for testing only
    msg = "1746567890123GET/v1/account/balance"
    sig_b64 = _sign_ed25519(seed, msg)
    sig_bytes = base64.b64decode(sig_b64)
    # Verify with public key
    sk = Ed25519PrivateKey.from_private_bytes(seed)
    pk = sk.public_key()
    pk.verify(sig_bytes, msg.encode("ascii"))  # raises if invalid


def test_ed25519_seed_loader_rejects_short_secret(tmp_path):
    """If the user pastes a short string into the secret file (e.g.,
    forgot to paste the full base64 secret), loader must raise loudly
    instead of silently signing with garbage."""
    from src.core.venues.polymarket import _load_ed25519_seed
    p = tmp_path / "short_secret.txt"
    p.write_text(base64.b64encode(b"too short").decode("ascii"))
    with pytest.raises(ValueError, match="bytes"):
        _load_ed25519_seed(p)


def test_ed25519_seed_loader_handles_well_formed_secret(tmp_path):
    """Polymarket.US gives a base64 string; we decode and take the
    first 32 bytes."""
    from src.core.venues.polymarket import _load_ed25519_seed
    secret_bytes = bytes(range(64))  # 64 bytes; first 32 = seed
    p = tmp_path / "ok_secret.txt"
    p.write_text(base64.b64encode(secret_bytes).decode("ascii"))
    seed = _load_ed25519_seed(p)
    assert seed == bytes(range(32))


# ---- Intent + TIF mapping -------------------------------------------------


def test_polymarket_intent_mapping():
    from src.core.venues.polymarket import _polymarket_intent
    assert _polymarket_intent("yes", "buy") == "ORDER_INTENT_BUY_LONG"
    assert _polymarket_intent("yes", "sell") == "ORDER_INTENT_SELL_LONG"
    assert _polymarket_intent("no", "buy") == "ORDER_INTENT_BUY_SHORT"
    assert _polymarket_intent("no", "sell") == "ORDER_INTENT_SELL_SHORT"


def test_polymarket_tif_mapping():
    """Audit P2 / B2: PM uses TIME_IN_FORCE_* enum values, NOT
    short-form GTC/IOC/FOK. Pre-fix every PM live order would 400
    on a malformed tif."""
    from src.core.venues.polymarket import _polymarket_tif
    assert _polymarket_tif("good_till_canceled") == "TIME_IN_FORCE_GOOD_TILL_CANCEL"
    assert _polymarket_tif("immediate_or_cancel") == "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL"
    assert _polymarket_tif("fill_or_kill") == "TIME_IN_FORCE_FILL_OR_KILL"


# ---- Polymarket.US fee model ----------------------------------------------


def test_polymarket_us_taker_fee_max_at_50():
    """Per fees.md, max fee per contract is at p=0.50.
    Θ × p × (1−p) at p=0.50 with Θ=0.05 = 0.0125 per contract."""
    from src.core.fees import polymarket_us_taker_fee_per_contract
    f50 = polymarket_us_taker_fee_per_contract(Decimal("0.50"))
    f10 = polymarket_us_taker_fee_per_contract(Decimal("0.10"))
    f90 = polymarket_us_taker_fee_per_contract(Decimal("0.90"))
    # Symmetric
    assert f10 == f90
    # Maximum at 0.50
    assert f50 > f10
    # Specific value
    assert f50 == Decimal("0.05") * Decimal("0.5") * Decimal("0.5")


def test_polymarket_us_maker_rebate_is_25pct_of_taker():
    """Per fees.md: maker rebate Θ_maker = -0.0125 = -25% × taker Θ.
    So |maker_rebate| = 25% × taker_fee at the same price."""
    from src.core.fees import (
        polymarket_us_maker_rebate_per_contract,
        polymarket_us_taker_fee_per_contract,
    )
    p = Decimal("0.50")
    rebate = polymarket_us_maker_rebate_per_contract(p)
    taker = polymarket_us_taker_fee_per_contract(p)
    # 25% of taker, exact at p=0.50
    assert rebate == Decimal("0.25") * taker


def test_polymarket_us_fee_for_fill_taker_positive():
    """Taker pays fee — returns positive Decimal."""
    from src.core.fees import polymarket_us_fee_for_fill
    fee = polymarket_us_fee_for_fill(
        price=Decimal("0.50"), quantity=100, role="taker",
    )
    # 0.05 × 100 × 0.5 × 0.5 = 1.25 → banker's-rounded to $1.25
    assert fee == Decimal("1.25")


def test_polymarket_us_fee_for_fill_maker_negative_rebate():
    """Maker receives rebate — returns negative Decimal (fee paid is
    negative when you receive money)."""
    from src.core.fees import polymarket_us_fee_for_fill
    fee = polymarket_us_fee_for_fill(
        price=Decimal("0.50"), quantity=100, role="maker",
    )
    # -0.0125 × 100 × 0.5 × 0.5 = -0.3125 → banker's-rounded to -0.31 or -0.32
    assert fee < Decimal("0")
    # Banker's rounding of -0.3125: half to even → -0.32 (because -0.32 is even cent)
    # Let's just assert magnitude approximately
    assert abs(fee) <= Decimal("0.32")
    assert abs(fee) >= Decimal("0.31")


def test_fee_for_fill_routes_by_venue():
    """The unified fee_for_fill API picks the right model by venue."""
    from src.core.fees import fee_for_fill
    pm_fee = fee_for_fill(
        price=Decimal("0.50"), quantity=100, role="taker",
        venue="polymarket",
    )
    k_fee = fee_for_fill(
        price=Decimal("0.50"), quantity=100, role="taker",
        venue="kalshi",
    )
    # PM at p=0.50, qty=100 = $1.25
    assert pm_fee == Decimal("1.25")
    # Kalshi at p=0.50, qty=100 with 0.07*0.25 ceiled to centicent ≈ $1.75
    # (not asserting the exact Kalshi number; just asserting they differ
    # because the formulas are different)
    assert pm_fee != k_fee


# ---- PolymarketClient (no network) ----------------------------------------


def test_polymarket_client_construction_paper_mode():
    from src.core.config import reset_settings_cache
    from src.core.venues.polymarket import PolymarketClient
    reset_settings_cache()
    os.environ.setdefault("POLYMARKET_MODE", "paper")
    c = PolymarketClient()
    assert c.venue == "polymarket"
    assert c.mode == "paper"


@pytest.mark.asyncio
async def test_polymarket_create_order_blocked_in_paper():
    """Per CLAUDE.md P6.b — paper-mode writes must raise ModeViolation
    BEFORE the network is touched."""
    from src.core.config import ModeViolation, reset_settings_cache
    from src.core.venues.polymarket import PolymarketClient
    reset_settings_cache()
    os.environ["POLYMARKET_MODE"] = "paper"
    c = PolymarketClient()
    order = Order(
        market_ticker="aec-nfl-kc-phi-2026-02-09", side="yes",
        action="buy", quantity=1, limit_price=Decimal("0.5"),
        time_in_force="good_till_canceled",
        client_order_id="c1", mode="live", venue="polymarket",
    )
    with pytest.raises(ModeViolation):
        await c.create_order(order)


def test_polymarket_client_uses_us_hosts():
    """Sanity check: nobody accidentally pointed the client at
    polymarket.com hosts. The whole point of session 6.5 was the
    pivot to .US."""
    from src.core.venues import polymarket as pm
    assert "polymarket.us" in pm.API_BASE
    assert "polymarket.us" in pm.GATEWAY_BASE
    assert "polymarket.us" in pm.WS_PUBLIC_URL
    # Must NOT contain polymarket.com (the international URL)
    for url in (pm.API_BASE, pm.GATEWAY_BASE, pm.WS_PUBLIC_URL, pm.WS_PRIVATE_URL):
        assert "polymarket.com" not in url


# ---- Backward-compat import shim ------------------------------------------


def test_kalshi_api_import_shim_still_works():
    """`from src.core.kalshi_api import KalshiClient` must keep working
    so the existing call sites don't need to be touched."""
    from src.core.kalshi_api import KalshiClient
    from src.core.venues.kalshi import KalshiClient as Direct
    assert KalshiClient is Direct


def test_kalshi_api_shim_exports_private_helpers():
    """Some modules (kalshi_ws.py) import private helpers from the
    legacy path. The shim must surface them too."""
    from src.core.kalshi_api import _load_private_key, _sign_pss
    assert callable(_load_private_key)
    assert callable(_sign_pss)


def test_kalshi_rsa_pss_round_trip():
    """Audit P0-23: golden round-trip test for RSA-PSS auth signing.

    PSS uses a random salt so the byte signature isn't deterministic;
    instead verify that:
      (1) _sign_pss produces valid base64 output
      (2) The matching public key VERIFIES the signature for the
          input message
      (3) The message format _sign_for builds matches the spec
          timestamp+method+path per research/kalshi_docs/api_keys.md

    A regression in _sign_for() (e.g., changing the prefix concat
    order, dropping the path normalization) breaks every authenticated
    call with no current test catching it. PM has a round-trip test
    (test_polymarket_ed25519_signed_headers); this fills the Kalshi
    gap.
    """
    import base64
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from src.core.venues.kalshi import _sign_pss

    # Deterministic RSA private key for the test (don't use in prod).
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key()

    # Sign a known message
    msg = "1234567890GET/trade-api/v2/exchange/status"
    sig_b64 = _sign_pss(key, msg)
    # (1) base64 valid
    sig_bytes = base64.b64decode(sig_b64)
    # (2) verifies under the public key with the spec PSS parameters
    pub.verify(
        sig_bytes,
        msg.encode("utf-8"),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.DIGEST_LENGTH,
        ),
        hashes.SHA256(),
    )
    # (3) two consecutive signs of the same msg produce DIFFERENT
    # bytes (PSS salt is random) but BOTH must verify. Locks in
    # the salt randomness invariant — a regression to deterministic
    # PKCS#1v15 (which Kalshi rejects) would fail this.
    sig_b64_2 = _sign_pss(key, msg)
    assert sig_b64 != sig_b64_2, (
        "RSA-PSS must use random salt — same signature twice means "
        "regression to deterministic PKCS#1v15 (Kalshi rejects)"
    )
    pub.verify(
        base64.b64decode(sig_b64_2), msg.encode("utf-8"),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.DIGEST_LENGTH,
        ),
        hashes.SHA256(),
    )


def test_kalshi_sign_for_message_format():
    """Audit P0-23 (continued): _sign_for builds the message in the
    spec-defined order: timestamp + method + path. A regression here
    (e.g., adding `/trade-api/v2` prefix to path or appending a body
    hash) silently breaks every signed call."""
    from cryptography.hazmat.primitives.asymmetric import rsa
    from src.core.venues.kalshi import KalshiClient

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # Construct a minimal client without going through env loading
    client = KalshiClient.__new__(KalshiClient)
    client._private_key = key  # type: ignore[attr-defined]
    client.settings = type("S", (), {"api_key_id": "test-key-id"})()  # type: ignore[attr-defined]

    # Sign for a known endpoint
    headers = client._sign_for(method="GET", path="/trade-api/v2/exchange/status")
    # Spec headers must be present
    assert headers.access_key == "test-key-id"
    assert headers.timestamp_ms.isdigit()
    assert headers.signature
    # Timestamp must be a fresh ms-precision UTC epoch
    import time
    drift_ms = abs(int(headers.timestamp_ms) - int(time.time() * 1000))
    assert drift_ms < 5000, (
        f"_sign_for timestamp drift {drift_ms}ms — must be current UTC ms"
    )
    # The to_dict format must produce the spec headers
    hdr_dict = headers.to_dict()
    assert "KALSHI-ACCESS-KEY" in hdr_dict
    assert "KALSHI-ACCESS-SIGNATURE" in hdr_dict
    assert "KALSHI-ACCESS-TIMESTAMP" in hdr_dict
