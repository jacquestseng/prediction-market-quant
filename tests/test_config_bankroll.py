"""Audit P0-1 (tests): bankroll validation at load_settings.

Pre-fix this validation existed (raises ConfigError on <=0) but no test
covered it. A regression here silently caps every order at 0, which
either no-ops or divides by zero downstream.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest

from src.core.config import ConfigError, load_settings, reset_settings_cache


def _set_required_env(monkeypatch):
    """Set the minimum env required for load_settings to even attempt."""
    monkeypatch.setenv("KALSHI_API_KEY_ID", "test-key-id")
    # We need a private-key path that exists; create a dummy
    import tempfile
    f = tempfile.NamedTemporaryFile(suffix=".pem", delete=False)
    f.write(b"-----BEGIN RSA PRIVATE KEY-----\nTEST\n-----END RSA PRIVATE KEY-----\n")
    f.close()
    monkeypatch.setenv("KALSHI_PRIVATE_KEY_PATH", f.name)


@pytest.mark.parametrize("bad_value", ["0", "-100", "-0.01"])
def test_kalshi_bankroll_zero_or_negative_raises_config_error(monkeypatch, bad_value):
    """KALSHI_BANKROLL_USD <= 0 must raise ConfigError at load time
    so the runner never starts with degenerate caps."""
    _set_required_env(monkeypatch)
    monkeypatch.setenv("KALSHI_BANKROLL_USD", bad_value)
    monkeypatch.delenv("KALSHI_BANKROLL_USD_PAPER", raising=False)
    monkeypatch.delenv("KALSHI_BANKROLL_USD_LIVE", raising=False)
    reset_settings_cache()
    with pytest.raises(ConfigError, match="must be > 0"):
        load_settings()


@pytest.mark.parametrize("bad_value", ["0", "-50"])
def test_kalshi_bankroll_paper_zero_or_negative_raises(monkeypatch, bad_value):
    """KALSHI_BANKROLL_USD_PAPER override also gated."""
    _set_required_env(monkeypatch)
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_PAPER", bad_value)
    reset_settings_cache()
    with pytest.raises(ConfigError, match="must be > 0"):
        load_settings()


@pytest.mark.parametrize("bad_value", ["0", "-1"])
def test_kalshi_bankroll_live_zero_or_negative_raises(monkeypatch, bad_value):
    """KALSHI_BANKROLL_USD_LIVE override also gated (cold-start
    fallback for live mode before first venue API balance lands)."""
    _set_required_env(monkeypatch)
    monkeypatch.setenv("KALSHI_BANKROLL_USD", "1000")
    monkeypatch.setenv("KALSHI_BANKROLL_USD_LIVE", bad_value)
    reset_settings_cache()
    with pytest.raises(ConfigError, match="must be > 0"):
        load_settings()
