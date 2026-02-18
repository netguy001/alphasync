"""
app/main.py
===========
Flask application entry point.

Architecture
------------
    TradingEngine    -- central orchestrator (EventBus-driven)
    EngineController -- single source of truth for engine state (IDLE/RUNNING/STOPPED/PAUSED)
    StrategyEngine   -- strategy logic, guarded by controller
    TradingService   -- unified order/position/PnL/capital management (SINGLE SOURCE OF TRUTH)
    SimulatedBroker  -- fake exchange with latency/slippage
    DemoDataFeed     -- historical CSV replayed as ticks
    EventBus         -- decoupled pub/sub between components
    ChannelManager   -- WebSocket channel-based broadcasting
    ExecutionManager -- simulated fills with slippage/spread/latency
    RiskManager      -- portfolio-level risk validation

Tick loop design:
    Market data (ticks, candles) ALWAYS streams regardless of engine state.
    Strategy signals, SL/TP, PnL updates are ONLY processed when
    controller.state == RUNNING.

Run::

    python -m app.main [--use-ml]
"""

# --- eventlet monkey-patching MUST happen before any other imports ---
# This patches stdlib threading, socket, time, etc. so that
# Flask-SocketIO background tasks can emit to WebSocket clients.
import eventlet

eventlet.monkey_patch()

import argparse
import logging
import logging.handlers
import os
import sys
import threading
import time as _time_mod
from pathlib import Path

# --- Ensure project root is on sys.path so ``app.*`` imports work ---
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from flask import Flask, send_from_directory
from flask_cors import CORS
from flask_socketio import SocketIO

from app.config import (
    DEFAULT_SYMBOLS,
    FLASK_DEBUG,
    FLASK_HOST,
    FLASK_PORT,
    INITIAL_CAPITAL,
    LOG_FILE,
    LOG_LEVEL,
    ML_ENABLED,
    SECRET_KEY,
    TICK_INTERVAL_SEC,
    PROJECT_ROOT,
    MAX_OPEN_POSITIONS,
    DAILY_LOSS_LIMIT,
    MAX_POSITION_SIZE_PER_TRADE,
    MAX_TOTAL_EXPOSURE_PERCENT,
    MAX_QTY_PER_ORDER,
    STRATEGY_COOLDOWN_CANDLES,
    SIGNAL_COOLDOWN_SEC,
    MODE,
    PNL_SNAPSHOT_INTERVAL,
    LIVE_DATA,
    TWELVEDATA_API_KEY,
)

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------


def _setup_logging() -> None:
    log_dir = Path(LOG_FILE).parent
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=5_000_000, backupCount=3
        ),
    ]
    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


_setup_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Create Flask + SocketIO
# ---------------------------------------------------------------------------

app = Flask(
    __name__,
    static_folder=str(PROJECT_ROOT / "frontend" / "static"),
    static_url_path="/static",
)
app.config["SECRET_KEY"] = SECRET_KEY
app.config["SQLALCHEMY_DATABASE_URI"] = (
    f"sqlite:///{PROJECT_ROOT / 'data' / 'algo_platform.db'}"
)
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*", async_mode="eventlet")

# Initialise SQLAlchemy (v2 multi-user tables)
from app.models.base import db, init_db

init_db(app)

# ---------------------------------------------------------------------------
# Shared mutable state (thread-safe via locks in respective modules)
# ---------------------------------------------------------------------------

# Latest prices per symbol — updated by tick thread, read by API / engine
current_prices: dict[str, float] = {}

# Ring buffer of recent ticks per symbol — sent to clients on connect so
# the chart shows historical candles immediately instead of starting empty.
TICK_HISTORY_SIZE = 500  # keep last N ticks per symbol
tick_history: dict[str, list] = {}  # {symbol: [tick_dict, ...]}

# ---------------------------------------------------------------------------
# Wire components
# ---------------------------------------------------------------------------

from app.engine_controller import EngineController
from app.broker.simulated_broker import SimulatedBroker
from app.data_feed.demo_feed import DemoDataFeed
from app.data_feed.provider import create_provider
from app.market_data.fallback_manager import FallbackManager
from app.strategy.engine import StrategyEngine
from app.routes.api import api_bp, init_api_deps
from app.routes.webhook import webhook_bp, init_webhook_deps
from app.routes.auth import auth_bp
from app.ws.socket_server import init_socketio
from app.db import storage
from app.utils.clock import EngineClock
from app.utils.candle_aggregator import CandleAggregator

# --- New architecture components ---
from app.core.engine import TradingEngine
from app.core.event_bus import EventBus
from app.core.events import EventType, tick_event, signal_event
from app.core.state_manager import EngineStateManager
from app.execution.ems import ExecutionManager
from app.execution.simulator import MarketSimulator
from app.risk.risk_manager import RiskManager
from app.risk.drawdown_monitor import DrawdownMonitor
from app.analytics.performance import PerformanceCalculator
from app.analytics.equity_curve import EquityCurveTracker
from app.analytics.trade_journal import TradeJournal
from app.data_feed.tick_store import TickStore
from app.ws.channels import ChannelManager

# --- Multi-user architecture ---
from app.routes.multi_user_api import mu_api
from app.services.algo_service import AlgoService
from app.services.trading_service import TradingService
from app.services.market_data_service import MarketDataService
from app.services.portfolio_service import PortfolioService
from app.services.execution_service import ExecutionService

# --- ML (optional) ---
ml_predict_fn = None


def _load_ml():
    global ml_predict_fn
    try:
        from app.ml.predictor import predict_proba

        ml_predict_fn = predict_proba
        logger.info("ML predictor loaded")
    except Exception as exc:
        logger.warning("ML module not available: %s", exc)


# --- Engine Controller (SINGLE SOURCE OF TRUTH for engine state) ---
controller = EngineController(
    persist_fn=storage.update_engine_state,
    restore_fn=storage.get_engine_state,
)

# --- Engine Clock (IST / NSE market hours awareness) ---
engine_clock = EngineClock(mode=MODE)

# --- Candle Aggregator (timeframe-aligned candles) ---
candle_aggregator = CandleAggregator(clock=engine_clock, timeframe="1m")


# --- Simulated broker ---
# Use a direct in-process callback instead of HTTP webhook.
# The webhook approach fails because the broker's threading.Thread
# issues HTTP POSTs back to the same server, which can deadlock
# or silently fail under eventlet.
def _broker_on_update(payload):
    """Direct callback from SimulatedBroker -- runs in broker thread.

    Routes fills through TradingService (single source of truth) for
    position/capital updates, then emits WebSocket events via the eventlet hub.
    """
    order_id = payload.get("order_id")
    new_status = payload.get("status", "")
    filled_qty = int(payload.get("filled_qty", 0))
    avg_price = float(payload.get("avg_price", 0.0))

    # ── Update via TradingService (single path) ──
    updated = None
    try:
        with app.app_context():
            updated = TradingService.update_order_status(
                order_id,
                new_status,
                filled_qty=filled_qty,
                avg_price=avg_price,
            )
    except Exception as exc:
        logger.error(
            "TradingService update failed for %s: %s",
            order_id[:8] if order_id else "?",
            exc,
        )

    if updated is None:
        return

    # Build the payload once, then emit from the eventlet hub
    ts_now = engine_clock.now_iso()
    order_data = {
        "order_id": updated.get("order_id", order_id),
        "symbol": updated.get("symbol", ""),
        "side": updated.get("side", ""),
        "qty": updated.get("qty", 0),
        "filled_qty": updated.get("filled_qty", 0),
        "avg_price": updated.get("avg_price", 0),
        "price": updated.get("price", 0),
        "status": updated.get("status", new_status),
        "order_type": updated.get("order_type", "MARKET"),
        "strategy": updated.get("strategy", ""),
        "stop_loss": updated.get("stop_loss", 0),
        "take_profit": updated.get("take_profit", 0),
        "created_at": updated.get("created_at", ""),
        "updated_at": updated.get("updated_at", ""),
        "timestamp": ts_now,
    }

    def _do_emit():
        """Runs on the eventlet hub -- safe to call socketio.emit here."""
        socketio.emit("order_update", order_data)
        logger.debug("Order update emitted: %s -> %s", order_id[:8], new_status)

        # Broadcast position + PnL from TradingService
        try:
            with app.app_context():
                account_id = updated.get("account_id")
                if account_id:
                    positions = TradingService.get_positions(account_id)
                    _enrich_positions(positions)
                    socketio.emit(
                        "position_update",
                        {
                            "positions": positions,
                            "account_id": account_id,
                            "timestamp": ts_now,
                        },
                    )
                    pnl = TradingService.get_pnl(
                        account_id, current_prices=current_prices
                    )
                    pnl["timestamp"] = ts_now
                    pnl["account_id"] = account_id
                    socketio.emit("pnl_update", pnl)
        except Exception as exc:
            logger.debug("Post-fill broadcast error: %s", exc)

    socketio.start_background_task(_do_emit)


def _enrich_positions(positions: dict) -> None:
    """Add current_price, unrealised_pnl, pnl_pct to each position dict."""
    for sym, pos in positions.items():
        cp = current_prices.get(sym, 0)
        pos["current_price"] = cp
        if cp > 0 and pos.get("avg_price", 0) > 0 and pos.get("qty", 0) > 0:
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


broker = SimulatedBroker(on_update=_broker_on_update, current_prices=current_prices)


# Track which account started the engine (set by start_strategy / control)
_active_account_id: str = ""


def _v2_order_callback(signal: dict) -> None:
    """Route strategy signals through TradingService (v2 path).

    Called by StrategyEngine when a strategy emits a BUY/SELL signal.
    Uses the account that started the engine (_active_account_id), falling
    back to the most recently updated account.
    """
    from app.models.account import Account, DEFAULT_CAPITAL

    try:
        with app.app_context():
            # Prefer the account that started the engine
            account = None
            if _active_account_id:
                account = Account.query.get(_active_account_id)
            if not account:
                # Fallback: most recently updated account
                account = Account.query.order_by(Account.updated_at.desc()).first()
            if not account:
                account = Account(initial_capital=INITIAL_CAPITAL)
                from app.models.base import db as _db

                _db.session.add(account)
                _db.session.commit()
                logger.info("Auto-created default v2 account: %s", account.id[:8])

            result = TradingService.place_order(
                account_id=account.id,
                symbol=signal.get("symbol", ""),
                side=signal.get("action", signal.get("side", "BUY")),
                qty=int(signal.get("qty", 0)) or _auto_size_qty(account, signal),
                price=signal.get("price", 0),
                order_type=signal.get("order_type", "MARKET"),
                stop_loss=float(signal.get("stop_loss", 0)),
                take_profit=float(signal.get("take_profit", 0)),
                strategy=signal.get("strategy", "unknown"),
            )
            if "error" in result:
                logger.warning("V2 order rejected: %s", result["error"])
    except Exception as exc:
        logger.error("V2 order callback failed: %s", exc)


def _auto_size_qty(account, signal: dict) -> int:
    """Auto-size quantity based on available capital and price."""
    from app.config import MAX_POSITION_SIZE_PER_TRADE, MAX_QTY_PER_ORDER

    price = signal.get("price", 0)
    if price <= 0:
        return 1
    allocation = min(
        account.available_capital * (MAX_POSITION_SIZE_PER_TRADE / 100),
        account.available_capital * 0.1,
    )
    qty = max(1, int(allocation / price))
    return min(qty, MAX_QTY_PER_ORDER)


# --- Strategy engine (delegates state to controller) ---
engine = StrategyEngine(
    order_callback=_v2_order_callback,
    ml_predict_fn=None,
    use_ml=False,
    capital_mgr=None,
    controller=controller,
)

# --- Data feed ---
data_feed = DemoDataFeed(
    symbols=DEFAULT_SYMBOLS,
    tick_interval=TICK_INTERVAL_SEC,
)

# --- Market data provider (abstraction layer) ---
# FallbackManager wraps LiveProvider (TwelveData) + SimulationProvider.
# If LIVE_DATA=true and TWELVEDATA_API_KEY is set, live data is attempted
# first with automatic fallback to simulation on failure.
# Legacy create_provider kept for backward compat.
market_data_provider = create_provider(MODE)  # legacy path

# New architecture: FallbackManager (live ↔ sim auto-switch)
fallback_mgr = FallbackManager(
    api_key=TWELVEDATA_API_KEY if LIVE_DATA else "",
    data_dir=str(PROJECT_ROOT / "data"),
)
_data_mode = "LIVE" if (LIVE_DATA and TWELVEDATA_API_KEY) else "SIMULATION"
logger.info(
    "Market data: FallbackManager active  mode=%s  provider=%s",
    _data_mode,
    fallback_mgr.active_provider_name,
)

# ---------------------------------------------------------------------------
# TradingEngine — central orchestrator (EventBus-driven)
# ---------------------------------------------------------------------------
trading_engine = TradingEngine(socketio=socketio)
trading_engine.initialise(
    data_feed=data_feed,
    strategy_engine=engine,
    broker=broker,
    order_manager=None,
    capital_manager=None,
    engine_controller=controller,
    order_validator=None,
)

# --- Expose sub-components for API/WS access ---
event_bus = trading_engine.event_bus
channel_manager = trading_engine.channel_manager
tick_store = trading_engine.tick_store
equity_tracker = trading_engine.equity_tracker
drawdown_monitor = trading_engine.drawdown_monitor
state_manager = trading_engine.state_manager

# --- Analytics (lazy, computed on demand) ---
perf_calculator = PerformanceCalculator()
trade_journal = TradeJournal()

logger.info("TradingEngine wired -- EventBus, ChannelManager, EMS, RiskManager active")

# --- Per-user algo service (manages AlgoInstances) ---
algo_service = AlgoService()

# --- TradingService (unified order/position/PnL path) ---
TradingService.init(
    broker_submit_fn=broker.submit_order,
    socketio=socketio,
    current_prices=current_prices,
)
logger.info("TradingService initialised (broker + socketio wired)")

# --- TradingContext (per-user context factory) ---
from app.services.trading_context import TradingContext

TradingContext.init(
    broker_submit_fn=broker.submit_order,
    socketio=socketio,
    current_prices=current_prices,
)
logger.info("TradingContext factory initialised")

# --- MarketDataService (wraps FallbackManager) ---
MarketDataService.init(
    fallback_manager=fallback_mgr,
    current_prices=current_prices,
)

# --- PortfolioService (per-user portfolio + capital) ---
PortfolioService.init(
    capital_manager=None,
    current_prices=current_prices,
)

# --- ExecutionService (unified order entry facade) ---
ExecutionService.init(
    ems=trading_engine.ems,
    trading_engine=trading_engine,
    order_manager=None,
    broker=broker,
    controller=controller,
)

logger.info("Service layer initialised: MarketData, Portfolio, Execution")

# --- Register blueprints ---
app.register_blueprint(api_bp)
app.register_blueprint(webhook_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(mu_api)  # Multi-user API at /api/v2

# --- Global error handling & request logging ---
from app.utils.error_handler import register_error_handlers, register_request_logging

register_error_handlers(app)
register_request_logging(app)
logger.info("Global error handlers + request logging registered")

# --- Inject dependencies ---
init_api_deps(
    engine,
    current_prices,
    ml_predict_fn,
    controller,
    engine_clock,
)
init_webhook_deps(socketio, current_prices)
init_socketio(socketio, engine, current_prices, tick_history, controller, engine_clock)

# ---------------------------------------------------------------------------
# Frontend serving
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    return send_from_directory(str(PROJECT_ROOT / "frontend"), "index.html")


@app.route("/assets/<path:filename>")
def serve_assets(filename):
    return send_from_directory(str(PROJECT_ROOT / "frontend" / "assets"), filename)


@app.route("/favicon.ico")
def favicon():
    return "", 204


# ---------------------------------------------------------------------------
# Tick streaming background thread
# ---------------------------------------------------------------------------

_tick_thread_stop = threading.Event()


def _tick_loop(symbols: list[str]) -> None:
    """
    Background thread: emit ticks for ALL symbols every cycle.

    CRITICAL DESIGN:
        - Market data (ticks + candle persistence) ALWAYS runs.
        - Strategy signals are ONLY processed when controller == RUNNING.
        - SL/TP enforcement ALWAYS runs (protects positions even when STOPPED).
        - PnL/position broadcasts ALWAYS run.
        - When STOPPED: prices update, chart updates, SL/TP enforced, but no new strategy signals.
    """
    if MODE != "demo":
        logger.warning(
            "MODE=%s — synthetic tick loop disabled. "
            "Attach a live market-data provider to push ticks.",
            MODE,
        )
        return

    data_feed.connect()
    generators = data_feed.create_generators()

    logger.info("Tick loop started for %s", list(generators.keys()))
    _pnl_counter = 0
    _snapshot_counter = 0

    while not _tick_thread_stop.is_set() and not data_feed.should_stop:

        # ── Get authoritative timestamp for this tick cycle ──
        cycle_ts = engine_clock.now_iso()
        cycle_epoch = engine_clock.epoch()

        # ── Emit ticks for EVERY symbol (market data always streams) ──
        for yf_sym, gen in generators.items():
            try:
                tick = next(gen)
            except StopIteration:
                continue

            # Stamp tick with authoritative UTC timestamp
            tick["timestamp"] = cycle_ts

            # Update shared price map (always — needed for chart)
            current_prices[yf_sym] = tick["price"]

            # Store in new TickStore (ring buffer with VWAP)
            tick_store.append(yf_sym, tick)

            # Ring buffer for reconnecting clients (always)
            buf = tick_history.setdefault(yf_sym, [])
            buf.append(tick)
            if len(buf) > TICK_HISTORY_SIZE:
                tick_history[yf_sym] = buf[-TICK_HISTORY_SIZE:]

            # ── Candle aggregation (timeframe-aligned) ──
            try:
                completed = candle_aggregator.on_tick(
                    yf_sym, tick["price"], tick.get("volume", 0), cycle_epoch
                )
                if completed:
                    storage.upsert_candle(completed)

                # Also persist a raw "tick" candle for chart compatibility
                raw_candle = {
                    "symbol": yf_sym,
                    "timeframe": "tick",
                    "timestamp": cycle_epoch,
                    "open": tick.get("open", tick["price"]),
                    "high": tick.get("high", tick["price"]),
                    "low": tick.get("low", tick["price"]),
                    "close": tick["price"],
                    "volume": tick.get("volume", 0),
                }
                storage.insert_or_update_candle(raw_candle)
            except Exception as exc:
                logger.debug("Candle persistence error: %s", exc)

            # Emit tick to all clients (always — chart updates regardless)
            socketio.emit("tick", tick)

            # Publish to EventBus (for new architecture components)
            try:
                evt = tick_event(yf_sym, tick["price"], volume=tick.get("volume", 0))
                event_bus.publish(evt)
            except Exception:
                pass  # Don't let EventBus errors break tick loop

            # ── STRATEGY: only when RUNNING, market open, AND state allows trading ──
            if (
                controller.is_running
                and engine_clock.is_market_open()
                and state_manager.can_trade
            ):
                signal = engine.on_tick(tick)
                if signal:
                    signal["timestamp"] = cycle_ts
                    socketio.emit("signal", signal)

                    # Also publish signal to EventBus
                    try:
                        sig_evt = signal_event(
                            yf_sym,
                            signal.get("action", ""),
                            signal.get("price", tick["price"]),
                            reason=signal.get("reason", ""),
                            strategy=signal.get("strategy", ""),
                        )
                        event_bus.publish(sig_evt)
                    except Exception:
                        pass

            # ── Feed tick to all active per-user algo instances ──
            try:
                algo_service.feed_tick(tick)
            except Exception:
                pass  # Don't let per-user algo errors break tick loop

            socketio.sleep(0.02)

        # ── SL/TP enforcement: ALWAYS run (protects positions even when STOPPED) ──
        # V2 path: SL/TP enforcement for ALL active accounts via TradingService
        try:
            with app.app_context():
                from app.models.account import Account

                active_accounts = Account.query.filter_by(daily_loss_halted=False).all()
                for acct in active_accounts:
                    try:
                        v2_closings = TradingService.check_sl_tp(
                            acct.id, current_prices
                        )
                        for co in v2_closings:
                            socketio.emit(
                                "signal",
                                {
                                    "action": co.get("side", ""),
                                    "symbol": co.get("symbol", ""),
                                    "price": co.get("price", 0),
                                    "reason": f"Auto {co.get('strategy', 'sl/tp')} exit",
                                    "strategy": co.get("strategy", "auto_exit"),
                                    "timestamp": engine_clock.now_iso(),
                                },
                            )
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("V2 SL/TP sweep error: %s", exc)

        # ── LIMIT order pending book: check against current prices ──
        try:
            with app.app_context():
                limit_fills = TradingService.check_pending_limits(current_prices)
                for lf in limit_fills:
                    socketio.emit(
                        "signal",
                        {
                            "action": lf.get("side", ""),
                            "symbol": lf.get("symbol", ""),
                            "price": lf.get("avg_price", 0),
                            "reason": "LIMIT order filled",
                            "strategy": lf.get("strategy", "manual"),
                            "timestamp": engine_clock.now_iso(),
                        },
                    )
        except Exception as exc:
            logger.debug("Pending LIMIT check error: %s", exc)

        # ── PnL/positions: ALWAYS broadcast (V2 only) ──
        _pnl_counter += 1
        if _pnl_counter % 2 == 0:
            pnl_ts = engine_clock.now_iso()

            try:
                with app.app_context():
                    from app.models.account import Account as AcctModel

                    v2_accounts = AcctModel.query.all()
                    for acct in v2_accounts:
                        try:
                            v2_pnl = TradingService.get_pnl(
                                acct.id, current_prices=current_prices
                            )
                            v2_pnl["engine_running"] = controller.is_running
                            v2_pnl["timestamp"] = pnl_ts
                            v2_pnl["account_id"] = acct.id
                            socketio.emit("pnl_update", v2_pnl)

                            v2_positions = TradingService.get_positions(acct.id)
                            _enrich_positions(v2_positions)
                            socketio.emit(
                                "position_update",
                                {
                                    "positions": v2_positions,
                                    "account_id": acct.id,
                                    "timestamp": pnl_ts,
                                },
                            )
                        except Exception:
                            pass
            except Exception as exc:
                logger.debug("V2 periodic PnL broadcast error: %s", exc)

            socketio.sleep(0)  # yield so eventlet flushes the frames

        # ── PnL snapshot to DB (periodic) ──
        _snapshot_counter += 1
        if _snapshot_counter % PNL_SNAPSHOT_INTERVAL == 0:
            try:
                with app.app_context():
                    from app.models.account import Account as SnapAcct

                    acct = SnapAcct.query.first()
                    if acct:
                        snap = TradingService.get_pnl(
                            acct.id, current_prices=current_prices
                        )
                        snap["timestamp"] = engine_clock.now_iso()
                        storage.insert_pnl_snapshot(snap)

                        equity_val = snap.get("equity", INITIAL_CAPITAL)
                        equity_tracker.update(equity_val)
                        drawdown_monitor.update(equity_val)

                        storage.insert_equity_snapshot(
                            {
                                "equity": equity_val,
                                "cash": snap.get("available_capital", equity_val),
                                "positions_value": snap.get("unrealised_pnl", 0),
                                "drawdown_pct": drawdown_monitor.current_drawdown_pct,
                                "peak_equity": drawdown_monitor._peak,
                            }
                        )
            except Exception as exc:
                logger.debug("PnL/equity snapshot error: %s", exc)

        socketio.sleep(max(0.05, TICK_INTERVAL_SEC - 0.06))

    data_feed.disconnect()
    logger.info("Tick loop stopped")


# ---------------------------------------------------------------------------
# Main entry
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(description="Algo Trading Terminal")
    parser.add_argument("--use-ml", action="store_true", help="Enable ML module")
    parser.add_argument("--host", default=FLASK_HOST)
    parser.add_argument("--port", type=int, default=FLASK_PORT)
    args = parser.parse_args()

    use_ml = args.use_ml or ML_ENABLED

    if use_ml:
        _load_ml()
        engine._ml_predict_fn = ml_predict_fn
        engine.use_ml = True
        init_api_deps(
            engine,
            current_prices,
            ml_predict_fn,
            controller,
            engine_clock,
        )

    broker.start()
    trading_engine.start()
    socketio.start_background_task(_tick_loop, DEFAULT_SYMBOLS)

    logger.info(
        "Starting server on %s:%d  ML=%s  EventBus=active",
        args.host,
        args.port,
        use_ml,
    )
    socketio.run(app, host=args.host, port=args.port, debug=FLASK_DEBUG)


if __name__ == "__main__":
    main()
