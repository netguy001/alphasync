"""
app/market_data/broker_api.py
=============================
BrokerAPIDataProvider — skeleton for real-time data from broker WebSockets.

This provider fetches live market data from broker APIs (Zerodha, AngelOne,
Upstox) while execution remains local via SimulatedBroker.

NOT YET IMPLEMENTED — this is a skeleton for future integration.
Usage mode: LIVE_DATA (real prices, simulated execution).
"""

import logging
from typing import Callable, Generator, Optional

from app.market_data.provider import MarketDataProvider

logger = logging.getLogger(__name__)


class BrokerAPIDataProvider(MarketDataProvider):
    """
    Real-time market data from broker WebSocket APIs.

    Supported brokers (future):
        - Zerodha KiteTicker
        - AngelOne SmartAPI
        - Upstox v2

    IMPORTANT: This only provides DATA. Execution is always local.
    """

    def __init__(self, broker: str = "zerodha", credentials: dict = None):
        self._broker = broker
        self._credentials = credentials or {}
        self._connected = False
        self._symbols: list[str] = []
        self._subscribers: dict[str, list[Callable]] = {}
        self._ws_client = None

    @property
    def name(self) -> str:
        return f"BrokerAPI({self._broker})"

    @property
    def mode(self) -> str:
        return "LIVE_DATA"

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connect(self, symbols: list[str]) -> bool:
        """Connect to broker WebSocket for real-time data.

        TODO: Implement actual broker SDK connection.
        Currently returns False (not implemented).
        """
        logger.warning(
            "BrokerAPIDataProvider.connect() — NOT YET IMPLEMENTED for %s",
            self._broker,
        )
        self._symbols = symbols
        # Future: Initialize KiteTicker / SmartAPI / Upstox SDK
        # self._ws_client = self._create_ws_client()
        # self._ws_client.connect()
        # self._connected = True
        return False

    def disconnect(self) -> None:
        """Disconnect from broker WebSocket."""
        if self._ws_client:
            try:
                # self._ws_client.close()
                pass
            except Exception as exc:
                logger.warning("Disconnect error: %s", exc)
        self._connected = False
        logger.info("BrokerAPIDataProvider disconnected")

    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Not applicable for push-based providers.

        Broker APIs use subscribe() with callbacks instead.
        This returns an empty generator.
        """
        return iter([])

    def get_historical(
        self, symbol: str, timeframe: str = "1d", limit: int = 250
    ) -> list[dict]:
        """Fetch historical data from broker API.

        TODO: Implement via broker's historical data API.
        Falls back to SimulatedDataProvider's CSV data for now.
        """
        logger.warning("BrokerAPIDataProvider.get_historical() -- falling back to CSV")
        from app.market_data.simulated import SimulatedDataProvider

        fallback = SimulatedDataProvider()
        return fallback.get_historical(symbol, timeframe, limit)

    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        """Subscribe to real-time ticks from broker.

        TODO: Wire to actual broker WebSocket callbacks.
        """
        for sym in symbols:
            if sym not in self._subscribers:
                self._subscribers[sym] = []
            self._subscribers[sym].append(on_tick)
        logger.info(
            "Subscribed to %d symbols (pending broker implementation)", len(symbols)
        )

    def unsubscribe(self, symbols: list[str]) -> None:
        for sym in symbols:
            self._subscribers.pop(sym, None)

    # ── Future broker-specific implementations ────────────────

    def _create_zerodha_client(self):
        """Create Zerodha KiteTicker WebSocket client."""
        # from kiteconnect import KiteTicker
        # ticker = KiteTicker(self._credentials['api_key'], self._credentials['access_token'])
        # ticker.on_ticks = self._on_broker_ticks
        # ticker.on_connect = self._on_connect
        # return ticker
        raise NotImplementedError("Zerodha integration pending")

    def _create_angelone_client(self):
        """Create AngelOne SmartAPI WebSocket client."""
        raise NotImplementedError("AngelOne integration pending")

    def _create_upstox_client(self):
        """Create Upstox v2 WebSocket client."""
        raise NotImplementedError("Upstox integration pending")

    def _on_broker_ticks(self, ws, ticks):
        """Handle incoming ticks from broker WebSocket.

        Normalises broker-specific format to our standard tick dict.
        """
        for raw_tick in ticks:
            normalised = self._normalise_tick(raw_tick)
            sym = normalised.get("symbol", "")
            for cb in self._subscribers.get(sym, []):
                try:
                    cb(normalised)
                except Exception as exc:
                    logger.error("Tick callback error: %s", exc)

    def _normalise_tick(self, raw: dict) -> dict:
        """Convert broker-specific tick to standard format.

        TODO: Implement per-broker normalisation.
        """
        return {
            "symbol": raw.get("tradingsymbol", raw.get("symbol", "")),
            "price": raw.get("last_price", raw.get("ltp", 0)),
            "open": raw.get("ohlc", {}).get("open", 0),
            "high": raw.get("ohlc", {}).get("high", 0),
            "low": raw.get("ohlc", {}).get("low", 0),
            "close": raw.get("ohlc", {}).get("close", 0),
            "volume": raw.get("volume_traded", raw.get("volume", 0)),
        }
