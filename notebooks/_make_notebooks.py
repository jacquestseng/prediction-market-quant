"""Generate the 6 notebook ipynb files from a Python template.

Run once after schema changes; commit the generated files."""
from __future__ import annotations

import json
import sys
from pathlib import Path

NB_DIR = Path(__file__).resolve().parent


def _cell(source: str, cell_type: str = "code") -> dict:
    return {
        "cell_type": cell_type,
        "metadata": {},
        "source": source.splitlines(keepends=True),
        **({"outputs": [], "execution_count": None} if cell_type == "code" else {}),
    }


def _nb(cells: list[dict]) -> dict:
    return {
        "cells": cells,
        "metadata": {
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def _save(name: str, nb: dict) -> None:
    (NB_DIR / name).write_text(json.dumps(nb, indent=2), encoding="utf-8")


# 00 — schema
_save("00_db_schema.ipynb", _nb([
    _cell("# DB schema reference\n\nQuery `sqlite_master` for the live schema.\n", "markdown"),
    _cell("from _template import conn, q\n\nq(\"SELECT type, name, sql FROM sqlite_master WHERE type IN ('table','index') ORDER BY name\")"),
    _cell("# Row counts per table\nq(\"\"\"SELECT 'fills' AS t, COUNT(*) AS n FROM fills\nUNION ALL SELECT 'signals', COUNT(*) FROM signals\nUNION ALL SELECT 'orders', COUNT(*) FROM orders\nUNION ALL SELECT 'heartbeats', COUNT(*) FROM heartbeats\nUNION ALL SELECT 'alerts', COUNT(*) FROM alerts\nUNION ALL SELECT 'daily_pnl', COUNT(*) FROM daily_pnl\"\"\")"),
]))

# 01 — pnl attribution
_save("01_pnl_attribution.ipynb", _nb([
    _cell("# P&L attribution\n\nP&L by module, market, time-of-day, day-of-week.\n", "markdown"),
    _cell("from _template import conn, q\nimport pandas as pd"),
    _cell("# By module\ndf = q(\"SELECT module_id, SUM(realized_pnl_dollars) AS pnl, SUM(n_fills) AS fills, AVG(hit_rate) AS avg_hit FROM daily_pnl GROUP BY module_id\")\ndf"),
    _cell("# By day-of-week\nq(\"\"\"SELECT strftime('%w', date) AS dow, SUM(realized_pnl_dollars) AS pnl, COUNT(*) AS n FROM daily_pnl GROUP BY dow\"\"\")"),
    _cell("# Cumulative P&L chart\nimport matplotlib.pyplot as plt\nser = q(\"SELECT date, SUM(realized_pnl_dollars) AS pnl FROM daily_pnl GROUP BY date ORDER BY date\")\nser['cum'] = ser['pnl'].cumsum()\nplt.figure(figsize=(8,3)); plt.plot(ser['date'], ser['cum'], marker='o'); plt.xticks(rotation=45); plt.title('Cumulative P&L'); plt.tight_layout(); plt.show()"),
]))

# 02 — lip reconciliation
_save("02_lip_reconciliation.ipynb", _nb([
    _cell("# LIP predicted vs realized\n\nDistribution of predicted-realized drift across markets.\n", "markdown"),
    _cell("from _template import conn, q"),
    _cell("q(\"SELECT * FROM lip_predicted_vs_realized ORDER BY ts DESC LIMIT 20\")"),
    _cell("# Aggregate drift\nq(\"\"\"SELECT period_id, SUM(predicted_score) AS predicted, SUM(realized_reward_dollars) AS realized, SUM(predicted_score) - SUM(realized_reward_dollars) AS drift FROM lip_predicted_vs_realized GROUP BY period_id ORDER BY period_id\"\"\")"),
]))

# 03 — adverse selection
_save("03_adverse_selection.ipynb", _nb([
    _cell("# Adverse selection\n\nDistribution of (fill_price - mid_t+5min) by module.\n", "markdown"),
    _cell("from _template import conn, q\nimport matplotlib.pyplot as plt\n\n# Fills only — adverse selection annotation lives on the fill row's raw_json,\n# computed by RiskManager.adverse.average_realised(). For richer analysis we'd\n# join against the order book at fill_time + 5min.\nq(\"SELECT module_id, COUNT(*) AS n, AVG(CAST(fill_price AS REAL)) AS avg_price, AVG(CAST(fee AS REAL)) AS avg_fee FROM fills GROUP BY module_id\")"),
]))

# 04 — market universe
_save("04_market_universe.ipynb", _nb([
    _cell("# Market universe\n\nWhat the universe selector saw most recently. Source: config_snapshots rows of mode='universe'.\n", "markdown"),
    _cell("from _template import conn, q\nimport json\nrows = q(\"SELECT ts, raw_json FROM config_snapshots WHERE mode='universe' ORDER BY id DESC LIMIT 10\")\nrows"),
    _cell("if not rows.empty:\n    latest = json.loads(rows.iloc[0]['raw_json'])\n    print(json.dumps(latest, indent=2))"),
]))

# 05 — anomaly explorer
_save("05_anomaly_explorer.ipynb", _nb([
    _cell("# Anomaly explorer\n\nTemplate for 'what happened on day X'. Set DAY then run all cells.\n", "markdown"),
    _cell("DAY = '2026-05-06'  # CHANGE ME"),
    _cell("from _template import conn, q\n\nq(\"SELECT * FROM daily_pnl WHERE date = ?\", (DAY,))"),
    _cell("q(\"SELECT * FROM heartbeats WHERE substr(ts, 1, 10) = ? ORDER BY id\", (DAY,))"),
    _cell("q(\"SELECT * FROM fills WHERE substr(ts, 1, 10) = ? ORDER BY ts\", (DAY,))"),
    _cell("q(\"SELECT * FROM alerts WHERE substr(ts, 1, 10) = ? ORDER BY id\", (DAY,))"),
]))

# 06 — strategy comparison
_save("06_strategy_comparison.ipynb", _nb([
    _cell(
        "# Strategy comparison\n\n"
        "Side-by-side performance of all active modules across the chosen "
        "metric suite (Sortino, Sharpe, hit rate, ann ret on capital, max DD).\n",
        "markdown",
    ),
    _cell(
        "from _template import conn, q\n"
        "from datetime import datetime, timedelta, timezone\n"
        "from src.core.metrics import compute_metrics\n"
        "from src.core.metrics_io import fills_dataframe\n"
        "import pandas as pd\n\n"
        "cutoff = datetime.now(timezone.utc) - timedelta(days=30)\n"
        "rows = []\n"
        "for mid in ('lip_mm', 'flb_residual', 'cme_macro'):\n"
        "    df = fills_dataframe(module_id=mid, since=cutoff)\n"
        "    if df is None or df.empty:\n"
        "        continue\n"
        "    m = compute_metrics(df, module_id=mid, bankroll_usd=1000)\n"
        "    rows.append({'module_id': mid, **m.__dict__})\n"
        "comparison = pd.DataFrame(rows)\n"
        "comparison[['module_id','sortino_annualized','sharpe_annualized','hit_rate','ann_return_on_locked_capital_pct','max_drawdown_dollars','n_fills']]"
    ),
]))

# 07 — kalshi-flb (sibling project) vs pmq FLB module
_save("07_kalshi_flb_vs_pmq_flb.ipynb", _nb([
    _cell(
        "# kalshi-flb (sibling project) vs pmq FLB module\n\n"
        "Head-to-head on the same backtest period.\n\n"
        "**This notebook is a manual analysis template.** The kalshi-flb\n"
        "data lives in `C:/dev/projects/kalshi-flb/data/kalshi.db` and is\n"
        "read-only here.\n",
        "markdown",
    ),
    _cell(
        "import sqlite3, pandas as pd\n\n"
        "FLB_DB = 'C:/dev/projects/kalshi-flb/data/kalshi.db'\n"
        "fconn = sqlite3.connect(FLB_DB)\n"
        "fconn.row_factory = sqlite3.Row\n"
        "fpaper = pd.read_sql_query('SELECT * FROM paper_trades LIMIT 100', fconn)\n"
        "fpaper.head()"
    ),
    _cell(
        "from _template import q\n"
        "qfills = q(\"SELECT * FROM fills WHERE module_id='flb_residual' ORDER BY ts DESC LIMIT 100\")\n"
        "qfills.head()"
    ),
    _cell(
        "# Compare hit rates if both samples are large enough\n"
        "if len(fpaper) > 30 and len(qfills) > 30:\n"
        "    print(f'kalshi-flb sample size: {len(fpaper)}')\n"
        "    print(f'pmq flb_residual sample size: {len(qfills)}')\n"
        "else:\n"
        "    print('insufficient data on at least one side')"
    ),
]))

# 08 — promotion eligibility (forward-test gate, audit-23.8)
_save("08_promotion_eligibility.ipynb", _nb([
    _cell(
        "# Promotion eligibility (P6.c)\n\n"
        "Per CLAUDE.md P6.c, live promotion requires the forward-test "
        "gate per active module per venue: at least 30 settled paper "
        "fills AND positive avg CLV per contract on those fills. "
        "The 30-day calendar gate and the Sortino-backtest gate were "
        "removed in audit-23.8.\n",
        "markdown",
    ),
    _cell(
        "from src.live.runner import _forward_test_summary, MIN_FORWARD_FILLS_PER_MODULE\n\n"
        "modules = ['lip_mm', 'flb_residual']\n"
        "import pandas as pd\n"
        "rows = []\n"
        "for mid in modules:\n"
        "    s = _forward_test_summary(venue='kalshi', module_id=mid)\n"
        "    rows.append({\n"
        "        'module_id': mid,\n"
        "        'n_fills': s['n_fills_settled'],\n"
        "        'avg_clv_per_ct': round(s['avg_clv_per_contract'], 4),\n"
        "        'meets_gate': s['meets_threshold'],\n"
        "    })\n"
        "df = pd.DataFrame(rows)\n"
        "df['n_needed'] = MIN_FORWARD_FILLS_PER_MODULE - df['n_fills']\n"
        "df"
    ),
]))

# 06b — DB query performance (P4.3)
_save("06_db_query_perf.ipynb", _nb([
    _cell(
        "# DB query perf\n\n"
        "Times every query the dashboard issues. Flags any over 100ms.\n",
        "markdown",
    ),
    _cell(
        "from _template import conn, q, pd\n"
        "import time\n\n"
        "queries = {\n"
        "  'fills_recent': \"SELECT * FROM fills ORDER BY id DESC LIMIT 100\",\n"
        "  'heartbeats_recent': \"SELECT * FROM heartbeats ORDER BY id DESC LIMIT 50\",\n"
        "  'alerts_recent': \"SELECT * FROM alerts ORDER BY id DESC LIMIT 50\",\n"
        "  'daily_pnl_all': \"SELECT * FROM daily_pnl ORDER BY date DESC, module_id\",\n"
        "  'config_snapshots_recent': \"SELECT ts FROM config_snapshots ORDER BY id DESC LIMIT 5\",\n"
        "  'orders_by_ticker': \"SELECT * FROM orders WHERE market_ticker='X' LIMIT 50\",\n"
        "  'fills_by_module_30d': \"SELECT * FROM fills WHERE module_id='lip_mm' AND ts >= datetime('now','-30 days') ORDER BY ts\",\n"
        "}\n"
        "rows = []\n"
        "for name, sql in queries.items():\n"
        "    t0 = time.perf_counter()\n"
        "    df = pd.read_sql_query(sql, conn)\n"
        "    dt = (time.perf_counter() - t0) * 1000\n"
        "    rows.append({'query': name, 'rows': len(df), 'ms': round(dt, 2),\n"
        "                 'status': 'SLOW' if dt > 100 else 'OK'})\n"
        "pd.DataFrame(rows)"
    ),
]))

# 09 — LIP market economics
_save("09_lip_market_economics.ipynb", _nb([
    _cell(
        "# LIP market economics\n\n"
        "For each LIP-eligible market, expected daily reward at our quote sizes\n"
        "vs realized.\n",
        "markdown",
    ),
    _cell(
        "from _template import q\n"
        "q(\"SELECT * FROM lip_predicted_vs_realized ORDER BY ts DESC LIMIT 50\")"
    ),
    _cell(
        "# Aggregate predicted vs realized by market\n"
        "q(\"\"\"SELECT market_ticker,\n"
        "         SUM(predicted_score) AS predicted,\n"
        "         SUM(realized_reward_dollars) AS realized,\n"
        "         SUM(predicted_score) - SUM(realized_reward_dollars) AS drift\n"
        "    FROM lip_predicted_vs_realized GROUP BY market_ticker ORDER BY ABS(drift) DESC\"\"\")"
    ),
]))

print("notebooks generated")
