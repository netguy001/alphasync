"""
app/ws/socket_server.py
=======================
Flask-SocketIO event handlers.

All control actions (start/stop/set_strategy) go through the EngineController
so that engine state is always consistent.

All position/PnL data comes from TradingService (single source of truth).

Events emitted by the server:
    tick            -- per-tick price data
    order_update    -- order state changes
    position_update -- position changes
    status          -- engine state snapshot

Events accepted from the UI:
    control         -- start/stop/switch strategy/pause
    ping            -- keep-alive
    subscribe       -- change active symbol on this client
    request_state   -- full state dump
"""

import logging
from flask_socketio import SocketIO, emit

logger = logging.getLogger(__name__)

# Will be initialised by init_socketio()
_engine = None
_current_prices = {}
_tick_history = {}
_controller = None  # EngineController
_clock = None  # EngineClock


def init_socketio(
    socketio: SocketIO,
    engine,
    current_prices_ref,
    tick_history_ref=None,
    controller=None,
    clock=None,
):
    """Register SocketIO event handlers."""
    global _engine, _current_prices, _tick_history, _controller, _clock
    _engine = engine
    _current_prices = current_prices_ref
    _tick_history = tick_history_ref or {}
    _controller = controller
    _clock = clock

    @socketio.on("connect")
    def handle_connect():
        logger.info("WebSocket client connected")
        emit("status", _build_status())

    @socketio.on("disconnect")
    def handle_disconnect():
        logger.info("WebSocket client disconnected")

    @socketio.on("control")
    def handle_control(data):
        """
        Accept control commands from the UI.

        data: {"action": "start"|"stop"|"pause"|"set_strategy"|"toggle_ml",
               "strategy": "sma_crossover", "use_ml": true}
        """
        action = data.get("action", "")
        logger.info("Control event: %s  payload=%s", action, data)

        if action == "start":
            strategy = data.get("strategy")
            if strategy:
                _engine.set_strategy(strategy)
            _engine.start()  # delegates to controller
            # Track which account started the engine
            try:
                import app.main as _main_mod
                from flask import request as ws_request, session

                acct_id = data.get("account_id") or session.get("account_id", "")
                if acct_id:
                    _main_mod._active_account_id = acct_id
            except Exception:
                pass
        elif action == "stop":
            _engine.stop()  # delegates to controller
            # Emit a final PnL/position snapshot so UI freezes on correct values
            try:
                _emit_v2_state(socketio)
            except Exception:
                pass
        elif action == "pause":
            if _controller:
                _controller.pause(reason="user_pause")
        elif action == "set_strategy":
            _engine.set_strategy(data.get("strategy", "sma_crossover"))
        elif action == "toggle_ml":
            _engine.use_ml = bool(data.get("use_ml", False))
        else:
            logger.warning("Unknown control action: %s", action)

        emit("status", _build_status())

    @socketio.on("ping")
    def handle_ping():
        emit("pong", {"msg": "alive"})

    @socketio.on("request_state")
    def handle_request_state():
        """Client asks for full current state on (re)connect."""
        emit("status", _build_status())

        # Send accumulated tick history for chart
        if _tick_history:
            emit("tick_history", _tick_history)

        # Emit positions and PnL from TradingService (v2)
        # Use the active engine account, fallback to most recently updated
        try:
            from flask import current_app

            with current_app.app_context():
                from app.models.account import Account
                from app.services.trading_service import TradingService

                # Import active account id from main
                try:
                    from app.main import _active_account_id

                    acct = (
                        Account.query.get(_active_account_id)
                        if _active_account_id
                        else None
                    )
                except ImportError:
                    acct = None
                if not acct:
                    acct = Account.query.order_by(Account.updated_at.desc()).first()
                if acct:
                    positions = TradingService.get_positions(acct.id)
                    # Enrich positions
                    for sym, pos in positions.items():
                        cp = _current_prices.get(sym, 0)
                        pos["current_price"] = cp
                        if (
                            cp > 0
                            and pos.get("avg_price", 0) > 0
                            and pos.get("qty", 0) > 0
                        ):
                            diff = (
                                (cp - pos["avg_price"])
                                if pos.get("side") == "BUY"
                                else (pos["avg_price"] - cp)
                            )
                            pos["unrealised_pnl"] = round(diff * pos["qty"], 2)
                            pos["pnl_pct"] = round(diff / pos["avg_price"] * 100, 2)
                        else:
                            pos["unrealised_pnl"] = 0
                            pos["pnl_pct"] = 0
                    emit(
                        "position_update",
                        {"positions": positions, "account_id": acct.id},
                    )
                    pnl = TradingService.get_pnl(
                        acct.id, current_prices=_current_prices
                    )
                    pnl["account_id"] = acct.id
                    emit("pnl_update", pnl)

                    orders = TradingService.get_orders(acct.id, limit=50)
                    emit("orders_snapshot", {"orders": orders})
        except Exception as exc:
            logger.debug("request_state v2 fetch error: %s", exc)


def _emit_v2_state(socketio):
    """Emit latest positions/PnL from TradingService for active account."""
    try:
        from flask import current_app

        with current_app.app_context():
            from app.models.account import Account
            from app.services.trading_service import TradingService

            try:
                from app.main import _active_account_id

                acct = (
                    Account.query.get(_active_account_id)
                    if _active_account_id
                    else None
                )
            except ImportError:
                acct = None
            if not acct:
                acct = Account.query.order_by(Account.updated_at.desc()).first()
            if acct:
                pnl = TradingService.get_pnl(acct.id, current_prices=_current_prices)
                pnl["account_id"] = acct.id
                socketio.emit("pnl_update", pnl)
                positions = TradingService.get_positions(acct.id)
                socketio.emit(
                    "position_update", {"positions": positions, "account_id": acct.id}
                )
    except Exception:
        pass


def _build_status() -> dict:
    """Merge engine status with controller state and clock info."""
    st = _engine.status()
    if _controller:
        st["state"] = _controller.state.value
        st["running"] = _controller.is_running
    from app.config import MODE

    st["mode"] = MODE
    if _clock:
        st["market_open"] = _clock.is_market_open()
        st["ist_time"] = _clock.now().strftime("%H:%M:%S")
        st["utc_timestamp"] = _clock.now_iso()
    return st
