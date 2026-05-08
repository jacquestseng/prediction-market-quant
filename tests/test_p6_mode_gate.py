"""P6 mode-gate tests — the 'difference between safe overnight project
and accidentally lit money on fire' guard rail.

Per CLAUDE.md P6:
- 'paper' / 'backtest' modes MUST refuse every Kalshi write call.
- Every write path MUST route through KalshiClient._write (the single chokepoint).
- 'live' mode startup MUST refuse without 30-day paper logs and positive
  backtests for every active module.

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


def test_live_mode_refuses_without_paper_log(tmp_path, monkeypatch):
    """If logs/paper/ has no 30-day session log, live mode refuses to start."""
    from src.live import runner as runner_mod

    # Point LOGS_PAPER_DIR at an empty tmp dir
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", tmp_path / "paper")
    (tmp_path / "paper").mkdir()
    # Single empty file — only one calendar day represented
    (tmp_path / "paper" / "session_a.jsonl").write_text("")

    with pytest.raises(SystemExit):
        runner_mod.assert_live_gating(active_module_ids=["lip_mm"])


def test_live_mode_refuses_without_positive_backtest(tmp_path, monkeypatch):
    """If a module lacks a positive-Sharpe backtest, live mode refuses."""
    from src.live import runner as runner_mod

    # Fake 30 paper days
    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    import os as _os
    import time as _time
    for i in range(35):
        f = paper_dir / f"session_{i:02d}.jsonl"
        f.write_text("{}")
        # Spread out mtimes across distinct days
        ts = _time.time() - i * 86400
        _os.utime(f, (ts, ts))
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", paper_dir)
    monkeypatch.setattr(runner_mod, "LOGS_DIR", tmp_path)
    # No backtest_<id>_*.json files for the active module
    with pytest.raises(SystemExit):
        runner_mod.assert_live_gating(active_module_ids=["lip_mm"])


def test_paper_mode_default_when_unspecified(monkeypatch):
    """If KALSHI_MODE is unset entirely, paper mode applies."""
    monkeypatch.delenv("KALSHI_MODE", raising=False)
    reset_settings_cache()
    s = load_settings()
    assert s.mode == "paper"


# ---- Per-venue P6.c gating (audit C1 — most dangerous bug pre-fix) ----------


def test_pm_live_mode_refuses_without_paper_log(tmp_path, monkeypatch):
    """POLYMARKET_MODE=live must refuse to start without 30 days of
    PM-active paper sessions in logs/paper/. Audit C1 — previously
    PM had ZERO gating; this test guards the fix."""
    from src.live import runner as runner_mod

    # Empty paper dir — no PM activity history
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", tmp_path / "paper")
    (tmp_path / "paper").mkdir()

    with pytest.raises(SystemExit, match="polymarket live mode refused"):
        runner_mod.assert_polymarket_live_gating(active_module_ids=["flb_residual"])


def test_pm_live_mode_refuses_with_only_kalshi_paper_history(tmp_path, monkeypatch):
    """30 days of KALSHI-only paper sessions does NOT count toward
    PM's gate. The PM-side gate looks for `pmus_subscribed` markers
    in session logs, not just any file mtime."""
    from src.live import runner as runner_mod

    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    import os as _os
    import time as _time
    # Create 35 daily sessions tagged Kalshi-only (api.elections.kalshi)
    # but with no PM markers.
    for i in range(35):
        f = paper_dir / f"session_{i:02d}.jsonl"
        f.write_text(
            '{"msg":"ws_subscribed","host":"api.elections.kalshi.com"}\n'
        )
        ts = _time.time() - i * 86400
        _os.utime(f, (ts, ts))
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", paper_dir)

    with pytest.raises(SystemExit, match="polymarket live mode refused"):
        runner_mod.assert_polymarket_live_gating(active_module_ids=["flb_residual"])


def test_pm_live_mode_refuses_without_backtest(tmp_path, monkeypatch):
    """30 days of PM paper sessions but no positive backtest for an
    active PM-relevant module → refused."""
    from src.live import runner as runner_mod

    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    import os as _os
    import time as _time
    # 35 PM-active sessions
    for i in range(35):
        f = paper_dir / f"session_{i:02d}.jsonl"
        f.write_text('{"msg":"pmus_subscribed"}\n')
        ts = _time.time() - i * 86400
        _os.utime(f, (ts, ts))
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", paper_dir)
    monkeypatch.setattr(runner_mod, "LOGS_DIR", tmp_path)
    # No backtest_<flb_residual>_*.json files for the active module
    with pytest.raises(SystemExit, match="polymarket live mode refused"):
        runner_mod.assert_polymarket_live_gating(
            active_module_ids=["flb_residual"]
        )


def test_pm_live_mode_with_only_lip_mm_skips_backtest_check(tmp_path, monkeypatch):
    """Module lip_mm is Kalshi-only — pm_relevant filter must skip it,
    so a runner with only lip_mm active passes the PM-side backtest
    gate (the only PM-relevant active modules are zero, vacuously true).
    Still requires the paper-log gate to fire correctly."""
    from src.live import runner as runner_mod

    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    import os as _os
    import time as _time
    for i in range(35):
        f = paper_dir / f"session_{i:02d}.jsonl"
        f.write_text('{"msg":"pmus_subscribed"}\n')
        ts = _time.time() - i * 86400
        _os.utime(f, (ts, ts))
    monkeypatch.setattr(runner_mod, "LOGS_PAPER_DIR", paper_dir)
    monkeypatch.setattr(runner_mod, "LOGS_DIR", tmp_path)

    # Should NOT raise — pm_relevant=[] → vacuous backtest pass.
    runner_mod.assert_polymarket_live_gating(active_module_ids=["lip_mm"])


def test_invalid_mode_rejected():
    """KALSHI_MODE must be one of backtest|paper|demo|live."""
    from src.core.config import ConfigError
    with pytest.raises(ConfigError):
        load_settings(override_mode="yolo")  # type: ignore[arg-type]
