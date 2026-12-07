"""One Passenger mount; scoped API requests run in the same venv, isolated processes."""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent
LEGACY = ROOT.parent / "kallah-api-legacy"
HOST = "api.kallah.in"
ENVIRONMENTS = {"LD": "dev", "LT": "tst", "LP": "prd"}
ACTIVATION = {"/api/v1/devices/activate", "/api/v1/devices/activation-check"}
MAX_BYTES = 2 * 1024 * 1024
MAX_META = 64 * 1024
MAX_RESPONSE = 64 * 1024 * 1024
# Snapshot before the legacy app loads and mutates its own process environment.
BASE_ENV = dict(os.environ)
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailer", "transfer-encoding", "upgrade"}
CGI_KEYS = {"REQUEST_METHOD", "SCRIPT_NAME", "PATH_INFO", "QUERY_STRING", "CONTENT_TYPE",
            "CONTENT_LENGTH", "SERVER_NAME", "SERVER_PORT", "SERVER_PROTOCOL", "REMOTE_ADDR"}


def error(start, status, code):
    data = json.dumps({"success": False, "error": {"code": code, "message": code}}).encode()
    start(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                   ("Content-Length", str(len(data)))])
    return [data]


@lru_cache(maxsize=1)
def legacy_application():
    if not (LEGACY / "app/__init__.py").is_file() or not (LEGACY / ".env").is_file():
        raise RuntimeError("Legacy checkout unavailable")
    # Read the same private file as the scoped workers. The original
    # unscoped R2 settings remain untouched for Publish rollback.
    from dotenv import dotenv_values
    env_file = ROOT / ".env"
    if not (LEGACY / ".env").samefile(env_file):
        raise RuntimeError("Legacy must use the same private configuration")
    values = dotenv_values(env_file, interpolate=False)
    dev_r2 = {}
    for key in ("R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"):
        value = (values.get(key + "_DEV") or "").strip()
        if not value or value.lower().startswith(("replace_", "replace-", "your_")):
            raise RuntimeError("Missing DEV R2 configuration: " + key)
        dev_r2[key] = value
    if dev_r2["R2_BUCKET"] != "kallah-dev":
        raise RuntimeError("Unexpected DEV bucket")
    dev_r2["R2_PUBLIC_BASE_URL"] = (values.get("R2_PUBLIC_BASE_URL_DEV") or "").strip()
    for key, default in (("R2_ENDPOINT_URL", ""), ("R2_REGION", "auto"),
                         ("R2_ACCOUNT_ID", ""), ("R2_PRESIGNED_URL_TTL_SECONDS", "300")):
        dev_r2[key] = (values.get(key) or default).strip()
    # Bind before import and before any cached provider is created. BASE_ENV
    # was captured above, so isolated worker startup never inherits this overlay.
    os.environ.update(dev_r2)
    sys.path.insert(0, str(LEGACY))
    import app
    if Path(app.__file__).resolve() != LEGACY / "app/__init__.py":
        raise RuntimeError("Unexpected legacy application")
    api = app.create_app()
    # The preserved root is a DEV compatibility endpoint, not a way to use
    # legacy DEV credentials with the isolated TST or PRD databases.
    if os.getenv("DB_DEFAULT_ENV", "dev").strip().lower() != "dev":
        raise RuntimeError("Legacy default must remain DEV")
    db = (os.getenv("DB_NAME_DEV") or os.getenv("DB_NAME") or "").strip()
    if db != (values.get("DB_NAME_DEV") or "").strip() or db != "dnatechy_kallah":
        raise RuntimeError("Legacy DEV database binding mismatch")
    for key in ("APP_SECRET_KEY", "KALLAH_SQLITE_KEK_HEX",
                "KALLAH_LEASE_PRIVATE_KEY_HEX", "KALLAH_LICENSE_KEY_KEK_HEX"):
        if not os.getenv(key) or os.getenv(key).strip() != (values.get(key + "_DEV") or "").strip():
            raise RuntimeError("Legacy DEV key mismatch: " + key)
    # Do not silently relocate existing media or give legacy DEV access to PRD.
    if (os.getenv("R2_BUCKET") or "").strip() != "kallah-dev":
        raise RuntimeError("Legacy DEV R2 bucket mismatch; reconcile media before cutover")
    return api


def read_meta(stream):
    line = stream.readline(MAX_META + 1)
    if len(line) > MAX_META or not line.endswith(b"\n"):
        raise ValueError("Invalid worker metadata")
    return json.loads(line)


def python_executable():
    # Passenger may report a base interpreter in sys.executable. Prefer its venv.
    candidate = Path(sys.prefix) / "bin/python"
    return str(candidate) if candidate.is_file() else sys.executable


def worker(sector, fd):
    if sector not in ENVIRONMENTS.values():
        raise ValueError("Unknown sector")
    root = ROOT / sector
    sys.path.insert(0, str(root))
    import app
    if Path(app.__file__).resolve() != root / "app/__init__.py":
        raise RuntimeError("Unexpected child application")
    api = app.create_app()
    if os.getenv("KALLAH_DEPLOY_ENV") != sector:
        raise RuntimeError("Unexpected worker environment")
    environ = read_meta(sys.stdin.buffer)
    body = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES or len(body) != int(environ["CONTENT_LENGTH"]):
        raise ValueError("Invalid worker body")
    environ.update({"wsgi.version": (1, 0), "wsgi.url_scheme": "https", "wsgi.input": io.BytesIO(body),
                    "wsgi.errors": sys.stderr, "wsgi.multithread": False,
                    "wsgi.multiprocess": True, "wsgi.run_once": True})
    with os.fdopen(fd, "wb") as output:
        pending = None
        sent = False
        size = 0

        def write(data):
            nonlocal sent, size
            if not isinstance(data, bytes) or pending is None:
                raise ValueError("Invalid WSGI response")
            if not sent:
                header = json.dumps(pending).encode() + b"\n"
                if len(header) > MAX_META:
                    raise ValueError("Response metadata too large")
                output.write(header)
                sent = True
            size += len(data)
            if size > MAX_RESPONSE:
                raise ValueError("Response too large")
            output.write(data)

        def start(status, headers, exc_info=None):
            nonlocal pending
            if exc_info and sent:
                raise exc_info[1].with_traceback(exc_info[2])
            if pending is not None and not exc_info:
                raise RuntimeError("Duplicate start_response")
            pending = (status, [(k, v) for k, v in headers if k.lower() not in HOP])
            return write

        result = api(environ, start)
        try:
            for chunk in result:
                if chunk:
                    write(chunk)
            if not sent:
                write(b"")
        finally:
            if hasattr(result, "close"):
                result.close()


def forward(environ, start, sector, path, body):
    query = environ.get("QUERY_STRING", "")
    if not query.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in query):
        return error(start, "400 Bad Request", "INVALID_QUERY")
    # Keep standard request fields and application headers, not proxy identity or hop headers.
    denied = HOP | {"host", "forwarded", "x-real-ip", "x-kallah-route"}
    meta = {k: v for k, v in environ.items() if isinstance(v, str) and (
        k in CGI_KEYS or (k.startswith("HTTP_") and not k.startswith("HTTP_X_FORWARDED_")
                          and k[5:].replace("_", "-").lower() not in denied))}
    meta.update({"SCRIPT_NAME": "/" + sector, "PATH_INFO": path, "CONTENT_LENGTH": str(len(body)),
                 "HTTP_HOST": HOST, "SERVER_NAME": HOST, "SERVER_PORT": "443"})
    payload = json.dumps(meta).encode() + b"\n"
    if len(payload) > MAX_META:
        return error(start, "431 Request Header Fields Too Large", "INVALID_REQUEST_METADATA")
    output = tempfile.TemporaryFile()
    try:
        # No shell, network proxy, public child listener, or retry of a write.
        # The response FD is private and separate from worker logging.
        result = subprocess.run([python_executable(), "-E", "-B", str(ROOT / "passenger_wsgi.py"),
                                 "--worker", sector, str(output.fileno())],
                                cwd=ROOT / sector, env=BASE_ENV, input=payload + body,
                                pass_fds=(output.fileno(),), stdout=subprocess.DEVNULL, timeout=45, check=False)
        if result.returncode:
            raise RuntimeError("Worker failed")
        output.seek(0)
        status, headers = read_meta(output)
        if not re.fullmatch(r"[1-5][0-9]{2} [^\r\n]+", status):
            raise ValueError("Invalid worker response status")
        headers = [(k, v) for k, v in headers]
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        output.close()
        return error(start, "502 Bad Gateway", "ENVIRONMENT_UNAVAILABLE")
    try:
        start(status, headers)
    except BaseException:
        output.close()
        raise

    def chunks():
        try:
            while chunk := output.read(65536):
                yield chunk
        finally:
            output.close()
    # file_wrapper isn't used: output starts after the private response metadata.
    return chunks()


def application(environ, start_response):
    path = environ.get("PATH_INFO", "/")
    first, _, rest = path.lstrip("/").partition("/")
    direct = first if first in ENVIRONMENTS.values() else None
    if direct:
        path = "/" + rest
    route = environ.get("HTTP_X_KALLAH_ROUTE")
    if route is not None and route not in ENVIRONMENTS.values():
        return error(start_response, "400 Bad Request", "INVALID_ENVIRONMENT")
    if direct and route and direct != route:
        return error(start_response, "409 Conflict", "ENVIRONMENT_MISMATCH")
    route = direct or route
    hint = environ.get("HTTP_X_KALLAH_ENV")
    normalized_hint = hint.strip().lower() if hint is not None else None
    if normalized_hint is not None and normalized_hint not in ENVIRONMENTS.values():
        return error(start_response, "400 Bad Request", "INVALID_ENVIRONMENT")
    # Older clients can send a saved TST/PRD environment at the common URL.
    # Dispatch to the actual scoped API, which authenticates against its own
    # data and keys; never let frozen Publish select another database.
    if route is None and normalized_hint in ("tst", "prd"):
        route = normalized_hint
    inspect_key = path in ACTIVATION and environ["REQUEST_METHOD"] == "POST"
    body = b""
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
        if not direct and not re.fullmatch(r"/(?:api/v1/[A-Za-z0-9_/-]+|check)", path):
            return error(start_response, "400 Bad Request", "INVALID_ROUTE")
        # Owner-approved public POS releases only. The PRD business hold remains.
        if route == "prd":
            public_update = (
                environ["REQUEST_METHOD"] in ("GET", "HEAD")
                and environ.get("PATH_INFO") == "/prd/api/v1/app-updates/latest"
            )
            if public_update:
                try:
                    args = parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True,
                                    strict_parsing=True, max_num_fields=2)
                except ValueError:
                    args = {}
                if (set(args) != {"app", "platform"} or args.get("app") != ["kallah-pos"]
                        or args.get("platform") not in (["android"], ["windows"])):
                    return error(start_response, "400 Bad Request", "INVALID_UPDATE_QUERY")
            elif not (
                environ["REQUEST_METHOD"] in ("GET", "HEAD")
                and path in ("/", "/api/v1/health", "/check", "/api/v1/diagnostics/environment")
            ):
                return error(start_response, "503 Service Unavailable", "PRD_RELEASE_PENDING")
        return forward(environ, start_response, route, path, body)
    try:
        legacy = legacy_application()
    except (ImportError, RuntimeError):
        return error(start_response, "503 Service Unavailable", "LEGACY_API_UNAVAILABLE")
    return legacy(environ, start_response)


if __name__ == "__main__":
    if len(sys.argv) != 4 or sys.argv[1] != "--worker":
        raise SystemExit(2)
    worker(sys.argv[2], int(sys.argv[3]))
