"""
app/market_data/fallback_manager.py
====================================
FallbackManager — intelligent provider routing with automatic failover.

Strategy:
    1. If ``LIVE_DATA=true`` and ``TWELVEDATA_API_KEY`` is set:
         → try LiveProvider first
    2. If LiveProvider fails to connect, or any API call returns error:
         → automatically switch to SimulationProvider
    3. Periodically attempt to reconnect to LiveProvider (every 5 minutes)

The rest of the system only sees FallbackManager — it exposes the same
BaseProvider interface, routing calls to whichever provider is active.

Thread-safe: all state transitions are protected by a lock.
"""

import logging
import threading
import time
from typing import Callable, Generator, Optional

from app.market_data.base_provider import BaseProvider
from app.market_data.simulation_provider import SimulationProvider
from app.market_data.live_provider import LiveProvider

logger = logging.getLogger(__name__)

_RECONNECT_INTERVAL = 300  # seconds between re-connection attempts


class FallbackManager(BaseProvider):
    """Routes data requests through the best available provider.

    Exposes the ``BaseProvider`` contract.  Internally manages a primary
    (LiveProvider) and fallback (SimulationProvider) and transparently
    switches between them.

    Usage::

        mgr = FallbackManager(api_key="...", symbols=["RELIANCE.NS"])
        mgr.connect(symbols)
        candles = mgr.get_candles("RELIANCE.NS")
    """

    def __init__(
        self,
        api_key: str = "",
        live_data_enabled: bool = False,
        data_dir: str = None,
        poll_interval: float = 2.0,
    ):
        self._api_key = api_key
        self._live_enabled = live_data_enabled and bool(api_key)
        self._data_dir = data_dir
        self._poll_interval = poll_interval

        # Providers
        self._sim = SimulationProvider(data_dir=data_dir)
        self._live: Optional[LiveProvider] = None
        self._active: BaseProvider = self._sim  # start with sim

        self._symbols: list[str] = []
        self._connected = False
        self._lock = threading.Lock()
        self._reconnect_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

        # Failure tracking
        self._consecutive_failures = 0
        self._last_failure_time = 0.0
        self._max_failures_before_fallback = 3

    # ── Identity ──────────────────────────────────────────────

    @property
    def name(self) -> str:
        with self._lock:
            return f"FallbackManager({self._active.name})"

    @property
    def mode(self) -> str:
        with self._lock:
            return self._active.mode

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._connected and self._active.is_connected

    @property
    def active_provider(self) -> BaseProvider:
        """Expose the currently active provider (for diagnostics)."""
        with self._lock:
            return self._active

    @property
    def active_provider_name(self) -> str:
        """Return the name of the currently active provider."""
        with self._lock:
            return self._active.name if self._active else "none"

    # ── Lifecycle ─────────────────────────────────────────────

    def connect(self, symbols: list[str]) -> bool:
        """Connect the best available provider.

        If live is enabled, try LiveProvider first.  On failure, fall back
        to SimulationProvider (which always succeeds).
        """
        self._symbols = symbols
        self._stop_event.clear()

        with self._lock:
            if self._live_enabled:
                logger.info("FallbackManager: attempting LiveProvider (TwelveData)")
                self._live = LiveProvider(
                    api_key=self._api_key,
                    poll_interval=self._poll_interval,
                )
                if self._live.connect(symbols):
                    self._active = self._live
                    self._connected = True
                    self._consecutive_failures = 0
                    logger.info("FallbackManager: LiveProvider connected")
                    return True
                else:
                    logger.warning(
                        "FallbackManager: LiveProvider failed — falling back to SIM"
                    )
                    self._live.disconnect()

            # Fallback to simulation
            self._sim.connect(symbols)
            self._active = self._sim
            self._connected = True
            logger.info("FallbackManager: SimulationProvider active")

            # Start reconnection attempts if live was requested but failed
            if self._live_enabled:
                self._start_reconnect_thread()

        return True

    def disconnect(self) -> None:
        self._stop_event.set()
        with self._lock:
            if self._live:
                self._live.disconnect()
            self._sim.disconnect()
            self._connected = False

        if self._reconnect_thread and self._reconnect_thread.is_alive():
            self._reconnect_thread.join(timeout=5)
        logger.info("FallbackManager disconnected")

    # ── Data retrieval (delegated) ────────────────────────────

    def get_ltp(self, symbol: str) -> Optional[float]:
        return self._safe_call(lambda p: p.get_ltp(symbol))

    def get_candles(
        self,
        symbol: str,
        interval: str = "1day",
        outputsize: int = 250,
    ) -> list[dict]:
        result = self._safe_call(lambda p: p.get_candles(symbol, interval, outputsize))
        return result if result else []

    def get_tick_generator(self, symbol: str) -> Generator[dict, None, None]:
        """Return a tick generator from the active provider.

        If the active provider's generator raises, switch to fallback.
        """
        with self._lock:
            provider = self._active

        gen = provider.get_tick_generator(symbol)
        while True:
            try:
                tick = next(gen)
                self._record_success()
                yield tick
            except StopIteration:
                return
            except Exception as exc:
                logger.warning("FallbackManager: tick generator error -- %s", exc)
                self._record_failure()
                # Switch to fallback and get a new generator
                with self._lock:
                    if self._active != self._sim:
                        self._switch_to_sim("tick_generator error")
                    provider = self._active
                gen = provider.get_tick_generator(symbol)

    # ── Streaming ─────────────────────────────────────────────

    def subscribe(self, symbols: list[str], on_tick: Callable[[dict], None]) -> None:
        with self._lock:
            self._active.subscribe(symbols, on_tick)

    def unsubscribe(self, symbols: list[str]) -> None:
        with self._lock:
            self._active.unsubscribe(symbols)

    # ── Health ────────────────────────────────────────────────

    def health_check(self) -> dict:
        with self._lock:
            active_health = self._active.health_check()
        return {
            **active_health,
            "fallback_manager": True,
            "live_enabled": self._live_enabled,
            "consecutive_failures": self._consecutive_failures,
            "sim_available": self._sim.is_connected,
            "live_available": self._live.is_connected if self._live else False,
        }

    # ── Internal helpers ──────────────────────────────────────

    def _safe_call(self, fn, fallback_val=None):
        """Execute *fn(provider)* on the active provider; switch on failure."""
        with self._lock:
            provider = self._active

        try:
            result = fn(provider)
            self._record_success()
            return result
        except Exception as exc:
            logger.warning("FallbackManager: provider error -- %s", exc)
            self._record_failure()

            # If we were using live, switch to sim and retry
            with self._lock:
                if self._active != self._sim:
                    self._switch_to_sim(str(exc))
                    provider = self._active

            try:
                return fn(provider)
            except Exception:
                return fallback_val

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0

    def _record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            self._last_failure_time = time.time()
            if self._consecutive_failures >= self._max_failures_before_fallback:
                if self._active != self._sim:
                    self._switch_to_sim(
                        f"{self._consecutive_failures} consecutive failures"
                    )

    def _switch_to_sim(self, reason: str) -> None:
        """Switch active provider to SimulationProvider.

        MUST be called with ``self._lock`` held.
        """
        logger.warning("FallbackManager: switching to SIM -- reason: %s", reason)
        if self._live:
            try:
                self._live.disconnect()
            except Exception:
                pass
        if not self._sim.is_connected:
            self._sim.connect(self._symbols)
        self._active = self._sim
        self._consecutive_failures = 0

    def _start_reconnect_thread(self) -> None:
        """Background thread that periodically tries to reconnect LiveProvider."""
        if self._reconnect_thread and self._reconnect_thread.is_alive():
            return

        def _reconnect_loop():
            while not self._stop_event.is_set():
                self._stop_event.wait(_RECONNECT_INTERVAL)
                if self._stop_event.is_set():
                    break

                with self._lock:
                    if self._active != self._sim:
                        continue  # already on live

                logger.info("FallbackManager: attempting LiveProvider reconnection...")
                try:
                    new_live = LiveProvider(
                        api_key=self._api_key,
                        poll_interval=self._poll_interval,
                    )
                    if new_live.connect(self._symbols):
                        with self._lock:
                            old_live = self._live
                            self._live = new_live
                            self._active = new_live
                            self._consecutive_failures = 0
                        if old_live:
                            old_live.disconnect()
                        logger.info("FallbackManager: LiveProvider reconnected!")
                    else:
                        new_live.disconnect()
                        logger.info(
                            "FallbackManager: reconnection failed, staying on SIM"
                        )
                except Exception as exc:
                    logger.debug("FallbackManager: reconnection error -- %s", exc)

        self._reconnect_thread = threading.Thread(
            target=_reconnect_loop, daemon=True, name="FallbackManager-reconnect"
        )
        self._reconnect_thread.start()
