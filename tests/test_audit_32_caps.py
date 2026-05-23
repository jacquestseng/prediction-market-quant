"""Pin the audit-32 cap-raise values + the rationale.

Pre-audit-32 (audit-24 P9.1):  5% / 15% / 25% / 10%  — 5 concurrent slots.
Audit-32 (2026-05-23):         5% / 20% / 35% / 10%  — 7 concurrent slots.

This test pins the PRODUCTION default values defined in
`src.core.config.Settings`. Tests run with a fixture (`conftest.py`
`_reset_env`) that explicitly sets env-vars to the old values for
test isolation, so this test instantiates a Settings object directly
to inspect the dataclass defaults rather than reading settings_from_env.

Why these numbers (audit-32 Kelly math):
  - per_event 5% = 1/10 of single-trade full Kelly. UNCHANGED.
    Per-trade tail risk is preserved; sizing logic is identical.
  - per_module 35% = 7 concurrent slots × 5% per_event.
    Aggregate Kelly fraction = 0.7 × full Kelly = 91% of full-Kelly
    long-run growth rate (vs 75% at the old 25% cap; +21% growth).
  - per_category 20% = 4 concurrent same-category trades. Still
    < per_module so it binds and forces diversification, but
    accommodates Sports-heavy days without false-binding.
  - daily_loss 10% UNCHANGED. Tail risk cap kicks in identically.

Natural ordering preserved: per_event (5) < per_category (20) < per_module (35).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_production_caps_match_audit_32_values():
    """The defaults defined on the Settings dataclass must match the
    audit-32 calibration. If a future tuning lowers per_module below
    25% or raises per_event above 5%, this test trips and the author
    has to update the rationale comment block."""
    # Import after sys.path setup. We instantiate a Settings with the
    # minimum required args; everything else falls back to dataclass
    # defaults — which is exactly what we want to inspect.
    from decimal import Decimal
    from src.core.config import Settings
    s = Settings(
        kalshi_env="prod",
        mode="live",
        api_key_id="test",
        private_key_path=Path("/tmp/k.pem"),
        bankroll_usd=Decimal("1000"),
    )
    assert s.per_event_cap_pct == 0.05, (
        "per_event must stay at 5% (1/10 Kelly per single trade). "
        "Single-trade tail risk is the floor; do NOT raise without "
        "increasing daily_loss too."
    )
    assert s.per_category_cap_pct == 0.20, (
        "per_category at 20% allows 4 concurrent same-category slots "
        "(audit-32). Must stay STRICTLY LESS than per_module so it "
        "still binds and forces diversification."
    )
    assert s.per_module_cap_pct == 0.35, (
        "per_module at 35% targets 7 concurrent slots × 5% per_event "
        "= 0.7 × full Kelly aggregate (audit-32). Below 25% degrades "
        "to old-design 5-slot regime; above 40% exits fractional-Kelly "
        "safety band given n=35 settled live trades."
    )


def test_caps_preserve_natural_ordering():
    """per_event < per_category < per_module so each cap binds in
    some scenario. If a future change inverts this, smaller caps
    become no-ops."""
    from decimal import Decimal
    from src.core.config import Settings
    s = Settings(
        kalshi_env="prod",
        mode="live",
        api_key_id="test",
        private_key_path=Path("/tmp/k.pem"),
        bankroll_usd=Decimal("1000"),
    )
    assert s.per_event_cap_pct < s.per_category_cap_pct, (
        "per_event must be < per_category — otherwise category cap "
        "is a no-op."
    )
    assert s.per_category_cap_pct < s.per_module_cap_pct, (
        "per_category must be < per_module — otherwise module cap "
        "is a no-op in FLB-only mode."
    )


def test_concurrent_slots_at_full_per_event_cap():
    """Sanity-check that per_module accommodates the intended slot
    count. At per_event 5% × N slots = per_module, we have N
    concurrent at full per-event cap."""
    from decimal import Decimal
    from src.core.config import Settings
    s = Settings(
        kalshi_env="prod",
        mode="live",
        api_key_id="test",
        private_key_path=Path("/tmp/k.pem"),
        bankroll_usd=Decimal("1000"),
    )
    slots = s.per_module_cap_pct / s.per_event_cap_pct
    assert 6 < slots <= 8, (
        f"per_module / per_event = {slots:.1f} slots. Audit-32 "
        f"targets ~7; outside [7±1] means a calibration drift."
    )


def test_load_settings_matches_dataclass_defaults():
    """Audit-33 (2026-05-23) guard against the silent-downgrade bug.

    `load_settings()` populates Settings from env-vars with fallback
    strings. If those fallbacks drift from the dataclass defaults,
    the running bot silently downgrades to the OLD cap values while
    docs/tests/changelog all claim the new values. This bug went
    undetected from audit-32 deploy until the deep audit caught it:
    `load_settings` was returning 5/15/25 (audit-24 P9.1) while
    `Settings(...)` returned 5/20/35 (audit-32). FLB ran at the
    LOWER caps for the entire audit-32 era.

    This test asserts the two paths agree on every cap value, so a
    future cap raise that updates only the dataclass default trips
    here.
    """
    import os
    from pathlib import Path
    # Force load_settings to use fallbacks (no env-var overrides).
    saved = {
        k: os.environ.pop(k, None)
        for k in (
            "KALSHI_CAP_EVENT_PCT",
            "KALSHI_CAP_CATEGORY_PCT",
            "KALSHI_CAP_MODULE_PCT",
        )
    }
    try:
        # Avoid full credential plumbing by setting the bare minimum
        # env-vars load_settings needs (it raises on missing).
        os.environ.setdefault("KALSHI_API_KEY_ID", "test-key")
        os.environ.setdefault(
            "KALSHI_PRIVATE_KEY_PATH",
            str(Path(__file__).resolve().parent / "fixtures" / "fake_key.pem"),
        )
        os.environ.setdefault("KALSHI_ENV", "prod")
        os.environ.setdefault("KALSHI_MODE", "paper")
        # Stub the key file so existence check passes
        fake = Path(os.environ["KALSHI_PRIVATE_KEY_PATH"])
        fake.parent.mkdir(parents=True, exist_ok=True)
        if not fake.exists():
            fake.write_text("-----BEGIN FAKE-----\n", encoding="ascii")
        from src.core.config import (
            load_settings, Settings, reset_settings_cache,
        )
        reset_settings_cache()
        from decimal import Decimal
        loaded = load_settings()
        defaults = Settings(
            kalshi_env="prod",
            mode="live",
            api_key_id="test",
            private_key_path=Path("/tmp/k.pem"),
            bankroll_usd=Decimal("1000"),
        )
        for field in (
            "per_event_cap_pct",
            "per_category_cap_pct",
            "per_module_cap_pct",
        ):
            lv = getattr(loaded, field)
            dv = getattr(defaults, field)
            assert lv == dv, (
                f"{field}: load_settings()={lv} but dataclass default "
                f"={dv}. The two MUST agree — otherwise running the "
                f"bot uses one value while code/docs/tests assume "
                f"another. Update the env-var fallback in "
                f"src/core/config.py:load_settings to match the "
                f"new dataclass default."
            )
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        from src.core.config import reset_settings_cache
        reset_settings_cache()
