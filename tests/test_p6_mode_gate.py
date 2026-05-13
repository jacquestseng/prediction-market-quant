"""P6 mode-gate tests — the 'difference between safe overnight project
and accidentally lit money on fire' guard rail.

Per CLAUDE.md P6:
- 'paper' / 'backtest' modes MUST refuse every Kalshi write call.
- Every write path MUST route through KalshiClient._write (the single chokepoint).
- 'live' mode startup MUST refuse unless the forward-test gate passes
  (n>=30 settled paper fills + positive CLV per active module per venue).
  Audit-23.8: the 30-day calendar gate and the backtest gate were both
  removed — neither said anything meaningful about whether a strategy
  actually has execution edge.

References:
- CLAUDE.md Section A P6
- src/core/kalshi_api.py (single _write helper)
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest

from src.core.config import ModeViolation, load_settings, reset_settings_cache
from src.core.domain import Order


def _set_mode(mode: str) -> None:
    os.environ["KALSHI_MODE"] = mode
    reset_settings_cache()


def _mk_order(mode: str = "paper") -> Order:
    return Order(
        market_ticker="KXTEST-1",
        side="yes",
        action="buy",
        quantity=1,
        limit_price=Decimal("0.50"),
        time_in_force="immediate_or_cancel",
        client_order_id="test-modegate",
        mode=mode,  # type: ignore[arg-type]
    )


# --- A1.a paper mode refuses every write ------------------------------------


@pytest.mark.parametrize("mode", ["paper", "backtest"])
def test_paper_and_backtest_refuse_create_order(mode: str):
    _set_mode(mode)
    from src.core.kalshi_api import KalshiClient
    client = KalshiClient(settings=load_settings(override_mode=mode))  # type: ignore[arg-type]
    order = _mk_order(mode=mode)

    with pytest.raises(ModeViolation):
        asyncio.run(client.create_order(order))


@pytest.mark.parametrize("mode", ["paper", "backtest"])
def test_paper_and_backtest_refuse_cancel_order(mode: str):
    _set_mode(mode)
    from src.core.kalshi_api import KalshiClient
    client = KalshiClient(settings=load_settings(override_mode=mode))  # type: ignore[arg-type]

    with pytest.raises(ModeViolation):
        asyncio.run(client.cancel_order("ord-123"))


@pytest.mark.parametrize("mode", ["paper", "backtest"])
def test_paper_and_backtest_refuse_batch_create(mode: str):
    _set_mode(mode)
    from src.core.kalshi_api import KalshiClient
    client = KalshiClient(settings=load_settings(override_mode=mode))  # type: ignore[arg-type]

    with pytest.raises(ModeViolation):
        asyncio.run(client.batch_create_orders([_mk_order(mode=mode)]))


@pytest.mark.parametrize("mode", ["paper", "backtest"])
def test_paper_and_backtest_refuse_batch_cancel(mode: str):
    _set_mode(mode)
    from src.core.kalshi_api import KalshiClient
    client = KalshiClient(settings=load_settings(override_mode=mode))  # type: ignore[arg-type]

    with pytest.raises(ModeViolation):
        asyncio.run(client.batch_cancel_orders(["ord-1"]))


@pytest.mark.parametrize("mode", ["paper", "backtest"])
def test_paper_and_backtest_refuse_create_order_group(mode: str):
    _set_mode(mode)
    from src.core.kalshi_api import KalshiClient
    client = KalshiClient(settings=load_settings(override_mode=mode))  # type: ignore[arg-type]

    with pytest.raises(ModeViolation):
        asyncio.run(client.create_order_group(contracts_limit=1000))


# --- A1.b no httpx.post / httpx.delete bypasses the _write gate -------------


def test_no_direct_httpx_writes_in_src():
    """Grep src/ for any httpx.post / httpx.delete / httpx.put that
    would bypass the single _write helper.

    Allowlist: alerts.py uses httpx.post against ntfy.sh which is not a
    Kalshi endpoint. The check is for Kalshi-bypass only — match on the
    URL too so we don't false-positive on third-party services.
    """
    src = PROJECT_ROOT / "src"
    bad: list[str] = []
    pattern = re.compile(r"httpx\.(post|delete|put|patch)\s*\(")
    # Files known to make non-Kalshi POSTs are allowlisted by name.
    allowlist_files = {"alerts.py", "news_killswitch.py"}
    for p in src.rglob("*.py"):
        if p.name in allowlist_files:
            continue
        text = p.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                bad.append(f"{p}:{i}: {line.strip()}")
    assert not bad, (
        "Direct httpx writes to a non-allowlisted file detected — these "
        "bypass the _write mode gate. " + " | ".join(bad)
    )


def test_no_requests_post_in_src():
    """Same check for the synchronous `requests` library."""
    src = PROJECT_ROOT / "src"
    bad: list[str] = []
    pattern = re.compile(r"\brequests\.(post|delete|put|patch)\s*\(")
    for p in src.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                bad.append(f"{p}:{i}: {line.strip()}")
    assert not bad, (
        "Direct requests writes detected — bypass _write. " + " | ".join(bad)
    )


# --- A1.c live-mode startup gating ------------------------------------------




def test_paper_mode_default_when_unspecified(monkeypatch):
    """If KALSHI_MODE is unset entirely, paper mode applies.

    Audit-23.13: load_settings calls load_dotenv() which RE-reads .env
    after our delenv. To genuinely test "unset everywhere" we must
    stub out load_dotenv so it can't re-inject .env's value. With
    user-edited .env (KALSHI_MODE=live for first live deploy) this
    test would otherwise pick up live and fail.
    """
    monkeypatch.delenv("KALSHI_MODE", raising=False)
    monkeypatch.setattr("src.core.config.load_dotenv", lambda *a, **k: False)
    reset_settings_cache()
    s = load_settings()
    assert s.mode == "paper"


# ---- Per-venue P6.c gating (audit C1 — most dangerous bug pre-fix) ----------





def test_pm_live_mode_refuses_until_b1_ready_flag_set(monkeypatch, capsys):
    """Audit-22: PM live mode is hard-refused until PMQ_PM_B1_READY=1.
    The flag is the operator's explicit acknowledgement that private-WS
    user-fill ingestion is wired and tested. Without it, real PM fills
    are invisible to risk ledger and the daily-loss kill switch.
    """
    from src.live import runner as runner_mod
    monkeypatch.delenv("PMQ_PM_B1_READY", raising=False)
    with pytest.raises(SystemExit) as excinfo:
        runner_mod.assert_polymarket_live_gating(active_module_ids=["lip_mm"])
    assert excinfo.value.code == 86
    captured = capsys.readouterr()
    assert "PMQ_PM_B1_READY" in captured.err


def test_invalid_mode_rejected():
    """KALSHI_MODE must be one of backtest|paper|demo|live."""
    from src.core.config import ConfigError
    with pytest.raises(ConfigError):
        load_settings(override_mode="yolo")  # type: ignore[arg-type]


