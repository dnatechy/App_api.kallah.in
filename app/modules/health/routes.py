"""Liveness endpoint: no credential, DB or R2 details exposed."""
from flask import Blueprint

from app.core.response import success
from app.core.config import hosted_environment_identity

blueprint = Blueprint("health", __name__)


@blueprint.get("/health")
def health():
    return success({"service": "kallah-api", "status": "ok", **hosted_environment_identity()})
