"""Standard safe HTTP errors; never return tracebacks or database internals."""
from __future__ import annotations

from flask import current_app, g
from werkzeug.exceptions import HTTPException

from app.core.response import failure


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def register_error_handlers(app):
    @app.errorhandler(ApiError)
    def known_error(error):
        return failure(error.code, error.message, error.status, details=error.details)

    @app.errorhandler(HTTPException)
    def http_error(error):
        return failure(
            "HTTP_ERROR",
            "Invalid API request" if (error.code or 500) < 500 else "Service unavailable",
            error.code or 500,
        )

    @app.errorhandler(Exception)
    def unknown_error(error):
        # Do not log raw exception text: provider errors may include secrets.
        current_app.logger.error(
            "Unhandled API error type=%s request_id=%s",
            type(error).__name__,
            g.get("request_id"),
        )
        return failure("INTERNAL_ERROR", "Internal server error", 500)
