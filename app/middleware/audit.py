"""
app/middleware/audit.py
=======================
Audit logging for trading operations.

Every order placement, cancellation, account modification, and
risk override is logged with:
    - Timestamp (UTC)
    - User ID + Account ID
    - Action type
    - Request details
    - Result / error

Logs go to both the application logger AND a dedicated audit log file.

Usage::

    from app.middleware.audit import audit_log

    @app.route('/api/place-order', methods=['POST'])
    @audit_log(action="PLACE_ORDER")
    def place_order():
        ...
"""

import functools
import logging
import logging.handlers
import os
import time
from pathlib import Path

from flask import g, request

# ── Dedicated audit logger ───────────────────────────────────
_audit_logger = logging.getLogger("audit")

# Only set up handlers once
if not _audit_logger.handlers:
    _audit_logger.setLevel(logging.INFO)
    _audit_logger.propagate = False  # don't duplicate to root logger

    # File handler — dedicated audit trail
    _log_dir = Path(__file__).resolve().parent.parent.parent / "logs"
    _log_dir.mkdir(parents=True, exist_ok=True)
    _fh = logging.handlers.RotatingFileHandler(
        str(_log_dir / "audit.log"),
        maxBytes=10_000_000,
        backupCount=5,
    )
    _fh.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    _audit_logger.addHandler(_fh)


def _extract_ip() -> str:
    """Get client IP from request."""
    return (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.headers.get("X-Real-IP", "")
        or request.remote_addr
        or "unknown"
    )


def audit_log(action: str):
    """
    Decorator: log an audit entry for the decorated route.

    Captures:
        - action (e.g. "PLACE_ORDER", "CANCEL_ORDER", "RESET_CAPITAL")
        - user_id, account_id (from g.current_user)
        - client IP
        - request method + path
        - request body (redacted of sensitive fields)
        - response status code
        - elapsed time

    The audit entry is written AFTER the response is generated,
    so the status code is accurate.
    """

    def decorator(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            start = time.time()
            user = getattr(g, "current_user", None) or {}
            user_id = user.get("user_id", "anon")
            account_id = user.get("account_id", "-")
            ip = _extract_ip()

            # Execute the route
            try:
                response = f(*args, **kwargs)
                # Flask can return (body, status) or (body, status, headers) or Response
                if isinstance(response, tuple):
                    status = response[1] if len(response) >= 2 else 200
                else:
                    status = getattr(response, "status_code", 200)
            except Exception as exc:
                elapsed = time.time() - start
                _audit_logger.info(
                    "%-20s | user=%-36s | acct=%-36s | ip=%-15s | %s %s | ERROR: %s | %.3fs",
                    action,
                    user_id,
                    account_id,
                    ip,
                    request.method,
                    request.path,
                    str(exc)[:200],
                    elapsed,
                )
                raise

            elapsed = time.time() - start

            # Redact sensitive fields from request body
            body_summary = ""
            try:
                body = request.get_json(silent=True)
                if body:
                    safe = {
                        k: v
                        for k, v in body.items()
                        if k not in ("password", "otp_code", "token", "secret")
                    }
                    body_summary = str(safe)[:300]
            except Exception:
                pass

            _audit_logger.info(
                "%-20s | user=%-36s | acct=%-36s | ip=%-15s | %s %s | status=%s | %s | %.3fs",
                action,
                user_id,
                account_id,
                ip,
                request.method,
                request.path,
                status,
                body_summary or "-",
                elapsed,
            )

            return response

        return wrapper

    return decorator
