"""Owner connectivity probes and the optional read-only hosting dashboard."""
import hmac
import json
import os
from concurrent.futures import ThreadPoolExecutor
from time import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

from flask import Blueprint, g, make_response, render_template_string, request
from werkzeug.security import check_password_hash

from app.core.config import hosted_environment_identity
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


_MONITOR_BASES = {
    "dev": "https://api.kallah.in/dev",
    "tst": "https://api.kallah.in/tst",
    "prd": "https://api.kallah.in/prd",
}
_MONITOR_PATH = "/api/v1/diagnostics/environment"
_MAX_REPORT_BYTES = 64 * 1024


def _monitor_context():
    identity = hosted_environment_identity()
    environment = identity.get("environment")
    secret = os.getenv("CHECK_SESSION_SECRET", "")
    if not request.is_secure:
        raise ApiError(403, "HTTPS_REQUIRED", "HTTPS is required")
    if (environment not in _MONITOR_BASES or len(secret) < 32
            or not os.getenv("CHECK_USERNAME") or not os.getenv("CHECK_PASSWORD_HASH")):
        raise ApiError(404, "CHECK_DISABLED", "Monitoring is unavailable")
    return environment, secret.encode()


def _probe_token(environment, secret, minute):
    return hmac.digest(secret, f"kallah-check-v1:{environment}:{minute}".encode(), "sha256").hex()


def _environment_snapshot(environment):
    from sqlalchemy import inspect, text

    from app.core.database import get_engine
    from app.core.device_crypto import lease_public_key_hex
    from app.integrations.r2 import bucket_name, check_r2, get_r2_client
    from app.modules.app_updates.service import _read_manifest
    from app.modules.auth.service import test_mode_enabled
    from app.modules.sync.service import V2_CONTRACT_VERSION, _v2_has_schema

    result = {
        "environment": environment, "api": "ok", "api_version": "v1",
        "database": "unavailable", "r2": "unavailable", "sync": "unavailable",
        "sync_contract": V2_CONTRACT_VERSION, "table_count": None, "view_count": None,
        "tables": [], "android": None, "windows": None,
    }
    try:
        with get_engine().connect() as db:
            if db.execute(text("SELECT 1")).scalar_one() == 1:
                result["database"] = "connected"
            schema = inspect(db)
            tables = sorted(schema.get_table_names())
            result.update(tables=tables[:200], table_count=len(tables),
                          view_count=len(schema.get_view_names()))
            if not test_mode_enabled():
                result["sync"] = "device auth disabled"
            elif not _v2_has_schema(db):
                result["sync"] = "schema incomplete"
            else:
                try:
                    lease_public_key_hex()
                except RuntimeError:
                    result["sync"] = "lease signing unavailable"
                else:
                    result["sync"] = "ready"
    except Exception:
        # Provider errors may contain credentials; only report availability.
        pass

    try:
        if check_r2():
            result["r2"] = "connected"
            client, bucket = get_r2_client(), bucket_name()
            for platform in ("android", "windows"):
                key = f"app-updates/kallah-pos/{platform}/latest.json"
                try:
                    manifest = _read_manifest(client, bucket, key)
                except ApiError:
                    continue
                release_environment = manifest.get("environment")
                version = manifest.get("version")
                if ((release_environment == environment
                        or environment == "prd" and release_environment is None)
                        and isinstance(version, str) and 0 < len(version) <= 64):
                    result[platform] = version
    except Exception:
        pass
    return result


@blueprint.get("/diagnostics/environment")
def environment_diagnostics():
    environment, secret = _monitor_context()
    matched = request.headers.get("Authorization", "").removeprefix("Bearer ")
    minute = int(time()) // 60
    if (len(matched) != 64 or not matched.isascii()
            or not request.headers.get("Authorization", "").startswith("Bearer ")
            or not any(hmac.compare_digest(matched, _probe_token(environment, secret, slot))
                       for slot in (minute, minute - 1))):
        raise ApiError(401, "AUTH_REQUIRED", "Monitoring authorization required")
    return success(_environment_snapshot(environment))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _remote_snapshot(environment, secret):
    uri = _MONITOR_BASES[environment] + _MONITOR_PATH
    try:
        token = _probe_token(environment, secret, int(time()) // 60)
        probe = Request(uri, headers={
            "Authorization": "Bearer " + token, "Accept": "application/json",
        })
        with build_opener(_NoRedirect()).open(probe, timeout=4) as response:
            raw = response.read(_MAX_REPORT_BYTES + 1)
        if len(raw) <= _MAX_REPORT_BYTES:
            data = json.loads(raw)["data"]
            if isinstance(data, dict) and data.get("environment") == environment:
                return data
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {"environment": environment, "api": "unavailable"}


_CHECK_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>KALLAH API Health</title>
<style>
body{font:16px system-ui,sans-serif;background:#f6f8fa;color:#142033;margin:2rem auto;padding:0 1rem;max-width:76rem}
h1{font-size:1.6rem}section{overflow:auto;background:white;border:1px solid #dae1e7;border-radius:.5rem}
table{border-collapse:collapse;width:100%;text-align:left}th,td{padding:.8rem;border-bottom:1px solid #dae1e7;vertical-align:top}
thead{background:#e8eef5}ul{margin:.5rem 0;padding-left:1.3rem}
</style>
</head>
<body>
<h1>KALLAH API Health</h1>
<section><table>
<thead><tr><th>Environment</th><th>API</th><th>Database</th><th>R2</th><th>Sync readiness</th><th>APK</th><th>Windows</th><th>Tables</th></tr></thead>
<tbody>{% for item in snapshots %}
<tr>
<th scope="row">{{ item.environment|upper }}</th>
<td>{{ item.api }}{% if item.api_version %} · {{ item.api_version }}{% endif %}</td>
<td>{{ item.database or '—' }}</td><td>{{ item.r2 or '—' }}</td>
<td>{{ item.sync or '—' }}{% if item.sync_contract %} · v{{ item.sync_contract }}{% endif %}</td>
<td>{{ item.android or '—' }}</td><td>{{ item.windows or '—' }}</td>
<td>{% if item.table_count is defined and item.table_count is not none %}
<details><summary>{{ item.table_count }} tables · {{ item.view_count }} views</summary>
<ul>{% for name in item.tables %}<li>{{ name }}</li>{% endfor %}</ul></details>
{% else %}—{% endif %}</td>
</tr>{% endfor %}</tbody>
</table></section>
</body></html>"""


def check_dashboard():
    environment, secret = _monitor_context()
    credentials = request.authorization
    if (credentials is None or credentials.type != "basic"
            or not hmac.compare_digest((credentials.username or "").encode(), os.environ["CHECK_USERNAME"].encode())
            or not 0 < len(credentials.password or "") <= 1024
            or not check_password_hash(os.environ["CHECK_PASSWORD_HASH"], credentials.password)):
        return "Monitoring authorization required", 401, {
            "WWW-Authenticate": 'Basic realm="KALLAH API Health", charset="UTF-8"',
        }

    with ThreadPoolExecutor(max_workers=2) as executor:
        other_reports = {
            sector: executor.submit(_remote_snapshot, sector, secret)
            for sector in _MONITOR_BASES if sector != environment
        }
        local = _environment_snapshot(environment)
        snapshots = [local if sector == environment else other_reports[sector].result()
                     for sector in _MONITOR_BASES]
    response = make_response(render_template_string(_CHECK_TEMPLATE, snapshots=snapshots))
    response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
    return response
