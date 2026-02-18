"""
app/routes/api.py
=================
REST API endpoints for the AlphaSync Trading Terminal.

Security:
    - Trading operations (place/cancel/reset) require JWT via @require_auth
    - Read-only market data (/candles, /clock, /datasource) are public
    - Rate limiting on order placement (30/min per IP)
    - Audit logging on all state-changing operations

All endpoints return JSON.
"""

import logging
from flask import Blueprint, jsonify, request, g

from app.middleware.auth import require_auth, optional_auth
from app.middleware.rate_limit import rate_limit
from app.middleware.audit import audit_log

logger = logging.getLogger(__name__)

api_bp = Blueprint("api", __name__, url_prefix="/api")

# These are set at app startup via init_api_deps()
_engine = None
_current_prices: dict[str, float] = {}
_ml_predict_fn = None
_controller = None  # EngineController
_clock = None  # EngineClock


def init_api_deps(
    engine,
    current_prices_ref,
    ml_predict_fn=None,
    controller=None,
    clock=None,
):
    """Inject dependencies from main.py (avoids circular imports)."""
    global _engine, _current_prices, _ml_predict_fn, _controller, _clock
    _engine = engine
    _current_prices = current_prices_ref
    _ml_predict_fn = ml_predict_fn
    _controller = controller
    _clock = clock


# ------------------------------------------------------------------
# Candles (historical chart data — persisted in SQLite)
# ------------------------------------------------------------------


@api_bp.route("/candles", methods=["GET"])
def get_candles():
    """Return historical candles for a symbol/timeframe.

    Query params:
        symbol    — e.g. RELIANCE.NS  (required)
        timeframe — e.g. tick, 1m      (default: tick)
        limit     — max rows           (default: 500)

    Returns candles sorted ascending by timestamp so the frontend can
    load them directly into the chart without re-sorting.
    """
    from app.db import storage

    symbol = request.args.get("symbol", "")
    if not symbol:
        return jsonify({"error": "symbol query param required"}), 400

    timeframe = request.args.get("timeframe", "tick")
    try:
        limit = int(request.args.get("limit", "500"))
    except (ValueError, TypeError):
        limit = 500
    limit = min(max(limit, 1), 5000)  # clamp 1-5000

    candles = storage.get_recent_candles(symbol, timeframe, limit)
    return jsonify({"candles": candles, "count": len(candles)}), 200


# ------------------------------------------------------------------
# Engine control
# ------------------------------------------------------------------


@api_bp.route("/start", methods=["POST"])
@require_auth
@audit_log(action="ENGINE_START")
def start_strategy():
    """Start the strategy engine.  Requires JWT.  Optionally accepts {"strategy": "...", "symbol": "..."}."""
    body = request.get_json(silent=True) or {}
    strategy = body.get("strategy")
    if strategy:
        _engine.set_strategy(strategy)
    _engine.start()
    # Track which account started the engine for strategy signals
    try:
        import app.main as _main_mod

        user = getattr(g, "current_user", {}) or {}
        _main_mod._active_account_id = user.get("account_id", "")
    except Exception:
        pass
    return jsonify({"status": "started", "strategy": _engine.strategy_name}), 200


@api_bp.route("/stop", methods=["POST"])
@require_auth
@audit_log(action="ENGINE_STOP")
def stop_strategy():
    """Stop the strategy engine.  Requires JWT."""
    _engine.stop()
    state = _controller.state.value if _controller else "STOPPED"
    return jsonify({"status": "stopped", "state": state}), 200


@api_bp.route("/status", methods=["GET"])
def get_status():
    """Return engine status, active strategy, tick count, and trading mode."""
    from app.config import MODE

    status = _engine.status()
    status["mode"] = MODE
    if _controller:
        status["state"] = _controller.state.value
        status["running"] = _controller.is_running
    if _clock:
        status["market_open"] = _clock.is_market_open()
        status["ist_time"] = _clock.now().strftime("%H:%M:%S")
        status["utc_timestamp"] = _clock.now_iso()
    return jsonify(status), 200


@api_bp.route("/clock", methods=["GET"])
def get_clock():
    """Return EngineClock state — IST time, market open status, etc."""
    if _clock:
        return jsonify(_clock.to_dict()), 200
    return jsonify({"error": "Clock not available"}), 503


# ------------------------------------------------------------------
# Positions & PnL
# ------------------------------------------------------------------


@api_bp.route("/positions", methods=["GET"])
@require_auth
def get_positions():
    """Return open positions.  Requires JWT.
    Routes through TradingContext when authenticated.
    """
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        positions_list = ctx.get_positions()
        # Enrich with current price + unrealised PnL for frontend display
        enriched = []
        for pos in positions_list:
            if pos.get("qty", 0) <= 0:
                continue
            sym = pos.get("symbol", "")
            cp = _current_prices.get(sym, 0)
            pos["current_price"] = cp
            # Compute unrealised PnL per position
            if cp > 0 and pos.get("avg_price", 0) > 0:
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
            enriched.append(pos)
        return jsonify({"positions": enriched}), 200

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/pnl", methods=["GET"])
@require_auth
def get_pnl():
    """Return PnL for the authenticated user.  Requires JWT."""
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        pnl = ctx.get_pnl()
        return jsonify(pnl), 200

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/account", methods=["GET"])
@require_auth
def get_account():
    """Return account state (capital, realised PnL).  Requires JWT."""
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        summary = ctx.get_account_summary()
        return jsonify(summary), 200

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/account/reset", methods=["POST"])
@require_auth
@audit_log(action="RESET_ACCOUNT")
def reset_account():
    """Reset account to initial capital.  Requires JWT."""
    from app.config import INITIAL_CAPITAL

    body = request.get_json(silent=True) or {}
    new_capital = body.get("capital")
    cap = float(new_capital) if new_capital else INITIAL_CAPITAL

    # ── Route through TradingContext if authenticated ──
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        result = ctx.reset_account(cap)
        return jsonify({"status": "reset", "initial_capital": cap, **result}), 200

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/account-summary", methods=["GET"])
@require_auth
def account_summary():
    """Comprehensive account summary with PnL, exposure, risk.  Requires JWT."""
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        summary = ctx.get_account_summary()
        return jsonify(summary), 200

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/equity-history", methods=["GET"])
def get_equity_history():
    """
    Return equity curve data (PnL snapshots over time).

    Query params:
        - limit: max number of records (default 500)

    Returns list of snapshots with timestamp, capital, realised_pnl, unrealised_pnl, total_pnl.
    """
    from app.db import storage

    limit = request.args.get("limit", 500, type=int)
    limit = min(max(1, limit), 5000)  # clamp to reasonable range
    snapshots = storage.get_pnl_history(limit=limit)
    # Reverse to chronological order (oldest first) for charting
    snapshots.reverse()
    return jsonify({"equity_history": snapshots, "count": len(snapshots)}), 200


@api_bp.route("/drawdown", methods=["GET"])
@require_auth
def get_drawdown():
    """
    Return current drawdown metrics from TradingService.
    """
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        pnl = ctx.get_pnl()
        initial = pnl.get("initial_capital", 1_000_000)
        equity = pnl.get("equity", initial)
        dd_val = max(0, initial - equity)
        dd_pct = round((dd_val / initial) * 100, 2) if initial > 0 else 0
        return (
            jsonify(
                {
                    "current_equity": equity,
                    "peak_equity": initial,
                    "drawdown_value": round(dd_val, 2),
                    "drawdown_pct": dd_pct,
                }
            ),
            200,
        )
    return jsonify({"error": "Authentication required"}), 401


# ------------------------------------------------------------------
# Orders
# ------------------------------------------------------------------


@api_bp.route("/place-order", methods=["POST"])
@require_auth
@rate_limit(max_calls=30, window_sec=60)
@audit_log(action="PLACE_ORDER")
def place_order():
    """
    Place a manual order.

    Body::

        {"symbol": "RELIANCE.NS", "side": "BUY", "qty": 10, "price": 2500}

    Requires JWT authentication.  Routes through TradingService when
    authenticated with a valid account, falls back to legacy OrderManager.
    """
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"error": "JSON body required"}), 400

    required = ("symbol", "side", "qty", "price")
    missing = [f for f in required if f not in body]
    if missing:
        return jsonify({"error": f"Missing fields: {missing}"}), 400

    if body["side"].upper() not in ("BUY", "SELL"):
        return jsonify({"error": "side must be BUY or SELL"}), 400

    # Gate manual orders when engine is stopped (unless config allows it)
    from app.config import ALLOW_MANUAL_WHEN_STOPPED

    if _controller and not _controller.is_running and not ALLOW_MANUAL_WHEN_STOPPED:
        return jsonify({"error": "Engine is stopped — manual orders disabled"}), 400

    try:
        qty = int(body["qty"])
        raw_price = float(body["price"])
    except (ValueError, TypeError):
        return jsonify({"error": "qty must be int, price must be float"}), 400

    # Resolve price for MARKET orders — use current market price when 0
    price = raw_price
    if price <= 0:
        price = _current_prices.get(body["symbol"], 0.0)
        if price <= 0:
            return jsonify({"error": f"No market price for {body['symbol']}"}), 400

    # ── Convert SL/TP from percentage to absolute price ──
    #   Frontend sends stop_loss=2 (meaning 2%) and target_pct=4 (meaning 4%).
    #   We convert these to actual price levels here.
    sl_pct = float(body.get("stop_loss", 0))
    tp_pct = float(body.get("target_pct", 0))
    side_upper = body["side"].upper()

    if sl_pct > 0 and sl_pct < price:
        # Looks like a percentage (small number relative to price)
        if side_upper == "BUY":
            stop_loss = round(price * (1 - sl_pct / 100), 2)
        else:
            stop_loss = round(price * (1 + sl_pct / 100), 2)
    else:
        stop_loss = sl_pct  # absolute price or 0

    if tp_pct > 0 and tp_pct < price:
        if side_upper == "BUY":
            take_profit = round(price * (1 + tp_pct / 100), 2)
        else:
            take_profit = round(price * (1 - tp_pct / 100), 2)
    else:
        take_profit = tp_pct  # absolute price or 0

    # ── Route through TradingContext if authenticated ──
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        result = ctx.place_order(
            symbol=body["symbol"],
            side=side_upper,
            qty=qty,
            price=price,
            order_type=body.get("order_type", "MARKET"),
            stop_loss=stop_loss,
            take_profit=take_profit,
            strategy="manual",
            idempotency_key=body.get("idempotency_key", ""),
        )
        if "error" in result:
            return jsonify({"error": result["error"]}), 400
        # result is {"order": {...}} from TradingService -- return directly
        order_data = result.get("order", result)
        return jsonify({"order": order_data}), 201

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/cancel-order", methods=["POST"])
@require_auth
@rate_limit(max_calls=30, window_sec=60)
@audit_log(action="CANCEL_ORDER")
def cancel_order():
    """Cancel an order.  Body: {"order_id": "..."}  Requires JWT."""
    body = request.get_json(silent=True)
    if not body or "order_id" not in body:
        return jsonify({"error": "order_id required"}), 400

    # ── Route through TradingContext if authenticated ──
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        result = ctx.cancel_order(body["order_id"])
        if "error" in result:
            return jsonify({"error": result["error"]}), 400
        return (
            jsonify(
                {"status": "cancelled", "order_id": body["order_id"], "order": result}
            ),
            200,
        )

    return jsonify({"error": "Authentication required"}), 401


@api_bp.route("/orders", methods=["GET"])
@require_auth
def get_orders():
    """Return recent orders with pagination.  Requires JWT.

    Query params:
        limit  — max rows (default 50, max 500)
        offset — row offset for pagination (default 0)
    """
    try:
        limit = min(int(request.args.get("limit", "50")), 500)
        offset = max(int(request.args.get("offset", "0")), 0)
    except (ValueError, TypeError):
        limit, offset = 50, 0

    # ── Route through TradingContext if authenticated ──
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        orders = ctx.get_orders(limit=limit)
        return jsonify({"orders": orders, "limit": limit, "offset": offset}), 200

    # Fallback: legacy DB
    from app.db import storage

    orders = storage.get_all_orders(limit=limit, offset=offset)
    return jsonify({"orders": orders, "limit": limit, "offset": offset}), 200


@api_bp.route("/trades", methods=["GET"])
@require_auth
def get_trades():
    """Return recent filled trades.  Requires JWT.

    Query params:
        limit — max rows (default 100, max 500)
    """
    try:
        limit = min(int(request.args.get("limit", "100")), 500)
    except (ValueError, TypeError):
        limit = 100

    # ── Route through TradingContext if authenticated ──
    ctx = getattr(g, "trading_ctx", None)
    if ctx:
        trades = ctx.get_trades(limit=limit)
        return jsonify({"trades": trades}), 200

    # Fallback: legacy DB
    from app.db import storage

    trades = storage.get_trades(limit=limit)
    return jsonify({"trades": trades}), 200


# ------------------------------------------------------------------
# ML prediction (standalone endpoint)
# ------------------------------------------------------------------


@api_bp.route("/ml-predict", methods=["GET"])
def ml_predict():
    """
    Return ML prediction for a symbol.

    Query params: ?symbol=RELIANCE.NS
    """
    symbol = request.args.get("symbol", "RELIANCE.NS")
    price = _current_prices.get(symbol, 0)

    if _ml_predict_fn is None:
        return jsonify({"error": "ML module not loaded", "ml_enabled": False}), 200

    try:
        prob = _ml_predict_fn(symbol, price)
        return (
            jsonify(
                {
                    "symbol": symbol,
                    "price": price,
                    "probability_up": round(prob, 4) if prob is not None else None,
                    "ml_enabled": True,
                }
            ),
            200,
        )
    except Exception as exc:
        return jsonify({"error": str(exc), "ml_enabled": True}), 500


# ------------------------------------------------------------------
# Data Source Debug Info
# ------------------------------------------------------------------


@api_bp.route("/datasource", methods=["GET"])
def get_datasource():
    """Return data source info per symbol — CSV date range, source type, mode."""
    from app.config import MODE, DEFAULT_SYMBOLS, DATA_DIR
    from app.utils.data import load_cached_ohlcv, resolve_symbol
    from pathlib import Path

    result = {}
    for sym in DEFAULT_SYMBOLS:
        resolved = resolve_symbol(sym)
        df = load_cached_ohlcv(resolved)
        csv_path = DATA_DIR / f"{resolved.replace('.', '_')}_1d.csv"

        info = {
            "symbol": sym,
            "resolved": resolved,
            "source": "unknown",
            "csv_exists": csv_path.exists(),
            "rows": 0,
            "date_range": None,
        }

        if not df.empty:
            info["rows"] = len(df)
            try:
                first_date = (
                    str(df.index[0].date())
                    if hasattr(df.index[0], "date")
                    else str(df.index[0])
                )
                last_date = (
                    str(df.index[-1].date())
                    if hasattr(df.index[-1], "date")
                    else str(df.index[-1])
                )
                info["date_range"] = f"{first_date} → {last_date}"
            except Exception:
                info["date_range"] = "?"

            # Detect source: if CSV has >250 rows it's likely Yahoo; <250 synthetic
            if len(df) > 200:
                info["source"] = "Yahoo Cached"
            else:
                info["source"] = "Synthetic Generated"
        elif csv_path.exists():
            info["source"] = "CSV (empty)"
        else:
            info["source"] = "None"

        result[sym] = info

    return jsonify({"mode": MODE, "symbols": result}), 200


# ===========================================================================
#  ANALYTICS endpoints
# ===========================================================================


@api_bp.route("/analytics/performance", methods=["GET"])
def analytics_performance():
    """Return performance metrics computed from trade history."""
    try:
        from app.db import storage
        from app.analytics.performance import PerformanceCalculator

        trades = storage.get_trades(limit=5000)
        if not trades:
            return jsonify({"error": "No trades yet"}), 200

        calc = PerformanceCalculator()
        metrics = calc.compute_all(trades=list(reversed(trades)))
        return jsonify(metrics), 200
    except Exception as exc:
        logger.error("Analytics performance error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/analytics/equity", methods=["GET"])
def analytics_equity():
    """Return equity curve snapshots."""
    try:
        from app.db import storage

        limit = request.args.get("limit", 500, type=int)
        snapshots = storage.get_equity_snapshots(limit=limit)
        return jsonify({"snapshots": snapshots}), 200
    except Exception as exc:
        logger.error("Analytics equity error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/analytics/risk", methods=["GET"])
def analytics_risk():
    """Return risk snapshots."""
    try:
        from app.db import storage

        limit = request.args.get("limit", 200, type=int)
        snapshots = storage.get_risk_snapshots(limit=limit)
        return jsonify({"snapshots": snapshots}), 200
    except Exception as exc:
        logger.error("Analytics risk error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/analytics/execution", methods=["GET"])
def analytics_execution():
    """Return execution / TCA statistics."""
    try:
        from app.db import storage

        stats = storage.get_execution_stats()
        log = storage.get_execution_log(limit=50)
        return jsonify({"stats": stats, "recent": log}), 200
    except Exception as exc:
        logger.error("Analytics execution error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/analytics/journal", methods=["GET"])
def analytics_journal():
    """Return trade journal with grading and grouping."""
    try:
        from app.db import storage
        from app.analytics.trade_journal import TradeJournal

        journal = TradeJournal(storage_module=storage)
        entries = journal.get_journal(limit=100)
        stats = journal.get_stats_by_strategy()

        return (
            jsonify(
                {
                    "entries": entries,
                    "stats": stats,
                }
            ),
            200,
        )
    except Exception as exc:
        logger.error("Analytics journal error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/diagnostics", methods=["GET"])
def diagnostics():
    """Return engine health diagnostics."""
    try:
        # Try to get diagnostics from TradingEngine
        from app.main import trading_engine

        return jsonify(trading_engine.diagnostics), 200
    except Exception as exc:
        return (
            jsonify(
                {
                    "error": str(exc),
                    "engine_state": _controller.state if _controller else "UNKNOWN",
                }
            ),
            200,
        )


@api_bp.route("/emergency-stop", methods=["POST"])
@require_auth
@audit_log(action="EMERGENCY_STOP")
def emergency_stop():
    """Hard emergency stop — stops all trading immediately."""
    try:
        from app.main import trading_engine

        body = request.get_json(silent=True) or {}
        reason = body.get("reason", "Manual emergency stop via API")
        trading_engine.emergency_stop(reason)
        return jsonify({"status": "emergency_stop", "reason": reason}), 200
    except Exception as exc:
        logger.error("Emergency stop error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/engine-state", methods=["GET"])
def get_engine_state():
    """Return EngineStateManager snapshot."""
    try:
        from app.main import trading_engine

        return jsonify(trading_engine.state_manager.snapshot), 200
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/reset-circuit-breaker", methods=["POST"])
@require_auth
@audit_log(action="RESET_CIRCUIT_BREAKER")
def reset_circuit_breaker():
    """Reset circuit breaker and resume trading."""
    try:
        from app.main import trading_engine

        trading_engine.state_manager.reset_circuit_breaker()
        trading_engine.drawdown_monitor.reset_circuit_breaker()
        return jsonify({"status": "circuit_breaker_reset"}), 200
    except Exception as exc:
        logger.error("Reset circuit breaker error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/reset-emergency", methods=["POST"])
@require_auth
@audit_log(action="RESET_EMERGENCY")
def reset_emergency():
    """Full reset from emergency state."""
    try:
        from app.main import trading_engine

        trading_engine.state_manager.reset_emergency()
        trading_engine.drawdown_monitor.reset_circuit_breaker()
        return (
            jsonify(
                {
                    "status": "emergency_reset",
                    "note": "Engine is STOPPED — call /start to resume",
                }
            ),
            200,
        )
    except Exception as exc:
        logger.error("Reset emergency error: %s", exc)
        return jsonify({"error": str(exc)}), 500


@api_bp.route("/risk-dashboard", methods=["GET"])
@require_auth
def risk_dashboard():
    """Consolidated risk + PnL dashboard for frontend polling.

    Returns exposure, drawdown, equity, PnL, and risk limits in one call.
    Uses TradingContext (v2) for PnL when authenticated, falls back to legacy.
    """
    try:
        from app.main import trading_engine

        # ── Use TradingContext PnL when authenticated ──
        ctx = getattr(g, "trading_ctx", None)
        if ctx:
            pnl = ctx.get_pnl()
        else:
            pnl = {}

        risk = (
            trading_engine.risk_manager.dashboard if trading_engine.risk_manager else {}
        )
        dd = {
            "current_pct": round(
                trading_engine.drawdown_monitor.current_drawdown_pct, 2
            ),
            "max_pct": round(trading_engine.drawdown_monitor.max_drawdown_pct, 2),
            "circuit_breaker": trading_engine.drawdown_monitor.circuit_breaker_triggered,
        }
        state = trading_engine.state_manager.snapshot
        return (
            jsonify(
                {
                    "pnl": pnl,
                    "risk": risk,
                    "drawdown": dd,
                    "engine_state": state,
                }
            ),
            200,
        )
    except Exception as exc:
        logger.error("Risk dashboard error: %s", exc)
        return jsonify({"error": str(exc)}), 500


# ===========================================================================
#  SYSTEM STATUS  (comprehensive system health endpoint)
# ===========================================================================


@api_bp.route("/system-status", methods=["GET"])
def system_status():
    """
    Comprehensive system status — returns mode, health, components, and version.

    This is the authoritative endpoint for frontend system awareness.
    Public (no auth required) so the login screen can show system state.
    """
    from app.config import MODE, LIVE_DATA, DEFAULT_SYMBOLS, INITIAL_CAPITAL
    import sys

    # Engine state
    engine_state = "UNKNOWN"
    engine_running = False
    if _controller:
        engine_state = _controller.state.value
        engine_running = _controller.is_running

    # Market clock
    market_info = {}
    if _clock:
        market_info = {
            "ist_time": _clock.now().strftime("%H:%M:%S"),
            "market_open": _clock.is_market_open(),
            "utc_timestamp": _clock.now_iso(),
        }

    # Data mode
    data_mode = "SIMULATION"
    data_provider = "simulated"
    try:
        from app.services.market_data_service import MarketDataService

        if hasattr(MarketDataService, "mode"):
            data_mode = MarketDataService.mode
        if hasattr(MarketDataService, "active_provider_name"):
            data_provider = MarketDataService.active_provider_name
    except Exception:
        pass

    # Component health
    components = {
        "engine": {"status": "ok" if _engine else "missing"},
        "broker": {"status": "ok"},
        "trading_service": {"status": "ok"},
        "clock": {"status": "ok" if _clock else "missing"},
    }

    # Risk state
    risk_state = "NORMAL"
    circuit_breaker = False
    try:
        from app.main import trading_engine

        if trading_engine.risk_manager:
            risk_state = trading_engine.risk_manager.risk_state.value
        circuit_breaker = trading_engine.drawdown_monitor.circuit_breaker_triggered
    except Exception:
        pass

    return (
        jsonify(
            {
                "version": "2.0.0",
                "mode": MODE,
                "data_mode": data_mode,
                "data_provider": data_provider,
                "live_data": LIVE_DATA,
                "engine": {
                    "state": engine_state,
                    "running": engine_running,
                },
                "market": market_info,
                "risk": {
                    "state": risk_state,
                    "circuit_breaker": circuit_breaker,
                    "daily_loss_halted": False,
                },
                "config": {
                    "symbols_count": len(DEFAULT_SYMBOLS),
                    "initial_capital": INITIAL_CAPITAL,
                },
                "components": components,
                "python_version": sys.version.split()[0],
            }
        ),
        200,
    )
