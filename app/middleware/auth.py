"""
app/middleware/auth.py
=====================
Unified authentication middleware.

Provides ``require_auth`` — a decorator that:
    1. Extracts JWT from ``Authorization: Bearer <token>`` header
    2. Falls back to session-based auth (backward compatibility)
    3. Falls back to X-User-ID / X-Account-ID headers (internal)
    4. Injects ``g.current_user`` and ``g.trading_ctx`` into Flask ``g``
    5. Returns 401 if no valid auth is found

Usage::

    from app.middleware.auth import require_auth

    @app.route('/api/place-order', methods=['POST'])
    @require_auth
    def place_order():
        ctx = g.trading_ctx   # TradingContext for this user
        ...

For routes that should work WITHOUT auth (e.g. /api/candles, /api/clock),
simply omit the decorator.
"""

import functools
import logging
import os
import time

import jwt
from flask import g, jsonify, request, session

logger = logging.getLogger(__name__)

# JWT configuration (mirrors auth.py)
_JWT_SECRET = os.getenv("JWT_SECRET", os.getenv("SECRET_KEY", "dev-jwt-secret"))
_JWT_ALGORITHM = "HS256"


def _extract_user() -> dict:
    """
    Extract authenticated user from request.

    Priority:
        1. JWT Bearer token
        2. Session cookie
        3. X-User-ID / X-Account-ID headers (internal/gateway)

    Returns dict with user_id, username, account_id or empty dict.
    """
    # 1. JWT Bearer token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        try:
            payload = jwt.decode(
                auth_header[7:], _JWT_SECRET, algorithms=[_JWT_ALGORITHM]
            )
            return {
                "user_id": payload["sub"],
                "username": payload.get("username", ""),
                "account_id": payload.get("account_id", ""),
            }
        except jwt.ExpiredSignatureError:
            return {}
        except jwt.InvalidTokenError:
            return {}

    # 2. Session cookie
    if session.get("user_id"):
        return {
            "user_id": session["user_id"],
            "username": session.get("username", ""),
            "account_id": session.get("account_id", ""),
        }

    # 3. X-headers (for internal/gateway calls)
    x_user = request.headers.get("X-User-ID", "")
    x_account = request.headers.get("X-Account-ID", "")
    if x_user:
        return {
            "user_id": x_user,
            "username": request.headers.get("X-Username", ""),
            "account_id": x_account,
        }

    return {}


def require_auth(f):
    """
    Decorator: require valid JWT, session, or X-header auth.

    On success, sets:
        - ``g.current_user`` — dict with user_id, username, account_id
        - ``g.trading_ctx``  — TradingContext for this user+account

    On failure, returns 401 JSON.
    """

    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = _extract_user()
        if not user or not user.get("user_id"):
            return jsonify({"error": "Authentication required"}), 401

        g.current_user = user

        # Lazily create TradingContext
        account_id = user.get("account_id", "")
        if account_id:
            from app.services.trading_context import TradingContext

            g.trading_ctx = TradingContext.for_user(user["user_id"], account_id)
        else:
            g.trading_ctx = None

        return f(*args, **kwargs)

    return wrapper


def optional_auth(f):
    """
    Decorator: attempt auth extraction but DON'T fail if absent.

    Sets ``g.current_user`` if auth is present, None otherwise.
    Useful for routes that behave differently when authenticated
    (e.g. returning per-user data vs global data).
    """

    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = _extract_user()
        g.current_user = user if user and user.get("user_id") else None
        g.trading_ctx = None

        if g.current_user and g.current_user.get("account_id"):
            try:
                from app.services.trading_context import TradingContext

                g.trading_ctx = TradingContext.for_user(
                    g.current_user["user_id"],
                    g.current_user["account_id"],
                )
            except Exception:
                pass

        return f(*args, **kwargs)

    return wrapper
