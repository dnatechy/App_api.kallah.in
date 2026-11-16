#!/usr/bin/env python3
"""Read-only local WSGI smoke test; no DNS, network, DB or R2 needed.

Run from application root with the EXACT cPanel Python virtualenv:
  /path/to/virtualenv/bin/python .ai/scripts/hosting/verify_api.py
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    try:
        from passenger_wsgi import application
    except Exception:
        print("API_IMPORT_FAILED: check Passenger Python environment and error logs")
        return 1
    print("API_IMPORT_OK")
    if not hasattr(application, "test_client"):
        print("API_WSGI_INVALID")
        return 1

    with application.test_client() as client:
        health = client.get("/api/v1/health")
        if health.status_code != 200:
            print(f"API_HEALTH_FAILED: HTTP {health.status_code}")
            return 1
        payload = health.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("data", {}).get("status") != "ok":
            print("API_HEALTH_FAILED: unexpected JSON")
            return 1
        print("API_HEALTH_OK")

        blocked = client.get("/api/v1/diagnostics/connections")
        if blocked.status_code != 401:
            print(f"API_SECURITY_FAILED: HTTP {blocked.status_code}")
            return 1
        print("API_PROTECTED_DIAGNOSTICS_OK")

        for path in ("/api/v1/sync/pull", "/api/v1/media/1"):
            if client.get(path).status_code != 404:
                print(f"API_UNEXPECTED_ROUTE: {path}")
                return 1
        print("API_NO_SYNC_OR_MEDIA_ROUTES_OK")
    print("API_LOCAL_SMOKE_TEST_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
