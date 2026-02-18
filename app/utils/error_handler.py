"""
app/utils/error_handler.py
===========================
Global error handling middleware for Flask.

Provides:
    - Structured JSON error responses for all HTTP errors
    - Uncaught exception handler
    - Request/response logging
    - Rate limiting protection
"""

import logging
import time
import traceback
from functools import wraps
from flask import jsonify, request

logger = logging.getLogger(__name__)


def register_error_handlers(app):
    """Register all error handlers with the Flask app."""

    @app.errorhandler(400)
    def bad_request(e):
        return (
            jsonify(
                {
                    "error": "Bad Request",
                    "message": (
                        str(e.description) if hasattr(e, "description") else str(e)
                    ),
                    "status": 400,
                }
            ),
            400,
        )

    @app.errorhandler(401)
    def unauthorized(e):
        return (
            jsonify(
                {
                    "error": "Unauthorized",
                    "message": "Authentication required",
                    "status": 401,
                }
            ),
            401,
        )

    @app.errorhandler(403)
    def forbidden(e):
        return (
            jsonify(
                {
                    "error": "Forbidden",
                    "message": "You do not have permission to access this resource",
                    "status": 403,
                }
            ),
            403,
        )

    @app.errorhandler(404)
    def not_found(e):
        # Don't log 404s for static assets
        if not request.path.startswith("/static"):
            logger.debug("404: %s %s", request.method, request.path)
        return (
            jsonify(
                {
                    "error": "Not Found",
                    "message": f"The requested URL {request.path} was not found",
                    "status": 404,
                }
            ),
            404,
        )

    @app.errorhandler(405)
    def method_not_allowed(e):
        return (
            jsonify(
                {
                    "error": "Method Not Allowed",
                    "message": f"{request.method} is not allowed for {request.path}",
                    "status": 405,
                }
            ),
            405,
        )

    @app.errorhandler(429)
    def rate_limited(e):
        return (
            jsonify(
                {
                    "error": "Too Many Requests",
                    "message": "Rate limit exceeded. Please try again later.",
                    "status": 429,
                }
            ),
            429,
        )

    @app.errorhandler(500)
    def internal_error(e):
        logger.error(
            "500 Internal Error: %s %s\n%s",
            request.method,
            request.path,
            traceback.format_exc(),
        )
        return (
            jsonify(
                {
                    "error": "Internal Server Error",
                    "message": "An unexpected error occurred. Please try again.",
                    "status": 500,
                }
            ),
            500,
        )

    @app.errorhandler(Exception)
    def unhandled_exception(e):
        logger.error(
            "Unhandled exception: %s %s — %s\n%s",
            request.method,
            request.path,
            str(e),
            traceback.format_exc(),
        )
        return (
            jsonify(
                {
                    "error": "Internal Server Error",
                    "message": "An unexpected error occurred.",
                    "status": 500,
                }
            ),
            500,
        )

    logger.info("Global error handlers registered")


def register_request_logging(app):
    """Log slow requests and errors."""

    @app.before_request
    def _start_timer():
        request._start_time = time.time()

    @app.after_request
    def _log_response(response):
        if hasattr(request, "_start_time"):
            duration_ms = (time.time() - request._start_time) * 1000
            # Log slow requests (>500ms) or errors
            if duration_ms > 500 or response.status_code >= 400:
                logger.info(
                    "%s %s → %d (%.1fms)",
                    request.method,
                    request.path,
                    response.status_code,
                    duration_ms,
                )
        return response


def retry(
    max_attempts: int = 3,
    delay: float = 0.5,
    backoff: float = 2.0,
    exceptions: tuple = (Exception,),
):
    """Decorator: retry a function on failure with exponential backoff.

    Usage::

        @retry(max_attempts=3, delay=1.0)
        def fragile_operation():
            ...
    """

    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            current_delay = delay
            last_exception = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as e:
                    last_exception = e
                    if attempt < max_attempts:
                        logger.warning(
                            "Retry %d/%d for %s: %s (next in %.1fs)",
                            attempt,
                            max_attempts,
                            func.__name__,
                            e,
                            current_delay,
                        )
                        time.sleep(current_delay)
                        current_delay *= backoff
                    else:
                        logger.error(
                            "All %d attempts failed for %s: %s",
                            max_attempts,
                            func.__name__,
                            e,
                        )
            raise last_exception

        return wrapper

    return decorator
