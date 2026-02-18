"""
app/market_data/live_provider.py
================================
LiveProvider — TwelveData REST API for candles and LTP.

Uses TwelveData's free-tier endpoints:
    - ``/time_series`` for OHLCV candles
    - ``/price``       for latest traded price

Requires environment variable ``TWELVEDATA_API_KEY``.

If the API call fails or the market is closed, the FallbackManager
automatically switches to SimulationProvider.

Rate-limit awareness:
    Free tier = 8 calls/minute, 800 calls/day.
    We cache aggressively and use bulk endpoints where possible.
"""

import logging
import os
import threading
import time
from queue import Queue, Empty
from typing import Callable, Generator, Optional

import requests

from app.market_data.base_provider import BaseProvider

logger = logging.getLogger(__name__)

_TWELVE_BASE = "https://api.twelvedata.com"
_CACHE_TTL_SEC = 30  # LTP cache freshness


class LiveProvider(BaseProvider):
    """TwelveData REST-based market data provider.

    Lifecycle:
        1. ``connect(symbols)`` — validates API key, warms LTP cache.
        2. ``get_ltp(sym)`` — cached REST call to ``/price``.
        3. ``get_candles(sym)`` — REST call to ``/time_series``.
        4. ``get_tick_generator(sym)`` — polls ``/price`` at interval.
        5. ``disconnect()`` — stops polling threads.
    """

    def __init__(self, api_key: str = None, poll_interval: float = 2.0):
        self._api_key = api_key or os.getenv("TWELVEDATA_API_KEY", "")
        self._poll_interval = max(poll_interval, 1.0)
        self._connected = False
        self._symbols: list[str] = []
        self._subscribers: dict[str, list[Callable]] = {}

        # LTP cache: {symbol: (price, timestamp)}
        self._ltp_cache: dict[str, tuple[float, float]] = {}
        self._cache_lock = threading.Lock()

        # Polling control
        self._stop_event = threading.Event()
        self._poll_threads: list[threading.Thread] = []

        # Rate-limit tracking
        self._call_timestamps: list[float] = []
        self._rate_lock = threading.Lock()

        # Session for connection reuse
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "AlphaSync/1.0"})

    # ── Identity ──────────────────────────────────────────────

    @property
    def name(self) -> str:
        return "TwelveData-Live"

    @property
    def mode(self) -> str:
        return "LIVE_DATA"

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ── Lifecycle ─────────────────────────────────────────────

    def connect(self, symbols: list[str]) -> bool:
        """Validate API key and warm the LTP cache for *symbols*.

        Returns ``False`` if the key is missing or the first API call fails.
        """
        if not self._api_key:
            logger.warning("LiveProvider: TWELVEDATA_API_KEY not set")
            return False

        self._symbols = symbols
        self._stop_event.clear()

        # Test connectivity with a simple /price call
        test_sym = self._to_twelve_symbol(symbols[0]) if symbols else "RELIANCE:NSE"
        try:
            resp = self._api_get("/price", {"symbol": test_sym})
            if resp is None or "price" not in resp:
                logger.warning("LiveProvider: API test failed for %s", test_sym)
                return False
        except Exception as exc:
            logger.warning("LiveProvider: connect failed -- %s", exc)
            return False

        # Warm cache for all symbols
        for sym in symbols:
            try:
                self._refresh_ltp(sym)
            except Exception:
                pass

        self._connected = True
        logger.info("LiveProvider connected -- %d symbols via TwelveData", len(symbols))
        return True

    def disconnect(self) -> None:
        self._stop_event.set()
        self._connected = False
        for t in self._poll_threads:
            t.join(timeout=3)
        self._poll_threads.clear()
        self._subscribers.clear()
        self._ltp_cache.clear()
        try:
            self._session.close()
        except Exception:
            pass
        logger.info("LiveProvider disconnected")

    # ── Data retrieval ────────────────────────────────────────

    def get_ltp(self, symbol: str) -> Optional[float]:
        """Return cached LTP, refreshing if stale."""
        with self._cache_lock:
            cached = self._ltp_cache.get(symbol)
            if cached and (time.time() - cached[1]) < _CACHE_TTL_SEC:
                return cached[0]

        # Refresh
        try:
            return self._refresh_ltp(symbol)
        except Exception as exc:
            logger.debug("LiveProvider get_ltp error for %s: %s", symbol, exc)
            # Return stale value if available
            with self._cache_lock:
                cached = self._ltp_cache.get(symbol)
                return cached[0] if cached else None

    def get_candles(
        self,
        symbol: str,
        interval: str = "1day",
        outputsize: int = 250,
    ) -> list[dict]:
        """Fetch OHLCV from TwelveData ``/time_series`` endpoint.

        Parameters
        ----------
        interval : str
            TwelveData interval: ``1min``, ``5min``, ``15min``, ``1h``, ``1day``.
        outputsize : int
            Number of candles (max 5000 on paid, 30 on free).
        """
        td_sym = self._to_twelve_symbol(symbol)
        params = {
            "symbol": td_sym,
            "interval": interval,
            "outputsize": min(outputsize, 250),
            "format": "JSON",
        }
        try:
            data = self._api_get("/time_series", params)
            if not data or "values" not in data:
                logger.warning("LiveProvider: no candle data for %s", symbol)
                return []

            candles = []
            for v in reversed(data["values"]):  # oldest first
                candles.append(
                    {
                        "timestamp": v.get("datetime", ""),
                        "open": float(v.get("open", 0)),
                        "high": float(v.get("high", 0)),
                        "low": float(v.get("low", 0)),
                        "close": float(v.get("close", 0)),
                        "volume": float(v.get("volume", 0)),
                    }
                )
            return candles
        except Exception as exc:
            logger.warning("LiveProvider get_candles error for %s: %s", symbol, exc)
            return []

    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Poll ``/price`` at ``_poll_interval`` and yield tick dicts.

        In a real WebSocket integration this would be event-driven.
        For REST-based TwelveData, polling is the practical approach.
        """
        td_sym = self._to_twelve_symbol(symbol)
        prev_price = self.get_ltp(symbol) or 0.0

        while not self._stop_event.is_set():
            try:
                resp = self._api_get("/price", {"symbol": td_sym})
                if resp and "price" in resp:
                    price = float(resp["price"])
                    with self._cache_lock:
                        self._ltp_cache[symbol] = (price, time.time())
                    change_pct = (
                        ((price - prev_price) / prev_price * 100) if prev_price else 0
                    )
                    prev_price = price
                    yield {
                        "symbol": symbol,
                        "price": round(price, 2),
                        "open": round(price, 2),
                        "high": round(price, 2),
                        "low": round(price, 2),
                        "close": round(price, 2),
                        "volume": 0,
                        "change_pct": round(change_pct, 4),
                    }
            except Exception as exc:
                logger.debug("LiveProvider tick poll error: %s", exc)

            # Respect rate limits
            time.sleep(self._poll_interval)

    # ── Streaming ─────────────────────────────────────────────

    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        for sym in symbols:
            self._subscribers.setdefault(sym, []).append(on_tick)

        # Start a background poller thread for subscribed symbols
        if not any(t.is_alive() for t in self._poll_threads):
            t = threading.Thread(
                target=self._poll_loop, daemon=True, name="TwelveData-poller"
            )
            t.start()
            self._poll_threads.append(t)

    def unsubscribe(self, symbols: list[str]) -> None:
        for sym in symbols:
            self._subscribers.pop(sym, None)

    # ── Health ────────────────────────────────────────────────

    def health_check(self) -> dict:
        base = super().health_check()
        base["api_key_set"] = bool(self._api_key)
        base["cached_symbols"] = len(self._ltp_cache)
        base["rate_calls_last_min"] = self._recent_call_count()
        return base

    # ── Internal helpers ──────────────────────────────────────

    def _refresh_ltp(self, symbol: str) -> float:
        """Fetch and cache the latest price for *symbol*."""
        td_sym = self._to_twelve_symbol(symbol)
        resp = self._api_get("/price", {"symbol": td_sym})
        if resp and "price" in resp:
            price = float(resp["price"])
            with self._cache_lock:
                self._ltp_cache[symbol] = (price, time.time())
            return price
        raise ValueError(f"No price data for {symbol}")

    def _api_get(self, endpoint: str, params: dict) -> Optional[dict]:
        """Make a rate-limited GET request to TwelveData."""
        self._enforce_rate_limit()
        params["apikey"] = self._api_key
        url = f"{_TWELVE_BASE}{endpoint}"
        try:
            resp = self._session.get(url, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            if data.get("status") == "error":
                logger.warning("TwelveData API error: %s", data.get("message", ""))
                return None
            return data
        except requests.exceptions.Timeout:
            logger.warning("TwelveData timeout on %s", endpoint)
            return None
        except requests.exceptions.RequestException as exc:
            logger.warning("TwelveData request error: %s", exc)
            return None

    def _enforce_rate_limit(self) -> None:
        """Block if we've exceeded 8 calls/minute (free tier)."""
        with self._rate_lock:
            now = time.time()
            # Prune old timestamps
            self._call_timestamps = [t for t in self._call_timestamps if now - t < 60]
            if len(self._call_timestamps) >= 7:  # leave 1 buffer
                wait = 60 - (now - self._call_timestamps[0])
                if wait > 0:
                    logger.debug("Rate limit: sleeping %.1fs", wait)
                    time.sleep(wait)
            self._call_timestamps.append(time.time())

    def _recent_call_count(self) -> int:
        with self._rate_lock:
            now = time.time()
            return sum(1 for t in self._call_timestamps if now - t < 60)

    def _poll_loop(self) -> None:
        """Background thread: poll LTP for all subscribed symbols."""
        while not self._stop_event.is_set():
            for sym, callbacks in list(self._subscribers.items()):
                if self._stop_event.is_set():
                    break
                try:
                    price = self._refresh_ltp(sym)
                    tick = {
                        "symbol": sym,
                        "price": round(price, 2),
                        "open": round(price, 2),
                        "high": round(price, 2),
                        "low": round(price, 2),
                        "close": round(price, 2),
                        "volume": 0,
                        "change_pct": 0.0,
                    }
                    for cb in callbacks:
                        try:
                            cb(tick)
                        except Exception as exc:
                            logger.debug("Subscriber callback error: %s", exc)
                except Exception as exc:
                    logger.debug("Poll loop error for %s: %s", sym, exc)
            self._stop_event.wait(self._poll_interval)

    @staticmethod
    def _to_twelve_symbol(symbol: str) -> str:
        """Convert ``RELIANCE.NS`` to ``RELIANCE:NSE`` for TwelveData."""
        if symbol.endswith(".NS"):
            return symbol.replace(".NS", ":NSE")
        if symbol.endswith(".BO"):
            return symbol.replace(".BO", ":BSE")
        return symbol
