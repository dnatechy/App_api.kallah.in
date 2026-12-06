#!/usr/bin/env python3
"""Private local HTTPS DEV API; never launches a TST or PRD worker."""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import ssl
import sys
import time
from pathlib import Path

DEV = Path(__file__).resolve().parents[3]
ROOT = DEV.parent
sys.path.insert(0, str(DEV))


def dev_only_application(api):
    def route(environ, start_response):
        path = environ.get("PATH_INFO", "")
        if not path.startswith("/dev/api/v1/"):
            body = json.dumps({"success": False, "error": {
                "code": "LOCAL_DEV_ONLY", "message": "Local DEV API only"}}).encode()
            start_response("404 Not Found", [("Content-Type", "application/json"),
                                             ("Content-Length", str(len(body)))])
            return [body]
        scoped = dict(environ)
        scoped["SCRIPT_NAME"] = "/dev"
        scoped["PATH_INFO"] = path[4:]
        return api(scoped, start_response)

    return route


def main():
    from dotenv import dotenv_values
    from werkzeug.serving import make_server, WSGIRequestHandler

    if DEV.name != "dev" or ROOT.name != "api.kallah.in":
        raise RuntimeError("Use the dev checkout under api.kallah.in")
    config = ROOT / ".env"
    if not config.is_file() or (DEV / ".env").exists():
        raise RuntimeError("Use one private parent .env, not a child .env")
    values = dotenv_values(config, interpolate=False)
    if values.get("DB_NAME_DEV") != "dnatechy_kallah" or values.get("DB_NAME_ISOLATED_DEV"):
        raise RuntimeError("Local debug requires the canonical DEV database")
    if values.get("R2_BUCKET_DEV") != "kallah-dev":
        raise RuntimeError("Local debug requires the DEV bucket")
    host = (values.get("DB_HOST") or "").strip()
    if not host or host.lower() == "localhost":
        raise RuntimeError("Configure the remote MySQL TLS hostname in local .env")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address and (address.is_loopback or address.is_unspecified):
        raise RuntimeError("Remote database hostname required")

    def private_file(name):
        raw = (values.get(name) or "").strip()
        if not raw:
            raise RuntimeError("Missing " + name)
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        if not path.is_file():
            raise RuntimeError("Missing file for " + name)
        return path

    ca = private_file("KALLAH_LOCAL_DB_SSL_CA")
    cert = private_file("KALLAH_LOCAL_TLS_CERT")
    key = private_file("KALLAH_LOCAL_TLS_KEY")
    bind = (values.get("KALLAH_LOCAL_BIND") or "127.0.0.1").strip()
    if bind != "127.0.0.1":
        address = ipaddress.ip_address(bind)
        if not address.is_private or address.is_unspecified or address.is_multicast or address.is_loopback:
            raise RuntimeError("Use a specific private LAN IPv4 address, not a wildcard")
        if address.version != 4:
            raise RuntimeError("IPv4 LAN bind required")
    port = int(values.get("KALLAH_LOCAL_PORT") or "8443")
    if not 1024 <= port <= 65535:
        raise RuntimeError("Invalid local HTTPS port")

    # Do not inherit an accidentally active sector. The normal hosted config
    # pins the real DEV credentials, canonical URL and key identity.
    if os.environ.get("KALLAH_DEPLOY_ENV") not in (None, "", "dev"):
        raise RuntimeError("Different sector already loaded")
    os.environ["KALLAH_LOCAL_DEV_DB_CA"] = str(ca)
    from app import create_app
    from app.core.database import get_engine
    from app.integrations.r2 import bucket_name, check_r2
    from sqlalchemy import text

    api = create_app()
    if (os.getenv("KALLAH_DEPLOY_ENV") != "dev"
            or os.getenv("DB_NAME") != "dnatechy_kallah"
            or bucket_name() != "kallah-dev"):
        raise RuntimeError("Unexpected DEV resource identity")

    # Fail closed before opening the listener; read-only probes.
    with get_engine().connect() as conn:
        if conn.execute(text("SELECT DATABASE()")).scalar_one() != "dnatechy_kallah":
            raise RuntimeError("Unexpected database")
        row = conn.execute(text("SHOW SESSION STATUS LIKE 'Ssl_cipher'")).first()
        if not row or not row[1]:
            raise RuntimeError("MySQL connection is not encrypted")
    if not check_r2():
        raise RuntimeError("DEV R2 preflight failed")

    # Retain normal Flask auth/error handling. No interactive debugger,
    # automatic reload, browser CORS bypass, raw SQL, body or token logging.
    # Log route templates, status, error code and request ID only.
    logger = logging.getLogger("kallah.local")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    from flask import g, request

    @api.before_request
    def start_timer():
        g.local_started = time.monotonic()

    @api.after_request
    def log_result(response):
        route = request.url_rule.rule if request.url_rule else "<unmatched>"
        code = "-"
        if response.status_code >= 400 and response.is_json:
            data = response.get_json(silent=True)
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                raw = error.get("code")
                if isinstance(raw, str) and raw.isascii() and raw.replace("_", "").isalnum():
                    code = raw[:80]
        logger.info("%s %s HTTP=%s code=%s id=%s ms=%.1f",
                    request.method, route, response.status_code, code,
                    g.get("request_id", "-"),
                    (time.monotonic() - g.get("local_started", time.monotonic())) * 1000)
        return response

    class QuietHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            # Default access logs may contain sensitive query parameters.
            pass


    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(str(cert), str(key))
    server = make_server(bind, port, dev_only_application(api), threaded=True, ssl_context=tls,
                         request_handler=QuietHandler)
    print(f"LOCAL DEV READY: https://{bind}:{port}/dev", flush=True)
    print("Remote DEV MySQL TLS and DEV R2 checks passed", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Provider exception text may expose private configuration. Use a
        # trusted local VS Code breakpoint to inspect details when needed.
        print("LOCAL DEV STARTUP FAILED:", type(exc).__name__, file=sys.stderr)
        if isinstance(exc, RuntimeError) and str(exc).startswith((
                "Use ", "Missing ", "Configure ", "Local debug ", "Remote ",
                "IPv4 ", "Invalid local ", "Different ", "Unexpected ",
                "MySQL connection ", "DEV R2 ")):
            print(str(exc), file=sys.stderr)
        raise SystemExit(1)
