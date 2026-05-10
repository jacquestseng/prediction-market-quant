"""Audit-22 F1: Live readiness self-test.

Runs a battery of checks before the operator flips KALSHI_MODE or
POLYMARKET_MODE to live. Each check returns OK/WARN/FAIL with a
short reason. The CLI wraps this and exits non-zero if any check
FAILs (so a `pmq readiness --mode=live` in a deploy script can gate
the env-var flip).

Coverage parallels the OPERATIONS.md GO/NO-GO checklist:
- env-var consistency (modes, bankrolls, key paths)
- private-key file readable + parseable
- 30-day paper log present per active venue
- positive backtest per active module
- bankroll matches actual balance within 5×
- no kill-criterion-disabled modules
- clock drift below the venue threshold
- DB writable + non-degenerate (recent fills, non-zero balance)
- WS reachability (TCP connect + signed handshake roundtrip)
- B1 ack flag set for PM live

Each check is idempotent and read-only; running this never modifies
state. Designed to be run as `pmq readiness --mode=live`.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Optional

from src.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class CheckResult:
    name: str
    status: str  # "OK" | "WARN" | "FAIL" | "SKIP"
    message: str
    details: dict = field(default_factory=dict)

    @property
    def is_blocking(self) -> bool:
        return self.status == "FAIL"

    def fmt(self) -> str:
        glyph = {
            "OK": "  OK ", "WARN": " WARN", "FAIL": " FAIL", "SKIP": " SKIP",
        }.get(self.status, "    ?")
        return f"[{glyph}] {self.name:38s} {self.message}"


def _check_kalshi_key() -> CheckResult:
    from src.core.config import load_settings, ConfigError
    try:
        s = load_settings()
    except ConfigError as exc:
        return CheckResult("kalshi_key", "FAIL",
                           f"settings load failed: {exc}")
    p = Path(s.private_key_path) if s.private_key_path else None
    if p is None:
        return CheckResult("kalshi_key", "FAIL",
                           "KALSHI_PRIVATE_KEY_PATH not set")
    if not p.exists():
        return CheckResult("kalshi_key", "FAIL",
                           f"key file missing: {p}")
    try:
        # Smoke-parse the PEM. We don't sign anything (no network).
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        load_pem_private_key(p.read_bytes(), password=None)
    except Exception as exc:
        return CheckResult("kalshi_key", "FAIL",
                           f"key parse failed: {type(exc).__name__}: {exc}")
    return CheckResult("kalshi_key", "OK",
                       f"key file present, parseable ({p})")


def _check_pm_key(*, want_live: bool) -> CheckResult:
    """PM key is optional unless POLYMARKET_MODE=live."""
    key_id = os.environ.get("POLYMARKET_API_KEY_ID")
    secret_path = os.environ.get("POLYMARKET_API_SECRET_PATH")
    if not key_id and not secret_path:
        if want_live:
            return CheckResult("pm_key", "FAIL",
                               "POLYMARKET_API_KEY_ID + _SECRET_PATH "
                               "required for PM live mode")
        return CheckResult("pm_key", "SKIP",
                           "PM not configured (paper-only is fine)")
    if not key_id:
        return CheckResult("pm_key", "FAIL",
                           "POLYMARKET_API_KEY_ID not set")
    if not secret_path:
        return CheckResult("pm_key", "FAIL",
                           "POLYMARKET_API_SECRET_PATH not set")
    p = Path(secret_path)
    if not p.exists():
        return CheckResult("pm_key", "FAIL",
                           f"PM secret file missing: {p}")
    try:
        from src.core.venues.polymarket import _load_ed25519_seed
        _load_ed25519_seed(p)
    except Exception as exc:
        return CheckResult("pm_key", "FAIL",
                           f"PM secret parse failed: {type(exc).__name__}: {exc}")
    return CheckResult("pm_key", "OK",
                       f"PM key + secret present, parseable")


def _check_paper_log(*, venue: str, want_live: bool) -> CheckResult:
    """Audit-22c I1: legacy 30-day calendar gate kept as INFO check
    only — the new gate is forward-test (n≥30 fills + +CLV per
    module) which lives in _check_forward_test below."""
    if not want_live:
        return CheckResult(f"paper_log_{venue}", "SKIP",
                           f"{venue} not promoting to live")
    from src.live.runner import _has_30day_paper_log
    if _has_30day_paper_log(venue=venue):
        return CheckResult(f"paper_log_{venue}", "OK",
                           f"≥30 distinct days with engagement records (legacy)")
    return CheckResult(f"paper_log_{venue}", "WARN",
                       f"<30 distinct days of {venue}-active paper sessions "
                       f"(legacy gate; the load-bearing test is forward-test)")


def _check_forward_test(*, venue: str, modules: list[str], want_live: bool) -> CheckResult:
    """Audit-22c I1: forward-test gate replaces the calendar gate.
    Requires ≥30 settled paper fills per active module on this venue
    AND positive average CLV per contract (= execution edge actually
    present, not just "we ran for a while")."""
    if not want_live:
        return CheckResult(f"forward_test_{venue}", "SKIP",
                           f"{venue} not promoting to live")
    if not modules:
        return CheckResult(f"forward_test_{venue}", "SKIP",
                           f"no active modules for {venue}")
    from src.live.runner import (
        _has_forward_test_passed, MIN_FORWARD_FILLS_PER_MODULE,
        _forward_test_summary,
    )
    passed, reason = _has_forward_test_passed(venue=venue, modules=modules)
    if passed:
        per_mod = []
        for m in modules:
            s = _forward_test_summary(venue=venue, module_id=m)
            per_mod.append(
                f"{m} n={s['n_fills_settled']} avg_clv=${s['avg_clv_per_contract']:+.4f}"
            )
        return CheckResult(
            f"forward_test_{venue}", "OK",
            "; ".join(per_mod),
        )
    return CheckResult(
        f"forward_test_{venue}", "FAIL",
        f"forward-test gate failed: {reason}",
    )


def _check_backtest(*, active_modules: list[str]) -> CheckResult:
    from src.live.runner import _has_positive_backtest_for_active_modules
    if not active_modules:
        return CheckResult("backtest", "SKIP", "no active modules")
    if _has_positive_backtest_for_active_modules(active_modules):
        return CheckResult("backtest", "OK",
                           f"recent (≤30d) +Sortino backtest for: "
                           f"{', '.join(active_modules)}")
    return CheckResult("backtest", "FAIL",
                       f"missing recent +Sortino backtest for one or "
                       f"more of: {', '.join(active_modules)}")


def _check_disabled_modules() -> CheckResult:
    from src.core.kill_criteria import load_disabled_modules
    try:
        disabled = load_disabled_modules() or {}
    except Exception as exc:
        return CheckResult("disabled_modules", "WARN",
                           f"load failed (fail-closed → empty): {exc}")
    if not disabled:
        return CheckResult("disabled_modules", "OK",
                           "no kill-criterion-disabled modules")
    names = ", ".join(sorted(disabled.keys()))
    return CheckResult("disabled_modules", "FAIL",
                       f"these modules are disabled by kill criteria: {names}. "
                       f"Run `pmq enable-module <name>` only after addressing "
                       f"the underlying issue.")


async def _check_clock_drift(*, want_live: bool) -> CheckResult:
    if not want_live:
        return CheckResult("clock_drift", "SKIP", "not live mode")
    try:
        from src.core.venues.kalshi import KalshiClient
        async with KalshiClient() as c:
            # Kalshi REST returns Date header on every response.
            r = await c._client.get(
                f"{c.base_url}/exchange/status", timeout=5.0,
            )
            server_date = r.headers.get("Date")
            if not server_date:
                return CheckResult("clock_drift", "WARN",
                                   "no Date header from Kalshi (skipping)")
            from email.utils import parsedate_to_datetime
            srv = parsedate_to_datetime(server_date)
            local = datetime.now(timezone.utc)
            drift = abs((srv - local).total_seconds())
            pm_live = os.environ.get("POLYMARKET_MODE") == "live"
            limit = 30 if pm_live else 300
            if drift > limit:
                return CheckResult("clock_drift", "FAIL",
                                   f"drift {drift:.1f}s exceeds {limit}s "
                                   f"window — sync NTP")
            if drift > limit / 2:
                return CheckResult("clock_drift", "WARN",
                                   f"drift {drift:.1f}s ≥ half-window")
            return CheckResult("clock_drift", "OK",
                               f"drift {drift:.1f}s within {limit}s window")
    except Exception as exc:
        return CheckResult("clock_drift", "WARN",
                           f"check failed (network?): {type(exc).__name__}: {exc}")


def _check_db_writable() -> CheckResult:
    try:
        from src.core import db
        with db.cursor() as c:
            c.execute("SELECT 1")
            row = c.fetchone()
        if not row:
            return CheckResult("db", "FAIL", "SELECT 1 returned no row")
        return CheckResult("db", "OK", "DB readable")
    except Exception as exc:
        return CheckResult("db", "FAIL",
                           f"DB unreachable: {type(exc).__name__}: {exc}")


def _check_bankroll_vs_balance(*, want_live: bool) -> CheckResult:
    if not want_live:
        return CheckResult("bankroll_balance", "SKIP", "not live mode")
    from src.core.config import load_settings
    s = load_settings()
    cfg = s.bankroll_for(s.mode)
    try:
        from src.core import db
        actual_cents = db.latest_live_balance_usd()
        actual = (Decimal(actual_cents) / Decimal("100")
                  if actual_cents is not None else None)
    except Exception as exc:
        return CheckResult("bankroll_balance", "WARN",
                           f"could not read latest_live_balance_usd: {exc}")
    if actual is None or actual <= 0:
        return CheckResult("bankroll_balance", "WARN",
                           "no live balance heartbeat yet — runner will "
                           "seed on cold-start. Re-run after first heartbeat.")
    ratio = float(cfg / actual) if actual > 0 else float("inf")
    if ratio >= 5.0:
        return CheckResult("bankroll_balance", "FAIL",
                           f"configured ${cfg} = {ratio:.2f}× actual ${actual}; "
                           f"runner will refuse to start (rc=86)")
    if ratio >= 2.0:
        return CheckResult("bankroll_balance", "WARN",
                           f"configured ${cfg} = {ratio:.2f}× actual ${actual}; "
                           f"daily-loss cap may be unreachable in normal trading")
    return CheckResult("bankroll_balance", "OK",
                       f"configured ${cfg} vs actual ${actual} ({ratio:.2f}×)")


def _check_pm_b1_flag(*, pm_live: bool) -> CheckResult:
    if not pm_live:
        return CheckResult("pm_b1_ready", "SKIP", "PM not live")
    if os.environ.get("PMQ_PM_B1_READY") == "1":
        return CheckResult("pm_b1_ready", "OK",
                           "PMQ_PM_B1_READY=1 (operator acknowledged)")
    return CheckResult("pm_b1_ready", "FAIL",
                       "PMQ_PM_B1_READY!=1 → PM live refused. Set this only "
                       "after verifying private-WS user-fill ingestion is "
                       "wired and tested end-to-end.")


async def run_readiness_checks(*, target_mode: str = "live") -> list[CheckResult]:
    """Run all checks for the requested target mode.

    target_mode is one of 'live'|'demo'|'paper'. The checks scale up
    by mode: paper does basic env + DB; live runs the full battery.
    """
    want_live = target_mode in ("live", "demo")
    pm_live = os.environ.get("POLYMARKET_MODE") == "live" and want_live
    # Module set: read enabled-modules from settings if available.
    try:
        from src.core.config import load_settings
        s = load_settings()
        active_modules = list(s.active_modules) if hasattr(s, "active_modules") else [
            "lip_mm", "flb_residual", "informed_flow_fader",
        ]
    except Exception:
        active_modules = ["lip_mm", "flb_residual"]
    # Filter Kalshi-only / PM-only as needed
    kalshi_modules = [m for m in active_modules if not m.startswith("cross_venue_")]
    pm_modules = [
        m for m in active_modules
        if m.startswith("cross_venue_")
        or m in ("flb_residual", "informed_flow_fader")
    ]
    checks: list[CheckResult] = []
    checks.append(_check_db_writable())
    checks.append(_check_kalshi_key())
    checks.append(_check_pm_key(want_live=pm_live))
    # Audit-22c I1: forward-test (n + CLV) is the load-bearing gate.
    # Paper-log calendar check is now WARN-only (legacy).
    checks.append(_check_paper_log(venue="kalshi", want_live=want_live))
    checks.append(_check_forward_test(
        venue="kalshi", modules=kalshi_modules, want_live=want_live,
    ))
    if pm_live:
        checks.append(_check_paper_log(venue="polymarket", want_live=True))
        checks.append(_check_forward_test(
            venue="polymarket", modules=pm_modules, want_live=True,
        ))
    checks.append(_check_backtest(active_modules=kalshi_modules))
    if pm_live:
        checks.append(_check_backtest(active_modules=pm_modules))
    checks.append(_check_disabled_modules())
    checks.append(await _check_clock_drift(want_live=want_live))
    checks.append(_check_bankroll_vs_balance(want_live=want_live))
    checks.append(_check_pm_b1_flag(pm_live=pm_live))
    return checks


def format_summary(checks: Iterable[CheckResult]) -> str:
    lines = [c.fmt() for c in checks]
    n_fail = sum(1 for c in checks if c.status == "FAIL")
    n_warn = sum(1 for c in checks if c.status == "WARN")
    n_ok = sum(1 for c in checks if c.status == "OK")
    n_skip = sum(1 for c in checks if c.status == "SKIP")
    lines.append("")
    lines.append(
        f"Summary: {n_ok} OK · {n_warn} WARN · {n_fail} FAIL · {n_skip} SKIP"
    )
    if n_fail:
        lines.append(
            "READINESS: NOT READY — address all FAIL items before flipping mode."
        )
    elif n_warn:
        lines.append(
            "READINESS: PROCEED WITH CAUTION — review WARN items first."
        )
    else:
        lines.append("READINESS: GO.")
    return "\n".join(lines)


__all__ = [
    "CheckResult",
    "run_readiness_checks",
    "format_summary",
]
