"""Public version lookup; no device session is required to update an APK."""
from flask import Blueprint, request

from app.core.errors import ApiError
from app.core.response import success
from app.modules.app_updates.service import latest_release

blueprint = Blueprint("app_updates", __name__)


@blueprint.get("/app-updates/latest")
def latest():
    if set(request.args.keys()) != {"app", "platform"} or any(
        len(request.args.getlist(name)) != 1 for name in ("app", "platform")
    ):
        raise ApiError(400, "INVALID_UPDATE_QUERY", "Provide one app and one platform")
    return success(latest_release(request.args["app"], request.args["platform"]))
