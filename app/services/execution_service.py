"""
app/services/execution_service.py
==================================
ExecutionService -- clean facade for the execution subsystem.

Wraps:
    - ExecutionManager (EMS) -- market microstructure simulation
    - SimulatedBroker -- order lifecycle
    - TradingService -- unified order path

Provides a single entry point for order placement from both
strategy signals and manual user actions, with consistent
validation, risk checks, and audit logging.

Thread-safe: delegates to thread-safe underlying components.
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)


class ExecutionService:
    """Singleton-style service -- call ``init()`` once at startup."""

    _ems = None
    _trading_engine = None
    _broker = None
    _controller = None

    @classmethod
    def init(
        cls,
        ems=None,
        trading_engine=None,
        order_manager=None,
        broker=None,
        controller=None,
    ):
        cls._ems = ems
        cls._trading_engine = trading_engine
        cls._broker = broker
        cls._controller = controller
        logger.info("ExecutionService initialised")

    # ── Order placement (v2 multi-user path) ─────────────────

    @classmethod
    def place_order(
        cls, account_id: str, symbol: str, side: str, qty: int, price: float, **kwargs
    ) -> dict:
        """Place an order through TradingService.

        Performs risk validation, persists to DB, routes to broker.
        Returns ``{"order": {...}}`` on success or ``{"error": "..."}`` on failure.
        """
        from app.services.trading_service import TradingService

        return TradingService.place_order(
            account_id=account_id,
            symbol=symbol,
            side=side,
            qty=qty,
            price=price,
            order_type=kwargs.get("order_type", "MARKET"),
            stop_loss=kwargs.get("stop_loss", 0.0),
            take_profit=kwargs.get("take_profit", 0.0),
            strategy=kwargs.get("strategy", "manual"),
            algo_run_id=kwargs.get("algo_run_id"),
        )

    # ── Cancel ───────────────────────────────────────────────

    @classmethod
    def cancel_order(cls, order_id: str, account_id: str) -> dict:
        """Cancel an order via TradingService."""
        from app.services.trading_service import TradingService

        return TradingService.cancel_order(order_id, account_id)

    # ── Status queries ───────────────────────────────────────

    @classmethod
    def get_open_orders(cls, account_id: str) -> list[dict]:
        """Return open orders for a v2 account."""
        from app.services.trading_service import TradingService

        return TradingService.get_open_orders(account_id)

    @classmethod
    def get_order_history(cls, account_id: str, limit: int = 50) -> list[dict]:
        """Return order history for a v2 account."""
        from app.services.trading_service import TradingService

        return TradingService.get_orders(account_id, limit=limit)

    @classmethod
    def get_trades(cls, account_id: str, limit: int = 100) -> list[dict]:
        """Return trade history for a v2 account."""
        from app.services.trading_service import TradingService

        return TradingService.get_trades(account_id, limit=limit)

    # ── Execution quality ────────────────────────────────────

    @classmethod
    def get_tca_summary(cls) -> dict:
        """Return trade-cost analysis summary from the EMS."""
        if cls._ems is None:
            return {"total_orders": 0, "avg_slippage_bps": 0}
        return cls._ems.get_tca_summary()

    @classmethod
    def get_execution_log(cls, limit: int = 100) -> list[dict]:
        """Return recent execution log entries."""
        if cls._ems is None:
            return []
        return cls._ems.get_execution_log(limit)

    # ── Engine state ─────────────────────────────────────────

    @classmethod
    def is_engine_running(cls) -> bool:
        """Check if the trading engine is running."""
        if cls._controller is not None:
            return cls._controller.is_running
        if cls._trading_engine is not None:
            return cls._trading_engine.is_running
        return False

    @classmethod
    def get_engine_diagnostics(cls) -> dict:
        """Return detailed engine diagnostics."""
        if cls._trading_engine is not None:
            return cls._trading_engine.diagnostics
        return {"running": False, "reason": "Trading engine not initialised"}

    # ── Simulator config ─────────────────────────────────────

    @classmethod
    def get_simulator_config(cls) -> dict:
        """Return current market simulator configuration."""
        if cls._ems is not None:
            return cls._ems.config_summary()
        return {}
