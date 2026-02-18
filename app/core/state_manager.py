"""
app/core/state_manager.py
=========================
Thread-safe engine state manager.

Single source of truth for the engine's operational state.
All modules that place orders, generate signals, or run strategy
logic MUST check this before proceeding.

States:
    running          — normal operation, signals + orders flow
    paused           — soft pause; market data streams, no new orders
    emergency_stop   — hard stop from any state; no recovery without reset
    circuit_breaker_active — triggered by drawdown/risk breach; blocks orders

Thread safety:
    All state reads/writes go through a single threading.Lock.
    Properties are atomic — safe to read from tick loop, strategy thread,
    and Flask request threads concurrently.
"""

import logging
import threading
import time
from typing import Optional, Callable

logger = logging.getLogger(__name__)


class EngineStateManager:
    """
    Centralised, thread-safe engine state.

    Usage::

        state = EngineStateManager()
        state.set_running()

        # In any module before placing an order:
        if not state.can_trade:
            return

        # On circuit breaker:
        state.activate_circuit_breaker("Drawdown 10%")

        # On emergency:
        state.trigger_emergency_stop("Manual kill")
    """

    def __init__(self, on_state_change: Optional[Callable] = None):
        """
        Parameters
        ----------
        on_state_change : callable(state_dict) -> None
            Optional callback fired on every state transition.
            Use this to broadcast state changes via WebSocket.
        """
        self._lock = threading.Lock()
        self._running: bool = False
        self._paused: bool = False
        self._emergency_stop: bool = False
        self._circuit_breaker_active: bool = False
        self._circuit_breaker_reason: str = ""
        self._emergency_reason: str = ""
        self._last_state_change: float = 0.0
        self._on_state_change = on_state_change

    # ── Read-only properties (thread-safe) ───────────────────

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def emergency_stop(self) -> bool:
        with self._lock:
            return self._emergency_stop

    @property
    def circuit_breaker_active(self) -> bool:
        with self._lock:
            return self._circuit_breaker_active

    @property
    def can_trade(self) -> bool:
        """True only if running, not paused, no emergency, no circuit breaker."""
        with self._lock:
            return (
                self._running
                and not self._paused
                and not self._emergency_stop
                and not self._circuit_breaker_active
            )

    @property
    def can_accept_orders(self) -> bool:
        """Alias for can_trade — explicit name for order-gating code."""
        return self.can_trade

    # ── State transitions ────────────────────────────────────

    def set_running(self) -> None:
        """Transition to running state."""
        with self._lock:
            if self._emergency_stop:
                logger.warning(
                    "Cannot set running: emergency stop active (%s)",
                    self._emergency_reason,
                )
                return
            self._running = True
            self._paused = False
            self._last_state_change = time.time()
        logger.info("EngineStateManager -> RUNNING")
        self._notify()

    def set_stopped(self) -> None:
        """Transition to stopped state (normal stop)."""
        with self._lock:
            self._running = False
            self._paused = False
            self._last_state_change = time.time()
        logger.info("EngineStateManager -> STOPPED")
        self._notify()

    def set_paused(self, reason: str = "") -> None:
        """Soft pause — market data streams, no new orders."""
        with self._lock:
            self._paused = True
            self._last_state_change = time.time()
        logger.info("EngineStateManager -> PAUSED (%s)", reason or "user")
        self._notify()

    def resume(self) -> None:
        """Resume from paused state."""
        with self._lock:
            if self._emergency_stop:
                logger.warning("Cannot resume: emergency stop active")
                return
            if self._circuit_breaker_active:
                logger.warning("Cannot resume: circuit breaker active")
                return
            self._paused = False
            self._last_state_change = time.time()
        logger.info("EngineStateManager -> RESUMED")
        self._notify()

    def activate_circuit_breaker(self, reason: str) -> None:
        """
        Activate circuit breaker — blocks all new orders.

        This is idempotent: calling it multiple times with the same
        or different reasons does NOT spam logs. The flag is set once
        and stays set until explicitly reset.
        """
        with self._lock:
            if self._circuit_breaker_active:
                return  # already active — no log spam
            self._circuit_breaker_active = True
            self._circuit_breaker_reason = reason
            self._paused = True  # also pause the engine
            self._last_state_change = time.time()
        logger.critical("CIRCUIT BREAKER ACTIVATED: %s", reason)
        self._notify()

    def reset_circuit_breaker(self) -> None:
        """Manually reset circuit breaker (admin action)."""
        with self._lock:
            self._circuit_breaker_active = False
            self._circuit_breaker_reason = ""
            self._paused = False
            self._last_state_change = time.time()
        logger.info("Circuit breaker reset")
        self._notify()

    def trigger_emergency_stop(self, reason: str) -> None:
        """
        Hard emergency stop — blocks everything, requires manual reset.

        Idempotent: multiple calls do not spam logs.
        """
        with self._lock:
            if self._emergency_stop:
                return  # already stopped — no log spam
            self._emergency_stop = True
            self._emergency_reason = reason
            self._running = False
            self._paused = True
            self._circuit_breaker_active = True
            self._circuit_breaker_reason = reason
            self._last_state_change = time.time()
        logger.critical("EMERGENCY STOP: %s", reason)
        self._notify()

    def reset_emergency(self) -> None:
        """Full reset from emergency state (admin action)."""
        with self._lock:
            self._emergency_stop = False
            self._emergency_reason = ""
            self._circuit_breaker_active = False
            self._circuit_breaker_reason = ""
            self._paused = False
            self._running = False  # must explicitly start after reset
            self._last_state_change = time.time()
        logger.info("Emergency stop reset -- engine in STOPPED state")
        self._notify()

    # ── Notification ─────────────────────────────────────────

    def _notify(self) -> None:
        """Fire the on_state_change callback if set."""
        if self._on_state_change:
            try:
                self._on_state_change(self.snapshot)
            except Exception as exc:
                logger.debug("State change callback error: %s", exc)

    # ── Serialisation ────────────────────────────────────────

    @property
    def snapshot(self) -> dict:
        """Thread-safe snapshot of all state flags."""
        with self._lock:
            return {
                "running": self._running,
                "paused": self._paused,
                "emergency_stop": self._emergency_stop,
                "circuit_breaker_active": self._circuit_breaker_active,
                "circuit_breaker_reason": self._circuit_breaker_reason,
                "emergency_reason": self._emergency_reason,
                "can_trade": (
                    self._running
                    and not self._paused
                    and not self._emergency_stop
                    and not self._circuit_breaker_active
                ),
                "last_state_change": self._last_state_change,
            }

    def __repr__(self) -> str:
        s = self.snapshot
        flags = []
        if s["running"]:
            flags.append("RUNNING")
        if s["paused"]:
            flags.append("PAUSED")
        if s["emergency_stop"]:
            flags.append("EMERGENCY")
        if s["circuit_breaker_active"]:
            flags.append("CB")
        return f"<EngineStateManager [{' | '.join(flags) or 'STOPPED'}]>"
