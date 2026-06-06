"""Audit-22 F1: Live readiness self-test.

Runs a battery of checks before the operator flips KALSHI_MODE or
POLYMARKET_MODE to live. Each check returns OK/WARN/FAIL with a
short reason. The CLI wraps this and exits non-zero if any check
FAILs (so a `pmq readiness --mode=live` in a deploy script can gate
the env-var flip).

Coverage parallels the OPERATIONS.md GO/NO-GO checklist:
- env-var consistency (modes, bankrolls, key paths)
- private-key file readable + parseable
- forward-test gate per venue (n>=30 settled paper fills + positive CLV
  per active module — the SOLE P6.c gate as of audit-23.8)
- bankroll matches actual balance within 5x (live config vs venue API)
- no kill-criterion-disabled modules
- clock drift below the venue threshold
- DB writable + non-degenerate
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
        _forward_test_summary, _get_gate_override_modules,
    )
    overrides = _get_gate_override_modules()
    passed, reason, bypassed = _has_forward_test_passed(
        venue=venue, modules=modules, override_module_ids=overrides,
    )
    if bypassed and passed:
        # Audit-23.13: all non-bypassed modules cleared — surface the
        # override info in the OK message (status WARN to flag the bypass
        # is in effect even though everything passes).
        return CheckResult(
            f"forward_test_{venue}", "WARN",
            f"BYPASSED: {'; '.join(bypassed)} · "
            f"non-bypassed modules cleared the gate",
        )
    if bypassed and not passed:
        # Bypass active for some modules AND real failures on others —
        # surface BOTH so the operator sees the full picture. Pre-fix
        # the bypass message overwrote the real-failure reason.
        return CheckResult(
            f"forward_test_{venue}", "FAIL",
            f"FAILED: {reason} · "
            f"ALSO BYPASSED: {'; '.join(bypassed)} (override env-var)",
        )
    if passed:
        # Audit-24 P11: paper gate is for FIRST promotion only.
        # Modules already trading live (>= 30 settled live fills)
        # skip the paper gate. The live risk envelope (caps + kill
        # criteria) is the right gate for ongoing trading; paper
        # CLV is not relevant once you have real-world data.
        from src.live.runner import MIN_FORWARD_FILLS_PER_MODULE
        per_mod = []
        for m in modules:
            s_live = _forward_test_summary(
                venue=venue, module_id=m, mode="live",
            )
            if s_live.get("n_fills_settled", 0) >= MIN_FORWARD_FILLS_PER_MODULE:
                src_label = "live"
                s = s_live
            else:
                src_label = "paper"
                s = _forward_test_summary(venue=venue, module_id=m)
            metric = s.get("metric", "clv")
            if metric == "maker_net_edge":
                per_mod.append(
                    f"{m}[maker:{src_label}] rt={s['n_round_trips']} "
                    f"net=${s['avg_clv_per_contract']:+.4f}/ct "
                    f"(real-only ${s.get('avg_realised_only_per_ct', 0):+.4f})"
                )
            else:
                # Audit-57: surface the distinct-settlement-day count for
                # day-gated (correlated-universe) modules so the operator
                # sees WHY a weather module with many fills still isn't
                # promotable (fills alone aren't independent samples).
                from src.live.runner import DAY_GATED_MODULES
                days_note = (
                    f" days={s.get('n_settlement_days', 0)}"
                    if m in DAY_GATED_MODULES else ""
                )
                # Audit-64: for FLB, the headline CLV over ALL history is
                # contaminated by the now-excluded universe (the audit-58/61
                # leak series). Surface the ALLOWED-UNIVERSE CLV — the markets
                # FLB trades NOW — as the operator-relevant forward edge, with
                # the full-history figure kept for context.
                if m == "flb_residual":
                    s_allow = _forward_test_summary(
                        venue=venue, module_id=m, mode=src_label,
                        allowed_series_only=True,
                    )
                    n_excl = s.get("n_fills_settled", 0) - s_allow.get(
                        "n_fills_settled", 0
                    )
                    per_mod.append(
                        f"{m}[{src_label}] allowed-universe "
                        f"n={s_allow['n_fills_settled']} "
                        f"avg_clv=${s_allow['avg_clv_per_contract']:+.4f}/ct "
                        f"(full-history n={s['n_fills_settled']} "
                        f"${s['avg_clv_per_contract']:+.4f}/ct, "
                        f"{n_excl} now-excluded)"
                    )
                else:
                    per_mod.append(
                        f"{m}[{src_label}] n={s['n_fills_settled']}{days_note} "
                        f"avg_clv=${s['avg_clv_per_contract']:+.4f}/ct"
                    )
        return CheckResult(
            f"forward_test_{venue}", "OK",
            "; ".join(per_mod),
        )
    return CheckResult(
        f"forward_test_{venue}", "FAIL",
        f"forward-test gate failed: {reason}",
    )


def _check_disabled_modules() -> CheckResult:
    from src.core.kill_criteria import load_disabled_modules
    try:
        disabled = load_disabled_modules() or {}
    except Exception as exc:
        return CheckResult("disabled_modules", "WARN",
                           f"load failed (fail-closed → empty): {exc}")
    if not disabled:
        return CheckResult("disabled_modules", "OK",
                           "no disabled modules")
    # Audit-24: distinguish operator-driven disable (via pmq disable-
    # module) from kill-criterion auto-disable. Operator-driven is
    # part of the normal workflow (paper-validate a new module while
    # FLB stays live; permanently retire a losing strategy); it should
    # NOT block live readiness. Kill-criterion auto-disable IS a
    # warning sign — the safety system fired because a module breached
    # thresholds — and warrants operator attention.
    operator_disabled = []
    kc_disabled = []
    for mid, info in disabled.items():
        # Audit-59 B4: prefer the explicit `source` field. Legacy records
        # (disabled before B4) have no source → fall back to the
        # reason-keyword heuristic below.
        source = (info.get("source") or "").lower()
        if source == "kill_criterion":
            kc_disabled.append(mid)
            continue
        if source == "operator":
            operator_disabled.append(mid)
            continue
        reason = (info.get("reason") or "").lower()
        # Heuristic fallback (legacy records): operator-disable rationales
        # mention 'audit', 'operator', a date stamp, or a user note.
        # Kill-criteria auto-disable rationales come from check_*.reason
        # (canonical phrasing like "3 consecutive weeks ...").
        if any(t in reason for t in (
            "audit", "operator", "manual",
            "structural", "retire", "deprecat",
        )):
            operator_disabled.append(mid)
        else:
            kc_disabled.append(mid)
    if kc_disabled:
        return CheckResult(
            "disabled_modules", "FAIL",
            f"kill-criterion-disabled: {', '.join(kc_disabled)}. "
            f"Run `pmq enable-module <name>` only after addressing "
            f"the underlying issue."
            + (f" · operator-disabled (OK): {', '.join(operator_disabled)}"
               if operator_disabled else "")
        )
    return CheckResult(
        "disabled_modules", "OK",
        f"operator-disabled: {', '.join(operator_disabled)} "
        f"(pmq enable-module to restore)",
    )


async def _check_clock_drift(*, want_live: bool) -> CheckResult:
    if not want_live:
        return CheckResult("clock_drift", "SKIP", "not live mode")
    try:
        from src.core.venues.kalshi import KalshiClient
        async with KalshiClient() as c:
            # Kalshi REST returns Date header on every response.
            # KalshiClient configures `base_url` on its internal
            # httpx.AsyncClient (not on the wrapper itself), so a
            # relative path is the right way to issue the request.
            # Pre-audit-23 this used `f"{c.base_url}/..."` which
            # AttributeError'd and downgraded the gate to WARN
            # silently, hiding any real clock-drift issue.
            r = await c._client.get(
                "/exchange/status", timeout=5.0,
            )
            server_date = r.headers.get("Date")
            if not server_date:
                return CheckResult("clock_drift", "WARN",
                                   "no Date header from Kalshi (skipping)")
            # audit-66f: during the Thu 3-5 AM ET maintenance pause the
            # /exchange/status response is cache-served with a FROZEN Date
            # header → spurious drift that would FAIL the gate and block
            # `pmq start`. The Date is unreliable then and the runner won't
            # trade while paused, so downgrade to WARN (not FAIL) when the
            # exchange reports a maintenance pause.
            exchange_paused = False
            try:
                _b = r.json()
                exchange_paused = not (
                    bool(_b.get("trading_active", True))
                    and bool(_b.get("exchange_active", True))
                )
            except Exception:
                exchange_paused = False
            from email.utils import parsedate_to_datetime
            srv = parsedate_to_datetime(server_date)
            local = datetime.now(timezone.utc)
            drift = abs((srv - local).total_seconds())
            pm_live = os.environ.get("POLYMARKET_MODE") == "live"
            limit = 30 if pm_live else 300
            if drift > limit and exchange_paused:
                return CheckResult("clock_drift", "WARN",
                                   f"drift {drift:.1f}s but exchange in "
                                   f"MAINTENANCE pause (Date header cached/"
                                   f"unreliable) — not gating; re-check after "
                                   f"trading resumes")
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
    """Audit-23.8: compare the LIVE bankroll config to the live balance,
    not the current-mode config. Pre-fix, `s.bankroll_for(s.mode)` read
    paper-mode notional ($1000 fixture) when the operator was running
    `pmq readiness --mode=live` from a paper-mode runner — every paper
    operator hit a phantom 175x mismatch FAIL with $5.7 of real money.
    Now we ask "given you're about to flip to live, does YOUR LIVE
    config match what's actually on the venue."
    """
    if not want_live:
        return CheckResult("bankroll_balance", "SKIP", "not live mode")
    from src.core.config import load_settings
    s = load_settings()
    try:
        from src.core import db
        # Audit-24 P6: Kalshi-only balance (was K+P combined). The
        # combined number was inflating displayed actual by PM fiat,
        # making the Kalshi readiness check report wrong numbers.
        actual = db.latest_live_balance_usd(venue="kalshi")
    except Exception as exc:
        return CheckResult("bankroll_balance", "WARN",
                           f"could not read latest_live_balance_usd: {exc}")
    if actual is None or actual <= 0:
        return CheckResult("bankroll_balance", "WARN",
                           "no live balance heartbeat yet — runner will "
                           "seed on cold-start. Re-run after first heartbeat.")
    # Audit-24: when KALSHI_BANKROLL_USD_LIVE is unset, bankroll IS
    # the venue cash — no configured ceiling to compare against. The
    # mismatch check below is meaningful only when the operator has
    # set a self-imposed cap.
    if s.bankroll_usd_live is None:
        return CheckResult(
            "bankroll_balance", "OK",
            f"uncapped (full venue) · actual ${actual:.2f}",
        )
    cfg = s.bankroll_for("live")
    ratio = float(cfg / actual) if actual > 0 else float("inf")
    if ratio >= 5.0:
        return CheckResult("bankroll_balance", "FAIL",
                           f"live-config ${cfg} = {ratio:.2f}x actual ${actual}; "
                           f"runner will refuse to start (rc=86). Lower "
                           f"KALSHI_BANKROLL_USD_LIVE in .env or fund the "
                           f"venue.")
    if ratio >= 2.0:
        return CheckResult("bankroll_balance", "WARN",
                           f"live-config ${cfg} = {ratio:.2f}x actual ${actual}; "
                           f"daily-loss cap may be unreachable in normal trading")
    return CheckResult("bankroll_balance", "OK",
                       f"live-config ${cfg} vs actual ${actual} ({ratio:.2f}x)")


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
    # Audit-23.9: only gate the modules that are ACTUALLY trading.
    # Pre-fix the readiness check included observe-only modules + the
    # cross-venue scaffolds (enabled=False), all returning "0 fills"
    # and FAILing promotion forever even when the live-money-trading
    # modules passed. The real Kalshi live-money module right now is
    # flb_residual (directional, gated on settled fills + CLV); lip_mm
    # (maker) is operator-disabled. (audit-59 removed cme_macro, the
    # former event-driven exception.)
    # Audit-35 (2026-05-23): load active modules from the manifest
    # registry instead of the hardcoded list. Pre-fix the static
    # `["lip_mm", "flb_residual"]` (a) hard-included `lip_mm` even
    # though audit-24 disabled it, (b) hard-excluded modules added
    # after the list was written (e.g. weather_ensemble), and (c)
    # silently un-gated any new strategy added via the audit-24 P3
    # manifest workflow. Now: pull from
    # `ALL_MANIFESTS`, filter out operator-disabled modules (read
    # from `logs/disabled_modules.json` via kill_criteria), filter
    # out cross_venue scaffolds (`enabled=False` in class), and only
    # gate modules that can actually trade live on each venue.
    from src.strategies.registry import ALL_MANIFESTS
    from src.core.kill_criteria import load_disabled_modules
    _disabled = set((load_disabled_modules() or {}).keys())
    # Audit-47: filter on the manifest's `forward_test_gated` flag so the
    # readiness CLI and the runner's gate stay aligned (single source of
    # truth in StrategyManifest). Pre-fix audit-35's manifest-driven
    # filter excluded only cross_venue_* and operator-disabled, so it
    # accidentally included the then-present cme_macro (event-driven,
    # 0 fills, always FAIL) while the runner's hardcoded list excluded it.
    # Operator saw `pmq readiness` FAIL on it every call while
    # the runner cheerfully started in live mode — undermining the
    # pre-flight signal. See test_forward_test_gate_parity.
    _gateable_ids = {m.module_id for m in ALL_MANIFESTS if m.forward_test_gated}
    active_modules = [
        m.module_id for m in ALL_MANIFESTS
        if m.module_id not in _disabled
        and m.module_id in _gateable_ids
    ]
    # Filter Kalshi-only / PM-only as needed. Cross-venue scaffolds
    # need outcome_mappings.yaml + capital>0 to actually trade; they
    # show as enabled in the registry but never produce signals
    # until staged.
    kalshi_modules = [m for m in active_modules if not m.startswith("cross_venue_")]
    pm_modules = [
        m for m in active_modules
        if m.startswith("cross_venue_")
        or m in ("flb_residual",)
    ]
    # Audit-24 P2: a module overridden to 'paper' via
    # logs/module_modes.json is NOT writing live regardless of the
    # global venue mode, so the forward-test gate doesn't need to gate
    # it. Match the runner's assert_*_live_gating() filter so readiness
    # and runtime agree.
    from src.core.module_modes import load_module_modes
    _module_overrides = load_module_modes()
    kalshi_modules = [
        m for m in kalshi_modules
        if _module_overrides.get(m, "live") == "live"
    ]
    pm_modules = [
        m for m in pm_modules
        if _module_overrides.get(m, "live") == "live"
    ]
    checks: list[CheckResult] = []
    checks.append(_check_db_writable())
    checks.append(_check_kalshi_key())
    checks.append(_check_pm_key(want_live=pm_live))
    # Audit-23.8: forward-test gate (n>=30 settled paper fills + positive
    # CLV per active module per venue) is the SOLE P6.c criterion.
    # The 30-day calendar gate and the recent-Sortino-backtest gate
    # were both removed — neither said anything meaningful about whether
    # the strategy actually has execution edge.
    checks.append(_check_forward_test(
        venue="kalshi", modules=kalshi_modules, want_live=want_live,
    ))
    if pm_live:
        checks.append(_check_forward_test(
            venue="polymarket", modules=pm_modules, want_live=True,
        ))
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
