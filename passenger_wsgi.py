"""Root Passenger gateway. Each mounted API has a separate Python process and credentials."""
import http.client
import io
import json
import re
import sys
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LEGACY = ROOT.parent / "kallah-api-legacy"
HOST = "api.kallah.in"
ENVIRONMENTS = {"LD": "dev", "LT": "tst", "LP": "prd"}
ACTIVATION = {"/api/v1/devices/activate", "/api/v1/devices/activation-check"}
MAX_BYTES = 2 * 1024 * 1024
# Forward only API headers. The caller cannot supply an upstream host or proxy identity.
HEADERS = {"ACCEPT", "AUTHORIZATION", "COOKIE", "ORIGIN", "X_CSRF_TOKEN", "IF_NONE_MATCH",
           "ACCESS_CONTROL_REQUEST_METHOD", "ACCESS_CONTROL_REQUEST_HEADERS", "USER_AGENT", "X_KALLAH_ENV"}
HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
               "te", "trailer", "transfer-encoding", "upgrade"}


def error(start, status, code):
    data = json.dumps({"success": False, "error": {"code": code, "message": code}}).encode()
    start(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                   ("Content-Length", str(len(data)))])
    return [data]


@lru_cache(maxsize=1)
def legacy_application():
    # The frozen Publish checkout reads the original settings and session keys.
    # Never import a nested checkout into this process.
    if not (LEGACY / "app/__init__.py").is_file() or not (LEGACY / ".env").is_file():
        raise RuntimeError("Legacy checkout unavailable")
    sys.path.insert(0, str(LEGACY))
    import app
    if Path(app.__file__).resolve() != LEGACY / "app/__init__.py":
        raise RuntimeError("Unexpected legacy application")
    return app.create_app()


def forward(environ, start, sector, path, body):
    query = environ.get("QUERY_STRING", "")
    if not re.fullmatch(r"/(?:api/v1/[A-Za-z0-9_/-]+|check)", path):
        return error(start, "400 Bad Request", "INVALID_ROUTE")
    if not query.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in query):
        return error(start, "400 Bad Request", "INVALID_QUERY")
    target = "/" + sector + path + ("?" + query if query else "")
    headers = {name.replace("_", "-"): environ["HTTP_" + name] for name in HEADERS
               if "HTTP_" + name in environ}
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    connection = http.client.HTTPSConnection(HOST, timeout=20)
    try:
        connection.request(environ["REQUEST_METHOD"], target, body=body, headers=headers)
        response = connection.getresponse()
        excluded = HOP_HEADERS | {h.strip().lower() for h in response.getheader("Connection", "").split(",")}
        headers_out = [(k, v) for k, v in response.getheaders() if k.lower() not in excluded]
        # Keep auth material inside the chosen API. Do not follow redirects or retry writes.
        if 300 <= response.status < 400 and response.status != 304:
            connection.close()
            return error(start, "502 Bad Gateway", "UNEXPECTED_UPSTREAM_REDIRECT")
        start(f"{response.status} {response.reason}", headers_out)
    except (OSError, ValueError, http.client.HTTPException):
        connection.close()
        return error(start, "502 Bad Gateway", "ENVIRONMENT_UNAVAILABLE")

    def chunks():
        try:
            while chunk := response.read(65536):
                yield chunk
        finally:
            connection.close()
    return chunks()


def application(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    if path.split("/", 2)[:2][-1] in ENVIRONMENTS.values():
        # A correctly mounted child never reaches the root handler.
        return error(start_response, "503 Service Unavailable", "PASSENGER_MOUNT_MISSING")
    route = environ.get("HTTP_X_KALLAH_ROUTE")
    if route is not None and route not in ENVIRONMENTS.values():
        return error(start_response, "400 Bad Request", "INVALID_ENVIRONMENT")
    inspect_key = path in ACTIVATION and environ["REQUEST_METHOD"] == "POST"
    body = None
    if inspect_key or route is not None or path == "/check":
        if environ.get("wsgi.url_scheme") != "https":
            return error(start_response, "403 Forbidden", "HTTPS_REQUIRED")
        length = environ.get("CONTENT_LENGTH") or "0"
        if not re.fullmatch(r"[0-9]{1,10}", length) or int(length) > MAX_BYTES:
            return error(start_response, "413 Payload Too Large", "INVALID_BODY_LENGTH")
        body = environ["wsgi.input"].read(int(length))
        if len(body) != int(length):
            return error(start_response, "400 Bad Request", "INCOMPLETE_BODY")
        environ["wsgi.input"] = io.BytesIO(body)
    if inspect_key:
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            return error(start_response, "400 Bad Request", "INVALID_JSON")
        key = payload.get("activation_key") if isinstance(payload, dict) else None
        if not isinstance(key, str):
            return error(start_response, "400 Bad Request", "INVALID_ACTIVATION_KEY")
        marked = ENVIRONMENTS.get(key.strip().upper().partition("-")[0])
        if route and marked and route != marked:
            return error(start_response, "409 Conflict", "ENVIRONMENT_MISMATCH")
        route = marked or route
    if path == "/check":
        route = route or "prd"
    if route:
        hint = environ.get("HTTP_X_KALLAH_ENV")
        if hint is not None and hint.strip().lower() != route:
            return error(start_response, "409 Conflict", "ENVIRONMENT_MISMATCH")
        return forward(environ, start_response, route, path, body)
    try:
        legacy = legacy_application()
    except (ImportError, RuntimeError):
        return error(start_response, "503 Service Unavailable", "LEGACY_API_UNAVAILABLE")
    return legacy(environ, start_response)
