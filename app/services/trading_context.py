"""
app/services/trading_context.py
===============================
Per-user TradingContext — isolates every user's trading lifecycle.

Instead of global singletons (capital_mgr, order_mgr, broker, etc.),
each authenticated user gets a TradingContext that wraps:

    - AccountService   (CRUD for account)
    - TradingService   (place/cancel/status/PnL)
    - AlgoService      (per-user algo instances)
    - RiskService      (per-account risk profile)

The factory caches contexts keyed by ``(user_id, account_id)`` so the
same user hitting multiple requests reuses the same context (no
extra DB round-trips).

Usage::

    ctx = TradingContext.for_user(user_id, account_id)
    ctx.place_order(symbol, side, qty, price)
    pnl = ctx.get_pnl(current_prices)
"""

import logging
import threading
from typing import Optional

logger = logging.getLogger(__name__)


class TradingContext:
    """
    Isolated per-user trading context.

    All trading operations for a specific user + account are routed through
    this class.  It ensures strict isolation:

        - Orders are scoped to ``account_id``
        - Positions are scoped to ``account_id``
        - PnL is computed for ``account_id`` only
        - Risk limits are per-account
    """

    # ── Class-level context cache ────────────────────────────
    _cache: dict[str, "TradingContext"] = {}
    _cache_lock = threading.Lock()

    # ── Shared dependencies (set once at startup via init()) ─
    _broker_submit_fn = None
    _socketio = None
    _current_prices: dict[str, float] = {}

    @classmethod
    def init(cls, broker_submit_fn=None, socketio=None, current_prices=None):
        """Wire shared dependencies (called once from main.py)."""
        cls._broker_submit_fn = broker_submit_fn
        cls._socketio = socketio
        if current_prices is not None:
            cls._current_prices = current_prices
        logger.info("TradingContext factory initialised")

    @classmethod
    def for_user(cls, user_id: str, account_id: str) -> "TradingContext":
        """
        Get or create a TradingContext for a specific user + account.

        Cached so repeated calls in the same request cycle are free.
        """
        key = f"{user_id}:{account_id}"
        with cls._cache_lock:
            ctx = cls._cache.get(key)
            if ctx is not None:
                return ctx
            ctx = cls(user_id, account_id)
            cls._cache[key] = ctx
            logger.debug(
                "Created TradingContext for user=%s account=%s",
                user_id[:8] if user_id else "?",
                account_id[:8] if account_id else "?",
            )
            return ctx

    @classmethod
    def invalidate(cls, user_id: str, account_id: str):
        """Remove a cached context (e.g. on account reset)."""
        key = f"{user_id}:{account_id}"
        with cls._cache_lock:
            cls._cache.pop(key, None)

    @classmethod
    def invalidate_all(cls):
        """Clear all cached contexts."""
        with cls._cache_lock:
            cls._cache.clear()

    def __init__(self, user_id: str, account_id: str):
        self.user_id = user_id
        self.account_id = account_id

    # ── Delegated operations ─────────────────────────────────

    def place_order(
        self,
        symbol: str,
        side: str,
        qty: int,
        price: float,
        order_type: str = "MARKET",
        stop_loss: float = 0.0,
        take_profit: float = 0.0,
        strategy: str = "manual",
        idempotency_key: str = "",
    ) -> dict:
        """Place an order scoped to this user's account."""
        from app.services.trading_service import TradingService

        return TradingService.place_order(
            account_id=self.account_id,
            symbol=symbol,
            side=side,
            qty=qty,
            price=price,
            order_type=order_type,
            stop_loss=stop_loss,
            take_profit=take_profit,
            strategy=strategy,
            idempotency_key=idempotency_key,
        )

    def cancel_order(self, order_id: str) -> dict:
        """Cancel an order (verifies account ownership)."""
        from app.services.trading_service import TradingService

        return TradingService.cancel_order(order_id, self.account_id)

    def get_orders(self, status: str = "", limit: int = 50) -> list[dict]:
        """Get orders for this account."""
        from app.services.trading_service import TradingService

        return TradingService.get_orders(self.account_id, status=status, limit=limit)

    def get_positions(self) -> list[dict]:
        """Get open positions for this account as a list of dicts.

        TradingService returns ``{symbol: {qty, avg_price, side}}``.
        We normalise to ``[{symbol, qty, avg_price, side}, ...]`` for the API.
        """
        from app.services.trading_service import TradingService

        raw = TradingService.get_positions(self.account_id)
        # Convert dict-keyed-by-symbol to list-of-dicts
        if isinstance(raw, dict):
            return [
                {"symbol": sym, **data}
                for sym, data in raw.items()
                if data.get("qty", 0) > 0
            ]
        return raw

    def get_pnl(self, current_prices: dict = None) -> dict:
        """Get PnL for this account."""
        from app.services.trading_service import TradingService

        prices = current_prices or self._current_prices
        return TradingService.get_pnl(self.account_id, current_prices=prices)

    def get_trades(self, limit: int = 100) -> list[dict]:
        """Get trade history for this account."""
        from app.services.trading_service import TradingService

        return TradingService.get_trades(self.account_id, limit=limit)

    def get_account(self) -> dict:
        """Get account details."""
        from app.services.account_service import AccountService

        return AccountService.get_or_create_account(self.user_id)

    def get_account_summary(self) -> dict:
        """Get comprehensive account summary with PnL and risk."""
        from app.services.account_service import AccountService

        summary = AccountService.get_account_summary(self.account_id)
        # Enrich with live PnL
        pnl = self.get_pnl()
        summary.update(
            {
                "unrealised_pnl": pnl.get("unrealised_pnl", 0),
                "total_pnl": pnl.get("total_pnl", 0),
                "equity": pnl.get("equity", pnl.get("capital", 0)),
                "exposure_pct": pnl.get("exposure_pct", 0),
            }
        )
        return summary

    def reset_account(self, new_capital: float = None) -> dict:
        """Reset account capital and clear positions."""
        from app.services.account_service import AccountService

        result = AccountService.reset_capital(self.account_id, new_capital)
        # Invalidate cache so next call gets fresh state
        self.invalidate(self.user_id, self.account_id)
        return result

    def check_sl_tp(self, current_prices: dict = None) -> list[dict]:
        """Check SL/TP for all positions in this account."""
        from app.services.trading_service import TradingService

        prices = current_prices or self._current_prices
        return TradingService.check_sl_tp(self.account_id, prices)

    def __repr__(self):
        return (
            f"<TradingContext user={self.user_id[:8]} "
            f"account={self.account_id[:8]}>"
        )
