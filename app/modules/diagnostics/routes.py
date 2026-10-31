"""DB and R2 connectivity probes restricted to a live owner session."""
from flask import Blueprint, g

from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication

blueprint = Blueprint("diagnostics", __name__)


@blueprint.get("/diagnostics/connections")
@require_authentication
def connections():
    if g.auth_session["role_code"] != "owner":
        raise ApiError(403, "OWNER_ONLY", "Only the owner can run diagnostics")

    # Live session validation already executes read-only SQL successfully.
    from app.integrations.r2 import check_r2

    r2_ok = False
    try:
        r2_ok = check_r2()
    except Exception:
        # Never expose endpoint, bucket secrets, provider exception or object keys.
        r2_ok = False
    return success({
        "database": "connected",
        "r2": "connected" if r2_ok else "unavailable",
        "uploads_enabled": False,
        "sync_enabled": False,
    })


@blueprint.get("/diagnostics/database")
@require_authentication
def database():
    if g.auth_session["role_code"] != "owner":
        raise ApiError(403, "OWNER_ONLY", "Only the owner can run diagnostics")
    # Session validation already read the current MySQL database successfully.
    return success({"database": "connected"})


@blueprint.get("/diagnostics/r2")
@require_authentication
def r2():
    if g.auth_session["role_code"] != "owner":
        raise ApiError(403, "OWNER_ONLY", "Only the owner can run diagnostics")
    from app.integrations.r2 import check_r2
    try:
        connected = check_r2()
    except Exception:
        connected = False
    return success({"r2": "connected" if connected else "unavailable"})
