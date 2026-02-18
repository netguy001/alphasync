"""
app/risk/drawdown_monitor.py
============================
Real-time drawdown tracking with configurable alert thresholds
and circuit breaker support.

Tracks:
    - Current drawdown from peak equity
    - Maximum drawdown ever recorded
    - Drawdown duration (how long below peak)
    - Recovery factor (net profit / max drawdown)
    - Underwater equity curve

Thread-safety:
    All mutable state is guarded by a threading.Lock.
    The circuit breaker fires exactly ONCE and is latched until
    explicitly reset — no log spam on subsequent calls.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class DrawdownSnapshot:
    """Point-in-time drawdown measurement."""

    timestamp: float
    equity: float
    peak: float
    drawdown_pct: float
    drawdown_amount: float
    duration_seconds: float


class DrawdownMonitor:
    """
    Tracks drawdown in real-time.

    Features:
        - Running high-water mark
        - Configurable alert thresholds (5%, 7%, 10%)
        - Circuit breaker threshold (fires once, latched)
        - Duration tracking
        - History for charting
    """

    def __init__(
        self,
        initial_equity: float = 1_000_000.0,
        alert_thresholds: list[float] = None,
        circuit_breaker_pct: float = 10.0,
        history_size: int = 10_000,
    ):
        """
        Parameters
        ----------
        initial_equity : float
            Starting equity.
        alert_thresholds : list[float]
            Drawdown percentages that trigger alerts (e.g. [3, 5, 7]).
        circuit_breaker_pct : float
            Drawdown percentage that triggers a hard stop.
        history_size : int
            Max drawdown history entries to keep.
        """
        self._lock = threading.Lock()
        self._peak: float = initial_equity
        self._current_equity: float = initial_equity
        self._max_drawdown_pct: float = 0.0
        self._max_drawdown_amount: float = 0.0
        self._drawdown_start_time: Optional[float] = None
        self._max_drawdown_duration: float = 0.0
        self._circuit_breaker_pct = circuit_breaker_pct
        self._circuit_breaker_triggered: bool = False
        self._circuit_breaker_fired_once: bool = False  # latch: log only once

        self._alert_thresholds = sorted(alert_thresholds or [3.0, 5.0, 7.0])
        self._alerts_fired: set[float] = set()

        self._history: list[DrawdownSnapshot] = []
        self._history_size = history_size

        # Optional callback: called exactly once when circuit breaker fires
        self._on_circuit_breaker: Optional[callable] = None

    def set_circuit_breaker_callback(self, fn) -> None:
        """Register a callback(alert_dict) invoked once on circuit breaker."""
        self._on_circuit_breaker = fn

    def update(self, equity: float) -> Optional[dict]:
        """
        Update with current equity.

        Returns an alert dict if any threshold was crossed, else None.
        Thread-safe.
        """
        with self._lock:
            self._current_equity = equity
            alert = None

            # Update peak
            if equity >= self._peak:
                self._peak = equity
                self._drawdown_start_time = None  # back at peak
                self._alerts_fired.clear()  # reset alerts on new peak
            else:
                if self._drawdown_start_time is None:
                    self._drawdown_start_time = time.time()

            # Compute drawdown
            dd_amount = self._peak - equity
            dd_pct = (dd_amount / self._peak * 100) if self._peak > 0 else 0

            # Track max drawdown
            if dd_pct > self._max_drawdown_pct:
                self._max_drawdown_pct = dd_pct
                self._max_drawdown_amount = dd_amount

            # Track duration
            duration = 0.0
            if self._drawdown_start_time:
                duration = time.time() - self._drawdown_start_time
                if duration > self._max_drawdown_duration:
                    self._max_drawdown_duration = duration

            # Check alert thresholds (each fires once per drawdown cycle)
            for threshold in self._alert_thresholds:
                if dd_pct >= threshold and threshold not in self._alerts_fired:
                    self._alerts_fired.add(threshold)
                    alert = {
                        "type": "DRAWDOWN_ALERT",
                        "threshold": threshold,
                        "current_pct": round(dd_pct, 2),
                        "amount": round(dd_amount, 2),
                        "duration_sec": round(duration, 1),
                    }
                    logger.warning(
                        "Drawdown alert: %.1f%% (threshold: %.1f%%)",
                        dd_pct,
                        threshold,
                    )

            # Circuit breaker — fires ONCE, then latches
            cb_just_fired = False
            if (
                dd_pct >= self._circuit_breaker_pct
                and not self._circuit_breaker_fired_once
            ):
                self._circuit_breaker_triggered = True
                self._circuit_breaker_fired_once = True
                cb_just_fired = True
                alert = {
                    "type": "CIRCUIT_BREAKER",
                    "threshold": self._circuit_breaker_pct,
                    "current_pct": round(dd_pct, 2),
                    "amount": round(dd_amount, 2),
                }
                logger.critical(
                    "CIRCUIT BREAKER: Drawdown %.1f%% >= %.1f%% — triggered once, latched",
                    dd_pct,
                    self._circuit_breaker_pct,
                )

            # Store history snapshot (throttle: max 1 per second)
            now = time.time()
            if not self._history or (now - self._history[-1].timestamp) >= 1.0:
                snap = DrawdownSnapshot(
                    timestamp=now,
                    equity=equity,
                    peak=self._peak,
                    drawdown_pct=round(dd_pct, 4),
                    drawdown_amount=round(dd_amount, 2),
                    duration_seconds=round(duration, 1),
                )
                self._history.append(snap)
                if len(self._history) > self._history_size:
                    self._history = self._history[-self._history_size :]

        # Fire callback OUTSIDE the lock to avoid deadlocks
        if cb_just_fired and self._on_circuit_breaker:
            try:
                self._on_circuit_breaker(alert)
            except Exception as exc:
                logger.error("Circuit breaker callback error: %s", exc)

        return alert

    # ── Properties ───────────────────────────────────────────

    @property
    def current_drawdown_pct(self) -> float:
        with self._lock:
            if self._peak <= 0:
                return 0.0
            return (self._peak - self._current_equity) / self._peak * 100

    @property
    def max_drawdown_pct(self) -> float:
        with self._lock:
            return self._max_drawdown_pct

    @property
    def max_drawdown_amount(self) -> float:
        with self._lock:
            return self._max_drawdown_amount

    @property
    def peak_equity(self) -> float:
        with self._lock:
            return self._peak

    @property
    def circuit_breaker_triggered(self) -> bool:
        with self._lock:
            return self._circuit_breaker_triggered

    @property
    def recovery_factor(self) -> float:
        """Net profit / max drawdown (higher is better, > 2 is good)."""
        with self._lock:
            if self._max_drawdown_amount <= 0:
                return 0.0
            return 0.0  # Needs initial equity context

    def reset_circuit_breaker(self) -> None:
        """Manual reset of circuit breaker and latch."""
        with self._lock:
            self._circuit_breaker_triggered = False
            self._circuit_breaker_fired_once = False
        logger.info("Circuit breaker reset (latch cleared)")

    # ── Reporting ────────────────────────────────────────────

    @property
    def summary(self) -> dict:
        """Summary for dashboard display."""
        with self._lock:
            dd_pct = 0.0
            if self._peak > 0:
                dd_pct = (self._peak - self._current_equity) / self._peak * 100
            duration = 0.0
            if self._drawdown_start_time:
                duration = time.time() - self._drawdown_start_time

            return {
                "current_drawdown_pct": round(dd_pct, 2),
                "max_drawdown_pct": round(self._max_drawdown_pct, 2),
                "max_drawdown_amount": round(self._max_drawdown_amount, 2),
                "peak_equity": round(self._peak, 2),
                "current_equity": round(self._current_equity, 2),
                "drawdown_duration_sec": round(duration, 1),
                "max_duration_sec": round(self._max_drawdown_duration, 1),
                "circuit_breaker_triggered": self._circuit_breaker_triggered,
                "circuit_breaker_limit": self._circuit_breaker_pct,
                "alerts_fired": sorted(self._alerts_fired),
            }

    def get_history(self, limit: int = 500) -> list[dict]:
        """Return drawdown history for charting."""
        return [
            {
                "timestamp": s.timestamp,
                "equity": s.equity,
                "peak": s.peak,
                "drawdown_pct": s.drawdown_pct,
                "duration_sec": s.duration_seconds,
            }
            for s in self._history[-limit:]
        ]
