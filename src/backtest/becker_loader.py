"""Helpers to read the Becker prediction-market dataset.

Schema:
- markets: ticker, status, yes_bid, yes_ask, no_bid, no_ask (int cents),
  last_price (int cents), volume, result ('yes'|'no'|''), times.
- trades: trade_id, ticker, count, yes_price, no_price (int cents),
  taker_side ('yes'|'no'), created_time.

Source: research/datasets/becker/data/kalshi/
Citation: research/datasets/becker/README.md (Becker 2026,
"The Microstructure of Wealth Transfer in Prediction Markets").
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Optional

import pandas as pd
import pyarrow.dataset as pds
import pyarrow.parquet as pq

from src.core.config import BECKER_DATA_DIR

KALSHI_MARKETS_DIR = BECKER_DATA_DIR / "kalshi" / "markets"
KALSHI_TRADES_DIR = BECKER_DATA_DIR / "kalshi" / "trades"
PM_MARKETS_DIR = BECKER_DATA_DIR / "polymarket" / "markets"
PM_TRADES_DIR = BECKER_DATA_DIR / "polymarket" / "trades"


def list_markets_files() -> list[Path]:
    return sorted(KALSHI_MARKETS_DIR.glob("markets_*.parquet"))


def list_trades_files() -> list[Path]:
    return sorted(KALSHI_TRADES_DIR.glob("trades_*.parquet"))


_DEFAULT_MARKET_COLS = (
    "ticker",
    "event_ticker",
    "result",
    "status",
    "volume",
    "volume_24h",
    "close_time",
    "open_time",
)


def load_markets(
    *,
    only_settled: bool = True,
    columns: Optional[tuple[str, ...]] = _DEFAULT_MARKET_COLS,
    max_files: Optional[int] = None,
) -> pd.DataFrame:
    """Load the Kalshi markets table into a single DataFrame.

    Uses pyarrow.dataset to read the entire markets directory in one
    pass with column projection (~1s for the 7.7M-row Becker corpus).
    Drops duplicates by ticker, keeping the latest snapshot.

    `max_files` is honoured by truncating to the latest N files (used
    when memory is a concern; rarely needed since column-projected reads
    are small).
    """
    files = list_markets_files()
    if max_files is not None:
        files = files[-max_files:]
    cols = list(columns) if columns else None
    ds = pds.dataset([str(p) for p in files], format="parquet")
    tbl = ds.to_table(columns=cols)
    df = tbl.to_pandas()
    if only_settled:
        df = df[df["result"].isin(["yes", "no"])]
    df = df.drop_duplicates(subset=["ticker"], keep="last")
    return df.reset_index(drop=True)


_DEFAULT_TRADE_COLS = (
    "trade_id",
    "ticker",
    "count",
    "yes_price",
    "no_price",
    "taker_side",
    "created_time",
)


def iter_trades(
    *,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    columns: Optional[tuple[str, ...]] = _DEFAULT_TRADE_COLS,
    batch_size: int = 1_000_000,
) -> Iterator[pd.DataFrame]:
    """Yield trade DataFrames in batches via pyarrow.dataset.

    Uses dataset() across the whole trades directory with column
    projection AND an `after`/`before` predicate pushed into the parquet
    reader. On the Becker corpus this is 10–50x faster than the
    file-by-file approach when only recent data is needed.
    """
    import pyarrow.compute as pc
    cols = list(columns) if columns else None
    files = [str(p) for p in list_trades_files()]
    if not files:
        return
    ds = pds.dataset(files, format="parquet")
    expr = None
    if after is not None:
        ts = after if after.tzinfo else after.replace(tzinfo=timezone.utc)
        e = pc.field("created_time") >= pc.scalar(ts)
        expr = e if expr is None else (expr & e)
    if before is not None:
        ts = before if before.tzinfo else before.replace(tzinfo=timezone.utc)
        e = pc.field("created_time") <= pc.scalar(ts)
        expr = e if expr is None else (expr & e)
    scanner = ds.scanner(columns=cols, filter=expr, batch_size=batch_size)
    for batch in scanner.to_batches():
        df = batch.to_pandas()
        if not df.empty:
            yield df


# ---- Polymarket.com analogues (session 7 D7-8) ----------------------------
# These are .com data — Becker indexed Polymarket before .US existed. Use
# as a proxy for retail-flow patterns; recalibrate against live .US trade
# data (table `pm_trades`, populated by runner._on_pm_trade) once ≥30
# days accumulate.


def list_pm_markets_files() -> list[Path]:
    return sorted(PM_MARKETS_DIR.glob("markets_*.parquet"))


def list_pm_trades_files() -> list[Path]:
    return sorted(PM_TRADES_DIR.glob("trades_*.parquet"))


def load_pm_markets(
    *,
    columns: Optional[tuple[str, ...]] = None,
    max_files: Optional[int] = None,
) -> pd.DataFrame:
    """Load Becker's Polymarket markets table. Schema differs from
    Kalshi — fields aren't pre-projected (caller supplies columns)."""
    files = list_pm_markets_files()
    if max_files is not None:
        files = files[-max_files:]
    if not files:
        return pd.DataFrame()
    cols = list(columns) if columns else None
    ds = pds.dataset([str(p) for p in files], format="parquet")
    tbl = ds.to_table(columns=cols)
    return tbl.to_pandas()


def iter_pm_trades(
    *,
    after: Optional[datetime] = None,
    before: Optional[datetime] = None,
    columns: Optional[tuple[str, ...]] = None,
    batch_size: int = 1_000_000,
) -> Iterator[pd.DataFrame]:
    """Yield Becker Polymarket trade DataFrames. Same time-pushdown
    pattern as `iter_trades` (Kalshi)."""
    import pyarrow.compute as pc
    files = [str(p) for p in list_pm_trades_files()]
    if not files:
        return
    cols = list(columns) if columns else None
    ds = pds.dataset(files, format="parquet")
    expr = None
    # PM time field name varies across Becker chunks; the `created_time`
    # convention is consistent with Kalshi for the common batches but
    # callers should fall back to filtering in Python if no time pushdown
    # is possible on a given file set.
    if after is not None:
        ts = after if after.tzinfo else after.replace(tzinfo=timezone.utc)
        try:
            e = pc.field("created_time") >= pc.scalar(ts)
            expr = e if expr is None else (expr & e)
        except Exception:
            pass
    if before is not None:
        ts = before if before.tzinfo else before.replace(tzinfo=timezone.utc)
        try:
            e = pc.field("created_time") <= pc.scalar(ts)
            expr = e if expr is None else (expr & e)
        except Exception:
            pass
    scanner = ds.scanner(columns=cols, filter=expr, batch_size=batch_size)
    for batch in scanner.to_batches():
        df = batch.to_pandas()
        if not df.empty:
            yield df
