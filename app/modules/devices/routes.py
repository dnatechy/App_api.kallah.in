"""Verified activation, device status and server-approved secret access."""
from flask import Blueprint, current_app, g, request
from sqlalchemy.exc import SQLAlchemyError
from app.core.errors import ApiError
from app.core.config import hosted_environment_identity
from app.core.response import success
from app.core.security import require_authentication
from app.modules.devices import service
from app.modules.platform_admin import service as admin_service

blueprint = Blueprint("devices", __name__)


@blueprint.post("/devices/activate")
def activate():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success({**service.activate(body), **hosted_environment_identity()})


@blueprint.post("/devices/activation-check")
def activation_check():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success({**service.activate(body, check_only=True), **hosted_environment_identity()})


@blueprint.get("/devices/status")
@require_authentication
def status():
    return success({**service.get_status(g.auth_session), **hosted_environment_identity()})


@blueprint.get("/devices/system-sync")
@require_authentication
def system_sync():
    from app.modules.devices import system_sync as hourly
    allowed = {"catalog_revision", "notices_revision", "app_version"}
    if set(request.args) - allowed:
        raise ApiError(400, "INVALID_SYSTEM_SYNC_QUERY", "Unknown system sync parameter")
    return success(hourly.snapshot(
        g.auth_session,
        catalog_revision=request.args.get("catalog_revision"),
        notices_revision=request.args.get("notices_revision"),
        app_version=request.args.get("app_version", "1.0.0"),
    ))



def _secret_access_guard():
    if not request.is_secure:
        raise ApiError(403, "HTTPS_REQUIRED", "HTTPS is required")
    if not current_app.config.get("PLATFORM_ADMIN_ENABLED"):
        raise ApiError(503, "ADMIN_DISABLED", "Platform Admin is not enabled")
    admin_service.secret()


@blueprint.post("/devices/secret-access/request")
@require_authentication
def request_secret_access():
    _secret_access_guard()
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get("purpose") != "secret_page":
        raise ApiError(400, "INVALID_INPUT", "purpose=secret_page is required")
    try:
        admin_service.limit("pos-secret-access", request.remote_addr or "unknown")
        with admin_service.transaction() as db:
            result = admin_service.create_pos_secret_access(db, g.auth_session)
    except (SQLAlchemyError, RuntimeError) as error:
        raise ApiError(
            503, "SECRET_ACCESS_UNAVAILABLE",
            "Secret Access is not configured or its migration is pending",
        ) from error
    return success(result)


@blueprint.post("/devices/secret-access/verify")
@require_authentication
def verify_secret_access():
    _secret_access_guard()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    try:
        admin_service.limit("pos-secret-code", request.remote_addr or "unknown")
        with admin_service.transaction() as db:
            result = admin_service.verify_pos_secret_access(db, g.auth_session, body)
    except (SQLAlchemyError, RuntimeError) as error:
        raise ApiError(
            503, "SECRET_ACCESS_UNAVAILABLE",
            "Secret Access is not configured or its migration is pending",
        ) from error
    if isinstance(result, ApiError):
        raise result
    return success(result)


def _secret_recovery(verify=False):
    from app.modules.devices.secret_recovery import authenticate_recovery
    _secret_access_guard()
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, 'INVALID_JSON', 'A JSON object is required')
    if not verify and body.get('purpose') != 'secret_page':
        raise ApiError(400, 'INVALID_INPUT', 'purpose=secret_page is required')
    header = request.headers.get('Authorization', '')
    token = header[7:].strip() if header.startswith('Bearer ') else None
    try:
        admin_service.limit('pos-secret-recovery-code' if verify else
                            'pos-secret-recovery', request.remote_addr or 'unknown')
        with admin_service.transaction() as db:
            actor = authenticate_recovery(db, token, body.get('installation_instance_id'))
            if verify:
                result = admin_service.verify_pos_secret_access(db, actor, body)
            else:
                result = admin_service.create_pos_secret_access(db, actor)
    except (SQLAlchemyError, RuntimeError) as error:
        raise ApiError(503, 'SECRET_ACCESS_UNAVAILABLE',
                       'Secret recovery setup or database connection is unavailable') from error
    if isinstance(result, ApiError):
        raise result
    return success(result)


@blueprint.post('/devices/secret-access/recovery/request')
def request_secret_recovery():
    return _secret_recovery()


@blueprint.post('/devices/secret-access/recovery/verify')
def verify_secret_recovery():
    return _secret_recovery(verify=True)


@blueprint.post("/device-data/requests")
@require_authentication
def create_device_data_request():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_device_data_request(g.auth_session, body))


@blueprint.get("/device-data/requests/<request_uid>")
@require_authentication
def get_device_data_request(request_uid):
    return success(service.get_device_data_request(g.auth_session, request_uid))


@blueprint.get("/devices/commands")
@require_authentication
def claim_device_commands():
    return success(service.claim_device_commands(g.auth_session, request.args))


@blueprint.post("/devices/commands/<command_uid>/result")
@require_authentication
def submit_device_command_result(command_uid):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.submit_device_command_result(g.auth_session, command_uid, body))


@blueprint.post("/devices/commands/<command_uid>/snapshot-backup")
@require_authentication
def relay_device_backup(command_uid):
    if request.is_json:
        if not 0 < (request.content_length or 0) <= 1024 * 1024:
            raise ApiError(413, "INVALID_SIZE", "Backup part outside relay limit")
        part = request.get_json(silent=True)
        if not isinstance(part, dict) or "offset" not in part:
            raise ApiError(415, "INVALID_TYPE", "Backup part required")
        return success(service.relay_backup_part(g.auth_session, command_uid, part))
    # Compatibility for clients with direct binary transport.
    if request.mimetype != "application/octet-stream":
        raise ApiError(415, "INVALID_TYPE", "Binary backup required")
    if not 0 < (request.content_length or 0) <= service.SNAPSHOT_RELAY_MAX:
        raise ApiError(413, "INVALID_SIZE", "Backup outside relay limit")
    request.max_content_length = service.SNAPSHOT_RELAY_MAX
    return success(service.relay_device_backup(g.auth_session, command_uid, {
        "installation_uid": request.headers.get("X-Snapshot-Installation"),
        "request_uid": request.headers.get("X-Snapshot-Request"),
        "sha256": request.headers.get("X-Snapshot-SHA256"),
    }, request.get_data(cache=False)))


@blueprint.post("/devices/commands/<command_uid>/snapshot-upload-urls")
@require_authentication
def create_device_snapshot_upload_urls(command_uid):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.create_device_snapshot_upload_urls(g.auth_session, command_uid, body))


@blueprint.post("/devices/owner/enroll")
@require_authentication
def owner_enroll_device():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_enroll_device(g.auth_session, body))


@blueprint.post("/devices/owner/<int:target_device_id>/assign")
@require_authentication
def owner_assign_device(target_device_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_assign_device(g.auth_session, target_device_id, body))


@blueprint.post("/devices/owner/<int:target_device_id>/revoke")
@require_authentication
def owner_revoke_device(target_device_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_revoke_device(g.auth_session, target_device_id, body))


@blueprint.post("/devices/owner/license-rotate")
@require_authentication
def owner_rotate_license():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_rotate_license(g.auth_session, body))


@blueprint.route("/devices/owner/module-visibility", methods=["GET", "POST"])
@require_authentication
def owner_module_visibility():
    body = request.get_json(silent=True) if request.method == "POST" else None
    if request.method == "POST" and not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_module_visibility(g.auth_session, request.args.get("device_id"), body))


@blueprint.get("/devices/owner/permissions")
@require_authentication
def owner_list_permissions():
    return success(service.owner_list_permissions(g.auth_session, request.args))


@blueprint.post("/devices/owner/permissions")
@require_authentication
def owner_update_permissions():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_update_permissions(g.auth_session, body))


@blueprint.get("/devices/branch-settings")
@require_authentication
def get_branch_settings():
    return success(service.get_branch_settings(g.auth_session))


@blueprint.put("/devices/branch-settings")
@require_authentication
def put_branch_settings():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.put_branch_settings(g.auth_session, body))


@blueprint.post("/devices/owner/work-items")
@require_authentication
def owner_create_work_item():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ApiError(400, "INVALID_JSON", "A JSON object is required")
    return success(service.owner_create_work_item(g.auth_session, body))
