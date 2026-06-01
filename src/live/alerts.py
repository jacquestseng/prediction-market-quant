"""Alerts: ntfy.sh push notifications + DB log + ALERTS.md trail.

Per CLAUDE.md D6 / D7. Alert triggers:
- Runner crashed and supervisor exhausted restarts.
- Reconciliation drift exceeds threshold.
- Any kill criterion within 1 unit of breach.
- Daily P&L outside ±2σ of trailing 14d mean.
- WS disconnected > 5 minutes during active market hours.
- Any STOP_FOR_USER.md write.

ntfy.sh is free and requires no account; we publish to a topic
(suffix taken from .env / NTFY_TOPIC). The user subscribes to that
topic on their phone for push notifications.

DESIGN CHOICE (not from research): we don't depend on the heavier
'ntfy' Python client; the public ntfy server accepts a simple HTTP POST.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from src.core.config import PROJECT_ROOT
from src.core.db import insert_alert
from src.core.logging import get_logger

logger = get_logger(__name__)

ALERTS_FILE = PROJECT_ROOT / "ALERTS.md"
NTFY_BASE = "https://ntfy.sh"

SEVERITY_TAGS = {
    "info": "information_source",
    "warning": "warning",
    "critical": "rotating_light",
}


def _topic() -> Optional[str]:
    return os.environ.get("NTFY_TOPIC")


def _topic_for_severity(severity: str) -> Optional[str]:
    """Optional per-severity topic routing. Falls back to NTFY_TOPIC.

    Examples:
        NTFY_TOPIC=pmq-default
        NTFY_TOPIC_CRITICAL=pmq-911   # noisy phone alarm

    The user can subscribe phone-only to the critical topic and
    desktop-only to the default."""
    key = f"NTFY_TOPIC_{severity.upper()}"
    return os.environ.get(key) or _topic()


# Snooze: in-process map of code -> unsuppress_at_monotonic. A repeat
# alert with a snoozed code is still recorded to the DB and ALERTS.md
# but skips the push. Useful for known-issue alerts (e.g., a market we
# can't fill spamming the 'persistent_retry_suppressed' message).
#
# Audit L7 — KNOWN LIMITATION (intentional):
# Snoozes are PROCESS-LOCAL and do NOT persist across runner / supervisor
# restarts. A 60-min snooze set right before the supervisor cycles the
# runner (every ~4h on the auto-restart loop) will be lost. This is
# acceptable because:
#   1. Typical snoozes are short (15-60 min for known transient noise).
#   2. A genuinely persistent issue should be FIXED, not silently
#      suppressed across days.
#   3. Persisting snoozes to disk would surface the dual question of
#      "when does a stale snooze expire?" (clock skew, manual edits)
#      which we don't want to maintain.
# If a snooze needs to survive restarts, edit the alert producer
# directly (e.g., disable the noisy module) instead of relying on the
# snooze map.
_SNOOZE_UNTIL: dict[str, float] = {}

# Audit-22 F3: per-(severity, code) push throttling. Without this, a
# pathological condition (e.g., risk_block firing 50× per minute on
# illiquid markets) used to spam the operator's phone — they'd silence
# notifications and miss a real CRITICAL hours later. Throttle window
# applies only to PUSH; DB + ALERTS.md recording remain. CRITICAL
# severity bypasses the throttle so a kill_switch_tripped or
# bankroll_mismatch always reaches the operator.
_THROTTLE_LAST_PUSH: dict[str, float] = {}
_THROTTLE_WINDOW_SECONDS = 5 * 60  # 5 min default


def _should_push(*, severity: str, code: str) -> bool:
    """True if a push should fire now for (severity, code).

    CRITICAL bypasses throttle. Other severities throttle to one push
    per code per _THROTTLE_WINDOW_SECONDS.
    """
    import time as _time
    if severity == "critical":
        return True
    last = _THROTTLE_LAST_PUSH.get(code)
    now = _time.monotonic()
    if last is not None and (now - last) < _THROTTLE_WINDOW_SECONDS:
        return False
    _THROTTLE_LAST_PUSH[code] = now
    return True


def snooze(code: str, *, minutes: int = 60) -> None:
    """Suppress pushes for `code` for `minutes`. DB + ALERTS.md
    recording continues. PROCESS-LOCAL — does not persist across
    runner restarts (see module-level note)."""
    import time as _time
    _SNOOZE_UNTIL[code] = _time.monotonic() + minutes * 60


def is_snoozed(code: str) -> bool:
    import time as _time
    until = _SNOOZE_UNTIL.get(code)
    return until is not None and _time.monotonic() < until


# Audit-58 A8: ALERTS.md is a write-only human trail (the dashboard reads
# alerts from the DB, not this file). Without rotation it grew unbounded
# (observed 1.8 MB). Keep a bounded tail: when the file exceeds
# ALERTS_MD_MAX_BYTES, drop the oldest lines and keep the most recent
# ALERTS_MD_KEEP_BYTES worth.
ALERTS_MD_MAX_BYTES = 1_000_000   # rotate when over ~1 MB
ALERTS_MD_KEEP_BYTES = 250_000    # keep the most recent ~250 KB of lines

_ALERTS_MD_HEADER = (
    "# Alerts log\n\nAppend-only record of alerts raised by "
    "prediction-market-quant. Most-recent at bottom. Auto-trimmed to the "
    "recent tail (see ALERTS_MD_MAX_BYTES); full history is in the DB "
    "`alerts` table.\n\n"
)


def _maybe_rotate_alerts_md() -> None:
    """Keep-tail rotation: if ALERTS_FILE is too big, retain only the most
    recent ~ALERTS_MD_KEEP_BYTES of lines (rounded to a line boundary)."""
    try:
        if not ALERTS_FILE.exists():
            return
        if ALERTS_FILE.stat().st_size <= ALERTS_MD_MAX_BYTES:
            return
        data = ALERTS_FILE.read_text(encoding="utf-8", errors="replace")
        tail = data[-ALERTS_MD_KEEP_BYTES:]
        # Drop a possibly-partial first line so the tail starts clean.
        nl = tail.find("\n")
        if nl != -1:
            tail = tail[nl + 1:]
        ALERTS_FILE.write_text(
            _ALERTS_MD_HEADER
            + "_(older entries trimmed; see DB `alerts` table for full "
            "history)_\n\n" + tail,
            encoding="utf-8",
        )
    except OSError:
        pass  # best-effort; never let log rotation break alerting


def _append_alerts_md(*, severity: str, code: str, message: str) -> None:
    """Append a line to the human-readable trail (CLAUDE.md D7), with
    keep-tail rotation (audit-58 A8)."""
    ts = datetime.now(timezone.utc).isoformat()
    line = f"- {ts} [{severity.upper()}] {code}: {message}\n"
    ALERTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not ALERTS_FILE.exists():
        ALERTS_FILE.write_text(_ALERTS_MD_HEADER, encoding="utf-8")
    _maybe_rotate_alerts_md()
    with open(ALERTS_FILE, "a", encoding="utf-8") as fh:
        fh.write(line)


def _ntfy_publish(*, severity: str, code: str, message: str,
                  topic: Optional[str] = None,
                  topic_override: Optional[str] = None) -> bool:
    """Send a push via ntfy.sh. Returns True on success, False otherwise.

    Audit P1-1: critical alerts now retry up to 3× with exponential
    backoff (0.5s, 1s, 2s). Pre-fix a single-shot 5s timeout meant a
    transient ntfy.sh blip lost the alert entirely. The DB+ALERTS.md
    trail is preserved regardless (insert_alert always runs).
    """
    import time as _time
    tag = SEVERITY_TAGS.get(severity, "bell")
    headers = {
        "Title": f"[{severity.upper()}] pmq: {code}",
        "Priority": (
            "max" if severity == "critical"
            else "default" if severity == "warning"
            else "low"
        ),
        "Tags": tag,
    }
    use_topic = topic_override or topic
    if not use_topic:
        return False
    url = f"{NTFY_BASE}/{use_topic}"
    # Critical alerts retry; info/warning don't (we don't want flap-style
    # WARNs queuing up against a flaky ntfy.sh).
    n_attempts = 3 if severity == "critical" else 1
    last_exc: Optional[Exception] = None
    for attempt in range(n_attempts):
        try:
            r = httpx.post(url, content=message, headers=headers, timeout=5.0)
            r.raise_for_status()
            return True
        except Exception as exc:
            last_exc = exc
            if attempt < n_attempts - 1:
                _time.sleep(0.5 * (2 ** attempt))
    logger.warning(
        "ntfy_publish_failed",
        extra={"error": str(last_exc), "topic": topic, "attempts": n_attempts},
    )
    return False


def emit(
    *,
    severity: str,
    code: str,
    message: str,
    payload: Optional[dict[str, Any]] = None,
    push: bool = True,
) -> None:
    """Emit an alert. Records to DB + ALERTS.md + (optional) ntfy push.

    severity in {'info','warning','critical'}.
    """
    try:
        insert_alert(severity=severity, code=code, message=message, payload=payload)
    except Exception as exc:
        logger.warning("alert_db_insert_failed", extra={"error": str(exc), "code": code})
    try:
        _append_alerts_md(severity=severity, code=code, message=message)
    except Exception:
        pass
    logger.warning(
        "alert",
        # 'message' collides with LogRecord's reserved attribute (same
        # KeyError class as the session 1 'module' bug); use 'text'.
        extra={"severity": severity, "code": code, "text": message, "payload": payload or {}},
    )
    # Audit-22 F3: throttle non-CRITICAL pushes per code so a flapping
    # condition can't notification-spam the operator. CRITICAL bypass
    # ensures kill_switch / bankroll_mismatch / operator_action_required
    # always reach the phone.
    if push and not is_snoozed(code) and _should_push(severity=severity, code=code):
        topic = _topic_for_severity(severity)
        if topic:
            _ntfy_publish(severity=severity, code=code, message=message,
                          topic_override=topic)


# Convenience wrappers
def info(code: str, message: str, **payload: Any) -> None:
    emit(severity="info", code=code, message=message, payload=dict(payload))


def warn(code: str, message: str, **payload: Any) -> None:
    emit(severity="warning", code=code, message=message, payload=dict(payload))


def critical(code: str, message: str, **payload: Any) -> None:
    emit(severity="critical", code=code, message=message, payload=dict(payload))


# CLI helpers --------------------------------------------------------------


def main() -> int:
    """`python -m src.live.alerts test` to emit a smoke alert."""
    args = sys.argv[1:]
    if args and args[0] == "test":
        info("alert_smoke_test", "ntfy + DB + ALERTS.md plumbing OK")
        print("alert sent (set NTFY_TOPIC for the push to actually fire)")
        return 0
    print(f"current ntfy topic: {_topic() or '(unset)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
