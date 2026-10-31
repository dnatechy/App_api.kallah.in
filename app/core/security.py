"""Server-authenticated session middleware for protected endpoints."""
from functools import wraps

from flask import g, request

from app.core.errors import ApiError


def require_authentication(route):
    @wraps(route)
    def guarded(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer ") or not header[7:].strip():
            raise ApiError(401, "AUTH_REQUIRED", "Authentication required")
        from app.modules.auth.service import authenticate_access_token
        g.auth_session = authenticate_access_token(header[7:].strip())
        return route(*args, **kwargs)
    return guarded
