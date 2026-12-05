"""Read-only local or public checks for the single Passenger gateway."""
import http.client
import json
import sys
from pathlib import Path

HOST = "api.kallah.in"
HEALTH = "/api/v1/health"


def probe(path, headers=None, payload=None):
    connection = http.client.HTTPSConnection(HOST, timeout=55)
    try:
        connection.request("GET" if payload is None else "POST", path, body=payload, headers=headers or {})
        response = connection.getresponse()
        return response.status, json.loads(response.read(65536))
    finally:
        connection.close()


def local_probe(path, headers=None, payload=None):
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    from passenger_wsgi import application
    client = Client(application, Response, use_cookies=False)
    response = client.open(path, base_url="https://" + HOST, method="GET" if payload is None else "POST",
                           headers=headers, data=payload, buffered=True)
    return response.status_code, response.get_json()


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
    for path, headers, payload in (
        ("/prd/api/v1/app-updates/latest?app=kallah-pos&platform=android", {}, None),
        (HEALTH.replace("health", "app-updates/latest"), {"X-Kallah-Route": "prd"}, None),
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
