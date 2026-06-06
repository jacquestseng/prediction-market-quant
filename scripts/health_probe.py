#!/usr/bin/env python3
"""External health probe for the pmq trading bot (audit-65a, P0 ops).

WHY THIS EXISTS (and why it's separate from the supervisor's own watchdogs):
the supervisor can only alert you about problems it is alive to observe. If the
whole host dies - power loss, internet drop, Windows update reboot, a hard OS
hang - the bot and its alerting die WITH it, silently. This probe is the
out-of-band check: run it on a SECOND device (a laptop, a Raspberry Pi, a phone
with Termux, a cheap cloud box) pointed at the bot's `health.json`, and it will
notify you when the heartbeat goes stale or unreachable - i.e. exactly when the
bot can't tell you itself.

It is deliberately DEPENDENCY-FREE (Python stdlib only) and does NOT import the
project, so it keeps working even if the bot's venv / source is broken. It
reuses the same ntfy.sh push channel the bot uses (NTFY_TOPIC_CRITICAL /
NTFY_TOPIC), so alerts land on the same phone topic.

USAGE
  Local same-host check (catches a wedged/crashed supervisor while the OS is up):
    python scripts/health_probe.py

  Remote check over an SMB share from another machine (catches host death too):
    python health_probe.py --health "//DESKTOP/c$/dev/projects/prediction-market-quant/health.json"

  Point at any path / topic / threshold explicitly:
    python health_probe.py --health /path/to/health.json --topic pmq-911 --stale-min 10

SCHEDULE IT (so it actually runs unattended)
  Windows Task Scheduler (every 5 min):  see scripts/install-health-probe.ps1
  Linux/macOS cron (every 5 min):        */5 * * * * /usr/bin/python3 /path/health_probe.py

EXIT CODES: 0 = healthy · 1 = stale/unreachable (alert fired) · 2 = config error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_HEALTH = Path(__file__).resolve().parents[1] / "health.json"
NTFY_BASE = "https://ntfy.sh"
# Re-alert at most once per this window while a single outage persists, so a
# 5-minute schedule doesn't spam you every 5 min for a 3-hour outage.
RENOTIFY_SECONDS = 30 * 60


def _resolve_topic(explicit: str | None) -> str | None:
    return (
        explicit
        or os.environ.get("NTFY_TOPIC_CRITICAL")
        or os.environ.get("NTFY_TOPIC")
    )


def _push(topic: str, title: str, message: str) -> bool:
    """POST an ntfy.sh alert. Returns True on success. High priority + a
    warning tag so it stands out on the phone."""
    try:
        req = urllib.request.Request(
            f"{NTFY_BASE}/{topic}",
            data=message.encode("utf-8"),
            headers={
                "Title": title,
                "Priority": "high",
                "Tags": "rotating_light",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:  # noqa: BLE001 - probe must never crash
        print(f"[health_probe] ntfy push failed: {exc}", file=sys.stderr)
        return False


def _should_renotify(state_path: Path) -> bool:
    """True if we have NOT alerted within RENOTIFY_SECONDS (de-spam)."""
    try:
        last = float(state_path.read_text().strip())
        return (time.time() - last) >= RENOTIFY_SECONDS
    except (OSError, ValueError):
        return True


def _mark_notified(state_path: Path) -> None:
    try:
        state_path.write_text(str(time.time()))
    except OSError:
        pass


def _clear_notified(state_path: Path) -> None:
    try:
        if state_path.exists():
            state_path.unlink()
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="External pmq health probe")
    ap.add_argument("--health", default=str(DEFAULT_HEALTH),
                    help="path to health.json (local or UNC/SMB)")
    ap.add_argument("--topic", default=None,
                    help="ntfy topic (else NTFY_TOPIC_CRITICAL / NTFY_TOPIC)")
    ap.add_argument("--stale-min", type=float, default=10.0,
                    help="alert if heartbeat older than this many minutes")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the healthy-status stdout line")
    args = ap.parse_args(argv)

    topic = _resolve_topic(args.topic)
    health_path = Path(args.health)
    # State file lives next to the probe so it works on the remote device.
    state_path = Path(__file__).resolve().parent / "_health_probe_alerted.tmp"
    stale_seconds = args.stale_min * 60.0

    problem: str | None = None
    detail = ""

    if not health_path.exists():
        problem = "UNREACHABLE"
        detail = (
            f"health.json not found at {health_path} - the bot host may be "
            f"DOWN (power/internet/reboot) or the path is wrong."
        )
    else:
        # Prefer the in-file heartbeat timestamp; fall back to mtime.
        age_seconds = None
        try:
            data = json.loads(health_path.read_text(encoding="utf-8"))
            ts = data.get("ts")
            if ts:
                # ISO-8601; tolerate trailing Z.
                ts_clean = ts.replace("Z", "+00:00")
                import datetime as _dt
                hb = _dt.datetime.fromisoformat(ts_clean)
                if hb.tzinfo is None:
                    hb = hb.replace(tzinfo=_dt.timezone.utc)
                age_seconds = (
                    _dt.datetime.now(_dt.timezone.utc) - hb
                ).total_seconds()
        except Exception:
            age_seconds = None
        if age_seconds is None:
            try:
                age_seconds = time.time() - health_path.stat().st_mtime
            except OSError:
                age_seconds = None
        if age_seconds is None:
            problem = "UNREADABLE"
            detail = f"health.json at {health_path} exists but is unreadable."
        elif age_seconds > stale_seconds:
            problem = "STALE"
            detail = (
                f"heartbeat is {age_seconds/60:.0f} min stale "
                f"(threshold {args.stale_min:.0f} min). Supervisor likely "
                f"crashed or wedged - check the bot host."
            )

    if problem is None:
        _clear_notified(state_path)
        if not args.quiet:
            print(f"[health_probe] OK - heartbeat fresh ({health_path}).")
        return 0

    msg = f"pmq bot {problem}: {detail}"
    print(f"[health_probe] {msg}", file=sys.stderr)
    if not topic:
        print("[health_probe] no ntfy topic set (NTFY_TOPIC_CRITICAL / "
              "NTFY_TOPIC / --topic); cannot push.", file=sys.stderr)
        return 1
    if _should_renotify(state_path):
        if _push(topic, "pmq HEALTH ALERT", msg):
            _mark_notified(state_path)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
