"""
app/routes/auth.py
==================
Authentication routes with JWT + TOTP 2FA.

Endpoints:
    POST /auth/register       — create user, get QR code for 2FA setup
    POST /auth/verify-otp     — confirm 2FA setup with first OTP code
    POST /auth/login          — log in (password + OTP), receive JWT
    POST /auth/logout         — clear session
    GET  /auth/me             — return current user info (from JWT or session)
    POST /auth/refresh        — refresh JWT token

JWT tokens are sent via ``Authorization: Bearer <token>`` header.
Session-based auth is still supported for backward compatibility.
"""

import functools
import logging
import os
import time

import jwt
from flask import Blueprint, jsonify, request, session, g

from app.services.user_service import UserService

logger = logging.getLogger(__name__)

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")

# JWT configuration
_JWT_SECRET = os.getenv("JWT_SECRET", os.getenv("SECRET_KEY", "dev-jwt-secret"))
_JWT_ALGORITHM = "HS256"
_JWT_EXPIRY_SEC = int(os.getenv("JWT_EXPIRY_SEC", "3600"))  # 1 hour
_JWT_REFRESH_SEC = int(os.getenv("JWT_REFRESH_SEC", "86400"))  # 24 hours


# ── JWT Helpers ──────────────────────────────────────────────


def _create_token(
    user_id: str, username: str, account_id: str = "", expiry: int = None
) -> str:
    """Create a signed JWT token."""
    now = int(time.time())
    payload = {
        "sub": user_id,
        "username": username,
        "account_id": account_id,
        "iat": now,
        "exp": now + (expiry or _JWT_EXPIRY_SEC),
    }
    return jwt.encode(payload, _JWT_SECRET, algorithm=_JWT_ALGORITHM)


def _decode_token(token: str) -> dict:
    """Decode and validate a JWT token.  Raises on expiry / invalid."""
    return jwt.decode(token, _JWT_SECRET, algorithms=[_JWT_ALGORITHM])


def _get_current_user_from_token() -> dict:
    """Extract user info from Bearer token or session.  Returns {} if none."""
    # Try JWT first
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        try:
            payload = _decode_token(auth_header[7:])
            return {
                "user_id": payload["sub"],
                "username": payload.get("username", ""),
                "account_id": payload.get("account_id", ""),
            }
        except jwt.ExpiredSignatureError:
            return {}
        except jwt.InvalidTokenError:
            return {}

    # Fall back to session
    if session.get("user_id"):
        return {
            "user_id": session["user_id"],
            "username": session.get("username", ""),
            "account_id": session.get("account_id", ""),
        }
    return {}


def jwt_required(f):
    """Decorator: require valid JWT or session auth."""

    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        user = _get_current_user_from_token()
        if not user:
            return jsonify({"error": "Authentication required"}), 401
        g.current_user = user
        return f(*args, **kwargs)

    return wrapper


# ── Routes ───────────────────────────────────────────────────


@auth_bp.route("/register", methods=["POST"])
def register():
    """Register a new user.

    Body::
        {"username": "alice", "password": "secret123"}

    Returns user info + QR code for 2FA setup.
    """
    body = request.get_json(silent=True)
    if not body or not body.get("username") or not body.get("password"):
        return jsonify({"error": "username and password required"}), 400

    result = UserService.register(body["username"], body["password"], body.get("email"))
    if "error" in result:
        code = 409 if "taken" in result["error"] else 400
        return jsonify(result), code

    # Set session (backward compat) — but don't issue JWT until 2FA verified
    session["user_id"] = result["user"]["id"]
    session["username"] = result["user"]["username"]
    if result.get("account"):
        session["account_id"] = result["account"]["id"]

    logger.info("User registered: %s (2FA setup pending)", result["user"]["username"])
    return jsonify(result), 201


@auth_bp.route("/verify-otp", methods=["POST"])
def verify_otp():
    """Verify the first OTP code after registration.

    Body::
        {"user_id": "...", "otp_code": "123456"}
    """
    body = request.get_json(silent=True)
    if not body or not body.get("user_id") or not body.get("otp_code"):
        return jsonify({"error": "user_id and otp_code required"}), 400

    result = UserService.verify_totp_setup(body["user_id"], body["otp_code"])
    if "error" in result:
        return jsonify(result), 400

    # Issue JWT now that 2FA is verified
    user = result.get("user", {})
    account_id = session.get("account_id", "")
    token = _create_token(user.get("id", ""), user.get("username", ""), account_id)
    result["token"] = token

    logger.info("2FA verified for user %s -- JWT issued", user.get("username"))
    return jsonify(result), 200


@auth_bp.route("/login", methods=["POST"])
def login():
    """Log in with username, password, and OTP code.

    Body::
        {"username": "alice", "password": "secret123", "otp_code": "123456"}

    If 2FA is enabled and ``otp_code`` is missing, returns
    ``{"error": "OTP code required", "requires_otp": true}`` with 401.
    """
    body = request.get_json(silent=True)
    if not body or not body.get("username") or not body.get("password"):
        return jsonify({"error": "username and password required"}), 400

    result = UserService.login(
        body["username"],
        body["password"],
        otp_code=body.get("otp_code"),
    )
    if "error" in result:
        status = 401
        # If OTP is needed but missing, return 401 with requires_otp flag
        if result.get("requires_otp"):
            status = 401
        return jsonify(result), status

    # Set session (backward compat)
    session["user_id"] = result["user"]["id"]
    session["username"] = result["user"]["username"]
    if result.get("account"):
        session["account_id"] = result["account"]["id"]

    # Issue JWT
    account_id = result.get("account", {}).get("id", "")
    token = _create_token(result["user"]["id"], result["user"]["username"], account_id)
    result["token"] = token

    logger.info("User logged in: %s", result["user"]["username"])
    return jsonify(result), 200


@auth_bp.route("/refresh", methods=["POST"])
@jwt_required
def refresh():
    """Refresh the JWT token (extends expiry)."""
    user = g.current_user
    token = _create_token(
        user["user_id"],
        user["username"],
        user.get("account_id", ""),
        expiry=_JWT_REFRESH_SEC,
    )
    return jsonify({"token": token}), 200


@auth_bp.route("/logout", methods=["POST"])
def logout():
    """Clear the session.  JWT invalidation is client-side (discard token)."""
    username = session.get("username", "?")
    session.clear()
    logger.info("User logged out: %s", username)
    return jsonify({"status": "logged_out"}), 200


@auth_bp.route("/me", methods=["GET"])
def me():
    """Return the current user info.

    Checks JWT token first, then falls back to session.
    """
    user = _get_current_user_from_token()
    if user:
        return (
            jsonify(
                {
                    "logged_in": True,
                    **user,
                }
            ),
            200,
        )
    return jsonify({"logged_in": False}), 200


def get_current_account_id() -> str:
    """Helper: return the account_id for the current session/JWT."""
    user = _get_current_user_from_token()
    return user.get("account_id", "") if user else session.get("account_id", "")
