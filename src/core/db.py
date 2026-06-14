"""SQLite persistence layer (DB1).

Single source of truth for queries. JSONL files remain the raw forensic
trail; the SQLite DB is for downstream tools — daily reports, dashboards,
notebooks, alerts — to query without re-parsing JSONL.

DESIGN CHOICE (not from research): stdlib sqlite3 directly, no SQLAlchemy.
The project keeps dependencies tight (see config.py header). The DAO is
small and the schema is fixed.

Schema evolution (audit-58 correction): the original "no migrations —
drop-and-recreate is fine" stance no longer fully holds. SCHEMA_SQL is
idempotent (CREATE TABLE IF NOT EXISTS) and adds columns via
``_ensure_schema_columns``; there is also a real guarded ATOMIC rebuild
migration for ``daily_pnl_kill_switch`` (audit-56c, see below) so an
existing operator DB is upgraded in place, not dropped.

Tables (regenerate from sqlite_master if this drifts):
- fills              — every fill we recorded (real or simulated).
- signals            — strategy signals before risk/exec.
- orders             — orders we attempted to place (paper or real).
- heartbeats         — runner heartbeat snapshots.
- market_mids        — latest mid per market (MTM source).
- market_resolutions — settlement results (REST + WS).
- reconciliation     — runner vs Kalshi diffs.
- config_snapshots   — every runner-startup config dump.
- alerts             — alert log (Part 5 D7).
- daily_pnl          — nightly rollup, one row per (date, module_id).
- daily_pnl_kill_switch — per-(date, venue, mode) daily-loss accumulator.
- risk_blocks        — risk-manager rejections (diagnostics).
- backtest_fills     — fills from backtest runs (backtest_id-scoped).
- pm_trades          — Polymarket.US trade records.
- lip_estimates      — LIP shadow-rebate estimates (session-19).
- lip_predicted_vs_realized — LEGACY/UNUSED: a LIP reconcile-harness table
                       that exists in older DBs (0 rows) but is not written
                       or read by current code. Harmless; left in place.
- weather_forecasts  — weather_ensemble emission log (audit-50.2).
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Lock, local as _threading_local
from typing import Any, Iterator, Optional

from src.core.config import PROJECT_ROOT
from src.core.domain import Fill, Order, Signal


DB_PATH = PROJECT_ROOT / "db" / "pmq.sqlite"
# Ensure db/ directory exists for fresh installs even when no legacy
# file is present (session-11 audit fix).
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
# Legacy path before the 2026-05-06 (session 6) project rename. If the
# new file doesn't exist but the old one does, we copy it on first
# import so paper-mode history is preserved.
_LEGACY_DB_PATH = PROJECT_ROOT / "db" / "kalshi_quant.sqlite"
if (not DB_PATH.exists()) and _LEGACY_DB_PATH.exists():
    import shutil as _shutil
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
CREATE INDEX IF NOT EXISTS idx_fills_client_order_id ON fills(client_order_id);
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
-- Audit-21 P3 / perf P0-1: _outstanding_order_notional runs
-- WHERE status='submitted' AND ts >= ? on every signal — measured
-- 80ms per call as a full SCAN (no index covered both predicates).
-- 5000× speedup with a (status, ts) index. Hottest query in the
-- system; without this index the bot blocks on its own DB at
-- ~30k orders.
CREATE INDEX IF NOT EXISTS idx_orders_status_ts ON orders(status, ts);
-- Audit-21 P3 / perf P0-4: signals table grows ~100k rows/day. Per-
-- module + ts query patterns dominate. (module_id, ts) composite
-- speeds up the dashboard's per-strategy panels and prune queries.
CREATE INDEX IF NOT EXISTS idx_signals_module_ts ON signals(module_id, ts);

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

-- Latest mid-price snapshot per (venue, market_ticker). Updated by the
-- runner's WS handlers every N seconds so the dashboard can compute
-- MTM (mark-to-market) for open positions without re-querying the
-- venue REST API. Per session-14 dashboard rebuild — surfaces
-- unrealised P&L on /positions.
--
-- Single-row-per-(venue, ticker) — we UPSERT on every update.
-- ingested_ts lets the dashboard mark stale rows as "inactive" if
-- the WS hasn't refreshed in > N minutes.
CREATE TABLE IF NOT EXISTS market_mids (
    market_ticker TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT 'kalshi',
    yes_bid TEXT,
    yes_ask TEXT,
    mid TEXT,
    -- ISO-8601 expected market expiration. Set by the runner when it
    -- snapshots mids; lets the dashboard show real "time to resolve"
    -- on open positions (session-18). Nullable for backward-compat.
    expires_ts TEXT,
    -- Audit-23.14.1: last_traded price (in YES-axis fixed-point
    -- dollars). Used as a more-stable MTM mark on illiquid markets
    -- where bid/ask spread is wider than a few cents and the
    -- midpoint diverges from the actual transaction price.
    last_price TEXT,
    ts TEXT NOT NULL,
    ingested_ts TEXT NOT NULL,
    raw_json TEXT,
    PRIMARY KEY (market_ticker, venue)
);
CREATE INDEX IF NOT EXISTS idx_market_mids_ts ON market_mids(ts);

-- audit-66e: APPEND-ONLY price history (unlike market_mids, which keeps only
-- the latest snapshot per (ticker,venue)). This is the data foundation for
-- testing PRICE-DYNAMICS edges the project is currently blind to: momentum,
-- short-term reversal, mean-reversion, statistical pairs/correlation arb,
-- volatility, and patient-horizon (minutes-hours) over/under-reaction. One row
-- per market per persist cycle. Pruned to a retention window (rows accumulate
-- fast). Research-only today (no live strategy reads it); see
-- src/research/price_dynamics.py.
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT 'kalshi',
    market_ticker TEXT NOT NULL,
    yes_bid TEXT,
    yes_ask TEXT,
    mid TEXT,
    last_price TEXT
);
CREATE INDEX IF NOT EXISTS idx_price_history_ticker_ts
    ON price_history(market_ticker, venue, ts);
CREATE INDEX IF NOT EXISTS idx_price_history_ts ON price_history(ts);

-- Shadow forward-test (audit-66j A2). Materialized HYPOTHETICAL FLB
-- favorite-longshot entries over the BROAD observed universe (every market
-- in price_history, not just the allowlist), replayed offline by
-- src/research/shadow_collector.py. One row per market = the first time its
-- favorite entered FLB's [0.75,0.97] band (mimicking FLB's first maker fill).
-- NO orders, NO capital — this is observe-only data for the segmentation +
-- promotion screen (pmq flb-shadow --source shadow). Joined to
-- market_resolutions for the shadow settlement CLV. Decoupling observation
-- from trading: trading stays gated by the allowlist; this just records what
-- FLB WOULD have considered, to discover never-traded profitable segments.
CREATE TABLE IF NOT EXISTS shadow_signals (
    market_ticker TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT 'kalshi',
    series TEXT,
    favorite_side TEXT NOT NULL,     -- 'yes' | 'no' (the side priced >= 0.5)
    entry_price TEXT NOT NULL,       -- the favorite's price at first band-entry
    entry_ts TEXT NOT NULL,
    last_seen_ts TEXT,
    PRIMARY KEY (market_ticker, venue)
);
CREATE INDEX IF NOT EXISTS idx_shadow_signals_series ON shadow_signals(series);

-- Sharp-anchored sports fair odds (audit-67). Each row = a per-market-leg fair
-- probability the odds prefetcher computed (de-vigged sharp consensus), with the
-- market mid at fetch time. Lets us VALIDATE the strategy's PREMISE — is our
-- sharp fair value actually predictive of settlement? — independent of whether
-- we filled (the weather_forecasts pattern). One row per (ticker, as_of). Pruned
-- with the other volatile tables. NO money path.
CREATE TABLE IF NOT EXISTS sports_fair_odds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT 'kalshi',
    market_ticker TEXT NOT NULL,
    league TEXT,
    fair_p_yes TEXT NOT NULL,
    market_mid TEXT,
    n_books INTEGER,
    sharp_used INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sports_fair_odds_ticker ON sports_fair_odds(market_ticker, as_of);

-- Risk-rejected order intents (session-16 T49). When the risk manager
-- rejects an order via ``risk.evaluate()`` the intent never reaches
-- the DB ``orders`` table — leaving the funnel diagnostic with no
-- record of WHY signals failed to become orders. This table captures
-- every rejection: ts, mode, venue, module, ticker, attempted price/qty,
-- and the list of binding reasons. The dashboard joins it on /funnel
-- and per-module pages so the operator sees concretely "X signals
-- failed: Y were per-event-cap, Z were daily-loss-kill, etc."
CREATE TABLE IF NOT EXISTS risk_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mode TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT 'kalshi',
    module_id TEXT,
    market_ticker TEXT NOT NULL,
    side TEXT,
    action TEXT,
    qty INTEGER,
    limit_price TEXT,
    -- Pipe-separated list of rejection reasons (RiskManager.evaluate
    -- returns a tuple of strings; we join them so the operator can grep
    -- a single row to find the binding cap/lock/etc.).
    reasons TEXT NOT NULL,
    -- Primary reason code prefix (the part before ":") for fast
    -- aggregation queries — e.g. 'per_event_cap_exceeded',
    -- 'daily_loss_kill_switch', 'persistent_retry_suppressed', etc.
    primary_code TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_risk_blocks_ts ON risk_blocks(ts);
CREATE INDEX IF NOT EXISTS idx_risk_blocks_module_ts ON risk_blocks(module_id, ts);
CREATE INDEX IF NOT EXISTS idx_risk_blocks_code ON risk_blocks(primary_code);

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
-- Audit H5: prevent duplicate inserts on backtest re-runs with the
-- same backtest_id. Determinism is a contract — two runs with the
-- same inputs should produce the same row count, not double it.
CREATE UNIQUE INDEX IF NOT EXISTS uq_backtest_fills_dedupe
    ON backtest_fills(backtest_id, market_ticker, ts, qty, fill_price);

-- Polymarket.US public-trade firehose. Distinct from `fills` (which
-- records OUR own fills, real or simulated). pm_trades captures the
-- public-trade WS stream so we can recalibrate Bürgi/Le priors against
-- .US data once ≥30 days accumulate. Per session-7 D7-8 (Polymarket
-- parity = read+ingest+cross-venue, not per-module ports).
CREATE TABLE IF NOT EXISTS pm_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    market_slug TEXT NOT NULL,
    outcome_id TEXT,
    price TEXT NOT NULL,
    size TEXT NOT NULL,
    taker_side TEXT,
    raw_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_pm_trades_ts ON pm_trades(ts);
CREATE INDEX IF NOT EXISTS idx_pm_trades_slug ON pm_trades(market_slug);
-- Audit P2-4: pm_trades had no UNIQUE constraint — WS reconnect /
-- replay would double-count. Bayesian recalibration on PM data would
-- over-weight reconnect periods. Dedup key = (ts, slug, price, size,
-- taker_side) which is the natural identifier of a public trade.
CREATE UNIQUE INDEX IF NOT EXISTS uq_pm_trades_dedupe
    ON pm_trades(ts, market_slug, price, size, taker_side);

CREATE TABLE IF NOT EXISTS lip_estimates (
    -- Session-19: shadow rebate accumulator. The bot estimates LIP
    -- rebate per quote-second using the formula
    --   E[rebate] = (your_size / total_qualifying_size) × (pool / period_sec)
    -- and accumulates it here to make paper-mode LIP earnings VISIBLE.
    -- Real Kalshi pays rebates as end-of-period batch settlements that
    -- never land in paper mode; this table closes that visibility gap.
    -- One row per (date, mode, market_ticker).
    date TEXT NOT NULL,           -- YYYY-MM-DD UTC
    mode TEXT NOT NULL,           -- 'paper' | 'live' | 'demo'
    market_ticker TEXT NOT NULL,
    estimated_rebate_usd TEXT NOT NULL,  -- Decimal as string
    n_quote_seconds INTEGER NOT NULL,    -- approx total seconds quoted
    last_updated_ts TEXT NOT NULL,
    PRIMARY KEY (date, mode, market_ticker)
);
CREATE INDEX IF NOT EXISTS idx_lip_est_date ON lip_estimates(date);

CREATE TABLE IF NOT EXISTS daily_pnl_kill_switch (
    -- Audit P0-21 / P1-11: persists today's daily-loss kill switch
    -- accumulator across runner restarts. Pre-fix _daily_pnl_usd was
    -- in-memory only — a mid-day supervisor restart reset to 0 and
    -- another full 5%-of-bankroll budget could slip through before
    -- trip. Bucket key is PT-local date (operator-aligned), not UTC,
    -- so the day boundary doesn't shift mid-trading-session.
    date TEXT NOT NULL,            -- YYYY-MM-DD America/Los_Angeles
    venue TEXT NOT NULL DEFAULT 'kalshi',  -- audit-56c: per-venue kill switch
    mode TEXT NOT NULL,            -- 'paper' | 'live' | 'demo'
    total_usd TEXT NOT NULL,       -- Decimal as string; signed (loss is negative)
    updated_ts TEXT NOT NULL,      -- ISO UTC of last write
    PRIMARY KEY (date, venue, mode)
);

CREATE TABLE IF NOT EXISTS weather_forecasts (
    -- Audit-50.2: weather_ensemble strategy emission log. Captures the
    -- ensemble posterior + market mid + edge at the moment of each
    -- Signal emission. Drives the dashboard /weather tab's calibration
    -- panel + forward-test progress + per-station diagnostics.
    -- One row per emission (NOT per fill — that's the fills table).
    ts TEXT NOT NULL,               -- ISO UTC emission timestamp
    mode TEXT NOT NULL,             -- 'paper' | 'live' | 'demo'
    market_ticker TEXT NOT NULL,
    station TEXT NOT NULL,          -- e.g. 'KNYC'
    variable TEXT NOT NULL,         -- 'high_f' | 'low_f' | 'rain_in' | ...
    valid_date TEXT NOT NULL,       -- YYYY-MM-DD market settlement date
    strike_kind TEXT NOT NULL,      -- 'gt' | 'lt' | 'between'
    strike_low REAL NOT NULL,
    strike_high REAL,               -- NULL for non-band markets
    posterior REAL NOT NULL,        -- ensemble P(strike condition)
    market_mid REAL NOT NULL,       -- yes_mid at emit time
    edge REAL NOT NULL,             -- posterior - market_mid
    edge_floor REAL NOT NULL,       -- TTR-scaled floor applied
    ensemble_mean REAL NOT NULL,    -- bias-corrected ensemble mean
    ensemble_stdev REAL NOT NULL,
    ensemble_n_members INTEGER NOT NULL,
    bias_correction REAL NOT NULL,  -- per-station value applied
    providers TEXT NOT NULL,        -- comma-joined, e.g. 'gefs,ecmwf'
    ttr_days REAL NOT NULL,
    side TEXT NOT NULL,             -- 'yes' | 'no'
    quote_price REAL NOT NULL,
    desired_size INTEGER,           -- the strategy's Kelly-derived size
    confidence REAL NOT NULL,       -- includes Le adjustment
    le_adjustment REAL NOT NULL,
    forecast_age_hours REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_weather_fc_ticker ON weather_forecasts(market_ticker);
CREATE INDEX IF NOT EXISTS idx_weather_fc_ts ON weather_forecasts(ts);
CREATE INDEX IF NOT EXISTS idx_weather_fc_mode_ts ON weather_forecasts(mode, ts);
"""

# Source precedence for market_resolutions upsert. Higher number = more
# authoritative; an upsert with a lower-precedence source is dropped.
RESOLUTION_SOURCE_PRECEDENCE = {
    "rest_settlements": 30,    # /portfolio/settlements — Kalshi canonical
    "ws_lifecycle": 20,        # market_lifecycle_v2 WS — real-time
    # Session-19: paper-mode synthetic ingest. Reads market.result
    # from /v2/markets/{ticker} for finalized markets where the bot
    # has open paper positions but never had real fills (so
    # /portfolio/settlements has nothing). Lower precedence than
    # real settlement endpoints — if a real settlement later lands,
    # it overwrites the synthetic.
    "paper_market_finalized": 15,
    "backtest": 10,            # backtest writebacks — least authoritative
    # Audit-22c I2: paper-mode auto-close for stuck expired positions.
    # Lowest precedence — gets overwritten by ANY real source. Used
    # only as a defense against the dashboard accumulating dead rows
    # when Kalshi takes a long time to publish settlement.
    "paper_autoclose": 5,
    # Test-only source for unit tests that need to seed resolution
    # rows without going through the real ingest paths. Bottom of
    # the precedence ladder so it can never override real data.
    "test": 1,
    # Audit P3-8: gaps (10/15/20/30) leave room for future sources to
    # slot in (e.g., a 25-precedence "manual_correction" if Kalshi
    # disputes a settlement and the operator hand-records it).
}


# ---- Connection management ------------------------------------------------


_lock = Lock()
# Audit-35 (2026-05-23): per-thread connection pool. Previously `_conn`
# was a single process-wide singleton with `check_same_thread=False`.
# That worked when only the main asyncio event loop touched the DB,
# but the supervisor + runner together fire 22 `loop.run_in_executor`
# calls per cycle (snapshot, backup, prune, materialize, settlement
# ingest, etc.) — every one of those runs on a ThreadPoolExecutor
# worker. Concurrent .cursor() / .execute() on the shared connection
# can race even though sqlite3 serializes statements: a long-running
# cursor whose result set is mid-iteration can be interrupted by
# another thread's execute, producing "Cursor needed to be reset"
# errors on Python 3.12 or silent statement loss. This is the most
# plausible explanation for the audit-31 silent supervisor deaths
# that had no Python traceback (a C-level sqlite3 corruption can
# crash the process without surfacing via Python's exception path).
#
# Fix: thread-local connections. `get_conn()` returns the connection
# bound to the current thread; new threads get a fresh connection to
# the same DB file. WAL mode (set on every connection) lets multiple
# connections read concurrently and serializes writes via SQLite's
# own busy_timeout. `_conn` global is kept for `close_conn()`
# backwards compat and for tests that monkey-patch it.
_conn: Optional[sqlite3.Connection] = None
_tls = _threading_local()


def _ensure_db_dir() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def _new_connection() -> sqlite3.Connection:
    """Open a fresh sqlite3 connection with the standard pragmas.
    Used by both the legacy shared-singleton path and the per-thread
    pool. Idempotent — calling on an already-initialized DB file just
    re-opens it without re-running the schema (CREATE TABLE IF NOT
    EXISTS is a no-op when the table exists)."""
    _ensure_db_dir()
    conn = sqlite3.connect(
        str(DB_PATH),
        isolation_level=None,  # autocommit
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    # Audit-21 P4 / Audit-22: under contention (dashboard read while
    # runner writes; supervisor settlement ingest; PM reconcile loop),
    # SQLite returns SQLITE_BUSY immediately without busy_timeout.
    # 10s leaves room for any reasonable contended write to clear;
    # a true deadlock still surfaces.
    conn.execute("PRAGMA busy_timeout=10000;")
    # Audit C4: SQLite defaults FK enforcement OFF. Without this
    # pragma, ON DELETE / ON UPDATE clauses are inert.
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA_SQL)
    _ensure_schema_columns(conn)
    return conn


def get_conn() -> sqlite3.Connection:
    """Per-thread connection (audit-35). Each thread gets its own
    sqlite3.Connection bound to the same DB file. WAL mode allows
    concurrent reads + serialized writes between threads/connections.

    Backwards-compat: the legacy `_conn` global is set to the main-
    thread connection so existing tests that monkey-patch
    `db._conn = None` (the conftest `_isolate_db` fixture, the
    `close_conn` helper, etc.) still work — those paths reset both
    `_conn` AND the thread-local for safe cleanup.
    """
    global _conn
    # Per-thread cached connection
    existing = getattr(_tls, "conn", None)
    if existing is not None:
        # Tests / explicit close paths may swap out `_conn` and expect
        # all subsequent get_conn() calls to use the new DB_PATH. We
        # detect this by checking if `_conn` was reset to None.
        if _conn is None:
            # Cleanup the stale thread-local + fall through to reopen.
            try:
                existing.close()
            except Exception:
                pass
            _tls.conn = None
            existing = None
        else:
            return existing
    with _lock:
        # Re-check after acquiring lock to avoid double-init.
        existing = getattr(_tls, "conn", None)
        if existing is not None and _conn is not None:
            return existing
        conn = _new_connection()
        _tls.conn = conn
        # Maintain `_conn` global as the FIRST-created connection (the
        # main thread's). Tests + close_conn use this as the singleton
        # reset signal.
        if _conn is None:
            _conn = conn
        return conn


def wal_checkpoint(*, mode: str = "TRUNCATE") -> None:
    """Force a WAL checkpoint to keep the WAL file from growing
    unbounded. Audit P0-30: WAL mode without periodic checkpoint
    let the WAL grow if the DB is constantly written; long sessions
    could grow it to GB. The dashboard's read transactions can pin
    WAL frames and prevent automatic checkpoints. Periodic explicit
    checkpoint solves both.

    mode='TRUNCATE' is what we want for the supervisor's hourly call —
    it shrinks the WAL file back to zero after the checkpoint. PASSIVE
    is safer mid-write but doesn't shrink the file.
    """
    try:
        conn = get_conn()
        conn.execute(f"PRAGMA wal_checkpoint({mode});")
    except Exception:
        # Best-effort — checkpoint failures shouldn't take the bot down.
        pass


def db_size_stats() -> dict[str, float]:
    """Return file/used/freelist sizes in MB.

    Audit-43: the supervisor's db_size_growing alert used to measure
    raw file size, which conflated live data with freelist pages
    (deleted-row pages SQLite holds onto without VACUUM). With
    auto_vacuum=0 the freelist accumulates indefinitely — observed
    112 MB file with only 26 MB used after 18d of normal ops. Alert
    now uses `used_mb`; `compact_db()` is run when freelist% gets
    high so file size eventually catches up.
    """
    try:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("PRAGMA page_size")
        page_size = int(cur.fetchone()[0])
        cur.execute("PRAGMA page_count")
        page_count = int(cur.fetchone()[0])
        cur.execute("PRAGMA freelist_count")
        freelist = int(cur.fetchone()[0])
        mb = lambda n: round(n * page_size / (1024 * 1024), 2)
        return {
            "file_mb": mb(page_count),
            "used_mb": mb(page_count - freelist),
            "freelist_mb": mb(freelist),
            "freelist_pct": (
                round(100.0 * freelist / page_count, 1)
                if page_count else 0.0
            ),
        }
    except Exception:
        return {
            "file_mb": 0.0, "used_mb": 0.0,
            "freelist_mb": 0.0, "freelist_pct": 0.0,
        }


def compact_db() -> dict[str, float]:
    """Run VACUUM to reclaim freelist pages to OS.

    Holds an EXCLUSIVE lock for the duration (typically a few seconds
    at our DB size). Only call from the supervisor's daily housekeeping
    block when no other process is mid-write. Returns before/after
    `db_size_stats()` for logging.
    """
    before = db_size_stats()
    try:
        conn = get_conn()
        conn.execute("VACUUM")
    except Exception:
        # Best-effort — VACUUM failure isn't actionable mid-trading.
        return {"before_mb": before.get("file_mb", 0.0), "after_mb": -1.0}
    after = db_size_stats()
    return {
        "before_mb": before.get("file_mb", 0.0),
        "after_mb": after.get("file_mb", 0.0),
        "reclaimed_mb": round(
            before.get("file_mb", 0.0) - after.get("file_mb", 0.0), 2
        ),
    }


def get_outstanding_order_tickers(*, venue: str = "kalshi") -> set[str]:
    """Tickers with at least one resting order on the venue.

    Audit-44: the watchlist refresh used to keep tickers subscribed
    only when they were FLB-eligible OR held a non-zero position.
    A ticker with a resting maker order but no fills yet (position
    qty=0) could get unsubscribed when the book moved out of band —
    leaving the order to sit on Kalshi until market settlement
    with no book updates flowing to trigger smart cancel-replace.

    Status values treated as "resting": only `'submitted'`. Other
    statuses (`'filled'`, `'cancelled'`, `'rejected*'`, `'expired'`)
    are terminal. Only live/demo orders count — paper orders never
    leave the simulator.
    """
    # Audit-73: a silent empty set on a transient DB error (WAL write-burst
    # contention) would let the watchlist unsubscribe a resting-order ticker —
    # the exact zombie-order class audit-44 closed. Retry once, then WARN.
    for attempt in (1, 2):
        try:
            conn = get_conn()
            rows = conn.execute(
                "SELECT DISTINCT market_ticker FROM orders "
                "WHERE status = 'submitted' "
                "  AND mode IN ('live','demo') "
                "  AND COALESCE(venue, 'kalshi') = ?",
                (venue,),
            ).fetchall()
            return {r["market_ticker"] for r in rows if r["market_ticker"]}
        except Exception:
            # Contract (pinned by test_outstanding_order_subscription):
            # never raise — the watchlist refresh must survive any DB
            # hiccup. The retry + WARNING is the audit-73 addition.
            if attempt == 2:
                import logging as _logging
                _logging.getLogger(__name__).warning(
                    "get_outstanding_order_tickers failed after retry; "
                    "returning empty set", exc_info=True)
    return set()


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
        # Per session-13 R1: venue column lets pm_reconcile filter
        # fills by venue without needing a separate per-venue table.
        # New rows write 'kalshi' / 'polymarket'; legacy rows are NULL
        # which pm_reconcile treats as 'kalshi' (the only venue when
        # those rows were written).
        ("fills", "venue", "TEXT"),
        # Audit-23 P0: cache the parent Market.event_ticker on every
        # fill so the per-event cap rollup keys correctly without
        # needing a string-split heuristic on market_ticker (which
        # fails for any Kalshi player-prop / scalar market deeper than
        # 2 dash-segments — entire MLB/NHL/NBA-prop universe). Legacy
        # rows are NULL; positions.list_positions() falls back to a
        # safe heuristic for those.
        ("fills", "event_ticker", "TEXT"),
        # Per session-14 S2: rename kalshi_value -> venue_value because
        # the reconciliation table is now multi-venue (Kalshi + PM).
        # We add the new column and backfill from the legacy one;
        # legacy `kalshi_value` is kept as a transition column so any
        # external query against it doesn't 404.
        ("reconciliation", "venue_value", "TEXT"),
        # Session-14 S1: orders table also needs venue for PM open-order
        # reconciliation (count orders the runner thinks are resting on
        # PM vs PM-reported `/v1/orders/open`).
        ("orders", "venue", "TEXT"),
        # Session-18: market_mids gains expires_ts so dashboard shows
        # real "time to resolve" for open positions.
        ("market_mids", "expires_ts", "TEXT"),
        # Audit-23.14.1: market_mids gains last_price. On illiquid
        # markets the bid/ask midpoint is meaningless (e.g.,
        # KXNHLFIRSTGOAL with bid $0.02 / ask $0.49 → mid $0.255,
        # but last trade $0.95). Kalshi UI's "Positions" mark uses
        # last_traded price; positions.py MTM now prefers it.
        ("market_mids", "last_price", "TEXT"),
        # Audit-23.16: market_resolutions gains closing_mid. The
        # Bürgi 2026 closing-line value (CLV) is the per-Bürgi
        # canonical execution-edge metric: fill_price vs the
        # consensus closing-line probability (the last good mid
        # before settlement). It's a far tighter edge measure than
        # realised P&L on small N — variance is bounded by the
        # mid-vs-truth gap rather than by p(1-p) settlement noise.
        # Captured at settlement-upsert time from the latest
        # market_mids row for the ticker; staleness is bounded by
        # the WS broadcast cadence (real-time on liquid markets).
        ("market_resolutions", "closing_mid", "TEXT"),
        # Audit-23.18: fills.trade_id captures Kalshi WS user_fills'
        # canonical per-execution identifier (per
        # research/kalshi_docs/websockets/user_fills.md the trade_id
        # field is REQUIRED and unique per matched fill). Used as the
        # primary dedupe key on the new uq_fills_trade_id index — the
        # legacy uq_fills_dedupe(mode,ticker,cli,ts,qty,fill_price) was
        # ts-sensitive, so a WS retransmission 37s later inserted a
        # second row for the same actual execution. The KXAPRPOTUS
        # manflatten 2026-05-13 incident (608/609 duplicate at +37s
        # offset) traced to this. Also fed by the REST /portfolio/fills
        # backfill path so a missed WS event still dedupes correctly
        # against a later REST pull. Legacy rows are NULL.
        ("fills", "trade_id", "TEXT"),
    ]
    import logging as _logging
    _migration_logger = _logging.getLogger(__name__)
    for table, col, typ in additions:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError as exc:
            # Audit-22 C7: distinguish "column already exists" (silent
            # no-op, the expected idempotent path) from other failures
            # (locked DB, malformed table, permissions). Pre-fix all
            # OperationalErrors were swallowed, hiding genuine schema
            # drift behind silently broken migrations.
            msg = str(exc).lower()
            if "duplicate column" in msg or "already exists" in msg:
                continue
            if "no such table" in msg:
                # Schema script will have created the table fresh on a
                # clean install; this branch only fires if the table
                # add was reordered relative to the schema. Log so we
                # notice in dev.
                _migration_logger.warning(
                    "schema_migration_no_such_table",
                    extra={"table": table, "col": col},
                )
                continue
            # Anything else is a real problem the operator should know
            # about. Don't crash the runner — but emit a WARNING so
            # the supervisor's log scan picks it up.
            _migration_logger.warning(
                "schema_migration_failed",
                extra={"table": table, "col": col, "error": str(exc)},
            )
    # Backfill: copy any existing kalshi_value rows into venue_value the
    # first time the new column appears. Idempotent — if venue_value
    # has already been populated, the WHERE clause skips rows.
    try:
        conn.execute(
            "UPDATE reconciliation SET venue_value = kalshi_value "
            "  WHERE venue_value IS NULL AND kalshi_value IS NOT NULL"
        )
    except sqlite3.OperationalError:
        pass
    # Audit-56c: per-venue kill switch needs daily_pnl_kill_switch keyed
    # by (date, VENUE, mode). A plain ADD COLUMN can't change the PK, so
    # rebuild the (tiny) table when the venue column is absent. Existing
    # rows are tagged venue='kalshi' (the only venue that wrote them).
    # Idempotent: skipped once the column exists.
    try:
        cols = {r[1] for r in conn.execute(
            "PRAGMA table_info(daily_pnl_kill_switch)"
        ).fetchall()}
        if cols and "venue" not in cols:
            # Audit-56c follow-up: run the rebuild as a SINGLE atomic
            # transaction (BEGIN IMMEDIATE … COMMIT). The connection is
            # autocommit (isolation_level=None) and sqlite3.executescript
            # does NOT wrap its statements in one transaction, so a
            # force-kill (pmq stop uses taskkill /F /T) between DROP and
            # RENAME would strand today's accumulated kill-switch P&L in
            # the orphan _v2 table and leave the canonical table missing —
            # then the next startup's CREATE TABLE IF NOT EXISTS makes a
            # fresh EMPTY table and the migration self-skips, silently
            # resetting the daily-loss accumulator. SQLite DDL is
            # transactional, so wrapping makes the rebuild all-or-nothing;
            # a crash rolls back to the intact old table and the migration
            # retries on next start. Also defensively drop any leftover
            # _v2 from a prior interrupted (pre-fix) attempt.
            conn.execute("DROP TABLE IF EXISTS daily_pnl_kill_switch_v2")
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "CREATE TABLE daily_pnl_kill_switch_v2 ("
                    "  date TEXT NOT NULL, venue TEXT NOT NULL DEFAULT 'kalshi',"
                    "  mode TEXT NOT NULL, total_usd TEXT NOT NULL,"
                    "  updated_ts TEXT NOT NULL, PRIMARY KEY (date, venue, mode))"
                )
                conn.execute(
                    "INSERT INTO daily_pnl_kill_switch_v2 "
                    "  (date, venue, mode, total_usd, updated_ts) "
                    "  SELECT date, 'kalshi', mode, total_usd, updated_ts "
                    "    FROM daily_pnl_kill_switch"
                )
                conn.execute("DROP TABLE daily_pnl_kill_switch")
                conn.execute(
                    "ALTER TABLE daily_pnl_kill_switch_v2 "
                    "RENAME TO daily_pnl_kill_switch"
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            _migration_logger.info("daily_pnl_kill_switch_venue_migrated")
    except sqlite3.OperationalError as exc:
        _migration_logger.warning(
            "daily_pnl_kill_switch_venue_migration_failed",
            extra={"error": str(exc)},
        )
    # Audit-23.18: partial UNIQUE index on fills(venue, trade_id) where
    # trade_id is non-null. Kalshi WS user_fills + REST /portfolio/fills
    # both expose a unique per-execution trade_id (see
    # research/kalshi_docs/websockets/user_fills.md). Using trade_id as
    # the primary dedupe key closes the WS-retransmission case the old
    # uq_fills_dedupe missed (608/609 duplicate at +37s offset; same
    # kalshi_order_id, same qty, same fill_price, different ts).
    # Partial index = no constraint on legacy rows where trade_id IS
    # NULL (paper sim, backtest, pre-23.18 rows).
    try:
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_fills_trade_id "
            "ON fills(venue, trade_id) WHERE trade_id IS NOT NULL"
        )
    except sqlite3.OperationalError as exc:
        _migration_logger.warning(
            "schema_migration_failed",
            extra={"table": "fills", "index": "uq_fills_trade_id", "error": str(exc)},
        )


def close_conn() -> None:
    """Audit-35: closes the legacy `_conn` singleton AND clears the
    current thread's local connection. Other threads' connections are
    NOT closed — they'll be torn down when their thread exits or on
    process shutdown. This is intentional: the only caller that
    matters is the test conftest's `_isolate_db` fixture, which runs
    on the main thread before any executor work has fired."""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:
                pass
            _conn = None
        # Also drop the thread-local for the calling thread so the
        # next get_conn() reopens against the (possibly redirected)
        # DB_PATH.
        current = getattr(_tls, "conn", None)
        if current is not None:
            try:
                current.close()
            except Exception:
                pass
            _tls.conn = None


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
    event_ticker: Optional[str] = None,
    raw: Optional[dict] = None,
    trade_id: Optional[str] = None,
) -> bool:
    """Insert a fill row. Audit-23.18: `trade_id` is the Kalshi per-
    execution identifier (from WS user_fills.trade_id or REST
    /portfolio/fills.trade_id). When provided, the
    uq_fills_trade_id(venue, trade_id) partial index dedupes against
    WS retransmissions and any later REST backfill of the same fill.
    None for paper-sim and backtest fills (no venue trade).

    Returns True if a NEW row was inserted, False if the fill was a
    trade_id duplicate (already present). 2026-06-08: callers that mutate
    the in-memory risk books (RiskManager.record_fill) MUST gate that
    mutation on the True return — record_fill has no idempotency, so a
    duplicate WS user_fill retransmission would otherwise double-count the
    persistent daily-loss kill-switch accumulator (the DB row is deduped
    here, but the risk-book mutation upstream is not). Existing callers
    that ignore the return are unaffected."""
    venue = getattr(fill, "venue", "kalshi") or "kalshi"
    with cursor() as c:
        try:
            c.execute(
                """INSERT INTO fills
                (ts, mode, module_id, market_ticker, side, action, qty,
                 fill_price, fee, simulated, client_order_id, kalshi_order_id,
                 fee_type, fee_model_version, venue, event_ticker, raw_json, trade_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                    venue,
                    event_ticker,
                    json.dumps(raw or {}),
                    trade_id,
                ),
            )
        except sqlite3.IntegrityError as e:
            # Audit-54: ONLY swallow the trade_id uniqueness collision
            # (already inserted via JSONL backfill or duplicate WS
            # delivery — uq_fills_trade_id partial index). Any OTHER
            # integrity failure (NOT NULL / CHECK / a future constraint)
            # is a genuinely-dropped fill that would silently corrupt
            # position + P&L + daily-loss accounting — log it loudly and
            # re-raise so it can't vanish unnoticed.
            msg = str(e).lower()
            if "uq_fills_trade_id" in msg or "unique" in msg:
                return False
            from src.core.logging import get_logger as _gl
            _gl(__name__).error(
                "insert_fill_integrity_error",
                extra={
                    "ticker": fill.market_ticker,
                    "trade_id": trade_id,
                    "err": str(e),
                },
            )
            raise
    return True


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


def insert_weather_forecast(
    *,
    mode: str,
    market_ticker: str,
    station: str,
    variable: str,
    valid_date: str,
    strike_kind: str,
    strike_low: float,
    strike_high: float | None,
    posterior: float,
    market_mid: float,
    edge: float,
    edge_floor: float,
    ensemble_mean: float,
    ensemble_stdev: float,
    ensemble_n_members: int,
    bias_correction: float,
    providers: str,
    ttr_days: float,
    side: str,
    quote_price: float,
    desired_size: int | None,
    confidence: float,
    le_adjustment: float,
    forecast_age_hours: float,
) -> None:
    """Audit-50.2: persist a weather_ensemble emission for dashboard
    + calibration tracking. One row per emit (not per fill).

    The dashboard /weather tab joins this against the fills table to
    show forward-test progress, calibration, and per-station drift.
    Pruned by ``prune_old_weather_forecasts``; default 30-day window.
    """
    with cursor() as c:
        c.execute(
            """INSERT INTO weather_forecasts (
                ts, mode, market_ticker, station, variable, valid_date,
                strike_kind, strike_low, strike_high,
                posterior, market_mid, edge, edge_floor,
                ensemble_mean, ensemble_stdev, ensemble_n_members,
                bias_correction, providers, ttr_days, side, quote_price,
                desired_size, confidence, le_adjustment, forecast_age_hours
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(), mode, market_ticker, station, variable, valid_date,
                strike_kind, strike_low, strike_high,
                posterior, market_mid, edge, edge_floor,
                ensemble_mean, ensemble_stdev, ensemble_n_members,
                bias_correction, providers, ttr_days, side, quote_price,
                desired_size, confidence, le_adjustment, forecast_age_hours,
            ),
        )


def prune_old_weather_forecasts(*, retention_days: int = 30) -> int:
    """Delete weather_forecasts rows older than retention_days. Same
    retention posture as signals. Best-effort."""
    from datetime import datetime, timedelta, timezone
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=retention_days)
    ).isoformat()
    try:
        with cursor() as c:
            c.execute(
                "DELETE FROM weather_forecasts WHERE ts < ?", (cutoff,),
            )
            return c.rowcount
    except Exception:
        return 0


def prune_old_signals(*, retention_days: int = 30) -> int:
    """Delete signals rows older than retention_days.

    Audit-21 P3 / perf P0-4: signals grow ~100k rows/day; without
    pruning the table holds 3M rows and ~500MB after 30 days. The
    only consumers of historical signals are the dashboard's /trace
    page (operator forensics) and the per-module diagnostic panels —
    both of which only need recent data. 30-day retention preserves
    enough for weekly-review cadence without runaway growth.

    Returns count deleted. Best-effort.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute("DELETE FROM signals WHERE ts < ?", (cutoff,))
            return c.rowcount or 0
    except Exception:
        return 0


def prune_stale_paper_orders(*, retention_minutes: int = 1440) -> int:
    """Audit-22c I5: aggressively prune paper-mode orders past the
    order TTL window. Paper-mode 'submitted' orders that are >24h
    old never went anywhere — the paper sim either filled them within
    the TTL (in which case status becomes 'filled') or the runner
    moved on to the next quote refresh (which now flips them to
    'cancelled' per audit-23 P1).

    Distinct from `prune_old_orders` which only touches NON-submitted
    rows and uses a 30-day cutoff. This catches truly-orphaned
    'submitted' rows (e.g., from a runner crash mid-quote) without
    nuking the recent post history the dashboard's "Fills / Posts"
    column needs to display the operator's quote-refresh footprint.

    Audit-23 P1: bumped retention from 60min → 24h. Pre-fix, every
    paper order over 60 min old was deleted regardless of whether
    it had been status-flipped — but eviction at re-quote time
    didn't update the DB row. Result: even FILLED orders disappeared
    from the orders table within 60 min if their status flip
    raced with the prune. Now: re-quote eviction flips status to
    'cancelled' (preserved for 30 days by `prune_old_orders`) so
    the only orders this prune deletes are genuinely orphaned ones
    where the runner crashed before status flipped.

    LIVE/demo orders are NEVER pruned by this — those reflect real
    state on the venue and the cap rollup needs them. Paper-mode
    only.

    Returns count deleted.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(minutes=retention_minutes)).isoformat()
    try:
        with cursor() as c:
            # Audit-23.7: defense in depth — never prune an order row
            # that has a matching fill, even if the status flip was
            # missed. Stops "fills > posts" recurring if any new code
            # path forgets to call update_order_status().
            c.execute(
                "DELETE FROM orders "
                " WHERE ts < ? AND mode = 'paper' AND status = 'submitted' "
                "   AND NOT EXISTS ("
                "     SELECT 1 FROM fills "
                "      WHERE fills.client_order_id = orders.client_order_id"
                "   )",
                (cutoff,),
            )
            return c.rowcount or 0
    except Exception:
        return 0


def prune_old_heartbeats(*, retention_days: int = 30) -> int:
    """Audit-30 P14: heartbeats grow ~1440/day (every 60s). At ~1KB each,
    30 days = ~43 MB, and queries on this table degrade noticeably past
    that. Only consumers are the dashboard's recent-heartbeats view and
    /diagnose's WS-staleness check — both only need the last few minutes
    to hours. 30-day retention preserves enough for forensics.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute("DELETE FROM heartbeats WHERE ts < ?", (cutoff,))
            return c.rowcount or 0
    except Exception:
        return 0


def prune_old_market_mids(*, retention_days: int = 7) -> int:
    """Audit-30 P14: market_mids gets a row per market per persist cycle
    (~5s). With 3000+ markets in watchlist that's ~600 rows/min. After a
    few days the table is the dominant DB size. Dashboard analytics only
    look back at most a few days (CLV uses settlement-mids, not
    market_mids). 7-day retention is generous.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute("DELETE FROM market_mids WHERE ts < ?", (cutoff,))
            return c.rowcount or 0
    except Exception:
        return 0


def prune_old_alerts(*, retention_days: int = 90) -> int:
    """Audit-30 P14: alerts grow with severity-event volume (news kill,
    cap-reject streaks, runner crashes). 90-day retention keeps a full
    weekly-review backlog while preventing the dashboard's recent-alerts
    view from scanning years of rows.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute("DELETE FROM alerts WHERE ts < ?", (cutoff,))
            return c.rowcount or 0
    except Exception:
        return 0


def prune_orphan_resolutions() -> int:
    """Audit-22b H1: drop market_resolutions rows that have no matching
    fill or order in the DB. The audit-21 P3 lifecycle filter prevents
    NEW orphans from accumulating, but the legacy ones (~99% of the
    table on a long-running paper instance) are still on disk.

    Safe to run anytime — the only consumer of resolutions is the
    fills × resolutions JOIN for P&L / CLV, and a JOIN against an
    orphan resolution returns nothing useful anyway.

    Returns count deleted.
    """
    try:
        with cursor() as c:
            c.execute(
                # audit-79: keep resolutions referenced by a fill, an order, OR a
                # shadow_signals entry (symmetric with the settlements.py orphan
                # filter) so the shadow forward-test's settlements survive the
                # prune and CLV can be computed on never-traded observed markets.
                "DELETE FROM market_resolutions "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM fills f WHERE f.market_ticker = market_resolutions.market_ticker"
                ") AND NOT EXISTS ("
                "  SELECT 1 FROM orders o WHERE o.market_ticker = market_resolutions.market_ticker"
                ") AND NOT EXISTS ("
                "  SELECT 1 FROM shadow_signals s WHERE s.market_ticker = market_resolutions.market_ticker"
                ")"
            )
            return c.rowcount or 0
    except Exception:
        return 0


def prune_old_orders(*, retention_days: int = 30) -> int:
    """Delete orders rows older than retention_days where status is
    NOT 'submitted' (only filled/cancelled/expired/failed).

    Audit-21 P3 / perf P0-2: orders.status was never updated pre-fix.
    Now that update_order_status is wired, prune resolved orders.
    Keeps recent + still-pending rows for the cap rollup.
    """
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute(
                "DELETE FROM orders WHERE ts < ? AND status != 'submitted'",
                (cutoff,),
            )
            return c.rowcount or 0
    except Exception:
        return 0


def update_order_status(
    *, client_order_id: str, status: str,
    kalshi_order_id: Optional[str] = None,
) -> None:
    """Update an order's status from 'submitted' to 'filled' /
    'cancelled' / 'failed' / 'expired'.

    Audit-21 P3 / perf P0-2: pre-fix `orders.status` was set to
    'submitted' on insert and NEVER updated. After 3 days of paper
    running, all 200k+ orders had status='submitted', defeating the
    `_outstanding_order_notional` rollup's `WHERE status='submitted'
    AND ts >= ?` pruning — the table scan grew linearly with full
    history. Combined with the missing (status, ts) index, that's
    the 80ms-per-signal hot path.

    Idempotent. Caller should set status to:
      - 'filled' on user_fills WS recv or paper-sim fill
      - 'cancelled' on cancel ack
      - 'failed' on order-place exception
      - 'expired' if a periodic sweep finds it past TTL
    """
    if not client_order_id:
        return
    # 2026-06-08 (audit-69d): a swallowed OperationalError here used to
    # SILENTLY drop the kalshi_order_id write-back, leaving the order row
    # NULL while the order was live on the venue — invisible to the cap
    # rollup. RETRY the locked write (transient under WAL contention) and
    # LOG loudly if it ultimately fails, instead of `except: pass`. The
    # `_outstanding_order_notional` grace window is the safety net that
    # still counts the order's exposure in the meantime.
    import time as _time
    last_exc: Optional[Exception] = None
    for _attempt in range(3):
        try:
            with cursor() as c:
                if kalshi_order_id is not None:
                    c.execute(
                        "UPDATE orders SET status = ?, kalshi_order_id = COALESCE(kalshi_order_id, ?) "
                        " WHERE client_order_id = ?",
                        (status, kalshi_order_id, client_order_id),
                    )
                else:
                    c.execute(
                        "UPDATE orders SET status = ? WHERE client_order_id = ?",
                        (status, client_order_id),
                    )
            return
        except sqlite3.OperationalError as exc:
            last_exc = exc
            _time.sleep(0.05 * (_attempt + 1))
    from src.core.logging import get_logger as _gl
    _gl(__name__).error(
        "update_order_status_failed",
        extra={
            "client_order_id": client_order_id,
            "status": status,
            "kalshi_order_id": kalshi_order_id,
            "err": str(last_exc),
            "note": "order may be live on venue with NULL kalshi_order_id "
                    "until reconcile backfills; cap rollup grace-window covers it",
        },
    )


def mark_orders_cancelled_by_kalshi_id(order_ids: list[str]) -> int:
    """Mark local order rows 'cancelled' given their Kalshi order_ids.

    Audit-67-followup-3: the news killswitch cancels resting orders on Kalshi by
    order_id but previously did NOT mirror the local DB, so for up to 5 min
    (until reconcile swept) smart cancel-replace still saw those rows as
    'submitted' and issued redundant 404 cancels. Mirroring here keeps the local
    book honest immediately. Only flips rows still 'submitted' (never resurrects
    a 'filled' row). Returns the number of rows updated."""
    ids = [str(o) for o in (order_ids or []) if o]
    if not ids:
        return 0
    n = 0
    with cursor() as c:
        for oid in ids:
            try:
                c.execute(
                    "UPDATE orders SET status = 'cancelled' "
                    " WHERE kalshi_order_id = ? AND status = 'submitted'",
                    (oid,),
                )
                n += c.rowcount if c.rowcount and c.rowcount > 0 else 0
            except sqlite3.OperationalError:
                pass
    return n


def update_order_status_on_fill(
    *, client_order_id: str, kalshi_order_id: Optional[str] = None,
) -> str:
    """Mark an order 'filled' ONLY when its cumulative fills cover the ordered
    quantity; otherwise leave it 'submitted' so the resting remainder stays
    visible (audit-67-followup-3).

    Background: maker GTC orders can PARTIALLY fill — a taker lifts part of the
    resting size and the remainder keeps resting on Kalshi. The pre-fix fill
    handler flipped status wholesale to 'filled' on the FIRST fill leg, so the
    still-resting remainder vanished from every `status='submitted'` consumer:
    smart cancel-replace (would stack a new order on top instead of cancelling
    the remainder) and `_outstanding_order_notional` (stopped counting the
    remainder toward the per-event/module cap). By keeping the row 'submitted'
    until cumulative fills cover the order, those consumers automatically manage
    the remainder correctly — no new status string, no other call-site changes.
    The cap counts the FULL ordered qty while partially filled, which is
    conservative (over-counts the already-filled slice, never under-counts → never
    over-exposes) and self-corrects when the order completes or is cancelled.

    Returns the status it set ('filled' or 'submitted'). Falls back to 'filled'
    if the order row or its qty can't be read (so a fill is never silently lost
    from order accounting — matches the pre-fix conservative default).
    """
    if not client_order_id:
        return "filled"
    with cursor() as c:
        ordered = None
        filled = 0.0
        try:
            c.execute(
                "SELECT qty FROM orders WHERE client_order_id = ?",
                (client_order_id,),
            )
            row = c.fetchone()
            if row is not None and row["qty"] is not None:
                ordered = float(row["qty"])
            c.execute(
                "SELECT COALESCE(SUM(qty), 0) AS f FROM fills "
                " WHERE client_order_id = ?",
                (client_order_id,),
            )
            frow = c.fetchone()
            if frow is not None and frow["f"] is not None:
                filled = float(frow["f"])
        except sqlite3.OperationalError:
            ordered = None
        # Unknown ordered qty (missing row / race) → conservative 'filled'
        # so the order is never left dangling 'submitted' forever on a
        # bookkeeping gap. Tolerance covers fractional-contract rounding.
        if ordered is None or ordered <= 0:
            new_status = "filled"
        elif filled + 1e-6 >= ordered:
            new_status = "filled"
        else:
            new_status = "submitted"
        try:
            if kalshi_order_id is not None:
                c.execute(
                    "UPDATE orders SET status = ?, "
                    " kalshi_order_id = COALESCE(kalshi_order_id, ?) "
                    " WHERE client_order_id = ?",
                    (new_status, kalshi_order_id, client_order_id),
                )
            else:
                c.execute(
                    "UPDATE orders SET status = ? WHERE client_order_id = ?",
                    (new_status, client_order_id),
                )
        except sqlite3.OperationalError:
            pass
    return new_status


def insert_order(
    *, order: Order, mode: str, status: str = "submitted",
    kalshi_order_id: Optional[str] = None, module_id: Optional[str] = None,
    raw: Optional[dict] = None,
) -> None:
    venue = getattr(order, "venue", "kalshi") or "kalshi"
    with cursor() as c:
        try:
            c.execute(
                """INSERT INTO orders
                (ts, mode, module_id, market_ticker, side, action, qty,
                 limit_price, client_order_id, status, kalshi_order_id,
                 order_group_id, venue, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                    venue,
                    json.dumps(raw or {}),
                ),
            )
        except sqlite3.IntegrityError as e:
            # Audit-67-followup-4: swallow ONLY the idempotent re-insert of the
            # same order (client_order_id is a uuid4-based unique id, so the only
            # expected collision is uq_orders_client_id). Any OTHER integrity
            # failure (a future NOT-NULL/CHECK) would silently DROP a real order
            # — degrading the cap rollup + reconcile baseline — so log it loudly
            # and re-raise, mirroring insert_fill's handling.
            msg = str(e).lower()
            if "uq_orders_client_id" in msg or "unique" in msg:
                return
            from src.core.logging import get_logger as _gl
            _gl(__name__).error(
                "insert_order_integrity_error",
                extra={"ticker": order.market_ticker,
                       "client_order_id": order.client_order_id, "err": str(e)},
            )
            raise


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


def insert_pm_trade(
    *, ts: str, market_slug: str, outcome_id: Optional[str],
    price: str, size: str, taker_side: Optional[str],
    raw: dict,
) -> None:
    """Persist a Polymarket.US public-trade WS message.

    Per session-7 D7-8: distinct from `fills` (our own orders).
    This table captures the public firehose so the Bayesian
    calibrator can re-fit .US priors once ≥30 days accumulate."""
    with cursor() as c:
        # INSERT OR IGNORE so WS reconnect/replay doesn't double-count
        # against the (ts, slug, price, size, taker_side) UNIQUE index
        # added in P2 batch C. A real-life duplicate would also be
        # silently dropped here, but that's the correct behavior.
        c.execute(
            """INSERT OR IGNORE INTO pm_trades
            (ts, market_slug, outcome_id, price, size, taker_side, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (ts, market_slug, outcome_id, price, size, taker_side, json.dumps(raw)),
        )


def insert_alert(*, severity: str, code: str, message: str, payload: Optional[dict] = None) -> None:
    with cursor() as c:
        c.execute(
            "INSERT INTO alerts (ts, severity, code, message, payload_json) VALUES (?, ?, ?, ?, ?)",
            (_ts_now(), severity, code, message, json.dumps(payload or {})),
        )


def upsert_lip_estimate(
    *,
    mode: str,
    market_ticker: str,
    estimated_rebate_usd: Decimal,
    n_quote_seconds: int,
    date: Optional[str] = None,
) -> None:
    """Accumulate paper-mode shadow LIP rebate estimates.

    Session-19: gap-1 closure. The strategy's `_score` function
    estimates per-quote rebate via the LIP scoring formula but doesn't
    persist it. This makes paper-mode P&L PESSIMISTIC vs real-money
    operation (rebate income is never credited). This upsert
    accumulates the estimate per (date, mode, market) so the
    dashboard can show 'we WOULD have earned $X today.'

    Both ``estimated_rebate_usd`` and ``n_quote_seconds`` are ADDED
    to existing values for the day. The default `date` is today UTC.
    """
    if date is None:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with cursor() as c:
        c.execute(
            """INSERT INTO lip_estimates
               (date, mode, market_ticker, estimated_rebate_usd,
                n_quote_seconds, last_updated_ts)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(date, mode, market_ticker) DO UPDATE SET
                   estimated_rebate_usd = CAST(
                       (CAST(estimated_rebate_usd AS REAL)
                        + CAST(excluded.estimated_rebate_usd AS REAL))
                       AS TEXT),
                   n_quote_seconds = n_quote_seconds + excluded.n_quote_seconds,
                   last_updated_ts = excluded.last_updated_ts""",
            (
                date,
                mode,
                market_ticker,
                str(estimated_rebate_usd),
                int(n_quote_seconds),
                _ts_now(),
            ),
        )


def insert_reconciliation(
    *,
    source: str,
    bot_value: Any,
    drift: Any,
    note: str = "",
    venue_value: Any = None,
    kalshi_value: Any = None,
) -> None:
    """Insert a row into the multi-venue reconciliation table.

    The canonical kwarg is ``venue_value``. ``kalshi_value`` is a
    deprecated alias accepted for backwards compatibility — callers
    written before session-14 S2 used it. Internally we write the
    same value to both columns during the transition so external
    SQL against the legacy column doesn't break.
    """
    val = venue_value if venue_value is not None else kalshi_value
    with cursor() as c:
        c.execute(
            """INSERT INTO reconciliation
            (ts, source, kalshi_value, venue_value, bot_value, drift, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(),
                source,
                None if val is None else str(val),
                None if val is None else str(val),
                None if bot_value is None else str(bot_value),
                None if drift is None else str(drift),
                note,
            ),
        )


def insert_risk_block(
    *,
    mode: str,
    module_id: Optional[str],
    market_ticker: str,
    venue: str = "kalshi",
    side: Optional[str] = None,
    action: Optional[str] = None,
    qty: Optional[int] = None,
    limit_price: Optional[Decimal] = None,
    reasons: tuple[str, ...] = (),
    raw: Optional[dict] = None,
) -> None:
    """Persist a single risk-rejection event.

    Called from ExecutionLayer.place() when ``risk.evaluate()`` returns
    a non-empty reasons tuple. The funnel-diagnostic page reads this
    table to surface "why signals never became orders" without making
    operators dig through stderr logs.

    `primary_code` is parsed from the first reason — everything before
    the first ':' (the convention RiskManager.evaluate uses).
    """
    if not reasons:
        return  # nothing to record
    pipe_reasons = " | ".join(str(r) for r in reasons)
    primary = str(reasons[0]).split(":", 1)[0].strip() or "unknown"
    with cursor() as c:
        c.execute(
            """INSERT INTO risk_blocks
               (ts, mode, venue, module_id, market_ticker, side, action, qty,
                limit_price, reasons, primary_code, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _ts_now(),
                mode,
                venue or "kalshi",
                module_id,
                market_ticker,
                side,
                action,
                int(qty) if qty is not None else None,
                str(limit_price) if limit_price is not None else None,
                pipe_reasons,
                primary,
                json.dumps(raw or {}),
            ),
        )


def upsert_market_mid(
    *,
    market_ticker: str,
    venue: str = "kalshi",
    yes_bid: Optional[Decimal] = None,
    yes_ask: Optional[Decimal] = None,
    mid: Optional[Decimal] = None,
    expires_ts: Optional[str] = None,
    last_price: Optional[Decimal] = None,
    ts: Optional[str] = None,
    raw: Optional[dict] = None,
) -> None:
    """Upsert latest mid-price snapshot for a (venue, market) pair.

    Called by the runner's WS book handler every N seconds (or on
    every book update — best to throttle on the caller side). The
    dashboard reads this to compute MTM + time-to-resolve for open
    positions.

    Session-18: ``expires_ts`` is the ISO-8601 expected market
    expiration. Pulled from `Market.expiration_time` by the runner.
    Nullable so legacy callers (and markets with no scheduled expiry)
    don't break.

    Idempotent UPSERT keyed on (market_ticker, venue). Each call
    overwrites the prior row for that key — we keep the LATEST
    snapshot, not history.
    """
    now = _ts_now()
    ts_value = ts or now
    with cursor() as c:
        _upsert_market_mid_row(
            c, market_ticker=market_ticker, venue=venue,
            yes_bid=yes_bid, yes_ask=yes_ask, mid=mid, expires_ts=expires_ts,
            last_price=last_price, ts_value=ts_value, now=now, raw=raw,
        )


def _upsert_market_mid_row(
    c, *, market_ticker, venue, yes_bid, yes_ask, mid, expires_ts,
    last_price, ts_value, now, raw,
) -> None:
    """Execute ONE market_mids upsert (+ throttled price_history append) on the
    given cursor. Shared by `upsert_market_mid` (single, own transaction) and
    `upsert_market_mids_batch` (many rows, one transaction). Extracted in
    audit-67-followup-4 so the batch path reuses the exact same SQL."""
    c.execute(
        """INSERT INTO market_mids
           (market_ticker, venue, yes_bid, yes_ask, mid, expires_ts,
            last_price, ts, ingested_ts, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(market_ticker, venue) DO UPDATE SET
               yes_bid = excluded.yes_bid,
               yes_ask = excluded.yes_ask,
               mid = excluded.mid,
               expires_ts = excluded.expires_ts,
               -- Preserve last_price across updates that don't carry
               -- a fresh trade tick (book updates fire more often
               -- than trade prints).
               last_price = COALESCE(excluded.last_price, last_price),
               ts = excluded.ts,
               ingested_ts = excluded.ingested_ts,
               raw_json = excluded.raw_json""",
        (
            market_ticker,
            venue,
            None if yes_bid is None else str(yes_bid),
            None if yes_ask is None else str(yes_ask),
            None if mid is None else str(mid),
            expires_ts,
            None if last_price is None else str(last_price),
            ts_value,
            now,
            json.dumps(raw or {}),
        ),
    )
    # audit-66e: ALSO append to the append-only price_history (same
    # transaction). market_mids keeps only the latest snapshot; this
    # accumulates the PRICE PATH so price-dynamics edges (momentum,
    # reversal, mean-reversion, pairs/correlation, volatility) become
    # testable. Best-effort: a failure here must never break the MTM
    # upsert above, so it's swallowed (research data, not money path).
    #
    # audit-66g THROTTLE: upsert_market_mid is called ~every 5s/market
    # (MTM refresh), which appended ~494k rows/h and bloated the DB
    # 46MB -> 782MB in 6h. Minutes-hours price-dynamics research does
    # NOT need 5s granularity — throttle to one row per market per
    # _PRICE_HISTORY_MIN_INTERVAL_S via an in-memory last-append cache
    # (resets on restart; ~universe-size dict; no per-call DB query).
    try:
        _ph_key = (market_ticker, venue)
        _ph_now = time.monotonic()
        if (
            _ph_now - _price_hist_last_append.get(_ph_key, 0.0)
            >= _PRICE_HISTORY_MIN_INTERVAL_S
        ):
            c.execute(
                """INSERT INTO price_history
                   (ts, venue, market_ticker, yes_bid, yes_ask, mid, last_price)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    ts_value,
                    venue,
                    market_ticker,
                    None if yes_bid is None else str(yes_bid),
                    None if yes_ask is None else str(yes_ask),
                    None if mid is None else str(mid),
                    None if last_price is None else str(last_price),
                ),
            )
            _price_hist_last_append[_ph_key] = _ph_now
        # Audit-66j (audit follow-up #22): bound the in-memory throttle
        # cache for a long-running (VPS) process — the subscribed universe
        # rotates over days, so distinct (ticker,venue) keys accumulate.
        # Evict stale entries (older than the interval, so re-adding them
        # writes a fresh row anyway) only when the dict grows large; O(n)
        # but rare, no behaviour change to the throttle itself.
        if len(_price_hist_last_append) > 5000:
            _stale = [
                k for k, v in _price_hist_last_append.items()
                if _ph_now - v >= _PRICE_HISTORY_MIN_INTERVAL_S
            ]
            for k in _stale:
                del _price_hist_last_append[k]
    except Exception:
        pass


def upsert_market_mids_batch(rows: list) -> int:
    """Batch-upsert many market mids in ONE transaction (audit-67-followup-4).

    The runner's mids-persist cycle previously called `upsert_market_mid` once
    per market — each an autocommit write — for the WHOLE subscribed universe
    (~100s of markets) every 5s, SYNCHRONOUSLY ON THE ASYNCIO EVENT LOOP. That
    blocked the loop (and thus the websockets keepalive ping/pong) long enough to
    drop the connection with `1011 keepalive ping timeout`, and hammered the WAL
    with N fsyncs/cycle. The runner now (a) offloads this to a thread executor
    and (b) calls THIS batch fn so N markets cost ~1 fsync (single BEGIN/COMMIT)
    instead of N.

    Each row is a dict of `upsert_market_mid` kwargs (market_ticker required).
    Per-row errors are isolated (one bad market never drops the batch); a fatal
    error rolls back. Returns the number of rows written."""
    if not rows:
        return 0
    now = _ts_now()
    n = 0
    with cursor() as c:
        c.execute("BEGIN")
        try:
            for r in rows:
                try:
                    _upsert_market_mid_row(
                        c,
                        market_ticker=r["market_ticker"],
                        venue=r.get("venue", "kalshi") or "kalshi",
                        yes_bid=r.get("yes_bid"),
                        yes_ask=r.get("yes_ask"),
                        mid=r.get("mid"),
                        expires_ts=r.get("expires_ts"),
                        last_price=r.get("last_price"),
                        ts_value=r.get("ts") or now,
                        now=now,
                        raw=r.get("raw"),
                    )
                    n += 1
                except Exception:
                    # Isolate a single bad row; keep the batch going. A failed
                    # statement under autocommit+explicit-BEGIN does NOT abort
                    # the open transaction, so the COMMIT below still persists
                    # the good rows.
                    pass
            c.execute("COMMIT")
        except Exception:
            try:
                c.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return n


# audit-66g: price_history write throttle. upsert_market_mid fires ~every 5s
# per market (MTM refresh); minutes-hours research needs only ~5-min snapshots.
# One row per (ticker,venue) per interval, gated by an in-memory last-append
# cache (resets each process; bounded by the subscribed-universe size).
_PRICE_HISTORY_MIN_INTERVAL_S = 300.0
_price_hist_last_append: dict[tuple[str, str], float] = {}


def prune_old_price_history(*, retention_days: int = 5) -> int:
    """audit-66e: prune append-only price_history beyond the retention
    window (it grows ~one row/market/persist-cycle — the largest table, the
    universe-sweep firehose). audit-68: default 7→5d (the supervisor passes 5
    explicitly); 5 days still spans the patient minutes-hours-days price-
    dynamics horizon the research consumes. Returns rows deleted."""
    from datetime import timedelta as _td
    cutoff = (datetime.now(timezone.utc) - _td(days=retention_days)).isoformat()
    try:
        with cursor() as c:
            c.execute("DELETE FROM price_history WHERE ts < ?", (cutoff,))
            return c.rowcount or 0
    except Exception:
        return 0


def load_price_path(
    *, market_ticker: str, venue: str = "kalshi",
) -> "list[tuple[str, Optional[float], Optional[float], Optional[float]]]":
    """audit-66e research helper: return the (ts, mid, yes_bid, yes_ask)
    price path for a market, oldest-first. Empty until price_history
    accumulates. Used by src/research/price_dynamics.py."""
    out: list = []
    with cursor() as c:
        c.execute(
            "SELECT ts, mid, yes_bid, yes_ask FROM price_history "
            " WHERE market_ticker = ? AND venue = ? ORDER BY ts ASC",
            (market_ticker, venue),
        )
        for row in c.fetchall():
            def _f(v):
                try:
                    return float(v) if v is not None else None
                except (TypeError, ValueError):
                    return None
            out.append((row["ts"], _f(row["mid"]), _f(row["yes_bid"]), _f(row["yes_ask"])))
    return out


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
    # Audit-23.16: capture the closing-line mid for CLV computation.
    # Pull the most-recent market_mids row for this ticker at or
    # before settlement. WS continues to broadcast post-settlement
    # state but we want the LAST live-market mid. Best-effort: if no
    # mid history exists (market settled before the bot ever scanned
    # it), closing_mid stays NULL and the CLV-vs-closing-line metric
    # falls back to settlement-based CLV.
    closing_mid_str: Optional[str] = None
    with cursor() as c:
        try:
            c.execute(
                "SELECT mid FROM market_mids "
                " WHERE market_ticker = ? AND mid IS NOT NULL "
                " ORDER BY ts DESC LIMIT 1",
                (market_ticker,),
            )
            row = c.fetchone()
            if row and row["mid"] is not None:
                closing_mid_str = str(row["mid"])
        except Exception:
            closing_mid_str = None
    with cursor() as c:
        c.execute(
            "SELECT source, market_result, settlement_value_cents "
            "  FROM market_resolutions WHERE market_ticker = ?",
            (market_ticker,),
        )
        existing = c.fetchone()
        if existing is not None:
            cur_prec = RESOLUTION_SOURCE_PRECEDENCE.get(existing["source"], 0)
            if cur_prec >= new_prec:
                # Audit P2-5: pre-fix a REST update with a CHANGED
                # settlement_value (Kalshi has corrected disputed
                # markets) was silently dropped because cur_prec ==
                # new_prec — the higher-precedence existing row 'won'.
                # Now: log when same-source comes in with a different
                # value so the operator can investigate. We still drop
                # the row because the existing record is canonical
                # until evidence to the contrary; logging surfaces the
                # divergence for manual review.
                # Audit-46 (2026-05-25): treat None cents as "no
                # information" rather than a contradicting value. The
                # Kalshi WS market_lifecycle channel emits multiple
                # `determined` events for the same ticker — the first
                # carries settlement_value, the next omits it (cents
                # parses to None). Comparing 0 vs None as inequality
                # produced 17/20MB false-positive warnings in the
                # supervisor log over a single day, drowning genuine
                # Kalshi corrections in noise. Real corrections always
                # arrive WITH a value; if incoming/existing is None we
                # have no second observation to compare against.
                cents_disagree = (
                    existing["settlement_value_cents"] is not None
                    and settlement_value_cents is not None
                    and existing["settlement_value_cents"] != settlement_value_cents
                )
                result_disagree = (
                    str(existing["market_result"]) != str(market_result)
                )
                if existing["source"] == source and (
                    result_disagree or cents_disagree
                ):
                    import logging as _logging
                    _logging.getLogger(__name__).warning(
                        "market_resolution_value_changed_same_source",
                        extra={
                            "market_ticker": market_ticker,
                            "source": source,
                            "existing_result": existing["market_result"],
                            "existing_cents": existing["settlement_value_cents"],
                            "incoming_result": market_result,
                            "incoming_cents": settlement_value_cents,
                        },
                    )
                return False
            c.execute(
                """UPDATE market_resolutions SET
                       event_ticker=?, market_result=?, settlement_value_cents=?,
                       settled_ts=?, determined_ts=COALESCE(?, determined_ts),
                       source=?, ingested_ts=?, raw_json=?,
                       closing_mid=COALESCE(closing_mid, ?)
                     WHERE market_ticker=?""",
                (
                    event_ticker, market_result, settlement_value_cents,
                    settled_ts, determined_ts, source, _ts_now(),
                    json.dumps(raw or {}), closing_mid_str, market_ticker,
                ),
            )
        else:
            c.execute(
                """INSERT INTO market_resolutions
                   (market_ticker, event_ticker, market_result,
                    settlement_value_cents, settled_ts, determined_ts,
                    source, ingested_ts, raw_json, closing_mid)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    market_ticker, event_ticker, market_result,
                    settlement_value_cents, settled_ts, determined_ts,
                    source, _ts_now(), json.dumps(raw or {}),
                    closing_mid_str,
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
    """Insert one backtest fill. Audit H5: re-running the same
    backtest_id is now idempotent via INSERT OR IGNORE against the
    uq_backtest_fills_dedupe unique index — two runs produce the same
    row count instead of doubling P&L."""
    with cursor() as c:
        c.execute(
            """INSERT OR IGNORE INTO backtest_fills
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
    n_signals: Optional[int], hit_rate: Optional[float] = None,
    realized_sharpe_30d: Optional[float] = None,
) -> None:
    # Audit-36: n_signals is Optional. Pass None when the caller has no
    # signal data for this (day, module) — e.g. db_rollup running with
    # since_days=30 while signals are 7-day-retained per audit-33; days
    # 8-30 have no signal data and pre-fix were silently overwritten
    # with 0 on every materialize pass, breaking /analyze + weekly-report
    # historical signal counts. Now: COALESCE preserves the existing
    # value when None is passed.
    with cursor() as c:
        c.execute(
            """INSERT INTO daily_pnl
            (date, module_id, realized_pnl_dollars, n_fills, n_signals, hit_rate, realized_sharpe_30d)
            VALUES (?, ?, ?, ?, COALESCE(?, 0), ?, ?)
            ON CONFLICT(date, module_id) DO UPDATE SET
                realized_pnl_dollars = excluded.realized_pnl_dollars,
                n_fills = excluded.n_fills,
                n_signals = COALESCE(?, n_signals),
                hit_rate = excluded.hit_rate,
                realized_sharpe_30d = excluded.realized_sharpe_30d
            """,
            (
                day, module_id, realized_pnl, n_fills, n_signals,
                hit_rate, realized_sharpe_30d, n_signals,
            ),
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


def latest_live_balance_usd(
    *, venue: Optional[str] = None,
) -> Optional[Decimal]:
    """Latest account balance from heartbeats.

    Audit-10.5.1: live bankroll comes from venue APIs, not env config.
    The runner writes both the combined `balance_cents` column and the
    per-venue `kalshi_balance_usd` / `polymarket_balance_usd` keys in
    `raw_json` every minute.

    Audit-24 P6: ``venue`` parameter to pull venue-specific balance.
    Pre-fix this returned the COMBINED Kalshi+PM sum unconditionally —
    so a Kalshi-only sizing path (per-event cap, FLB Kelly) added the
    full PM fiat balance to its bankroll denominator, inflating caps
    by the PM amount. With PM=$70 and Kalshi=$492, the bot sized
    Kalshi orders against a $562 phantom bankroll, +14% over real.
    Callers should now pass ``venue="kalshi"`` for Kalshi-only sizing
    and ``venue="polymarket"`` for PM-only. ``venue=None`` returns the
    combined value for back-compat (dashboard portfolio total).
    """
    try:
        with cursor() as c:
            c.execute(
                "SELECT balance_cents, raw_json FROM heartbeats "
                "WHERE balance_cents IS NOT NULL "
                "ORDER BY id DESC LIMIT 1"
            )
            row = c.fetchone()
    except Exception:
        return None
    if row is None or row["balance_cents"] is None:
        return None
    if venue is None:
        return Decimal(int(row["balance_cents"])) / Decimal(100)
    # Per-venue: pull from raw_json. Field names match runner.py heartbeat
    # writer (kalshi_balance_usd / polymarket_balance_usd).
    try:
        import json as _json
        raw = _json.loads(row["raw_json"] or "{}")
    except Exception:
        raw = {}
    key = (
        "kalshi_balance_usd" if venue == "kalshi"
        else "polymarket_balance_usd" if venue == "polymarket"
        else None
    )
    if key is None:
        return None
    v = raw.get(key)
    primary: Optional[Decimal] = None
    if v is not None:
        try:
            primary = Decimal(str(v))
        except Exception:
            primary = None
        # Audit-72: a negative primary value is garbage, not a balance —
        # treat it as missing (fall to the lookback) rather than letting
        # it poison the cap basis downstream. 0 IS a genuine balance.
        if primary is not None and primary < 0:
            primary = None
    if primary is not None:
        return primary
    # Audit-24 P6: fallback — older heartbeats wrote balance_cents
    # without raw_json keys (and post-audit-72, garbage values land
    # here too). For Kalshi-only callers, look back through recent
    # heartbeats to find one with a usable venue value. Bounded scan
    # (10 rows) so we don't degrade on pathological cases.
    try:
        with cursor() as c:
            c.execute(
                "SELECT raw_json FROM heartbeats "
                "WHERE balance_cents IS NOT NULL "
                "ORDER BY id DESC LIMIT 10"
            )
            for r in c.fetchall():
                try:
                    raw_b = _json.loads(r["raw_json"] or "{}")
                except Exception:
                    continue
                v_b = raw_b.get(key)
                if v_b is not None:
                    try:
                        d_b = Decimal(str(v_b))
                    except Exception:
                        continue
                    # Audit-72: skip negative garbage in lookback —
                    # a real balance is never < 0 (0 IS genuine).
                    if d_b < 0:
                        continue
                    return d_b
    except Exception:
        pass
    return None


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
    "update_order_status",
    "update_order_status_on_fill",
    "mark_orders_cancelled_by_kalshi_id",
    "prune_old_signals",
    "prune_old_orders",
    "insert_heartbeat",
    "insert_config_snapshot",
    "insert_alert",
    "insert_pm_trade",
    "insert_reconciliation",
    "upsert_daily_pnl",
    "upsert_lip_estimate",
    "upsert_market_resolution",
    "upsert_market_mid",
    "upsert_market_mids_batch",
    "prune_old_price_history",
    "load_price_path",
    "insert_risk_block",
    "latest_resolution_settled_ts",
    "insert_backtest_fill",
    "fills_since",
    "heartbeats_recent",
    "alerts_recent",
    "daily_pnl_rows",
]
