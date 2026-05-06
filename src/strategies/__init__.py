"""Strategy modules.

Each strategy is a subclass of src.strategies.base.Strategy. The runner
loads them, hands them order-book and trade events, and forwards their
Signals to src.core.signal_aggregator.SignalAggregator -> RiskManager ->
ExecutionLayer.
"""
