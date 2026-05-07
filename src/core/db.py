"""SQLite persistence layer (DB1).

Single source of truth for queries. JSONL files remain the raw forensic
trail; the SQLite DB is for downstream tools — daily reports, dashboards,
notebooks, alerts — to query without re-parsing JSONL.

DESIGN CHOICE (not from research): stdlib sqlite3 directly, no SQLAlchemy.
The project keeps dependencies tight (see config.py header). The DAO is
small and the schema is fixed.

Per CLAUDE.md Section H — no migrations for v1. Drop-and-recreate is fine.

Tables:
- fills              — every fill we recorded (real or simulated).
- signals            — strategy signals before risk/exec.
- orders             — orders we attempted to place (paper or real).
- heartbeats         — runner heartbeat snapshots.
- lip_predicted_vs_realized — for the LIP reconcile harness.
- reconciliation     — runner vs Kalshi diffs.
- config_snapshots   — every runner-startup config dump.
- alerts             — alert log (Part 5 D7).
- daily_pnl          — nightly rollup, one row per (date, module_id).
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Any, Iterator, Optional

from src.core.config import PROJECT_ROOT
from src.core.domain import Fill, Order, Signal


DB_PATH = PROJECT_ROOT / "db" / "pmq.sqlite"
# Legacy path before the 2026-05-06 (session 6) project rename. If the
# new file doesn't exist but the old one does, we copy it on first
# import so paper-mode history is preserved.
_LEGACY_DB_PATH = PROJECT_ROOT / "db" / "kalshi_quant.sqlite"
if (not DB_PATH.exists()) and _LEGACY_DB_PATH.exists():
    import shutil as _shutil
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copy2(_LEGACY_DB_PATH, DB_PATH)


# ---- Schema ---------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    module_id TEXT,
    market_ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    action TEXT NOT NULL,
    qty INTEGER NOT NULL,
    fill_price TEXT NOT NULL,
    fee TEXT NOT NULL,
    simulated INTEGER NOT NULL,
    client_order_id TEXT,
    kalshi_order_id TEXT,
    -- Fee snapshot fields per notes/kalshi_flb_deep_audit.md row 2:
    --   fee_type   : 'standard' | 'zero_maker' | etc. at fill time
    --   fee_model_version : 'centicent_2026_02' | 'flat_cents_pre_2026'
    -- A future fees.yaml change won't silently rewrite past predicted EV.
    fee_type TEXT,
    fee_model_version TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_fills_mode_ts ON fills(mode, ts);
CREATE INDEX IF NOT EXISTS idx_fills_module_ts ON fills(module_id, ts);
CREATE INDEX IF NOT EXISTS idx_fills_market ON fills(market_ticker);
CREATE UNIQUE INDEX IF NOT EXISTS uq_fills_dedupe
    ON fills(mode, market_ticker, client_order_id, ts, qty, fill_price);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    module_id TEXT NOT NULL,
    market_ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    fair_value TEXT NOT NULL,
    confidence REAL NOT NULL,
    urgency TEXT NOT NULL,
    horizon_seconds INTEGER NOT NULL,
    rationale TEXT,
    source_paper TEXT,
    was_acted_on INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_signals_mode_ts ON signals(mode, ts);
CREATE INDEX IF NOT EXISTS idx_signals_module ON signals(module_id);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    module_id TEXT,
    market_ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    action TEXT NOT NULL,
    qty INTEGER NOT NULL,
    limit_price TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    status TEXT NOT NULL,
    kalshi_order_id TEXT,
    order_group_id TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_mode_ts ON orders(mode, ts);
CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_client_id ON orders(client_order_id);

CREATE TABLE IF NOT EXISTS heartbeats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    balance_cents INTEGER,
    bankroll_util_pct REAL,
    n_open_orders INTEGER,
    ws_connected INTEGER,
    n_msgs_last_60s INTEGER,
    fills_last_60s INTEGER,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_heartbeats_ts ON heartbeats(ts);

CREATE TABLE IF NOT EXISTS lip_predicted_vs_realized (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    market_ticker TEXT NOT NULL,
    predicted_score REAL NOT NULL,
    realized_reward_dollars REAL NOT NULL,
    period_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lip_recon_period ON lip_predicted_vs_realized(period_id);

CREATE TABLE IF NOT EXISTS reconciliation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source TEXT NOT NULL,
    kalshi_value TEXT,
    bot_value TEXT,
    drift TEXT,
    note TEXT
);

CREATE TABLE IF NOT EXISTS config_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    severity TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    payload_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts);

CREATE TABLE IF NOT EXISTS daily_pnl (
    date TEXT NOT NULL,
    module_id TEXT NOT NULL,
    realized_pnl_dollars REAL NOT NULL,
    n_fills INTEGER NOT NULL,
    n_signals INTEGER NOT NULL,
    hit_rate REAL,
    realized_sharpe_30d REAL,
    PRIMARY KEY (date, module_id)
);

-- Market resolutions populated by GET /portfolio/settlements + WS market_lifecycle_v2.
-- Per notes/kalshi_flb_deep_audit.md row 21 and the session-4 plan
-- (settlement pipeline). Source precedence on conflict:
--   rest_settlements > ws_lifecycle > backtest
-- so a REST-confirmed row is never overwritten by a WS or backtest row.
CREATE TABLE IF NOT EXISTS market_resolutions (
    market_ticker TEXT NOT NULL PRIMARY KEY,
    event_ticker TEXT,
    market_result TEXT NOT NULL,
    settlement_value_cents INTEGER,
    settled_ts TEXT NOT NULL,
    determined_ts TEXT,
    source TEXT NOT NULL,
    ingested_ts TEXT NOT NULL,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_resolutions_settled_ts ON market_resolutions(settled_ts);
CREATE INDEX IF NOT EXISTS idx_resolutions_event ON market_resolutions(event_ticker);

-- Backtest fills mirror the live `fills` schema plus a backtest_id column.
-- Kept separate so live-mode metric queries are not polluted by backtest
-- volume. The same compute_metrics() works on both via metrics_io.
CREATE TABLE IF NOT EXISTS backtest_fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    backtest_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    module_id TEXT,
    market_ticker TEXT NOT NULL,
    side TEXT NOT NULL,
    action TEXT NOT NULL,
    qty INTEGER NOT NULL,
    fill_price TEXT NOT NULL,
    fee TEXT NOT NULL,
    fee_type TEXT,
    fee_model_version TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_backtest_fills_id ON backtest_fills(backtest_id);
CREATE INDEX IF NOT EXISTS idx_backtest_fills_market ON backtest_fills(market_ticker);
"""

# Source precedence for market_resolutions upsert. Higher number = more
# authoritative; an upsert with a lower-precedence source is dropped.
RESOLUTION_SOURCE_PRECEDENCE = {
    "rest_settlements": 30,
    "ws_lifecycle": 20,
    "backtest": 10,
}


# ---- Connection management ------------------------------------------------


_lock = Lock()
_conn: Optional[sqlite3.Connection] = None


def _ensure_db_dir() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def get_conn() -> sqlite3.Connection:
    """Process-wide singleton connection.

    sqlite3 connections are not thread-safe by default but support
    serialized access across threads; this DAO is invoked from the
    asyncio event loop primarily, with periodic batch jobs."""
    global _conn
    with _lock:
        if _conn is None:
            _ensure_db_dir()
            _conn = sqlite3.connect(
                str(DB_PATH),
                isolation_level=None,  # autocommit
                check_same_thread=False,
            )
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL;")
            _conn.execute("PRAGMA synchronous=NORMAL;")
            _conn.executescript(SCHEMA_SQL)
            _ensure_schema_columns(_conn)
        return _conn


def _ensure_schema_columns(conn: sqlite3.Connection) -> None:
    """Lightweight migrations for column-adds since v1 release.

    CLAUDE.md says drop-and-recreate is fine, but in practice we want
    to keep the backfilled fills table when adding new tracking columns
    like fee_type / fee_model_version (notes/kalshi_flb_deep_audit.md
    row 2). This function is idempotent — adding the column after it
    exists is a no-op via try/except."""
    additions = [
        ("fills", "fee_type", "TEXT"),
        ("fills", "fee_model_version", "TEXT"),
    ]
    for table, col, typ in additions:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError:
            # column already exists or table missing; the schema script
            # will have created the table fresh, so this is harmless
            pass


def close_conn() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None


@contextmanager
def cursor() -> Iterator[sqlite3.Cursor]:
    c = get_conn().cursor()
    try:
        yield c
    finally:
        c.close()


# ---- Writers --------------------------------------------------------------


def _ts_now() -> str:
    return datetime.now(timezone.utc).isoformat()


FEE_MODEL_VERSION_CURRENT = "centicent_2026_02"
"""Tracks which fee formula was in effect at fill time. Bumped when
src/core/fees.py changes the rounding model. Per
notes/kalshi_flb_deep_audit.md row 2: a future fix to fees.py never
silently rewrites past predicted EV — historical fills carry the
version they were computed under."""


def insert_fill(
    *, fill: Fill, mode: str, module_id: Optional[str],
    fee_type: Optional[str] = None,
    fee_model_version: Optional[str] = None,
    raw: Optional[dict] = None,
) -> None:
    with cursor() as c:
        try:
            c.execute(
                """INSERT INTO fills
                (ts, mode, module_id, market_ticker, side, action, qty,
                 fill_price, fee, simulated, client_order_id, kalshi_order_id,
                 fee_type, fee_model_version, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    fill.fill_time.isoformat(),
                    mode,
                    module_id,
                    fill.market_ticker,
                    fill.side,
                    fill.action,
                    fill.quantity,
                    str(fill.fill_price),
                    str(fill.fee),
                    1 if fill.simulated else 0,
                    fill.client_order_id,
                    fill.order_id,
                    fee_type,
                    fee_model_version or FEE_MODEL_VERSION_CURRENT,
                    json.dumps(raw or {}),
                ),
            )
        except sqlite3.IntegrityError:
            # uniqueness collision = already inserted via JSONL backfill
            pass


def insert_signal(*, signal: Signal, mode: str, was_acted_on: bool = False) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO signals
            (ts, mode, module_id, market_ticker, side, fair_value, confidence,
             urgency, horizon_seconds, rationale, source_paper, was_acted_on)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(),
                mode,
                signal.module_id,
                signal.market_ticker,
                signal.side,
                str(signal.fair_value),
                signal.confidence,
                signal.urgency,
                signal.horizon_seconds,
                signal.rationale,
                signal.source_paper,
                1 if was_acted_on else 0,
            ),
        )


def insert_order(
    *, order: Order, mode: str, status: str = "submitted",
    kalshi_order_id: Optional[str] = None, module_id: Optional[str] = None,
    raw: Optional[dict] = None,
) -> None:
    with cursor() as c:
        try:
            c.execute(
                """INSERT INTO orders
                (ts, mode, module_id, market_ticker, side, action, qty,
                 limit_price, client_order_id, status, kalshi_order_id,
                 order_group_id, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    _ts_now(),
                    mode,
                    module_id,
                    order.market_ticker,
                    order.side,
                    order.action,
                    int(order.quantity),
                    str(order.limit_price),
                    order.client_order_id,
                    status,
                    kalshi_order_id,
                    order.order_group_id,
                    json.dumps(raw or {}),
                ),
            )
        except sqlite3.IntegrityError:
            pass


def insert_heartbeat(
    *, mode: str, balance_cents: Optional[int] = None,
    bankroll_util_pct: Optional[float] = None,
    n_open_orders: Optional[int] = None,
    ws_connected: Optional[bool] = None,
    n_msgs_last_60s: Optional[int] = None,
    fills_last_60s: Optional[int] = None,
    raw: Optional[dict] = None,
) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO heartbeats
            (ts, mode, balance_cents, bankroll_util_pct, n_open_orders,
             ws_connected, n_msgs_last_60s, fills_last_60s, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(),
                mode,
                balance_cents,
                bankroll_util_pct,
                n_open_orders,
                None if ws_connected is None else (1 if ws_connected else 0),
                n_msgs_last_60s,
                fills_last_60s,
                json.dumps(raw or {}),
            ),
        )


def insert_config_snapshot(*, mode: str, raw: dict) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO config_snapshots (ts, mode, raw_json) VALUES (?, ?, ?)",
            (_ts_now(), mode, json.dumps(raw)),
        )


def insert_alert(*, severity: str, code: str, message: str, payload: Optional[dict] = None) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO alerts (ts, severity, code, message, payload_json) VALUES (?, ?, ?, ?, ?)",
            (_ts_now(), severity, code, message, json.dumps(payload or {})),
        )


def insert_reconciliation(
    *, source: str, kalshi_value: Any, bot_value: Any, drift: Any, note: str = ""
) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO reconciliation
            (ts, source, kalshi_value, bot_value, drift, note)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(),
                source,
                None if kalshi_value is None else str(kalshi_value),
                None if bot_value is None else str(bot_value),
                None if drift is None else str(drift),
                note,
            ),
        )


def upsert_market_resolution(
    *,
    market_ticker: str,
    market_result: str,
    settled_ts: str,
    source: str,
    event_ticker: Optional[str] = None,
    settlement_value_cents: Optional[int] = None,
    determined_ts: Optional[str] = None,
    raw: Optional[dict] = None,
) -> bool:
    """Upsert a market_resolutions row. Source-precedence-aware:
    a REST-sourced row is never overwritten by a WS or backtest row.

    Returns True if the row was inserted or updated; False if dropped
    because an equal-or-higher-precedence row already exists."""
    if source not in RESOLUTION_SOURCE_PRECEDENCE:
        raise ValueError(f"unknown source: {source!r}")
    new_prec = RESOLUTION_SOURCE_PRECEDENCE[source]
    with cursor() as c:
        c.execute(
            "SELECT source FROM market_resolutions WHERE market_ticker = ?",
            (market_ticker,),
        )
        existing = c.fetchone()
        if existing is not None:
            cur_prec = RESOLUTION_SOURCE_PRECEDENCE.get(existing["source"], 0)
            if cur_prec >= new_prec:
                return False
            c.execute(
                """UPDATE market_resolutions SET
                       event_ticker=?, market_result=?, settlement_value_cents=?,
                       settled_ts=?, determined_ts=COALESCE(?, determined_ts),
                       source=?, ingested_ts=?, raw_json=?
                     WHERE market_ticker=?""",
                (
                    event_ticker, market_result, settlement_value_cents,
                    settled_ts, determined_ts, source, _ts_now(),
                    json.dumps(raw or {}), market_ticker,
                ),
            )
        else:
            c.execute(
                """INSERT INTO market_resolutions
                   (market_ticker, event_ticker, market_result,
                    settlement_value_cents, settled_ts, determined_ts,
                    source, ingested_ts, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    market_ticker, event_ticker, market_result,
                    settlement_value_cents, settled_ts, determined_ts,
                    source, _ts_now(), json.dumps(raw or {}),
                ),
            )
        return True


def latest_resolution_settled_ts() -> Optional[str]:
    """Most recent settled_ts in market_resolutions; used by the
    settlement-ingest job to compute its trailing-window cursor."""
    with cursor() as c:
        c.execute("SELECT MAX(settled_ts) AS m FROM market_resolutions")
        row = c.fetchone()
        return row["m"] if row else None


def insert_backtest_fill(
    *, backtest_id: str, ts: str, module_id: Optional[str],
    market_ticker: str, side: str, action: str, qty: int,
    fill_price: str, fee: str,
    fee_type: Optional[str] = None,
    fee_model_version: Optional[str] = None,
    raw: Optional[dict] = None,
) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO backtest_fills
               (backtest_id, ts, module_id, market_ticker, side, action, qty,
                fill_price, fee, fee_type, fee_model_version, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                backtest_id, ts, module_id, market_ticker, side, action, qty,
                fill_price, fee, fee_type,
                fee_model_version or FEE_MODEL_VERSION_CURRENT,
                json.dumps(raw or {}),
            ),
        )


def upsert_daily_pnl(
    *, day: str, module_id: str, realized_pnl: float, n_fills: int,
    n_signals: int, hit_rate: Optional[float] = None,
    realized_sharpe_30d: Optional[float] = None,
) -> None:
    with cursor() as c:
        c.execute(
            """INSERT INTO daily_pnl
            (date, module_id, realized_pnl_dollars, n_fills, n_signals, hit_rate, realized_sharpe_30d)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, module_id) DO UPDATE SET
                realized_pnl_dollars = excluded.realized_pnl_dollars,
                n_fills = excluded.n_fills,
                n_signals = excluded.n_signals,
                hit_rate = excluded.hit_rate,
                realized_sharpe_30d = excluded.realized_sharpe_30d
            """,
            (day, module_id, realized_pnl, n_fills, n_signals, hit_rate, realized_sharpe_30d),
        )


# ---- Readers --------------------------------------------------------------


def fills_since(since: datetime, *, mode: Optional[str] = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM fills WHERE ts >= ?"
    params: list[Any] = [since.isoformat()]
    if mode is not None:
        sql += " AND mode = ?"
        params.append(mode)
    sql += " ORDER BY ts ASC"
    with cursor() as c:
        c.execute(sql, params)
        return c.fetchall()


def heartbeats_recent(limit: int = 50) -> list[sqlite3.Row]:
    with cursor() as c:
        c.execute(
            "SELECT * FROM heartbeats ORDER BY id DESC LIMIT ?", (limit,)
        )
        return c.fetchall()


def alerts_recent(limit: int = 50) -> list[sqlite3.Row]:
    with cursor() as c:
        c.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
        return c.fetchall()


def daily_pnl_rows(*, after: Optional[date] = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM daily_pnl"
    params: list[Any] = []
    if after is not None:
        sql += " WHERE date >= ?"
        params.append(after.isoformat())
    sql += " ORDER BY date DESC, module_id ASC"
    with cursor() as c:
        c.execute(sql, params)
        return c.fetchall()


__all__ = [
    "DB_PATH",
    "SCHEMA_SQL",
    "RESOLUTION_SOURCE_PRECEDENCE",
    "FEE_MODEL_VERSION_CURRENT",
    "get_conn",
    "close_conn",
    "cursor",
    "insert_fill",
    "insert_signal",
    "insert_order",
    "insert_heartbeat",
    "insert_config_snapshot",
    "insert_alert",
    "insert_reconciliation",
    "upsert_daily_pnl",
    "upsert_market_resolution",
    "latest_resolution_settled_ts",
    "insert_backtest_fill",
    "fills_since",
    "heartbeats_recent",
    "alerts_recent",
    "daily_pnl_rows",
]
