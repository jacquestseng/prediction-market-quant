# Notebooks

Jupyter notebooks for ad-hoc exploration. They all read from the
SQLite DB at `db/kalshi_quant.sqlite` (no live API calls).

| Notebook | Purpose |
|---|---|
| `00_db_schema.ipynb` | Table/column reference + sample queries. |
| `01_pnl_attribution.ipynb` | P&L by module, market, time-of-day, day-of-week. |
| `02_lip_reconciliation.ipynb` | LIP predicted vs realized rewards, with regression for systematic errors. |
| `03_adverse_selection.ipynb` | Distribution of (fill_price - mid_t+5min) by module. |
| `04_market_universe.ipynb` | Markets we quote, markets we don't, why. |
| `05_anomaly_explorer.ipynb` | Parameterized "what happened on day X" template. |

Run them with `jupyter lab` from the project root. The venv carries
the right Python; activate via `venv\Scripts\activate.ps1` first.

To regenerate from scratch (e.g. after a schema change):

```powershell
venv\Scripts\python -m src.core.db_backfill
venv\Scripts\python -m src.core.db_rollup
```
