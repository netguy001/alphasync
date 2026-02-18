"""
app/risk/risk_manager.py
========================
Portfolio-level risk engine.

Runs on a scheduled interval (NOT per-tick) to enforce risk limits.
Publishes RISK_BREACH, DRAWDOWN_ALERT, or KILL_SWITCH events
when thresholds are crossed.

Risk checks (defense-in-depth):
    Layer 1: OrderValidator (per-order, in broker/)
    Layer 2: RiskManager (this class — portfolio-wide)
    Layer 3: Circuit breakers (auto-halt on extreme conditions)

Metrics maintained in real-time:
    - Max drawdown (running high-water mark)
    - Daily PnL
    - Symbol concentration
    - Total exposure % = open_position_value / available_capital
    - VaR (parametric, 95% confidence)

Scheduling:
    Risk checks run at a fixed interval (default 1s) via a background
    thread, NOT on every tick.  This prevents hot-path latency and
    duplicated work when multiple symbols tick simultaneously.
"""

import enum
import logging
import math
import threading
import time
from collections import defaultdict
from typing import Optional

from app.core.event_bus import EventBus
from app.core.events import Event, EventType, risk_event

logger = logging.getLogger(__name__)


class RiskState(enum.Enum):
    """Risk state machine states."""

    NORMAL = "NORMAL"
    WARNING = "WARNING"
    HALTED = "HALTED"


class RiskManager:
    """
    Portfolio-level risk engine.

    Instantiated once per session.  Risk checks run on a background
    timer (default 1s) instead of per-tick to reduce overhead.
    Can VETO signals by publishing SIGNAL_REJECTED.

    Usage::

        risk_mgr = RiskManager(bus=event_bus, capital_mgr=capital_mgr)
        risk_mgr.start()   # start background risk monitor
        risk_mgr.stop()    # stop it
    """

    def __init__(
        self,
        bus: Optional[EventBus] = None,
        capital_mgr=None,
        state_manager=None,
        max_drawdown_pct: float = 10.0,
        max_daily_loss_pct: float = 5.0,
        max_exposure_pct: float = 100.0,
        max_symbol_concentration: float = 0.25,
        max_sector_concentration: float = 0.40,
        max_correlated_exposure: float = 0.60,
        var_confidence: float = 0.95,
        var_lookback: int = 252,
        risk_check_interval: float = 1.0,
    ):
        self._bus = bus
        self._capital = capital_mgr
        self._state_manager = state_manager  # EngineStateManager

        # Circuit breaker thresholds
        self._max_drawdown_pct = max_drawdown_pct
        self._max_daily_loss_pct = max_daily_loss_pct
        self._max_exposure_pct = max_exposure_pct
        self._max_symbol_concentration = max_symbol_concentration
        self._max_sector_concentration = max_sector_concentration
        self._max_correlated_exposure = max_correlated_exposure
        self._var_confidence = var_confidence
        self._var_lookback = var_lookback
        self._risk_check_interval = risk_check_interval

        # State (guarded by _lock)
        self._lock = threading.Lock()
        self._peak_equity: float = 0.0
        self._current_drawdown: float = 0.0
        self._daily_starting_equity: float = 0.0
        self._daily_pnl: float = 0.0
        self._var_95: float = 0.0
        self._returns_buffer: list[float] = []
        self._last_equity: float = 0.0
        self._breaches: list[dict] = []
        self._alerts_today: int = 0
        self._kill_switch_triggered: bool = False
        self._current_exposure_pct: float = 0.0

        # Symbol-level tracking
        self._symbol_exposures: dict[str, float] = {}
        self._tick_count: int = 0

        # Risk state machine
        self._risk_state: RiskState = RiskState.NORMAL
        self._trading_locked: bool = False

        # Log-once tracking: prevents repeated warnings for same breach
        self._logged_breaches: set[str] = set()  # e.g. {'DAILY_LOSS', 'EXPOSURE'}

        # Last prices cache (updated by on_tick)
        self._last_prices: dict[str, float] = {}

        # Background risk monitor thread
        self._monitor_thread: Optional[threading.Thread] = None
        self._monitor_stop = threading.Event()

        # Initialize from capital manager
        if capital_mgr:
            initial = capital_mgr.initial_capital
            self._peak_equity = initial
            self._daily_starting_equity = initial
            self._last_equity = initial

        # Auto-subscribe to EventBus
        if bus:
            bus.subscribe(EventType.TICK, self.on_tick, priority=5)
            bus.subscribe(EventType.SIGNAL, self.validate_signal, priority=5)
            bus.subscribe(EventType.ORDER_FILLED, self.on_fill, priority=5)

    # ── Background risk monitor ──────────────────────────────

    def start(self) -> None:
        """Start the background risk monitor thread."""
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()
        self._monitor_thread = threading.Thread(
            target=self._risk_monitor_loop,
            name="RiskMonitor",
            daemon=True,
        )
        self._monitor_thread.start()
        logger.info(
            "RiskManager: background monitor started (interval=%.1fs)",
            self._risk_check_interval,
        )

    def stop(self) -> None:
        """Stop the background risk monitor thread."""
        self._monitor_stop.set()
        if self._monitor_thread:
            self._monitor_thread.join(timeout=3.0)
            self._monitor_thread = None
        logger.info("RiskManager: background monitor stopped")

    def _risk_monitor_loop(self) -> None:
        """Background thread: run risk checks at fixed interval."""
        while not self._monitor_stop.is_set():
            try:
                self._run_risk_checks()
            except Exception as exc:
                logger.error("Risk monitor error: %s", exc)
            self._monitor_stop.wait(self._risk_check_interval)

    def _run_risk_checks(self) -> None:
        """
        Periodic risk checks — runs every N seconds, NOT per tick.

        Checks:
            1. Drawdown vs max_drawdown_pct
            2. Daily loss vs max_daily_loss_pct
            3. Exposure vs max_exposure_pct
        """
        if not self._capital:
            return

        # Get current equity
        try:
            total_equity = self._capital.get_equity(current_prices=self._last_prices)
        except (AttributeError, Exception):
            total_equity = getattr(self._capital, "_available_capital", 0) + getattr(
                self._capital, "realised_pnl", 0
            )

        if total_equity <= 0:
            return

        with self._lock:
            # Update peak & drawdown
            if total_equity > self._peak_equity:
                self._peak_equity = total_equity

            if self._peak_equity > 0:
                self._current_drawdown = (
                    (self._peak_equity - total_equity) / self._peak_equity * 100
                )

            # Update daily PnL
            if self._daily_starting_equity > 0:
                self._daily_pnl = total_equity - self._daily_starting_equity

            # Compute exposure: used_margin / total_equity (NOT raw capital)
            used_margin = self._capital.used_margin
            if total_equity > 0:
                self._current_exposure_pct = min(
                    (used_margin / total_equity) * 100, 100.0
                )
            else:
                self._current_exposure_pct = 100.0 if used_margin > 0 else 0.0

            # VaR update (every check cycle)
            if self._last_equity > 0:
                ret = (total_equity - self._last_equity) / self._last_equity
                self._returns_buffer.append(ret)
                if len(self._returns_buffer) > self._var_lookback:
                    self._returns_buffer = self._returns_buffer[-self._var_lookback :]
                self._var_95 = self._compute_var(total_equity)
            self._last_equity = total_equity

            # ── Circuit breakers ─────────────────────────────

            # Max drawdown
            if self._current_drawdown >= self._max_drawdown_pct:
                if not self._kill_switch_triggered:
                    self._kill_switch_triggered = True
                    breach = {
                        "type": "MAX_DRAWDOWN",
                        "value": round(self._current_drawdown, 2),
                        "limit": self._max_drawdown_pct,
                        "timestamp": time.time(),
                    }
                    self._breaches.append(breach)

        # Publish events OUTSIDE the lock
        if self._kill_switch_triggered:
            # Check if we just triggered (breach list has it)
            with self._lock:
                just_triggered = (
                    len(self._breaches) > 0
                    and self._breaches[-1].get("type") == "MAX_DRAWDOWN"
                    and time.time() - self._breaches[-1].get("timestamp", 0)
                    < self._risk_check_interval * 2
                )
            if just_triggered:
                logger.critical(
                    "RISK BREACH: Drawdown %.1f%% >= limit %.1f%%",
                    self._current_drawdown,
                    self._max_drawdown_pct,
                )
                if self._bus:
                    self._bus.publish(
                        risk_event(
                            EventType.KILL_SWITCH,
                            reason=f"Max drawdown {self._current_drawdown:.1f}% >= {self._max_drawdown_pct}%",
                            details={"type": "MAX_DRAWDOWN"},
                        )
                    )
                # Tell EngineStateManager
                if self._state_manager:
                    self._state_manager.activate_circuit_breaker(
                        f"Drawdown {self._current_drawdown:.1f}%"
                    )

        # Daily loss check
        with self._lock:
            daily_loss_pct = 0.0
            if self._daily_starting_equity > 0:
                daily_loss_pct = (
                    abs(min(self._daily_pnl, 0)) / self._daily_starting_equity * 100
                )
            exposure_pct = self._current_exposure_pct

        # --- Hard kill-switch: daily loss >= limit ---
        if daily_loss_pct >= self._max_daily_loss_pct:
            if "DAILY_LOSS" not in self._logged_breaches:
                self._logged_breaches.add("DAILY_LOSS")
                logger.critical(
                    "RISK BREACH: Daily loss %.1f%% >= limit %.1f%% — HALTING ENGINE",
                    daily_loss_pct,
                    self._max_daily_loss_pct,
                )
                self._activate_kill_switch(
                    f"Daily loss {daily_loss_pct:.1f}% >= {self._max_daily_loss_pct}%",
                    breach_type="DAILY_LOSS",
                    value=round(daily_loss_pct, 2),
                )
        else:
            # Clear the flag when condition resolves
            self._logged_breaches.discard("DAILY_LOSS")

        # Exposure check (warning-level, log once)
        if exposure_pct > self._max_exposure_pct:
            if "EXPOSURE" not in self._logged_breaches:
                self._logged_breaches.add("EXPOSURE")
                logger.warning(
                    "RISK: Exposure %.1f%% > max %.1f%%",
                    exposure_pct,
                    self._max_exposure_pct,
                )
                self._transition_risk_state(RiskState.WARNING)
                if self._bus:
                    self._bus.publish(
                        risk_event(
                            EventType.EXPOSURE_WARNING,
                            reason=f"Exposure {exposure_pct:.1f}% > {self._max_exposure_pct}%",
                            details={"exposure_pct": round(exposure_pct, 2)},
                        )
                    )
        else:
            if "EXPOSURE" in self._logged_breaches:
                self._logged_breaches.discard("EXPOSURE")
                # If no other warnings, return to NORMAL
                if (
                    self._risk_state == RiskState.WARNING
                    and not self._kill_switch_triggered
                ):
                    self._transition_risk_state(RiskState.NORMAL)

    # ── Kill-switch activation ────────────────────────────────

    def _activate_kill_switch(
        self, reason: str, breach_type: str = "", value: float = 0.0
    ) -> None:
        """Hard kill-switch: stop engine, lock trading, notify frontend."""
        with self._lock:
            if self._trading_locked:
                return  # already locked
            self._kill_switch_triggered = True
            self._trading_locked = True
            self._breaches.append(
                {
                    "type": breach_type,
                    "value": value,
                    "reason": reason,
                    "timestamp": time.time(),
                }
            )

        self._transition_risk_state(RiskState.HALTED)

        # Tell EngineStateManager to activate circuit breaker
        if self._state_manager:
            self._state_manager.activate_circuit_breaker(reason)

        # Publish KILL_SWITCH event for engine to stop
        if self._bus:
            self._bus.publish(
                risk_event(
                    EventType.KILL_SWITCH,
                    reason=reason,
                    details={"type": breach_type, "trading_locked": True},
                )
            )

    def _transition_risk_state(self, new_state: RiskState) -> None:
        """Transition risk state machine and broadcast change."""
        if self._risk_state == new_state:
            return
        old = self._risk_state
        self._risk_state = new_state
        logger.info("Risk state: %s -> %s", old.value, new_state.value)

    @property
    def risk_state(self) -> RiskState:
        return self._risk_state

    @property
    def trading_locked(self) -> bool:
        with self._lock:
            return self._trading_locked

    # ── Tick processing (lightweight — just cache price) ─────

    def on_tick(self, event: Event) -> None:
        """
        Cache latest price per symbol.

        Heavy risk checks are NOT done here — they run on the
        background timer thread instead.
        """
        self._tick_count += 1
        symbol = event.symbol
        price = event.data.get("price", 0)
        if symbol and price > 0:
            self._last_prices[symbol] = price

    # ── Signal validation ────────────────────────────────────

    def validate_signal(self, event: Event) -> None:
        """
        Pre-execution risk gate.  Can VETO a signal by publishing
        SIGNAL_REJECTED.

        Called at priority 5 (before EMS at priority 10).
        """
        # Check EngineStateManager first
        if self._state_manager and not self._state_manager.can_accept_orders:
            if self._bus:
                self._bus.publish(
                    risk_event(
                        EventType.SIGNAL_REJECTED,
                        reason="Engine not accepting orders (state: %s)"
                        % repr(self._state_manager),
                        details={"signal": event.data},
                    )
                )
            return

        if self._kill_switch_triggered or self._trading_locked:
            if self._bus:
                self._bus.publish(
                    risk_event(
                        EventType.SIGNAL_REJECTED,
                        reason="Trading locked — kill switch active",
                        details={"signal": event.data},
                    )
                )
            return

        signal = event.data
        symbol = event.symbol or signal.get("symbol", "")

        if not self._capital:
            return

        # Check exposure limit
        with self._lock:
            if self._current_exposure_pct > self._max_exposure_pct:
                if self._bus:
                    self._bus.publish(
                        risk_event(
                            EventType.SIGNAL_REJECTED,
                            reason=f"Exposure {self._current_exposure_pct:.1f}% > max {self._max_exposure_pct:.1f}%",
                            details={
                                "symbol": symbol,
                                "exposure_pct": self._current_exposure_pct,
                            },
                        )
                    )
                return

        # Check symbol concentration
        try:
            positions = self._capital.get_positions()
            available = self._capital.available_capital
            total_base = self._capital.initial_capital + self._capital.realised_pnl
            if total_base > 0 and positions:
                symbol_value = 0
                pos = positions.get(symbol)
                if pos and pos.get("qty", 0) > 0:
                    symbol_value = abs(pos["qty"] * pos.get("avg_price", 0))
                concentration = symbol_value / total_base
                if concentration >= self._max_symbol_concentration:
                    if self._bus:
                        self._bus.publish(
                            risk_event(
                                EventType.SIGNAL_REJECTED,
                                reason=f"Symbol concentration {concentration:.0%} >= {self._max_symbol_concentration:.0%}",
                                details={
                                    "symbol": symbol,
                                    "concentration": concentration,
                                },
                            )
                        )
                    return
        except Exception:
            pass  # Don't block signal if risk check itself fails

    # ── Order fill processing ────────────────────────────────

    def on_fill(self, event: Event) -> None:
        """Update tracking after an order fill."""
        # Refresh symbol exposures
        if self._capital:
            try:
                positions = self._capital.get_positions()
                with self._lock:
                    self._symbol_exposures.clear()
                    for sym, pos in positions.items():
                        val = abs(pos.get("qty", 0) * pos.get("avg_price", 0))
                        if val > 0:
                            self._symbol_exposures[sym] = val
            except Exception:
                pass

    # ── VaR calculation ──────────────────────────────────────

    def _compute_var(self, current_equity: float) -> float:
        """
        Compute parametric Value-at-Risk (1-day, 95% confidence).

        Uses the assumption that returns are normally distributed.
        VaR = equity * z_score * daily_volatility
        """
        if len(self._returns_buffer) < 20:
            return 0.0

        import statistics

        try:
            mean = statistics.mean(self._returns_buffer)
            stdev = statistics.stdev(self._returns_buffer)
        except Exception:
            return 0.0

        if stdev <= 0:
            return 0.0

        # z-score for 95% confidence = 1.645
        z_score = 1.645
        var = current_equity * z_score * stdev
        return round(var, 2)

    # ── Daily reset ──────────────────────────────────────────

    def reset_daily(self, current_equity: float = 0) -> None:
        """Reset daily tracking (call at market open)."""
        if current_equity > 0:
            self._daily_starting_equity = current_equity
        self._daily_pnl = 0.0
        self._alerts_today = 0
        self._kill_switch_triggered = False
        self._trading_locked = False
        self._logged_breaches.clear()
        self._transition_risk_state(RiskState.NORMAL)
        logger.info("RiskManager: daily reset (equity=%.2f)", current_equity)

    # ── Dashboard ────────────────────────────────────────────

    @property
    def dashboard(self) -> dict:
        """Real-time risk dashboard data for UI."""
        with self._lock:
            return {
                "drawdown_pct": round(self._current_drawdown, 2),
                "peak_equity": round(self._peak_equity, 2),
                "var_95": round(self._var_95, 2),
                "daily_pnl": round(self._daily_pnl, 2),
                "exposure_pct": round(self._current_exposure_pct, 2),
                "max_exposure_limit": self._max_exposure_pct,
                "max_drawdown_limit": self._max_drawdown_pct,
                "max_daily_loss_limit": self._max_daily_loss_pct,
                "kill_switch_active": self._kill_switch_triggered,
                "trading_locked": self._trading_locked,
                "risk_state": self._risk_state.value,
                "symbol_exposures": dict(self._symbol_exposures),
                "breach_count": len(self._breaches),
                "recent_breaches": self._breaches[-5:] if self._breaches else [],
                "tick_count": self._tick_count,
            }
