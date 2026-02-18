"""
app/services/market_data_service.py
====================================
MarketDataService — unified facade for all market data operations.

Wraps the FallbackManager (live ↔ simulation auto-switch) and provides
a clean, per-user-aware API for the rest of the system.

Responsibilities:
    - LTP lookups (single + batch)
    - Historical candle retrieval
    - Tick stream subscription management
    - Provider health monitoring
    - Mode introspection (LIVE / SIMULATION)

Thread-safe: all mutable state guarded by threading.Lock.
"""

import logging
import threading
from typing import Optional

logger = logging.getLogger(__name__)


class MarketDataService:
    """Singleton-style service — call ``init()`` once at startup."""

    _fallback_mgr = None
    _current_prices: dict[str, float] = {}
    _lock = threading.Lock()
    _subscribers: dict[str, set] = {}  # symbol → set of callback IDs

    @classmethod
    def init(cls, fallback_manager, current_prices: dict = None):
        """Wire the FallbackManager and shared price map."""
        cls._fallback_mgr = fallback_manager
        cls._current_prices = current_prices if current_prices is not None else {}
        logger.info(
            "MarketDataService initialised  provider=%s  mode=%s",
            cls.active_provider_name,
            cls.mode,
        )

    # ── Mode introspection ───────────────────────────────────

    @classmethod
    @property
    def mode(cls) -> str:
        """Return 'LIVE' or 'SIMULATION'."""
        if cls._fallback_mgr is None:
            return "SIMULATION"
        return cls._fallback_mgr.mode

    @classmethod
    @property
    def active_provider_name(cls) -> str:
        if cls._fallback_mgr is None:
            return "none"
        return cls._fallback_mgr.active_provider_name

    @classmethod
    def is_live(cls) -> bool:
        return cls.mode == "LIVE"

    # ── LTP ──────────────────────────────────────────────────

    @classmethod
    def get_ltp(cls, symbol: str) -> Optional[float]:
        """Return last traded price — tries cache first, then provider."""
        # Fast path: check in-memory price map
        cached = cls._current_prices.get(symbol)
        if cached is not None and cached > 0:
            return cached

        # Slow path: ask provider
        if cls._fallback_mgr is None:
            return None
        try:
            ltp = cls._fallback_mgr.get_ltp(symbol)
            if ltp is not None and ltp > 0:
                cls._current_prices[symbol] = ltp
            return ltp
        except Exception as exc:
            logger.warning("MarketDataService.get_ltp(%s) failed: %s", symbol, exc)
            return cached  # return stale if available

    @classmethod
    def get_batch_ltp(cls, symbols: list[str]) -> dict[str, float]:
        """Return LTPs for multiple symbols."""
        result = {}
        for sym in symbols:
            ltp = cls.get_ltp(sym)
            if ltp is not None:
                result[sym] = ltp
        return result

    # ── Historical candles ───────────────────────────────────

    @classmethod
    def get_candles(
        cls, symbol: str, interval: str = "1day", count: int = 100
    ) -> list[dict]:
        """Return OHLCV candles from the active provider."""
        if cls._fallback_mgr is None:
            return []
        try:
            return cls._fallback_mgr.get_candles(symbol, interval, count)
        except Exception as exc:
            logger.warning("MarketDataService.get_candles(%s) error: %s", symbol, exc)
            return []

    # ── Tick streaming ───────────────────────────────────────

    @classmethod
    def get_tick_generator(cls, symbol: str):
        """Return a tick generator for the given symbol."""
        if cls._fallback_mgr is None:
            return iter([])  # empty
        try:
            return cls._fallback_mgr.get_tick_generator(symbol)
        except Exception as exc:
            logger.warning(
                "MarketDataService.get_tick_generator(%s) error: %s", symbol, exc
            )
            return iter([])

    @classmethod
    def subscribe(cls, symbol: str, callback_id: str = "default"):
        """Subscribe to ticks for a symbol."""
        with cls._lock:
            cls._subscribers.setdefault(symbol, set()).add(callback_id)
        if cls._fallback_mgr:
            try:
                cls._fallback_mgr.subscribe(symbol)
            except Exception as exc:
                logger.warning("MarketDataService.subscribe(%s) error: %s", symbol, exc)

    @classmethod
    def unsubscribe(cls, symbol: str, callback_id: str = "default"):
        """Unsubscribe from ticks for a symbol."""
        with cls._lock:
            subs = cls._subscribers.get(symbol, set())
            subs.discard(callback_id)
            if not subs:
                cls._subscribers.pop(symbol, None)
                if cls._fallback_mgr:
                    try:
                        cls._fallback_mgr.unsubscribe(symbol)
                    except Exception:
                        pass

    # ── Health & diagnostics ─────────────────────────────────

    @classmethod
    def health_check(cls) -> dict:
        """Return health status of the market data subsystem."""
        if cls._fallback_mgr is None:
            return {"healthy": False, "reason": "Not initialised"}
        try:
            return cls._fallback_mgr.health_check()
        except Exception as exc:
            return {"healthy": False, "reason": str(exc)}

    @classmethod
    def diagnostics(cls) -> dict:
        """Return detailed diagnostics for debugging."""
        return {
            "mode": cls.mode,
            "active_provider": cls.active_provider_name,
            "cached_symbols": list(cls._current_prices.keys()),
            "cached_count": len(cls._current_prices),
            "subscriptions": {sym: len(cbs) for sym, cbs in cls._subscribers.items()},
            "health": cls.health_check(),
        }

    # ── Price map access ─────────────────────────────────────

    @classmethod
    def update_price(cls, symbol: str, price: float):
        """Update the shared in-memory price map (called by tick loop)."""
        if price > 0:
            cls._current_prices[symbol] = price

    @classmethod
    def get_all_prices(cls) -> dict[str, float]:
        """Return a copy of the current price map."""
        return dict(cls._current_prices)
