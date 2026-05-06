"""Backfill the SQLite DB from existing JSONL log files.

Idempotent — uniqueness indexes on the fills/orders tables make repeat
runs no-ops. Per CLAUDE.md DB2.

Sources:
- logs/paper/fills_*.jsonl    -> fills table
- logs/paper/session_*.jsonl   -> heartbeats + signals
- logs/<mode>/session_*.jsonl  -> same for live/demo
- logs/backtest_*.json         -> config_snapshots (latest known sharpes etc.)
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.config import LOGS_DIR
from src.core.db import (
    cursor,
    get_conn,
    insert_alert,
    insert_config_snapshot,
    insert_heartbeat,
    insert_signal,
)
from src.core.logging import get_logger

logger = get_logger(__name__)


def _parse_iso(s: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None


def _backfill_fills_jsonl(path: Path) -> int:
    """Each line is a JSON record produced by PaperSimulator._log_fill.

    Schema:
       ts, mode, ticker, side, action, quantity, fill_price, fee,
       simulated, client_order_id, rationale
    """
    n = 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("backfill_fill_read_failed", extra={"path": str(path), "error": str(exc)})
        return 0
    with cursor() as c:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = rec.get("ts")
            ticker = rec.get("ticker") or rec.get("market_ticker")
            if not ts or not ticker:
                continue
            try:
                c.execute(
                    """INSERT OR IGNORE INTO fills
                    (ts, mode, module_id, market_ticker, side, action, qty,
                     fill_price, fee, simulated, client_order_id,
                     kalshi_order_id, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        ts,
                        rec.get("mode") or "paper",
                        rec.get("module_id"),
                        ticker,
                        rec.get("side") or "yes",
                        rec.get("action") or "buy",
                        int(rec.get("quantity") or 0),
                        str(rec.get("fill_price") or "0"),
                        str(rec.get("fee") or "0"),
                        1 if rec.get("simulated", True) else 0,
                        rec.get("client_order_id"),
                        rec.get("order_id"),
                        json.dumps(rec),
                    ),
                )
                if c.rowcount > 0:
                    n += 1
            except Exception as exc:
                logger.warning("backfill_fill_insert_failed", extra={"error": str(exc)})
    return n


def _backfill_session_jsonl(path: Path, *, mode_hint: str) -> tuple[int, int]:
    """Walk a structured-log session file. Pull heartbeats and signals."""
    n_heartbeats = 0
    n_signals = 0
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0, 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        msg = rec.get("msg") or rec.get("event") or ""
        mode = rec.get("mode", mode_hint)
        # Heartbeat
        if msg == "heartbeat":
            try:
                bal_usd = rec.get("balance_usd")
                bal_cents = (
                    int(round(float(bal_usd) * 100)) if bal_usd is not None else None
                )
                insert_heartbeat(
                    mode=mode,
                    balance_cents=bal_cents,
                    n_open_orders=rec.get("n_open_orders"),
                    n_msgs_last_60s=rec.get("n_msgs_last_60s"),
                    fills_last_60s=rec.get("n_fills_last_60s"),
                    raw=rec,
                )
                n_heartbeats += 1
            except Exception:
                pass
        # Signal-shaped records (the runner doesn't currently emit these
        # as discrete "signal" events; this is a future-proof hook.)
        if msg == "signal_emitted":
            try:
                from src.core.domain import Signal
                sig = Signal(
                    module_id=rec.get("module_id", "?"),
                    market_ticker=rec.get("ticker", ""),
                    side=rec.get("side", "yes"),
                    fair_value=Decimal(str(rec.get("fair_value", "0.5"))),
                    confidence=float(rec.get("confidence", 0.5)),
                    urgency=rec.get("urgency", "maker_only"),
                    horizon_seconds=int(rec.get("horizon_seconds", 60)),
                    rationale=rec.get("rationale", ""),
                    source_paper=rec.get("source_paper", ""),
                )
                insert_signal(signal=sig, mode=mode)
                n_signals += 1
            except Exception:
                pass
    return n_heartbeats, n_signals


def _backfill_backtest_json(path: Path) -> bool:
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    insert_config_snapshot(mode="backtest", raw={"backtest_summary": rec, "source": str(path.name)})
    return True


def run_backfill() -> dict[str, int]:
    counts = {
        "fills": 0,
        "heartbeats": 0,
        "signals": 0,
        "backtests": 0,
        "session_files": 0,
    }
    # Initialize DB
    get_conn()

    # Fills under logs/paper/fills_*.jsonl (the PaperSimulator log)
    paper_dir = LOGS_DIR / "paper"
    if paper_dir.exists():
        for f in sorted(paper_dir.glob("fills_*.jsonl")):
            counts["fills"] += _backfill_fills_jsonl(f)

    # Session jsonl under logs/<mode>/session_*.jsonl
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if not d.exists():
            continue
        for f in sorted(d.glob("session_*.jsonl")):
            h, s = _backfill_session_jsonl(f, mode_hint=sub)
            counts["heartbeats"] += h
            counts["signals"] += s
            counts["session_files"] += 1

    # Backtest summaries under logs/backtest_*.json
    for f in sorted(LOGS_DIR.glob("backtest_*.json")):
        if _backfill_backtest_json(f):
            counts["backtests"] += 1

    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    counts = run_backfill()
    if not args.quiet:
        print(json.dumps(counts, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
