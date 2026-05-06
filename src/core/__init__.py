"""Core primitives shared across backtest, paper, and live runtimes.

Anything that must behave identically in every KALSHI_MODE lives here:
domain dataclasses, fixed-point math, fee math, the Kalshi REST client,
the risk manager, the execution gate, and the signal aggregator.

See CLAUDE.md Section A for the six principles that govern every module.
"""
