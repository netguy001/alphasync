"""
app/execution/ems.py
====================
Execution Management System (EMS).

Sits between StrategyEngine and BrokerAdapter.  Responsibilities:

    1. Receive validated signals
    2. Apply market microstructure simulation (paper mode)
    3. Build order with realistic fill parameters
    4. Route to broker adapter
    5. Track execution quality metrics (TCA)
    6. Publish order events to EventBus

In paper mode: applies slippage, spread, and latency simulation.
In live mode: routes directly to real broker, measures actual execution.
"""

import logging
import time
import uuid
from typing import Optional, Callable

from app.core.events import Event, EventType, order_event
from app.core.event_bus import EventBus
from app.execution.simulator import MarketSimulator
from app.execution.slippage_model import create_slippage_model
from app.execution.latency_model import create_latency_model

logger = logging.getLogger(__name__)


class ExecutionManager:
    """
    Execution Management System.

    Transforms strategy signals into broker orders with realistic
    market simulation for paper-trading.

    Usage::

        ems = ExecutionManager(bus=event_bus, broker_submit_fn=broker.submit_order)
        ems.on_signal(signal_event)  # called by EventBus subscription
    """

    def __init__(
        self,
        bus: Optional[EventBus] = None,
        broker_submit_fn: Optional[Callable] = None,
        simulator: Optional[MarketSimulator] = None,
        paper_mode: bool = True,
    ):
        """
        Parameters
        ----------
        bus : EventBus
            For publishing order events.
        broker_submit_fn : callable
            Function to submit orders to the broker.
        simulator : MarketSimulator
            Market microstructure simulator (for paper mode).
        paper_mode : bool
            If True, applies simulation before submission.
        """
        self._bus = bus
        self._broker_submit = broker_submit_fn
        self._simulator = simulator or MarketSimulator()
        self._paper_mode = paper_mode
        self._execution_log: list[dict] = []
        self._total_orders: int = 0
        self._total_slippage_cost: float = 0.0
        self._total_spread_cost: float = 0.0

    # ── Signal processing ────────────────────────────────────

    def on_signal(self, event: Event) -> Optional[dict]:
        """
        Process a SIGNAL event into a broker order.

        Called by EventBus subscription or directly by the tick loop.

        Parameters
        ----------
        event : Event
            A SIGNAL event with data containing action, symbol, price, qty.

        Returns
        -------
        dict | None
            The constructed order dict, or None if processing failed.
        """
        signal = event.data
        symbol = event.symbol or signal.get("symbol", "")
        action = signal.get("action", "")
        price = signal.get("price", 0.0)
        qty = signal.get("qty", 0)

        if not symbol or not action or price <= 0:
            logger.warning("EMS: invalid signal -- %s", signal)
            return None

        # Apply market simulation in paper mode
        if self._paper_mode:
            sim_result = self._simulator.simulate_fill(
                side=action,
                decision_price=price,
                qty=max(qty, 1),
                avg_daily_volume=signal.get("avg_daily_volume", 1_000_000),
            )
            fill_price = sim_result["fill_price"]
            latency_ms = sim_result["latency_ms"]
            slippage = sim_result["slippage"]
            spread_cost = sim_result["spread_cost"]
        else:
            fill_price = price
            latency_ms = 0
            slippage = 0
            spread_cost = 0

        # Build order
        order_id = str(uuid.uuid4())
        order = {
            "order_id": order_id,
            "symbol": symbol,
            "side": action,
            "qty": qty,
            "price": fill_price,
            "order_type": signal.get("order_type", "MARKET"),
            "decision_price": price,
            "slippage": slippage,
            "spread_cost": spread_cost,
            "latency_ms": latency_ms,
            "strategy": signal.get("strategy", ""),
            "stop_loss": signal.get("stop_loss", 0),
            "take_profit": signal.get("take_profit", 0),
            "market_price": price,
            "timestamp": time.time(),
        }

        # Track execution metrics
        self._total_orders += 1
        self._total_slippage_cost += slippage * qty
        self._total_spread_cost += spread_cost * qty

        # Log for TCA
        self._execution_log.append(
            {
                "order_id": order_id,
                "symbol": symbol,
                "side": action,
                "qty": qty,
                "decision_price": price,
                "fill_price": fill_price,
                "slippage": slippage,
                "spread_cost": spread_cost,
                "latency_ms": latency_ms,
                "timestamp": time.time(),
            }
        )

        # Trim execution log
        if len(self._execution_log) > 10_000:
            self._execution_log = self._execution_log[-5_000:]

        # Submit to broker
        if self._broker_submit:
            self._broker_submit(order)

        # Publish event
        if self._bus:
            self._bus.publish(
                order_event(
                    event_type=EventType.ORDER_SUBMITTED,
                    order_id=order_id,
                    symbol=symbol,
                    side=action,
                    qty=qty,
                    price=fill_price,
                    source="EMS",
                )
            )

        logger.info(
            "EMS: %s %d %s @ %.2f (decision=%.2f, slip=%.4f, spread=%.4f, lat=%.1fms)",
            action,
            qty,
            symbol,
            fill_price,
            price,
            slippage,
            spread_cost,
            latency_ms,
        )

        return order

    # ── Transaction Cost Analysis ────────────────────────────

    def get_tca_summary(self) -> dict:
        """Return transaction cost analysis summary."""
        if not self._execution_log:
            return {
                "total_orders": 0,
                "avg_slippage_bps": 0,
                "avg_spread_bps": 0,
                "avg_latency_ms": 0,
                "total_cost": 0,
            }

        slippages_bps = []
        spreads_bps = []
        latencies = []

        for entry in self._execution_log:
            dp = entry.get("decision_price", 0)
            if dp > 0:
                slippages_bps.append(entry["slippage"] / dp * 10_000)
                spreads_bps.append(entry["spread_cost"] / dp * 10_000)
            latencies.append(entry["latency_ms"])

        return {
            "total_orders": self._total_orders,
            "avg_slippage_bps": (
                round(sum(slippages_bps) / len(slippages_bps), 2)
                if slippages_bps
                else 0
            ),
            "avg_spread_bps": (
                round(sum(spreads_bps) / len(spreads_bps), 2) if spreads_bps else 0
            ),
            "avg_latency_ms": (
                round(sum(latencies) / len(latencies), 1) if latencies else 0
            ),
            "total_slippage_cost": round(self._total_slippage_cost, 2),
            "total_spread_cost": round(self._total_spread_cost, 2),
            "total_cost": round(self._total_slippage_cost + self._total_spread_cost, 2),
        }

    def get_execution_log(self, limit: int = 100) -> list[dict]:
        """Return recent execution log entries."""
        return self._execution_log[-limit:]

    # ── Configuration ────────────────────────────────────────

    @property
    def simulator(self) -> MarketSimulator:
        return self._simulator

    def config_summary(self) -> dict:
        """Return current EMS configuration."""
        return {
            "paper_mode": self._paper_mode,
            "simulator": self._simulator.config_summary(),
        }
