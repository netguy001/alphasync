"""
app/market_data/base_provider.py
================================
Canonical base class for all market data providers.

Every provider (Simulation, TwelveData Live, future broker feeds) implements
this interface.  The FallbackManager consumes providers through this contract.

Design:
    - ``connect()`` / ``disconnect()`` lifecycle
    - ``get_ltp()`` for latest traded price
    - ``get_candles()`` for OHLCV history
    - ``subscribe()`` / ``unsubscribe()`` for push-based streaming
    - ``health_check()`` for monitoring
"""

import abc
import logging
from typing import Callable, Generator, Optional

logger = logging.getLogger(__name__)


class BaseProvider(abc.ABC):
    """Canonical market-data provider interface.

    All concrete providers (SimulationProvider, LiveProvider, etc.) MUST
    implement every abstract method.
    """

    # ── Identity ──────────────────────────────────────────────

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Human-readable provider name (e.g. 'TwelveData', 'Simulation')."""

    @property
    @abc.abstractmethod
    def mode(self) -> str:
        """Provider mode string: 'SIM' | 'LIVE_DATA'."""

    @property
    @abc.abstractmethod
    def is_connected(self) -> bool:
        """Whether the provider is currently able to serve data."""

    # ── Lifecycle ─────────────────────────────────────────────

    @abc.abstractmethod
    def connect(self, symbols: list[str]) -> bool:
        """Initialise the provider for the given symbols.

        Returns ``True`` on success, ``False`` on failure.
        Implementations MUST be idempotent — calling connect() twice
        should not raise.
        """

    @abc.abstractmethod
    def disconnect(self) -> None:
        """Gracefully shut down.  Safe to call even if not connected."""

    # ── Data retrieval ────────────────────────────────────────

    @abc.abstractmethod
    def get_ltp(self, symbol: str) -> Optional[float]:
        """Return the latest traded price for *symbol*, or ``None``."""

    @abc.abstractmethod
    def get_candles(
        self,
        symbol: str,
        interval: str = "1day",
        outputsize: int = 250,
    ) -> list[dict]:
        """Return historical OHLCV candles.

        Each dict: ``{timestamp, open, high, low, close, volume}``.
        Returns ``[]`` on failure.
        """

    @abc.abstractmethod
    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Yield tick dicts ``{symbol, price, volume, …}`` forever.

        For pull-based providers (simulation) this drives the tick loop.
        Push-based providers may yield from an internal queue.
        """

    # ── Streaming (push) ──────────────────────────────────────

    @abc.abstractmethod
    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        """Register *on_tick* callback for real-time ticks on *symbols*."""

    @abc.abstractmethod
    def unsubscribe(self, symbols: list[str]) -> None:
        """Remove subscriptions for *symbols*."""

    # ── Monitoring ────────────────────────────────────────────

    def health_check(self) -> dict:
        """Return a status dict suitable for ``/api/v2/health``."""
        return {
            "provider": self.name,
            "mode": self.mode,
            "connected": self.is_connected,
        }

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} mode={self.mode} connected={self.is_connected}>"
