"""STATE.md generator (CLAUDE.md Part 3 P3.1).

The user's "what's going on" file. Plain markdown, scannable in 30
seconds. Regenerated every 5 minutes by the supervisor; the runner
writes a fresh one at startup; the daily report links to it.

The single most important content is the "If you read nothing else
today, read this" line, which is computed from the current state and
either says "all good" or names the specific problem.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Ensure .env is loaded BEFORE we read venue mode env vars below. The
# supervisor inherits its env from the launching shell which may have
# .env loaded, but ad-hoc CLI invocations (`pmq status`) start fresh
# and would otherwise misreport Polymarket as "not-configured".
from dotenv import load_dotenv as _load_dotenv
_load_dotenv(PROJECT_ROOT / ".env")

from src.core import db
from src.core.config import LOGS_PAPER_DIR
from src.core.kill_criteria import run_all_checks
from src.core.metrics import compute_metrics
from src.core.metrics_io import fills_dataframe, restrict_to_health_universe

STATE_PATH = PROJECT_ROOT / "STATE.md"
HEALTH_PATH = PROJECT_ROOT / "health.json"


def _format_age(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds/60:.0f}m"
    if seconds < 86400:
        return f"{seconds/3600:.1f}h"
    return f"{seconds/86400:.1f}d"


def _paper_session_days() -> int:
    """Count distinct UTC days where a paper RUNNER session ran.

    Audit P3-3: pre-fix iterated ALL files in LOGS_PAPER_DIR, including
    fills_YYYYMMDD.jsonl files. Both file types share days but the
    fills file's mtime can drift from the session's actual run day.
    Match only `session_*.jsonl` so the count reflects actual runner
    sessions.
    """
    if not LOGS_PAPER_DIR.exists():
        return 0
    days = set()
    for p in LOGS_PAPER_DIR.glob("session_*.jsonl"):
        try:
            ts = p.stat().st_mtime
            days.add(datetime.fromtimestamp(ts, tz=timezone.utc).date())
        except OSError:
            continue
    return len(days)


# Audit-58 A3: health.json is written by the supervisor heartbeat (~60s).
# If it is older than this, the supervisor is NOT running (operator did
# `pmq stop`, or it crashed) and its PID/uptime/"running" fields are stale
# lies. Treat a stale file as "no health" so STATE.md / `pmq status` report
# STOPPED instead of frozen-"all normal". 3× the 60s heartbeat = 180s.
HEALTH_STALE_AFTER_SECONDS = 180


def _health_is_stale(health: dict) -> bool:
    """True if health.json's timestamp is older than HEALTH_STALE_AFTER_SECONDS
    (or missing/unparseable) → the supervisor is not currently alive."""
    ts = health.get("ts")
    if not ts:
        return True
    try:
        from datetime import datetime as _dt
        age = (datetime.now(timezone.utc) - _dt.fromisoformat(ts)).total_seconds()
        return age > HEALTH_STALE_AFTER_SECONDS
    except Exception:
        return True


# Audit-73: set by write_state(stopped=True) for the supervisor's FINAL
# shutdown render — health.json is still fresh at that moment, so without
# this the goodbye render would read "All systems normal".
_FORCE_STOPPED = False


def _supervisor_health() -> dict:
    """Return the supervisor health payload, or {} if missing/stale.

    Audit-58 A3: a stale file (supervisor not heartbeating) returns {} so
    every consumer (render header, _diagnose, uptime/PID lines) correctly
    treats the bot as STOPPED rather than rendering dead PID/uptime as live."""
    if _FORCE_STOPPED:
        return {}
    if not HEALTH_PATH.exists():
        return {}
    try:
        h = json.loads(HEALTH_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if _health_is_stale(h):
        return {}
    return h


def _open_position_count() -> int:
    """Count open positions for the active Kalshi mode.

    Audit-29: pre-fix this always counted paper rows (`simulated=1`)
    even when KALSHI_MODE=live, so the "Open positions" line in
    STATE.md reported paper positions while the operator was watching
    live risk. Now switches on KALSHI_MODE.

    Audit-30 P2: also exclude tickers that have a settlement row in
    market_resolutions. Pre-fix a settled-but-not-cleaned position
    (DB has fills net != 0 but the market is resolved) was double-
    counted — `_open_position_count` reported 36 while Kalshi
    /portfolio/positions showed 7. The dashboard's `list_positions`
    already filters out resolved markets via market_result IS NOT NULL,
    so STATE was the odd one out.
    """
    sim_flag = 0 if (os.environ.get("KALSHI_MODE") or "paper").lower() == "live" else 1
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT f.market_ticker, "
                "       SUM(CASE WHEN f.action='buy' THEN f.qty ELSE -f.qty END) AS net "
                "  FROM fills f "
                "  LEFT JOIN market_resolutions r ON r.market_ticker = f.market_ticker "
                "  WHERE f.simulated=? AND r.market_ticker IS NULL "
                "  GROUP BY f.market_ticker "
                "  HAVING ABS(net) > 0",
                (sim_flag,),
            )
            return len(c.fetchall())
    except Exception:
        return 0


def _last_alerts(n: int = 5) -> list[dict]:
    try:
        rows = db.alerts_recent(limit=n)
        return [dict(r) for r in rows]
    except Exception:
        return []


def _last_heartbeat() -> Optional[dict]:
    try:
        rows = db.heartbeats_recent(limit=1)
        if rows:
            return dict(rows[0])
    except Exception:
        pass
    return None


def _last_pm_watchlist_count() -> Optional[int]:
    """Read the last `pm_watchlist_built` (or `pm_watchlist_refreshed`)
    event from the latest mode-matching session log. Returns None if
    no event found (PM disabled or runner just started).

    Audit-30 P11: pre-fix only checked LOGS_PAPER_DIR, so STATE.md
    reported "no pm_watchlist_built event yet" in KALSHI_MODE=live
    even when the runner had been actively building the PM watchlist
    for hours (the events landed in LOGS_LIVE_DIR). Now picks the
    directory matching the current mode.
    """
    try:
        from src.core.config import LOGS_PAPER_DIR, LOGS_LIVE_DIR
        mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
        log_dir = LOGS_LIVE_DIR if mode == "live" else LOGS_PAPER_DIR
        if not log_dir.exists():
            return None
        sessions = sorted(
            log_dir.glob("session_*.jsonl"),
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        for path in sessions[:3]:
            # Read backwards (last lines first via tail-like approach)
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            # Scan from end for fastest hit
            for line in reversed(content.splitlines()):
                if "pm_watchlist_built" in line or "pm_watchlist_refreshed" in line:
                    try:
                        d = json.loads(line)
                        if "count" in d:
                            return int(d["count"])
                    except (ValueError, KeyError, TypeError):
                        continue
        return None
    except Exception:
        return None


def _ws_health() -> tuple[bool, Optional[float]]:
    """Returns (ws_connected, age_of_last_message_seconds)."""
    hb = _last_heartbeat()
    if hb is None:
        return False, None
    try:
        ts = datetime.fromisoformat(hb["ts"].replace("Z", "+00:00"))
    except (TypeError, KeyError, ValueError):
        return False, None
    age = (datetime.now(timezone.utc) - ts).total_seconds()
    return bool(hb.get("ws_connected")), age


def _kalshi_exchange_status() -> tuple[bool, bool]:
    """Returns (trading_active, exchange_active) from the latest
    heartbeat's raw_json. Defaults (True, True) when missing so a
    new install / first-boot doesn't spuriously claim the venue is
    paused. Audit-30 P11."""
    hb = _last_heartbeat()
    if not hb:
        return True, True
    raw = hb.get("raw_json")
    if not raw:
        return True, True
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
    except Exception:
        return True, True
    return (
        bool(raw.get("kalshi_trading_active", True)),
        bool(raw.get("kalshi_exchange_active", True)),
    )


def _last_reconciliation() -> Optional[dict]:
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT * FROM reconciliation ORDER BY id DESC LIMIT 1"
            )
            row = c.fetchone()
            return dict(row) if row else None
    except Exception:
        return None


def _kill_criteria_summary() -> list[dict]:
    try:
        return [
            {
                "module_id": c.module_id,
                "breached": c.breached,
                "distance": c.distance,
                "reason": c.reason,
            }
            for c in run_all_checks()
        ]
    except Exception:
        return []


# NOTE (audit-59): this tuple is the LAST-RESORT fallback used only if the
# `ALL_MANIFESTS` registry import fails — `_module_status()` reads the live
# registry first. Kept hand-synced with the registry as a defensive constant;
# the registry is the source of truth (don't add a module here alone).
# Audit-66j (audit follow-up #5): drive the reported set from the REGISTRY so
# new modules (audit-66c flb_underconfident, audit-66j sports_model, and any
# future strategy) appear on STATE.md automatically instead of silently missing
# until someone edits this literal tuple. Mirrors the audit-36 registry-driven
# fix already used by _module_status. Falls back to the legacy literal if the
# registry can't be imported (keeps STATE.md rendering during a partial build).
def _compute_reported_modules() -> tuple[str, ...]:
    try:
        from src.strategies.registry import all_module_ids
        ids = all_module_ids()
        if ids:
            return ids
    except Exception:
        pass
    return (
        "lip_mm", "flb_residual",
        "weather_ensemble",
        "cross_venue_lead_lag", "cross_venue_retail_fade",
        "cross_venue_calibration_residual",
    )


_REPORTED_MODULES = _compute_reported_modules()
# Cross-venue modules are disabled by design until outcome_mappings.yaml
# is populated (Stage 2 deferred per DESIGN_DECISIONS.md D7-5). Module-
# level constant (audit-36) so it's reachable from _module_status too.
DISABLED_BY_DESIGN = frozenset({
    "cross_venue_lead_lag", "cross_venue_retail_fade",
    "cross_venue_calibration_residual",
})


def _module_metrics(*, days: int = 30) -> dict[str, dict]:
    out: dict[str, dict] = {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    # Audit-56b: scope each module's STATE.md metrics to its EFFECTIVE
    # mode (mirrors daily/weekly reports + the /strategies dashboard).
    # Otherwise a paper-override module's paper metrics blend with live
    # FLB on the operator's primary at-a-glance surface, and any module
    # with mixed-mode history silently blends.
    try:
        from src.core.module_modes import effective_mode_for_module as _eff
        from src.core.config import get_settings as _gs
        _venue_default = str(_gs().mode or "paper")
    except Exception:
        _eff = None  # type: ignore[assignment]
        _venue_default = "paper"
    for mid in _REPORTED_MODULES:
        try:
            _mid_mode = (
                _eff(module_id=mid, venue_default_mode=_venue_default)
                if _eff is not None else None
            )
        except Exception:
            _mid_mode = None
        try:
            df = fills_dataframe(module_id=mid, since=cutoff, mode=_mid_mode)
        except Exception:
            continue
        # Audit-66j D2: FLB health metrics on its CURRENT allowlisted
        # universe only (no-op for other modules) so the Sortino/hit/ann
        # columns match the kill criteria + forward-test gate.
        df = restrict_to_health_universe(df, mid)
        if df is None or df.empty:
            out[mid] = {"n_fills": 0}
            continue
        m = compute_metrics(df, module_id=mid, bankroll_usd=1000.0)
        out[mid] = {
            "sortino": m.sortino_annualized,
            "sharpe": m.sharpe_annualized,
            "hit_rate": m.hit_rate,
            "ann_capital_return_pct": m.ann_return_on_locked_capital_pct,
            "max_dd_dollars": m.max_drawdown_dollars,
            "n_fills": m.n_fills,
        }
    return out


def _operator_disabled() -> set[str]:
    """Load operator-disabled module IDs from logs/disabled_modules.json.

    Used by _module_status so a disabled module with historical fills
    no longer shows as "active" in STATE.md (audit-29 clarity fix).
    """
    try:
        from src.core.kill_criteria import load_disabled_modules
        d = load_disabled_modules() or {}
        return set(d.keys())
    except Exception:
        return set()


def _module_status(metrics: dict[str, dict], kc: list[dict]) -> dict[str, str]:
    """Map module_id -> 'active' / 'paused' / 'killed' / 'disabled' / 'idle'.

    Audit-29: operator-disabled modules (via `pmq disable-module`)
    now report "disabled" instead of "active" even when historical
    fills are present. Pre-fix lip_mm continued to show "active" with
    192 fills + Sortino 284 for days after being disabled May 14.

    Audit-36: source the module list from ALL_MANIFESTS (filtering out
    DISABLED_BY_DESIGN cross-venue modules) so any new strategy added
    via the audit-24 P3 manifest workflow auto-appears in STATE.md.
    Pre-fix the literal tuple required a code edit on every add.
    """
    breached = {c["module_id"] for c in kc if c["breached"]}
    disabled = _operator_disabled()
    try:
        from src.strategies.registry import ALL_MANIFESTS
        # DISABLED_BY_DESIGN (cross_venue_*) handled separately below.
        module_ids = [m.module_id for m in ALL_MANIFESTS
                      if m.module_id not in DISABLED_BY_DESIGN]
    except Exception:
        # Fallback to literal if registry import fails (defensive — keeps
        # STATE.md rendering even with a manifest typo).
        module_ids = [
            "lip_mm", "flb_residual",
            "weather_ensemble",
        ]
    out: dict[str, str] = {}
    for mid in module_ids:
        if mid in breached:
            out[mid] = "killed"
        elif mid in disabled:
            out[mid] = "disabled"
        elif metrics.get(mid, {}).get("n_fills", 0) > 0:
            out[mid] = "active"
        else:
            out[mid] = "idle"
    return out


def _diagnose() -> str:
    """The 'read nothing else' line.

    Order: STOP_FOR_USER.md > breach > drift > stale WS > paper-runway > all good.
    """
    if (PROJECT_ROOT / "STOP_FOR_USER.md").exists():
        return ("⛔ STOP_FOR_USER.md exists — open it and resolve before "
                "anything else.")

    # Audit-58 A3: if the supervisor isn't heartbeating, the bot is STOPPED.
    # Say so plainly instead of evaluating downstream checks against stale
    # data and concluding "✅ All systems normal" while nothing is running.
    if not _supervisor_health():
        return ("⏹  Bot STOPPED — supervisor not heartbeating (no fresh "
                "health.json). No trading is happening. Run `pmq start` to "
                "resume, or this is expected if you stopped it intentionally.")

    breached = [c for c in _kill_criteria_summary() if c["breached"]]
    if breached:
        names = ", ".join(c["module_id"] for c in breached)
        return f"🚨 KILL CRITERION BREACHED on {names} — module(s) auto-disabled at next restart."

    # Audit-30 P11: Kalshi scheduled maintenance / exchange pause.
    # Surface this BEFORE the WS-staleness check because (a) WS will
    # legitimately silence during the pause window and (b) operator
    # needs to know "no fills is expected here, not a bug." Per Kalshi
    # docs (research/kalshi_docs/getting_started/maintenance_and_pauses.md),
    # placement is blocked when EITHER trading_active=False (standard
    # Thursday window) OR exchange_active=False (rare intensive pause
    # that can appear mid-window without flipping trading_active).
    _trading, _exchange = _kalshi_exchange_status()
    if not _trading or not _exchange:
        scope = "exchange paused" if not _exchange else "trading paused"
        return (f"🛠  Kalshi {scope} (scheduled maintenance window — "
                f"Thursdays 3-5 AM ET). New-order placement suspended; "
                f"resting orders remain on book. Resumes automatically.")

    ws_connected, age = _ws_health()
    if age is not None and age > 600:
        # Suppress the false alarm right after a supervisor restart:
        # the heartbeats table still holds the last row from the
        # previous runner, but the new runner needs ~60s to write
        # its first heartbeat. If the supervisor has been alive for
        # less than max(2 × heartbeat cadence, 180s), trust that
        # the runner is still booting and skip the alarm.
        sup_uptime = float(_supervisor_health().get("supervisor_uptime_seconds", 0) or 0)
        if 0 < sup_uptime < 180:
            pass  # supervisor just restarted; first heartbeat pending
        else:
            return (f"⚠ Last heartbeat {_format_age(age)} ago — WS may be down. "
                    f"Check supervisor logs.")

    # Audit-29: paper-runway message is only meaningful pre-live.
    # When KALSHI_MODE=live the 30-day paper gate has been satisfied
    # (or bypassed via PMQ_FORWARD_TEST_GATE_OVERRIDE); showing
    # "Paper run X/30" for days on live mode misled the operator.
    kalshi_mode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    if kalshi_mode != "live":
        days = _paper_session_days()
        if days < 30:
            return (f"⏳ Paper run {days}/30 days. Keep supervisor running. "
                    f"No action needed.")
    return "✅ All systems normal."


def render() -> str:
    now = datetime.now(timezone.utc)
    health = _supervisor_health()
    mode = (health.get("mode") or os.environ.get("KALSHI_MODE") or "paper").lower()
    uptime_s = float(health.get("supervisor_uptime_seconds", 0))
    # Audit-30 P2: supervisor.py now emits both fields. Display runner
    # uptime separately so an operator can tell "supervisor has been up
    # 3 days, current runner instance has been up 12 min" — the second
    # number tells you if the runner crash-looped recently.
    runner_uptime_s = float(health.get("runner_uptime_seconds", 0) or 0)
    pid = health.get("runner_pid", "?")
    n_restarts = health.get("n_restarts_last_hour", 0)

    hb = _last_heartbeat() or {}
    balance_cents = hb.get("balance_cents")
    balance_str = (
        f"${(balance_cents or 0)/100:.2f}" if balance_cents is not None else "—"
    )
    n_open = _open_position_count()

    metrics = _module_metrics()
    kc = _kill_criteria_summary()
    status = _module_status(metrics, kc)
    alerts = _last_alerts(5)
    recon = _last_reconciliation()
    ws_ok, ws_age = _ws_health()
    days = _paper_session_days()

    lines: list[str] = []
    lines.append(f"# STATE — {now.isoformat()}")
    lines.append("")
    lines.append(f"_Auto-generated. Refreshed every 5 minutes by `src/live/supervisor.py`._")
    lines.append("")
    # Audit-73: this file is rewritten ONLY while the supervisor is alive.
    # When the bot dies hard the file freezes at its last (optimistic)
    # render — make that failure mode self-describing.
    lines.append("> ⚠️ **Staleness contract:** if the timestamp above is more "
                 "than ~12 minutes old, the bot is DOWN and everything below "
                 "is a snapshot from before it died. Run `pmq status` for "
                 "live truth.")
    lines.append("")

    # The headline
    lines.append("## If you read nothing else today")
    lines.append("")
    lines.append(f"> **{_diagnose()}**")
    lines.append("")

    # System
    lines.append("## System")
    lines.append("")
    # Per-venue mode display (CLAUDE.md P6 extension): both KALSHI_MODE
    # and POLYMARKET_MODE shown. PM mode "not-configured" when the
    # operator hasn't minted a Polymarket.US API key yet.
    pm_mode = (os.environ.get("POLYMARKET_MODE") or "paper").lower()
    pm_configured = bool(os.environ.get("POLYMARKET_API_KEY_ID"))
    pm_label = (
        f"`{pm_mode}`" if pm_configured
        else "`not-configured` (no POLYMARKET_API_KEY_ID in .env)"
    )
    lines.append(f"- **Kalshi mode**: `{mode}`")
    # Audit-30 P11: surface Kalshi exchange-status. Only show line when
    # we're paused — green steady-state is implicit.
    _k_trading, _k_exchange = _kalshi_exchange_status()
    if not _k_trading:
        _pause_label = "exchange paused" if not _k_exchange else "trading paused"
        lines.append(
            f"- **Kalshi venue**: 🛠 `{_pause_label}` "
            f"(scheduled maintenance — Thursdays 3-5 AM ET)"
        )
    lines.append(f"- **Polymarket.US mode**: {pm_label}")
    # Audit-58 A3: explicit process state. `health` is {} when the
    # supervisor isn't heartbeating (stopped/crashed), so don't render a
    # stale PID/uptime as if the bot were live.
    if health:
        lines.append(f"- **Process**: ✅ running")
        lines.append(f"- **Runner PID**: `{pid}`")
        lines.append(f"- **Supervisor uptime**: `{_format_age(uptime_s)}`")
        if runner_uptime_s > 0:
            lines.append(
                f"- **Current runner uptime**: `{_format_age(runner_uptime_s)}`"
            )
        lines.append(f"- **Restarts last hour**: `{n_restarts}` / 10 cap")
    else:
        lines.append(
            "- **Process**: ⏹ STOPPED (supervisor not heartbeating; figures "
            "below are last-known, not live)"
        )
    lines.append(f"- **Balance**: {balance_str}")
    lines.append(f"- **Open positions**: {n_open}")
    if ws_age is not None:
        ws_label = "✅ live" if ws_ok and ws_age < 120 else "⚠ stale"
        lines.append(f"- **WS**: {ws_label} (last msg {_format_age(ws_age)} ago)")
    # Pipeline activity counters from latest heartbeat (session 7).
    # Lets the operator see "is the firehose alive?" without reading
    # the session log. Quiet overnight = low book/trade counts but
    # nonzero; broken pipeline = all zeros.
    last_hb = _last_heartbeat() or {}
    raw_hb: dict = {}
    try:
        if last_hb.get("raw_json"):
            raw_hb = json.loads(last_hb["raw_json"])
    except (TypeError, ValueError):
        pass
    n_books = raw_hb.get("n_book_updates_last_60s")
    n_trades = raw_hb.get("n_public_trades_last_60s")
    n_signals = raw_hb.get("n_signals_last_60s")
    if any(v is not None for v in (n_books, n_trades, n_signals)):
        lines.append(
            f"- **Pipeline (last 60s)**: "
            f"book updates `{n_books or 0}`, "
            f"public trades `{n_trades or 0}`, "
            f"strategy signals `{n_signals or 0}`, "
            f"fills `{last_hb.get('fills_last_60s') or 0}`"
        )
    if recon:
        recon_age = "—"
        try:
            recon_ts = datetime.fromisoformat(recon["ts"].replace("Z", "+00:00"))
            recon_age = _format_age((now - recon_ts).total_seconds())
        except Exception:
            pass
        lines.append(f"- **Last reconciliation**: {recon_age} ago, "
                     f"source={recon.get('source')}, drift={recon.get('drift') or '—'}")
    # Audit-29: only show paper-runway line when not already live on
    # Kalshi. In live mode the gate has been passed (or bypassed) and
    # the bullet is just noise.
    _kmode = (os.environ.get("KALSHI_MODE") or "paper").lower()
    if _kmode != "live":
        lines.append(f"- **Paper days**: {days} / 30 needed for P6.c live promotion")
    # PM market liveness — surfaces the "PM is connected but no
    # liquid markets exist right now" state explicitly. Counts the
    # number of PM tickers in the last pm_watchlist_built log line.
    # This was an opaque failure mode pre-audit-9.1 — the operator
    # would see PM mode 'paper' + balance present + zero PM fills
    # and not know whether the platform was dormant or the runner
    # was broken.
    if pm_configured:
        n_pm_tickers = _last_pm_watchlist_count()
        if n_pm_tickers is None:
            lines.append(
                "- **PM watchlist**: `?` (no `pm_watchlist_built` event yet — "
                "runner just started or PM init failed)"
            )
        elif n_pm_tickers == 0:
            lines.append(
                f"- **PM watchlist**: `0` ⚠ Polymarket.US has no markets meeting "
                f"the volume>0 filter; rescanning every 30 min"
            )
        else:
            lines.append(
                f"- **PM watchlist**: `{n_pm_tickers}` markets subscribed"
            )
    # Cross-venue outcome-lock status: count of mappings loaded from
    # config/outcome_mappings.yaml. 0 = no overlap markets configured;
    # cross-venue strategies (Modules 7-9) have nothing to operate on
    # until the operator populates the YAML or the auto-discovery
    # heuristic ships.
    try:
        from src.core.outcome_mappings import get_outcome_mappings
        n_mappings = len(get_outcome_mappings())
    except Exception:
        n_mappings = 0
    lines.append(
        f"- **Cross-venue mappings**: `{n_mappings}` "
        f"({'edit config/outcome_mappings.yaml to enable cross-venue lock' if n_mappings == 0 else 'cross_venue_outcome_lock active'})"
    )
    lines.append("")

    # Modules
    lines.append("## Modules")
    lines.append("")
    lines.append("| Module | Status | 30d Sortino | 30d Sharpe | Hit rate | Ann ret on capital | Fills | Distance to kill |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    # Module list expanded for session 6 to include
    # the three cross-venue Modules 7-9 (which currently observe-only).
    # Suppress per-module risk-adjusted stats below MIN_FILLS_FOR_STATS
    # to keep the "100% hit rate / 730% return on 2 fills" noise out of
    # the operator's headline. Until we have ≥10 fills, the column
    # reads "—" and the operator sees only the raw fill count.
    MIN_FILLS_FOR_STATS = 10
    # DISABLED_BY_DESIGN hoisted to module level in audit-36.
    for mid in _REPORTED_MODULES:
        m = metrics.get(mid, {})
        st = status.get(mid, "—")
        if mid in DISABLED_BY_DESIGN:
            st = "off (Stage 2)"
        n_f = m.get("n_fills", 0)
        enough = n_f >= MIN_FILLS_FOR_STATS
        sort = (f"{m['sortino']:.2f}" if (enough and m.get("sortino") is not None) else "—")
        # Audit-73: forward Sharpe (daily realized P&L, annualized) was
        # computed but never displayed. Shown alongside Sortino — note at
        # ~90% hit rates with few/no down days both ratios are unstable
        # at small n; CLV/contract stays the primary edge metric.
        shp = (f"{m['sharpe']:.2f}" if (enough and m.get("sharpe") is not None) else "—")
        hr = (f"{m['hit_rate']:.1%}" if (enough and m.get("hit_rate") is not None) else "—")
        ann = (f"{m['ann_capital_return_pct']:.1f}%" if (enough and m.get("ann_capital_return_pct") is not None) else "—")
        kc_for = next((c for c in kc if c["module_id"] == mid), None)
        d = "—" if kc_for is None else (
            "BREACHED" if kc_for["breached"] else str(kc_for["distance"])
        )
        lines.append(f"| {mid} | {st} | {sort} | {shp} | {hr} | {ann} | {n_f} | {d} |")
    lines.append("")
    lines.append(
        "_Modules `cross_venue_*` show `off (Stage 2)` because they are "
        "disabled until `config/outcome_mappings.yaml` has populated "
        "entries — see `DESIGN_DECISIONS.md` D7-5. This is by design, "
        "not a fault state._"
    )
    lines.append("")
    # Audit-66j D2: the per-module Sortino / Hit-rate / Ann-ret columns for
    # flb_residual are computed over its CURRENT allowlisted universe (via
    # restrict_to_health_universe) — consistent with the kill criteria
    # (kill_criteria.check_flb_residual) and the forward-test gate
    # (`pmq readiness`), so all three health surfaces agree. The now-excluded
    # audit-58/61 leak-market history is dropped from these HEALTH metrics.
    # Real-money totals (equity, realised P&L, /positions) remain full-history
    # on their own pages — see `pmq flb-health` for the per-series decay read.
    lines.append(
        "_Note: `flb_residual` Sortino / Hit-rate / Ann-ret are computed on "
        "its **current allowlisted universe** (matching the kill criteria + "
        "`pmq readiness`); now-excluded leak-market history is dropped from "
        "these health metrics. Real-money totals stay full-history on the "
        "equity/positions pages. Per-series decay: `pmq flb-health`._"
    )
    lines.append("")

    # Kill criteria
    lines.append("## Kill criteria")
    lines.append("")
    if kc:
        for c in kc:
            tag = "🚨 BREACHED" if c["breached"] else "✅ OK"
            lines.append(f"- **{c['module_id']}** — {tag} (distance {c['distance']}): {c['reason']}")
    else:
        lines.append("_No checks available yet (insufficient data)._")
    lines.append("")

    # Recent alerts
    if alerts:
        lines.append("## Recent alerts")
        lines.append("")
        for a in alerts:
            sev = a.get("severity", "info").upper()
            lines.append(f"- `{a.get('ts')}` [{sev}] {a.get('code')}: {a.get('message')}")
        lines.append("")

    # Where to look
    lines.append("## Where to look next")
    lines.append("")
    lines.append("- `reports/daily/<today>.md` — yesterday's headlines")
    lines.append("- `reports/weekly/<this-week>.md` — week-over-week + recommendations")
    lines.append("- Dashboard: `python -m src.live.project_dashboard` then `http://127.0.0.1:8765`")
    lines.append("- CLI: `python -m src.cli status` / `... trace TICKER` / `... universe`")
    lines.append("- `OPERATIONS.md` — when something is broken")
    lines.append("")
    return "\n".join(lines)


def write_state(*, stopped: bool = False) -> Path:
    """Write STATE.md atomically.

    `stopped=True` (audit-73) forces the STOPPED rendering regardless of
    health.json freshness — used for the supervisor's final shutdown
    render so the on-disk file says the bot is down.

    Audit P1-3: pre-fix used `STATE_PATH.write_text(...)` which can
    leave a half-written file visible to a reader (the operator's
    morning routine tails STATE.md). Atomic-write via tmp + rename
    guarantees the reader sees either the old content or the full
    new content, never a half-written state.
    """
    global _FORCE_STOPPED
    if stopped:
        _FORCE_STOPPED = True
    try:
        text = render()
    finally:
        _FORCE_STOPPED = False
    # Audit-67-followup-4: per-writer-unique temp path. Two supervisor loops
    # (_emit_health + _operator_artifact_loop) can both call write_state from
    # separate executor threads; a SHARED ".tmp" path let one writer's
    # write_text clobber the other's before its rename, risking a momentarily
    # garbled STATE.md. A pid+thread-scoped temp name makes each writer's
    # write+rename independent (the final rename stays atomic).
    import os as _os
    import threading as _threading
    tmp = STATE_PATH.with_suffix(f".{_os.getpid()}.{_threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        # Audit-84: os.replace can raise PermissionError (WinError 5) on
        # Windows when the destination is momentarily open by another
        # handle (the dashboard reading STATE.md, an AV real-time scan,
        # a tailing `pmq status`). Pre-fix this surfaced as a
        # `state_refresh_failed` alert and — because each failed attempt
        # leaves STATE.md unchanged while health.json keeps refreshing in
        # the same loop — could freeze the operator's status file for
        # hours (it then reads ">12 min stale = bot DOWN" while the bot is
        # fine). A short bounded retry rides out the transient lock; the
        # final attempt re-raises so a genuine, persistent failure still
        # reaches the supervisor's streak/alert path.
        import time as _time
        for _attempt in range(5):
            try:
                tmp.replace(STATE_PATH)
                break
            except PermissionError:
                if _attempt == 4:
                    raise
                _time.sleep(0.2)
    finally:
        # If replace() didn't consume it (error path), don't leave the temp.
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return STATE_PATH


def main() -> int:
    out = write_state()
    print(f"[state] wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
