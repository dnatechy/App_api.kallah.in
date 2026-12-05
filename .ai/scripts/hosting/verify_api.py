"""Verify the three publicly mounted identities and the common gateway route without credentials."""
import http.client
import json
import sys
from pathlib import Path

HOST = "api.kallah.in"
HEALTH = "/api/v1/health"


def probe(path, headers=None, payload=None):
    connection = http.client.HTTPSConnection(HOST, timeout=12)
    try:
        connection.request("GET" if payload is None else "POST", path, body=payload, headers=headers or {})
        response = connection.getresponse()
        return response.status, json.loads(response.read(65536))
    finally:
        connection.close()


def main(direct_only=False):
    for env, marker in (("dev", "LD"), ("tst", "LT"), ("prd", "LP")):
        routes = [("/" + env + HEALTH, {})]
        if not direct_only:
            routes.append((HEALTH, {"X-Kallah-Route": env}))
        for path, headers in routes:
            status, reply = probe(path, headers)
            data = reply.get("data", {})
            if status != 200 or data.get("environment") != env or data.get("api_base_url") != f"https://{HOST}/{env}":
                raise SystemExit(f"{env}: health identity failed on {path}")
        wrong = "tst" if env == "dev" else "dev"
        status, _ = probe("/" + env + HEALTH, {"X-Kallah-Env": wrong})
        if status != 409:
            raise SystemExit(f"{env}: direct header check failed")
        if direct_only:
            continue
        status, _ = probe("/api/v1/devices/activation-check",
                          {"Content-Type": "application/json", "X-Kallah-Env": wrong},
                          json.dumps({"activation_key": marker + "-AAAA-2222"}))
        if status != 409:
            raise SystemExit(f"{env}: common license routing check failed")
        print(f"{env}: direct and common identity OK")
    print("Gateway routes OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--before-restart"]:
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from passenger_wsgi import legacy_application
        response = legacy_application().test_client().get(HEALTH)
        if response.status_code != 200 or response.get_json()["data"]["status"] != "ok":
            raise SystemExit("Legacy compatibility health failed")
        main(direct_only=True)
    elif not sys.argv[1:]:
        main()
    else:
        raise SystemExit("Unknown option")
