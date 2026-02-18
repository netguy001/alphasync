"""
app/routes/multi_user_api.py
=============================
Multi-user REST API endpoints.

All endpoints require user context via JWT token, X-User-Id / X-Account-Id
headers, or session (set after login).

This blueprint supplements the existing api.py — the legacy single-user
endpoints remain for backward compatibility.
"""

import logging
from flask import Blueprint, jsonify, request, Response, session

from app.routes.auth import _get_current_user_from_token

logger = logging.getLogger(__name__)

mu_api = Blueprint("mu_api", __name__, url_prefix="/api/v2")


def _get_user_context() -> tuple:
    """Extract user_id and account_id from request.

    Priority: JWT token → X-headers → session.
    Returns (user_id, account_id).
    """
    # Try JWT first
    jwt_user = _get_current_user_from_token()
    if jwt_user:
        return jwt_user.get("user_id", ""), jwt_user.get("account_id", "")

    # Fall back to headers then session
    user_id = request.headers.get("X-User-Id") or session.get("user_id")
    account_id = request.headers.get("X-Account-Id") or session.get("account_id")
    return user_id, account_id


def _require_auth():
    """Validate user context. Returns error response or None."""
    user_id, account_id = _get_user_context()
    if not user_id:
        return jsonify({"error": "Authentication required"}), 401
    return None


# ===========================================================================
#  AUTH
# ===========================================================================


@mu_api.route("/auth/register", methods=["POST"])
def register():
    """Register a new user.

    Body: {"username": "...", "password": "...", "email": "..."}
    """
    from app.services.user_service import UserService

    body = request.get_json(silent=True) or {}
    username = body.get("username", "")
    password = body.get("password", "")
    email = body.get("email")

    result = UserService.register(username, password, email)
    if "error" in result:
        return jsonify(result), 400

    # Set session
    session["user_id"] = result["user"]["id"]
    if result.get("account"):
        session["account_id"] = result["account"]["id"]

    return jsonify(result), 201


@mu_api.route("/auth/login", methods=["POST"])
def login():
    """Login.

    Body: {"username": "...", "password": "...", "otp_code": "123456"}
    """
    from app.services.user_service import UserService

    body = request.get_json(silent=True) or {}
    result = UserService.login(
        body.get("username", ""),
        body.get("password", ""),
        otp_code=body.get("otp_code"),
    )
    if "error" in result:
        status = 401
        return jsonify(result), status

    session["user_id"] = result["user"]["id"]
    if result.get("account"):
        session["account_id"] = result["account"]["id"]

    # Issue JWT token
    from app.routes.auth import _create_token

    account_id = result.get("account", {}).get("id", "")
    token = _create_token(result["user"]["id"], result["user"]["username"], account_id)
    result["token"] = token

    return jsonify(result), 200


@mu_api.route("/auth/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"status": "logged_out"}), 200


# ===========================================================================
#  ACCOUNT
# ===========================================================================


@mu_api.route("/account", methods=["GET"])
def get_account():
    """Get current user's account info."""
    err = _require_auth()
    if err:
        return err

    from app.services.account_service import AccountService

    user_id, account_id = _get_user_context()
    if account_id:
        account = AccountService.get_account(account_id)
    else:
        account = AccountService.get_user_account(user_id)

    if not account:
        return jsonify({"error": "No account found"}), 404
    return jsonify(account.to_dict()), 200


@mu_api.route("/account/reset", methods=["POST"])
def reset_account():
    """Reset account capital.

    Body (optional): {"capital": 1000000}
    """
    err = _require_auth()
    if err:
        return err

    from app.services.account_service import AccountService

    _, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}
    new_capital = body.get("capital")

    result = AccountService.reset_capital(account_id, new_capital)
    return jsonify(result), 200 if "error" not in result else 400


@mu_api.route("/account/modify-capital", methods=["POST"])
def modify_capital():
    """Change account capital.

    Body: {"capital": 2000000}
    """
    err = _require_auth()
    if err:
        return err

    from app.services.account_service import AccountService

    _, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}
    new_capital = body.get("capital")

    if not new_capital:
        return jsonify({"error": "capital field required"}), 400

    result = AccountService.modify_capital(account_id, float(new_capital))
    status = 200 if "error" not in result else 400
    return jsonify(result), status


@mu_api.route("/account/risk-profile", methods=["GET"])
def get_risk_profile():
    err = _require_auth()
    if err:
        return err

    from app.services.account_service import AccountService

    _, account_id = _get_user_context()
    profile = AccountService.get_risk_profile(account_id)
    if not profile:
        return jsonify({"error": "No risk profile"}), 404
    return jsonify(profile.to_dict()), 200


@mu_api.route("/account/risk-profile", methods=["PUT"])
def update_risk_profile():
    """Update risk limits.

    Body: {"max_exposure_pct": 90, "daily_loss_limit": 100000, ...}
    """
    err = _require_auth()
    if err:
        return err

    from app.services.account_service import AccountService

    _, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}
    result = AccountService.update_risk_profile(account_id, body)
    status = 200 if "error" not in result else 400
    return jsonify(result), status


# ===========================================================================
#  TRADING
# ===========================================================================


@mu_api.route("/place-order", methods=["POST"])
def place_order():
    """Place a manual order.

    Body: {"symbol": "RELIANCE.NS", "side": "BUY", "qty": 10, "price": 2500,
           "stop_loss": 2450, "take_profit": 2600}
    """
    err = _require_auth()
    if err:
        return err

    from app.services.trading_service import TradingService

    _, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}

    required = ("symbol", "side", "qty", "price")
    missing = [f for f in required if f not in body]
    if missing:
        return jsonify({"error": f"Missing fields: {missing}"}), 400

    result = TradingService.place_order(
        account_id=account_id,
        symbol=body["symbol"],
        side=body["side"],
        qty=int(body["qty"]),
        price=float(body["price"]),
        stop_loss=float(body.get("stop_loss", 0)),
        take_profit=float(body.get("take_profit", 0)),
        strategy="manual",
    )

    status = 201 if "order" in result else 400
    return jsonify(result), status


@mu_api.route("/cancel-order", methods=["POST"])
def cancel_order():
    """Cancel an open order. Body: {"order_id": "..."}"""
    err = _require_auth()
    if err:
        return err

    from app.services.trading_service import TradingService

    _, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}
    if "order_id" not in body:
        return jsonify({"error": "order_id required"}), 400

    result = TradingService.cancel_order(body["order_id"], account_id)
    status = 200 if "error" not in result else 400
    return jsonify(result), status


@mu_api.route("/orders", methods=["GET"])
def get_orders():
    """Get user's orders."""
    err = _require_auth()
    if err:
        return err

    from app.services.trading_service import TradingService

    _, account_id = _get_user_context()
    limit = request.args.get("limit", 50, type=int)
    offset = request.args.get("offset", 0, type=int)
    orders = TradingService.get_orders(account_id, limit=limit, offset=offset)
    return jsonify({"orders": orders}), 200


@mu_api.route("/trades", methods=["GET"])
def get_trades():
    """Get user's trade history."""
    err = _require_auth()
    if err:
        return err

    from app.services.trading_service import TradingService

    _, account_id = _get_user_context()
    limit = request.args.get("limit", 100, type=int)
    trades = TradingService.get_trades(account_id, limit=limit)
    return jsonify({"trades": trades}), 200


# ===========================================================================
#  ALGO ENGINE
# ===========================================================================


@mu_api.route("/algo/start", methods=["POST"])
def start_algo():
    """Start algo engine.

    Body: {"strategy": "sma_crossover", "symbols": ["RELIANCE.NS"]}
    """
    err = _require_auth()
    if err:
        return err

    from app.services.algo_service import AlgoService

    user_id, account_id = _get_user_context()
    body = request.get_json(silent=True) or {}

    result = AlgoService.start_algo(
        user_id=user_id,
        account_id=account_id,
        strategy=body.get("strategy", "sma_crossover"),
        symbols=body.get("symbols"),
        config=body.get("config"),
    )
    status = 200 if "error" not in result else 400
    return jsonify(result), status


@mu_api.route("/algo/stop", methods=["POST"])
def stop_algo():
    """Stop algo engine for current user."""
    err = _require_auth()
    if err:
        return err

    from app.services.algo_service import AlgoService

    user_id, _ = _get_user_context()
    result = AlgoService.stop_algo(user_id)
    status = 200 if "error" not in result else 400
    return jsonify(result), status


@mu_api.route("/algo/status", methods=["GET"])
def algo_status():
    """Get algo engine status."""
    err = _require_auth()
    if err:
        return err

    from app.services.algo_service import AlgoService

    user_id, _ = _get_user_context()
    return jsonify(AlgoService.get_status(user_id)), 200


@mu_api.route("/algo/runs", methods=["GET"])
def algo_runs():
    """Get algo run history."""
    err = _require_auth()
    if err:
        return err

    from app.services.algo_service import AlgoService

    user_id, _ = _get_user_context()
    limit = request.args.get("limit", 20, type=int)
    return jsonify({"runs": AlgoService.get_runs(user_id, limit)}), 200


# ===========================================================================
#  RISK
# ===========================================================================


@mu_api.route("/risk/dashboard", methods=["GET"])
def risk_dashboard():
    """Get full risk dashboard."""
    err = _require_auth()
    if err:
        return err

    from app.services.risk_service import RiskService

    _, account_id = _get_user_context()
    return jsonify(RiskService.get_risk_dashboard(account_id)), 200


@mu_api.route("/risk/reset-halt", methods=["POST"])
def reset_risk_halt():
    """Reset risk halt — allow trading to resume."""
    err = _require_auth()
    if err:
        return err

    from app.services.risk_service import RiskService

    _, account_id = _get_user_context()
    return jsonify(RiskService.reset_halt(account_id)), 200


# ===========================================================================
#  REPORTING / ANALYTICS
# ===========================================================================


@mu_api.route("/performance", methods=["GET"])
def performance():
    """Get performance metrics."""
    err = _require_auth()
    if err:
        return err

    from app.services.reporting_service import ReportingService

    _, account_id = _get_user_context()
    return jsonify(ReportingService.get_performance(account_id)), 200


@mu_api.route("/equity-curve", methods=["GET"])
def equity_curve():
    """Get equity curve data."""
    err = _require_auth()
    if err:
        return err

    from app.services.reporting_service import ReportingService

    _, account_id = _get_user_context()
    return jsonify({"curve": ReportingService.get_equity_curve(account_id)}), 200


@mu_api.route("/export/trades", methods=["GET"])
def export_trades():
    """Export trades as CSV download."""
    err = _require_auth()
    if err:
        return err

    from app.services.reporting_service import ReportingService

    _, account_id = _get_user_context()
    csv_data = ReportingService.export_trades_csv(account_id)

    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=trades.csv"},
    )


@mu_api.route("/export/orders", methods=["GET"])
def export_orders():
    """Export orders as CSV download."""
    err = _require_auth()
    if err:
        return err

    from app.services.reporting_service import ReportingService

    _, account_id = _get_user_context()
    csv_data = ReportingService.export_orders_csv(account_id)

    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=orders.csv"},
    )


# ===========================================================================
#  SYSTEM INFO
# ===========================================================================


@mu_api.route("/mode", methods=["GET"])
def get_mode():
    """Return current system mode (SIM or LIVE_DATA) + provider info."""
    from app.config import MODE
    from app.services.market_data_service import MarketDataService

    return (
        jsonify(
            {
                "mode": MODE.upper(),
                "data_mode": (
                    MarketDataService.mode
                    if hasattr(MarketDataService, "mode")
                    else "SIMULATION"
                ),
                "provider": (
                    MarketDataService.active_provider_name
                    if hasattr(MarketDataService, "active_provider_name")
                    else "unknown"
                ),
                "health": (
                    MarketDataService.health_check()
                    if hasattr(MarketDataService, "health_check")
                    else {}
                ),
            }
        ),
        200,
    )
