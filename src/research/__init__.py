"""Research scaffolds — NOT wired into the live trading path.

Modules here explore candidate edges before they earn a place in
`src/strategies/`. They read the existing DB (market_mids,
market_resolutions, fills) read-only and emit analysis, never orders.
Promotion to a live strategy follows the audit-24 manifest workflow +
P6 paper gating, same as any other module.
"""
