"""
app/middleware/rate_limit.py
============================
Simple in-memory rate limiter for API endpoints.

Uses a sliding-window counter per (client_ip, endpoint) pair.
No external dependency required (no Redis / Flask-Limiter).

Usage::

    from app.middleware.rate_limit import rate_limit

    @app.route('/api/place-order', methods=['POST'])
    @rate_limit(max_calls=30, window_sec=60)
    def place_order():
        ...

Limits are per-IP.  If behind a reverse proxy, set
``X-Forwarded-For`` or ``X-Real-IP`` headers.
"""

import functools
import logging
import threading
import time
from collections import defaultdict

from flask import jsonify, request

logger = logging.getLogger(__name__)

# Shared state: { (ip, endpoint): [timestamp, ...] }
_request_log: dict[tuple[str, str], list[float]] = defaultdict(list)
_lock = threading.Lock()

# Cleanup old entries every N calls
_cleanup_counter = 0
_CLEANUP_INTERVAL = 500


def _get_client_ip() -> str:
    """Extract client IP, respecting proxy headers."""
    return (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or request.headers.get("X-Real-IP", "")
        or request.remote_addr
        or "unknown"
    )


def _cleanup_old_entries(window_sec: float):
    """Prune timestamps older than the window."""
    global _cleanup_counter
    _cleanup_counter += 1
    if _cleanup_counter < _CLEANUP_INTERVAL:
        return
    _cleanup_counter = 0
    cutoff = time.time() - window_sec * 2
    keys_to_delete = []
    for key, timestamps in _request_log.items():
        _request_log[key] = [t for t in timestamps if t > cutoff]
        if not _request_log[key]:
            keys_to_delete.append(key)
    for key in keys_to_delete:
        del _request_log[key]


def rate_limit(max_calls: int = 60, window_sec: int = 60):
    """
    Decorator: enforce per-IP rate limit.

    Args:
        max_calls: Maximum requests allowed in the window.
        window_sec: Window size in seconds.

    Returns 429 Too Many Requests if limit is exceeded.
    """

    def decorator(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            ip = _get_client_ip()
            endpoint = request.endpoint or request.path
            key = (ip, endpoint)
            now = time.time()
            cutoff = now - window_sec

            with _lock:
                # Prune old timestamps
                _request_log[key] = [t for t in _request_log[key] if t > cutoff]

                if len(_request_log[key]) >= max_calls:
                    retry_after = int(window_sec - (now - _request_log[key][0])) + 1
                    logger.warning(
                        "Rate limit exceeded: %s on %s (%d/%d in %ds)",
                        ip,
                        endpoint,
                        len(_request_log[key]),
                        max_calls,
                        window_sec,
                    )
                    return (
                        jsonify(
                            {
                                "error": "Rate limit exceeded",
                                "retry_after": retry_after,
                            }
                        ),
                        429,
                        {"Retry-After": str(retry_after)},
                    )

                _request_log[key].append(now)
                _cleanup_old_entries(window_sec)

            return f(*args, **kwargs)

        return wrapper

    return decorator
