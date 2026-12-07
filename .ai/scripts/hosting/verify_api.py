"""Read-only local or public checks for the single Passenger gateway."""
import http.client
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HOST = "api.kallah.in"
HEALTH = "/api/v1/health"


def probe(path, headers=None, payload=None, *, method=None):
    method = method or ("GET" if payload is None else "POST")
    connection = http.client.HTTPSConnection(HOST, timeout=55)
    try:
        connection.request(method, path, body=payload, headers=headers or {})
        response = connection.getresponse()
        raw = response.read(65536)
        return response.status, None if method == "HEAD" else json.loads(raw)
    finally:
        connection.close()


def local_probe(path, headers=None, payload=None, *, method=None):
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    from passenger_wsgi import application
    client = Client(application, Response, use_cookies=False)
    method = method or ("GET" if payload is None else "POST")
    response = client.open(path, base_url="https://" + HOST, method=method,
                           headers=headers, data=payload, buffered=True)
    return response.status_code, None if method == "HEAD" else response.get_json()


def verify_prd_updates(check):
    path = "/prd/api/v1/app-updates/latest"
    for platform in ("android", "windows"):
        url = path + "?app=kallah-pos&platform=" + platform
        status, reply = check(url)
        if status == 404 and (reply or {}).get("error", {}).get("code") == "UPDATE_MANIFEST_NOT_FOUND":
            # A private production bucket may deliberately have no release yet.
            outcome = "no manifest (no fallback)"
        elif status == 200:
            data = (reply or {}).get("data", {})
            if (data.get("environment") != "prd" or data.get("api_base_url") != f"https://{HOST}/prd"
                    or data.get("app") != "kallah-pos" or data.get("platform") != platform):
                raise SystemExit(f"PRD {platform}: update identity failed")
            if data.get("release_available") is True:
                signed = urlsplit(data.get("download_url") or "")
                prefix = f"/app-updates/kallah-pos/{platform}/releases/"
                # S3 supports path-style and virtual-hosted-style bucket addressing.
                bucket_key_ok = (
                    signed.path.startswith("/kallah" + prefix)
                    or ((signed.hostname or "").startswith("kallah.") and signed.path.startswith(prefix))
                )
                sig = parse_qs(signed.query)
                if (signed.scheme != "https" or not signed.hostname or not bucket_key_ok
                        or not sig.get("X-Amz-Signature") or not sig.get("X-Amz-Credential")
                        or sig.get("X-Amz-Expires") != ["600"]
                        or data.get("url_expires_in_seconds") != 600):
                    raise SystemExit(f"PRD {platform}: production signed URL failed")
                outcome = "production signed URL OK"
            elif data.get("release_available") is False and data.get("download_url") is None:
                outcome = "unpublished manifest (no download)"
            else:
                raise SystemExit(f"PRD {platform}: invalid release status")
        else:
            raise SystemExit(f"PRD {platform}: public update GET failed ({status})")
        head_status, _ = check(url, method="HEAD")
        if head_status != status:
            raise SystemExit(f"PRD {platform}: update HEAD differs from GET")
        print(f"PRD {platform}: GET/HEAD OK; {outcome}", flush=True)

    for suffix in ("", "?app=other-app&platform=android",
                   "?app=kallah-pos&platform=linux",
                   "?app=kallah-pos&platform=android&bucket=kallah-dev"):
        status, reply = check(path + suffix)
        if status != 400 or (reply or {}).get("error", {}).get("code") != "INVALID_UPDATE_QUERY":
            raise SystemExit("PRD invalid update query was not rejected")
    valid = path + "?app=kallah-pos&platform=android"
    for wrong in ("dev", "tst"):
        for header in ("X-Kallah-Route", "X-Kallah-Env"):
            status, _ = check(valid, {header: wrong})
            if status != 409:
                raise SystemExit("PRD update environment mismatch was not rejected")
    for method in ("POST", "PUT", "DELETE", "OPTIONS"):
        status, reply = check(valid, method=method)
        if status != 503 or (reply or {}).get("error", {}).get("code") != "PRD_RELEASE_PENDING":
            raise SystemExit(f"PRD update {method} was not held")


def main(check=probe):
    status, reply = check(HEALTH)
    if status != 200 or (reply or {}).get("data", {}).get("status") != "ok":
        raise SystemExit("Legacy compatibility health failed")
    for env, marker in (("dev", "LD"), ("tst", "LT"), ("prd", "LP")):
        for path, headers in (("/" + env + HEALTH, {}), (HEALTH, {"X-Kallah-Route": env})):
            status, reply = check(path, headers)
            data = (reply or {}).get("data", {})
            if status != 200 or data.get("environment") != env or data.get("api_base_url") != f"https://{HOST}/{env}":
                raise SystemExit(f"{env}: health identity failed on {path}")
        if env != "dev":
            status, reply = check(HEALTH, {"X-Kallah-Env": env})
            if status != 200 or (reply or {}).get("data", {}).get("environment") != env:
                raise SystemExit(f"{env}: legacy header did not reach isolated API")
        wrong = "tst" if env == "dev" else "dev"
        for path, headers, payload in (
            ("/" + env + HEALTH, {"X-Kallah-Env": wrong}, None),
            ("/" + env + HEALTH, {"X-Kallah-Route": wrong}, None),
            ("/api/v1/devices/activation-check",
             {"Content-Type": "application/json", "X-Kallah-Env": wrong},
             json.dumps({"activation_key": marker + "-AAAA-2222"})),
        ):
            status, _ = check(path, headers, payload)
            if status != 409:
                raise SystemExit(f"{env}: routing conflict was not rejected")
        print(f"{env}: direct and common identity OK", flush=True)
    verify_prd_updates(check)
    for path, headers, payload in (
        ("/api/v1/app-updates/latest?app=kallah-pos&platform=android", {"X-Kallah-Route": "prd"}, None),
        ("/api/v1/app-updates/latest?app=kallah-pos&platform=windows", {"X-Kallah-Env": "prd"}, None),
        ("/prd/api/v1/sync/pull", {}, None),
        ("/prd/api/v1/sync/push", {"Content-Type": "application/json"}, "{}"),
        ("/api/v1/devices/activation-check", {"Content-Type": "application/json"},
         json.dumps({"activation_key": "LP-AAAA-2222"})),
    ):
        status, reply = check(path, headers, payload)
        if status != 503 or (reply or {}).get("error", {}).get("code") != "PRD_RELEASE_PENDING":
            raise SystemExit("PRD release hold failed")
    print("PRD business routes held", flush=True)
    print("Gateway routes OK", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--before-restart"]:
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        main(local_probe)
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit("Unknown option")
