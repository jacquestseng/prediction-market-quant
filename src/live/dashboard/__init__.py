"""Operator dashboard package (audit-55 split).

shared.py = theme/CSS + layout shell + KPI/table components + the
analytics/formatting helpers every page uses. The page renderers +
HTTP server live in src/live/project_dashboard.py and import from
shared. Per-tab page atomization is the documented next step; the
render-all-routes smoke test (tests/test_dashboard_smoke.py) guards
every move.
"""
