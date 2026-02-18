"""
app/execution — Execution Management System (EMS).

Sits between Strategy and Broker.  Applies market microstructure
simulation (slippage, spread, latency) in paper-trading mode and
routes orders to the appropriate broker adapter.
"""
