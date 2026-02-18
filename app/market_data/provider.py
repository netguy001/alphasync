"""
app/market_data/provider.py
===========================
Abstract base class for all market data providers.

Execution is ALWAYS local (SimulatedBroker). Only data sourcing changes
between SIM and LIVE_DATA modes.
"""

import abc
import logging
from typing import Any, Callable, Generator, Optional

logger = logging.getLogger(__name__)


class MarketDataProvider(abc.ABC):
    """
    Interface for market data sources.

    Implementations:
        - SimulatedDataProvider  — CSV replay + synthetic GBM (default)
        - BrokerAPIDataProvider  — Real-time data from broker WebSocket

    In all cases, trade execution remains local via SimulatedBroker.
    """

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Human-readable provider name."""

    @property
    @abc.abstractmethod
    def mode(self) -> str:
        """'SIM' or 'LIVE_DATA'."""

    @abc.abstractmethod
    def connect(self, symbols: list[str]) -> bool:
        """Establish connection and start streaming for given symbols.

        Returns True on success.
        """

    @abc.abstractmethod
    def disconnect(self) -> None:
        """Stop streaming and clean up resources."""

    @abc.abstractmethod
    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Return a generator that yields tick dicts for a symbol.

        Each tick dict has at minimum:
            {"symbol": str, "price": float, "volume": float, "timestamp": str}
        """

    @abc.abstractmethod
    def get_historical(
        self, symbol: str, timeframe: str = "1d", limit: int = 250
    ) -> list[dict]:
        """Return historical OHLCV candles.

        Returns list of dicts with: open, high, low, close, volume, timestamp.
        """

    @property
    @abc.abstractmethod
    def is_connected(self) -> bool:
        """Whether the provider is currently streaming data."""

    @abc.abstractmethod
    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        """Subscribe to real-time ticks with a callback.

        The callback receives tick dicts in the same format as get_tick_generator.
        """

    @abc.abstractmethod
    def unsubscribe(self, symbols: list[str]) -> None:
        """Unsubscribe from symbols."""

    def health_check(self) -> dict:
        """Return provider health status."""
        return {
            "provider": self.name,
            "mode": self.mode,
            "connected": self.is_connected,
        }
