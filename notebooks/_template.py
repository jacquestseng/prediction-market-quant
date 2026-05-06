"""Helper used by the notebooks: open the DB and import everything that
the rest of the notebooks expect.

Usage in a notebook cell:
    %run _template.py
or
    from _template import conn, pd
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DB_PATH = PROJECT_ROOT / "db" / "kalshi_quant.sqlite"

import pandas as pd  # noqa: E402

conn = sqlite3.connect(str(DB_PATH))
conn.row_factory = sqlite3.Row


def q(sql: str, params=()):
    return pd.read_sql_query(sql, conn, params=params)


__all__ = ["conn", "DB_PATH", "PROJECT_ROOT", "pd", "q"]
