"""
app/core/engine.py
==================
TradingEngine — the central orchestrator.

Wires all components via the EventBus and manages the tick lifecycle:

    DataFeed → tick → [TickStore, CandleAggregator]
                     → StrategyEngine → Signal
                     → RiskManager.validate_signal → vetted Signal
                     → ExecutionManager → Order
                     → SimulatedBroker → Fill
                     → CapitalManager → updated capital
                     → WebSocket channels → frontend

All communication between components happens through the EventBus,
except for the main tick loop which is explicit for latency control.

EngineStateManager is the single source of truth for whether the engine
can trade, accept orders, or is in emergency/circuit-breaker state.
All modules check ``state_manager.can_trade`` before proceeding.
"""

import logging
import threading
import time
from typing import Optional

from app.config import (
    INITIAL_CAPITAL,
    DEFAULT_SYMBOLS,
    DEFAULT_STRATEGY,
    TICK_INTERVAL_SEC,
    PNL_SNAPSHOT_INTERVAL,
    MODE,
    MAX_TOTAL_EXPOSURE_PERCENT,
)
from app.core.event_bus import EventBus
from app.core.events import EventType, tick_event, Event
from app.core.state_manager import EngineStateManager
from app.data_feed.tick_store import TickStore
from app.execution.ems import ExecutionManager
from app.execution.simulator import MarketSimulator
from app.risk.risk_manager import RiskManager
from app.risk.drawdown_monitor import DrawdownMonitor
from app.analytics.equity_curve import EquityCurveTracker
from app.ws.channels import ChannelManager

logger = logging.getLogger(__name__)


class TradingEngine:
    """
    Central orchestrator for the trading platform.

    Responsibilities:
        1. Initialise and wire all sub-components
        2. Subscribe EventBus listeners
        3. Drive the tick loop (demo mode) or attach to live feed
        4. Coordinate shutdown and state persistence

    Usage::

        engine = TradingEngine(socketio=sio)
        engine.initialise()       # wire components
        engine.start()            # begin tick loop
        # ... later ...
        engine.stop()
    """

    def __init__(self, socketio=None):
        # ── Core infrastructure ──────────────────────────────
        self.event_bus = EventBus()
        self.channel_manager = ChannelManager(socketio)
        self._socketio = socketio

        # ── Engine state (single source of truth) ────────────
        self.state_manager = EngineStateManager(
            on_state_change=self._on_engine_state_change,
        )

        # ── Market data ──────────────────────────────────────
        self.tick_store = TickStore(max_ticks_per_symbol=5000)

        # ── Execution ────────────────────────────────────────
        self.market_simulator = MarketSimulator()
        self.ems: Optional[ExecutionManager] = None

        # ── Risk ─────────────────────────────────────────────
        self.risk_manager: Optional[RiskManager] = None
        self.drawdown_monitor = DrawdownMonitor(
            initial_equity=INITIAL_CAPITAL,
            alert_thresholds=[2.0, 5.0, 8.0, 10.0],
            circuit_breaker_pct=10.0,
        )

        # Wire drawdown circuit breaker callback
        self.drawdown_monitor.set_circuit_breaker_callback(
            self._on_drawdown_circuit_breaker
        )

        # ── Analytics ────────────────────────────────────────
        self.equity_tracker = EquityCurveTracker(initial_capital=INITIAL_CAPITAL)

        # ── External components (set during initialise) ──────
        self._data_feed = None
        self._strategy_engine = None
        self._broker = None
        self._order_manager = None
        self._capital_manager = None
        self._engine_controller = None
        self._candle_aggregator_map: dict = {}

        # ── State ────────────────────────────────────────────
        self._running = False
        self._tick_thread: Optional[threading.Thread] = None
        self._tick_count = 0
        self._symbols: list[str] = list(DEFAULT_SYMBOLS)

    def initialise(
        self,
        data_feed=None,
        strategy_engine=None,
        broker=None,
        order_manager=None,
        capital_manager=None,
        engine_controller=None,
        order_validator=None,
    ) -> None:
        """
        Wire all components together.

        Accepts existing component instances (from main.py) so the engine
        can be integrated incrementally without rewriting everything at once.
        """
        self._data_feed = data_feed
        self._strategy_engine = strategy_engine
        self._broker = broker
        self._order_manager = order_manager
        self._capital_manager = capital_manager
        self._engine_controller = engine_controller

        # ── Create EMS ───────────────────────────────────────
        self.ems = ExecutionManager(
            bus=self.event_bus,
            simulator=self.market_simulator,
        )

        # ── Create RiskManager ───────────────────────────────
        self.risk_manager = RiskManager(
            bus=self.event_bus,
            capital_mgr=None,
            state_manager=self.state_manager,
            max_exposure_pct=MAX_TOTAL_EXPOSURE_PERCENT,
        )

        # Start background risk monitor (1-second interval)
        self.risk_manager.start()

        # ── Subscribe EventBus listeners ─────────────────────
        self._setup_event_subscriptions()

        logger.info(
            "TradingEngine initialised — mode=%s, symbols=%s",
            MODE,
            self._symbols,
        )

    def _setup_event_subscriptions(self) -> None:
        """Wire EventBus subscriptions for inter-component communication."""

        # Tick events → risk manager tracking
        self.event_bus.subscribe(
            EventType.TICK,
            self._on_tick_event,
            priority=10,
        )

        # Signal events → risk validation → EMS
        self.event_bus.subscribe(
            EventType.SIGNAL,
            self._on_signal_event,
            priority=20,
        )

        # Order events → channel manager broadcast
        self.event_bus.subscribe(
            EventType.ORDER_SUBMITTED,
            self._on_order_event,
            priority=50,
        )
        self.event_bus.subscribe(
            EventType.ORDER_FILLED,
            self._on_order_filled,
            priority=50,
        )
        self.event_bus.subscribe(
            EventType.ORDER_REJECTED,
            self._on_order_event,
            priority=50,
        )

        # Risk events → channel manager + logging
        self.event_bus.subscribe(
            EventType.RISK_BREACH,
            self._on_risk_alert,
            priority=5,
        )
        self.event_bus.subscribe(
            EventType.KILL_SWITCH,
            self._on_circuit_breaker,
            priority=1,
        )

        logger.debug("EventBus subscriptions configured")

    # ── Tick Processing ──────────────────────────────────────

    def process_tick(self, symbol: str, tick: dict) -> None:
        """
        Process a single tick through the full pipeline.

        Called by the tick loop (demo mode) or live feed callback.
        This is the main hot path — keep it fast.
        """
        if not self._running:
            return

        self._tick_count += 1

        # 1. Store tick
        self.tick_store.append(symbol, tick)

        # 2. Publish tick event to EventBus
        evt = tick_event(
            symbol, tick.get("ltp", tick.get("close", 0)), volume=tick.get("volume", 0)
        )
        self.event_bus.publish(evt)

        # 3. Equity tracking — capital_manager removed, equity is updated
        # from the tick loop's PnL snapshot (via drawdown_monitor.update)

        # 4. Broadcast to WebSocket channel
        self.channel_manager.publish_tick(symbol, tick)

        # 5. Periodic equity snapshot
        if self._tick_count % PNL_SNAPSHOT_INTERVAL == 0:
            self._take_equity_snapshot()

    def _take_equity_snapshot(self) -> None:
        """Persist an equity curve data point."""
        try:
            from app.db import storage

            equity = self.equity_tracker.current_equity
            peak = self.equity_tracker.peak_equity
            dd_pct = ((peak - equity) / peak * 100) if peak > 0 else 0

            storage.insert_equity_snapshot(
                {
                    "equity": equity,
                    "cash": equity,
                    "positions_value": 0,
                    "drawdown_pct": dd_pct,
                    "peak_equity": peak,
                }
            )

            # Also persist risk snapshot
            if self.risk_manager:
                dashboard = self.risk_manager.dashboard
                storage.insert_risk_snapshot(
                    {
                        "var_95": dashboard.get("var_95", 0),
                        "max_drawdown": dashboard.get("max_drawdown_pct", 0),
                        "exposure_pct": dashboard.get("exposure_pct", 0),
                        "open_positions": dashboard.get("open_positions", 0),
                        "daily_pnl": dashboard.get("daily_pnl", 0),
                        "circuit_breaker": (
                            "ON" if dashboard.get("circuit_breaker") else "OFF"
                        ),
                    }
                )

        except Exception as exc:
            logger.error("Equity snapshot error: %s", exc)

    # ── EventBus Handlers ────────────────────────────────────

    def _on_tick_event(self, event: Event) -> None:
        """Handle tick event from EventBus.

        Risk manager on_tick is already called via EventBus subscription
        in RiskManager.__init__(), so we don't call it again here.
        Heavy risk checks run on the background timer, not per-tick.
        """
        # Drawdown monitor update (cheap — just a comparison)
        if self.equity_tracker.current_equity > 0:
            self.drawdown_monitor.update(self.equity_tracker.current_equity)

    def _on_signal_event(self, event: Event) -> None:
        """Handle signal event: check state, validate via risk manager, then send to EMS."""
        # Gate: engine must be in tradeable state
        if not self.state_manager.can_trade:
            logger.debug("Signal blocked -- engine state: %s", repr(self.state_manager))
            return

        # Risk validation (publishes SIGNAL_REJECTED via EventBus if vetoed)
        # NOTE: validate_signal is already called via EventBus subscription
        # in RiskManager.__init__(), so we only check the result here.
        if self.risk_manager and self.risk_manager.trading_locked:
            logger.debug("Signal blocked -- risk manager trading locked")
            return

        # Forward to EMS for execution simulation
        if self.ems:
            self.ems.on_signal(event)

    def _on_order_event(self, event: Event) -> None:
        """Broadcast order lifecycle events to WebSocket."""
        self.channel_manager.publish_order_update(event.data)

    def _on_order_filled(self, event: Event) -> None:
        """Handle order fill: update portfolio, broadcast."""
        self.channel_manager.publish_trade(event.data)

    def _on_risk_alert(self, event: Event) -> None:
        """Handle risk alerts: broadcast to clients."""
        self.channel_manager.publish_risk_alert(event.data)
        logger.warning("Risk alert: %s", event.data.get("reason", "unknown"))

    def _on_circuit_breaker(self, event: Event) -> None:
        """Handle circuit breaker from RiskManager KILL_SWITCH event.

        Sets engine state to paused, prevents new orders, broadcasts.
        Only fires meaningful work once (EngineStateManager is idempotent).
        """
        reason = event.data.get("reason", "Risk breach")
        self.state_manager.activate_circuit_breaker(reason)

        # Broadcast to frontend
        self.channel_manager.publish_risk_alert(
            {
                "type": "circuit_breaker",
                "reason": reason,
                **event.data,
            }
        )

        # Update EngineController (legacy) if available
        if self._engine_controller:
            self._engine_controller.stop(reason=f"circuit_breaker: {reason}")

    def _on_drawdown_circuit_breaker(self, alert: dict) -> None:
        """Callback from DrawdownMonitor — fires exactly once.

        Activates circuit breaker, pauses engine, notifies frontend.
        """
        reason = (
            f"Drawdown {alert.get('current_pct', 0):.1f}% >= "
            f"{alert.get('threshold', 0):.1f}%"
        )
        self.state_manager.activate_circuit_breaker(reason)

        # Broadcast via WebSocket
        self.channel_manager.publish_risk_alert(
            {"type": "circuit_breaker", "source": "drawdown_monitor", **alert}
        )

        # Broadcast engine state change
        self.channel_manager.publish_engine_state(
            {
                "state": "PAUSED",
                "reason": reason,
                "circuit_breaker": True,
            }
        )

    def _on_engine_state_change(self, state_dict: dict) -> None:
        """Callback from EngineStateManager on any state transition.

        Broadcasts updated state to all WebSocket clients.
        """
        self.channel_manager.publish_engine_state(state_dict)

    # ── Emergency stop ───────────────────────────────────────

    def emergency_stop(self, reason: str) -> None:
        """Hard emergency stop — stops everything, notifies frontend.

        This method:
            1. Sets EngineStateManager to emergency state
            2. Stops the strategy loop (via EngineController)
            3. Prevents all new orders
            4. Broadcasts state change to frontend
        """
        # 1. Set state — idempotent, logs once
        self.state_manager.trigger_emergency_stop(reason)

        # 2. Stop engine
        self._running = False

        # 3. Stop strategy via EngineController (legacy)
        if self._engine_controller:
            self._engine_controller.emergency_stop(reason)

        # 4. Stop risk monitor
        if self.risk_manager:
            self.risk_manager.stop()

        # 5. Broadcast to frontend
        self.channel_manager.publish_risk_alert(
            {"type": "emergency_stop", "reason": reason}
        )
        self.channel_manager.publish_engine_state(
            {"state": "EMERGENCY_STOP", "reason": reason, "running": False}
        )

        logger.critical("EMERGENCY STOP executed: %s", reason)

    # ── Start / Stop ─────────────────────────────────────────

    def start(self) -> None:
        """Start the trading engine."""
        if self._running:
            logger.warning("TradingEngine already running")
            return

        if self.state_manager.emergency_stop:
            logger.warning("Cannot start: emergency stop active")
            return

        self._running = True
        self.state_manager.set_running()
        self.event_bus.resume()

        # Start risk monitor
        if self.risk_manager:
            self.risk_manager.start()

        # Start data feed
        if self._data_feed:
            self._data_feed.connect()

        # Start broker
        if self._broker:
            self._broker.connect()

        # Broadcast engine state
        self.channel_manager.publish_engine_state(
            {
                "state": "RUNNING",
                "symbols": self._symbols,
                "mode": MODE,
            }
        )

        logger.info("TradingEngine started")

    def stop(self) -> None:
        """Stop the trading engine gracefully."""
        if not self._running:
            return

        self._running = False
        self.state_manager.set_stopped()

        # Stop risk monitor
        if self.risk_manager:
            self.risk_manager.stop()

        # Flush pending WebSocket messages
        self.channel_manager.flush()

        # Disconnect data feed
        if self._data_feed:
            try:
                self._data_feed.disconnect()
            except Exception as exc:
                logger.error("Data feed disconnect error: %s", exc)

        # Broadcast engine state
        self.channel_manager.publish_engine_state(
            {
                "state": "STOPPED",
                "tick_count": self._tick_count,
            }
        )

        logger.info(
            "TradingEngine stopped — %d ticks processed",
            self._tick_count,
        )

    @property
    def is_running(self) -> bool:
        return self._running

    # ── Diagnostics ──────────────────────────────────────────

    @property
    def diagnostics(self) -> dict:
        """Return engine health diagnostics."""
        return {
            "running": self._running,
            "mode": MODE,
            "symbols": self._symbols,
            "tick_count": self._tick_count,
            "engine_state": self.state_manager.snapshot,
            "event_bus_stats": self.event_bus.stats,
            "channel_stats": self.channel_manager.stats,
            "active_channels": self.channel_manager.active_channels,
            "risk_dashboard": (
                self.risk_manager.dashboard if self.risk_manager else {}
            ),
            "drawdown": {
                "current_pct": self.drawdown_monitor.current_drawdown_pct,
                "max_pct": self.drawdown_monitor.max_drawdown_pct,
                "circuit_breaker_active": self.drawdown_monitor.circuit_breaker_triggered,
            },
            "equity": {
                "current": self.equity_tracker.current_equity,
                "peak": self.equity_tracker.peak_equity,
            },
        }
