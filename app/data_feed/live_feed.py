"""
app/data_feed/live_feed.py
==========================
Live WebSocket data feed router.

Routes live market data from any broker WebSocket adapter into the
unified DataFeed interface.  Normalizes tick formats so downstream
consumers never know if data came from Zerodha, Angel One, or CSV replay.

Architecture:
    BrokerWS → RawTick → TickNormalizer → UnifiedTick → callbacks

For now this module provides the framework and can be connected
to real broker WebSocket APIs when credentials are available.
"""

import logging
import threading
import time
from typing import Optional, Callable

from app.data_feed.base import DataFeed, TickCallback
from app.data_feed.normalizer import TickNormalizer, UnifiedTick

logger = logging.getLogger(__name__)


class LiveFeedAdapter:
    """
    Abstract base for broker-specific WebSocket adapters.

    Each broker (Zerodha, Angel One, Upstox) implements this to
    translate their WebSocket protocol into raw tick dicts.
    """

    def __init__(self):
        self._callbacks: list[Callable] = []
        self._connected: bool = False

    @property
    def name(self) -> str:
        return "base"

    def on_raw_tick(self, callback: Callable) -> None:
        """Register a callback for raw ticks."""
        self._callbacks.append(callback)

    def connect(self, symbols: list[str], credentials: dict = None) -> None:
        """Connect to broker WebSocket."""
        raise NotImplementedError

    def disconnect(self) -> None:
        """Disconnect from broker WebSocket."""
        self._connected = False

    def _emit_raw(self, raw: dict) -> None:
        """Emit a raw tick to all registered callbacks."""
        for cb in self._callbacks:
            try:
                cb(raw)
            except Exception as exc:
                logger.error("LiveFeedAdapter callback error: %s", exc)


class LiveFeedRouter(DataFeed):
    """
    Routes live WebSocket data from any broker adapter into the
    unified DataFeed interface.

    Usage::

        feed = LiveFeedRouter(adapter_name="zerodha", symbols=["RELIANCE.NS"])
        feed.on_tick(my_callback)
        feed.connect()
        # ... ticks flow via callback ...
        feed.disconnect()
    """

    def __init__(
        self,
        adapter_name: str = "zerodha",
        symbols: list[str] = None,
        credentials: dict = None,
    ):
        self._adapter_name = adapter_name
        self._symbols = list(symbols or [])
        self._credentials = credentials or {}
        self._normalizer = TickNormalizer()
        self._callbacks: list[TickCallback] = []
        self._connected = False
        self._adapter: Optional[LiveFeedAdapter] = None

    def connect(self) -> None:
        """Connect to the live data source."""
        if self._connected:
            logger.warning("LiveFeedRouter already connected")
            return

        self._adapter = self._create_adapter(self._adapter_name)
        self._adapter.on_raw_tick(self._on_raw_tick)

        try:
            self._adapter.connect(
                symbols=self._symbols,
                credentials=self._credentials,
            )
            self._connected = True
            logger.info(
                "LiveFeedRouter connected via %s — symbols=%s",
                self._adapter_name,
                self._symbols,
            )
        except Exception as exc:
            logger.error("LiveFeedRouter connection failed: %s", exc)
            raise

    def disconnect(self) -> None:
        """Disconnect from the live data source."""
        if self._adapter:
            self._adapter.disconnect()
        self._connected = False
        logger.info("LiveFeedRouter disconnected")

    def subscribe(self, symbol: str) -> None:
        if symbol not in self._symbols:
            self._symbols.append(symbol)
            logger.info("LiveFeedRouter subscribed to %s", symbol)

    def unsubscribe(self, symbol: str) -> None:
        if symbol in self._symbols:
            self._symbols.remove(symbol)
            logger.info("LiveFeedRouter unsubscribed from %s", symbol)

    def on_tick(self, callback: TickCallback) -> None:
        self._callbacks.append(callback)

    def start_streaming(self) -> None:
        """Start a background thread for streaming (if adapter supports it)."""
        pass  # Adapters handle their own threading

    # ── Internal ─────────────────────────────────────────────

    def _on_raw_tick(self, raw: dict) -> None:
        """Normalize raw tick and dispatch to callbacks."""
        try:
            unified = self._normalizer.normalize(raw, source=self._adapter_name)
            legacy_tick = unified.to_legacy_tick()
            for cb in self._callbacks:
                cb(legacy_tick)
        except Exception as exc:
            logger.error("LiveFeedRouter normalization error: %s", exc)

    def _create_adapter(self, name: str) -> LiveFeedAdapter:
        """Factory: create broker-specific adapter."""
        adapters = {
            "zerodha": "_create_zerodha",
            "angelone": "_create_angelone",
            "upstox": "_create_upstox",
        }
        factory = adapters.get(name.lower())
        if factory is None:
            raise ValueError(
                f"Unknown adapter: {name}. Available: {list(adapters.keys())}"
            )
        return getattr(self, factory)()

    def _create_zerodha(self) -> LiveFeedAdapter:
        """Create Zerodha KiteTicker adapter (requires kiteconnect)."""
        try:
            from app.data_feed.adapters.zerodha_ws import ZerodhaWSAdapter

            return ZerodhaWSAdapter()
        except ImportError:
            logger.warning("kiteconnect not installed -- using stub adapter")
            return LiveFeedAdapter()

    def _create_angelone(self) -> LiveFeedAdapter:
        """Create Angel One SmartAPI adapter."""
        try:
            from app.data_feed.adapters.angelone_ws import AngelOneWSAdapter

            return AngelOneWSAdapter()
        except ImportError:
            logger.warning("smartapi-python not installed -- using stub adapter")
            return LiveFeedAdapter()

    def _create_upstox(self) -> LiveFeedAdapter:
        """Create Upstox WebSocket adapter."""
        try:
            from app.data_feed.adapters.upstox_ws import UpstoxWSAdapter

            return UpstoxWSAdapter()
        except ImportError:
            logger.warning("upstox-python-sdk not installed -- using stub adapter")
            return LiveFeedAdapter()
