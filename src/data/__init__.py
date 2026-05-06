"""Data ingestion layer.

Wraps the Kalshi WebSocket protocol and historical Becker dataset access.
Strategies never touch this module directly; they receive
OrderBookSnapshot, Fill, and trade events through the runner.
"""
