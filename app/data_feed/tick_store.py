"""
app/data_feed/tick_store.py
===========================
In-memory tick ring buffer with optional DB persistence.

Stores recent ticks per symbol for:
    - Chart backfill on client reconnection
    - Short-term analytics (VWAP, TWAP)
    - Strategy lookback (if needed)

Thread-safe via per-symbol locks.
"""

import logging
import threading
import time
from collections import defaultdict, deque
from typing import Optional

logger = logging.getLogger(__name__)


class TickStore:
    """
    Per-symbol ring buffer of recent ticks.

    Usage::

        store = TickStore(max_ticks_per_symbol=1000)
        store.append("RELIANCE.NS", tick_dict)
        recent = store.recent("RELIANCE.NS", limit=100)
    """

    def __init__(self, max_ticks_per_symbol: int = 1000):
        """
        Parameters
        ----------
        max_ticks_per_symbol : int
            Maximum ticks retained per symbol (FIFO eviction).
        """
        self._max = max_ticks_per_symbol
        self._buffers: dict[str, deque] = defaultdict(lambda: deque(maxlen=self._max))
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._last_prices: dict[str, float] = {}
        self._total_ticks: int = 0

    def append(self, symbol: str, tick: dict) -> None:
        """Add a tick to the symbol's ring buffer."""
        with self._locks[symbol]:
            self._buffers[symbol].append(tick)
            self._last_prices[symbol] = tick.get("price", tick.get("ltp", 0))
            self._total_ticks += 1

    def recent(self, symbol: str, limit: int = 100) -> list[dict]:
        """Return the most recent ``limit`` ticks for a symbol."""
        with self._locks[symbol]:
            buf = self._buffers.get(symbol)
            if not buf:
                return []
            return list(buf)[-limit:]

    def all_symbols(self) -> list[str]:
        """Return all symbols with stored ticks."""
        return list(self._buffers.keys())

    def last_price(self, symbol: str) -> Optional[float]:
        """Return the last known price for a symbol."""
        return self._last_prices.get(symbol)

    def last_prices(self) -> dict[str, float]:
        """Return last known prices for all symbols."""
        return dict(self._last_prices)

    def tick_count(self, symbol: str) -> int:
        """Return the number of stored ticks for a symbol."""
        with self._locks[symbol]:
            return len(self._buffers.get(symbol, []))

    def total_ticks(self) -> int:
        """Return total ticks across all symbols."""
        return self._total_ticks

    def clear(self, symbol: Optional[str] = None) -> None:
        """Clear tick buffer(s)."""
        if symbol:
            with self._locks[symbol]:
                if symbol in self._buffers:
                    self._buffers[symbol].clear()
        else:
            for sym in list(self._buffers.keys()):
                with self._locks[sym]:
                    self._buffers[sym].clear()
            self._total_ticks = 0

    def vwap(self, symbol: str, window: int = 100) -> Optional[float]:
        """
        Compute Volume-Weighted Average Price over recent ticks.

        Returns None if insufficient data.
        """
        ticks = self.recent(symbol, limit=window)
        if not ticks:
            return None

        total_pv = 0.0
        total_v = 0
        for t in ticks:
            price = t.get("price", t.get("ltp", 0))
            volume = t.get("volume", 1)
            if price > 0 and volume > 0:
                total_pv += price * volume
                total_v += volume

        if total_v == 0:
            return None
        return round(total_pv / total_v, 2)

    def summary(self) -> dict:
        """Return store summary for monitoring."""
        return {
            "total_ticks": self._total_ticks,
            "symbols": len(self._buffers),
            "per_symbol": {sym: len(buf) for sym, buf in self._buffers.items()},
        }
