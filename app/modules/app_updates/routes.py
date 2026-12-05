"""Installer lookup for public legacy releases and enrolled DEV/TST devices."""
from flask import Blueprint, g, request

from app.core.config import hosted_environment_identity
from app.core.errors import ApiError
from app.core.response import success
from app.core.security import require_authentication
from app.modules.app_updates.service import latest_release

blueprint = Blueprint("app_updates", __name__)


@blueprint.get("/app-updates/latest")
def latest():
    if set(request.args.keys()) != {"app", "platform"} or any(
        len(request.args.getlist(name)) != 1 for name in ("app", "platform")
    ):
        raise ApiError(400, "INVALID_UPDATE_QUERY", "Provide one app and one platform")
    app = request.args["app"]
    platform = request.args["platform"]
    identity = hosted_environment_identity()
    if identity.get("environment") in ("dev", "tst") and app == "kallah-pos":
        return _device_release(app, platform, identity)
    if identity:
        release = latest_release(app, platform, environment=identity["environment"])
        return success({**release, **identity})
    return success(latest_release(app, platform))


@require_authentication
def _device_release(app, platform, identity):
    if platform != g.auth_session["registered_platform"]:
        raise ApiError(403, "PLATFORM_MISMATCH", "Update platform differs from device registration")
    release = latest_release(app, platform, environment=identity["environment"])
    return success({**release, **identity})
