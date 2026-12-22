"""No routing fallback to legacy POS or to another deployment."""
from flask import Blueprint, request, current_app
from app.core.errors import ApiError
from app.core.response import success
from app.modules.platform_admin import service as admin
from . import enabled, accounts, identity, replica, roles, sms

bp = Blueprint("native_v05", __name__)


@bp.before_request
def gate():
    if not enabled():
        raise ApiError(404,"NOT_FOUND","V05 disabled")
    if not request.is_secure:
        raise ApiError(403,"HTTPS_REQUIRED","Use HTTPS")
    if not current_app.config.get("PLATFORM_ADMIN_ENABLED"):
        raise ApiError(503,"ADMIN_DISABLED","DEV Admin unavailable")
    if not request.is_json:
        raise ApiError(415,"FORMAT","Use JSON")
    if request.content_length is None or request.content_length > 262144:
        raise ApiError(413,"SIZE","Invalid request size")


def payload():
    data=request.get_json(silent=True)
    if not isinstance(data,dict):
        raise ApiError(400,"FORMAT","JSON object required")
    return data


@bp.post("/login/request")
def begin():
    admin.limit("v05-start",request.remote_addr or "-")
    delivery=[]
    with admin.transaction() as db:
        result=identity.begin(db,payload(),delivery)
    if delivery:
        # Release the shared admin transaction before calling an external provider.
        try:
            sms.deliver(*delivery[0])
        except ApiError:
            from sqlalchemy import update
            table=identity.access
            with admin.transaction() as db:
                db.execute(update(table).where(table.c.request_id==result["request_id"],
                    table.c.status=="sms_ready").values(status="sms_failed",code_hash=None))
            raise
    return success(result)


@bp.post("/login/verify")
def verify():
    admin.limit("v05-verify",request.remote_addr or "-")
    with admin.transaction() as db:
        result=identity.verify(db,payload())
    # Wrong attempts must commit before returning the error.
    if isinstance(result,ApiError):
        raise result
    return success(result)


def bearer():
    auth=request.headers.get("Authorization","")
    if not auth.startswith("Bearer ") or len(auth)!=55:
        raise ApiError(401,"SIGN_IN","Sign in again")
    return auth[7:]


@bp.post("/business")
def business():
    with admin.transaction() as db:
        return success(accounts.setup(db,identity.session(db,bearer(),True),payload()))


@bp.post("/devices")
def devices():
    with admin.transaction() as db:
        return success(accounts.devices(db,identity.session(db,bearer()),payload()))


@bp.post("/team")
def team():
    with admin.transaction() as db:
        actor = identity.session(db, bearer())
        accounts.checked(db, actor)
        return success(roles.team(db, actor, payload()))


@bp.post("/sync")
def sync():
    # A branch lock for writers only. Never serialize all shops on the admin lock.
    engine=admin.engine()
    # Every read after the branch lock must include the last writer's commit.
    if engine.dialect.name=="mysql":
        engine=engine.execution_options(isolation_level="READ COMMITTED")
    with engine.begin() as db:
        actor=identity.session(db,bearer())
        scope=accounts.checked(db,actor)
        return success(replica.exchange(db,actor,scope,payload(),roles.current(db,actor)))
