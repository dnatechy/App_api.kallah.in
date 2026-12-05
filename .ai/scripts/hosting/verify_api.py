#!/usr/bin/env python3
"""Local WSGI smoke test and optional read-only DEV/TST resource preflight."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))


def check_resources(environment: str) -> None:
    from sqlalchemy import text

    from app.core.config import required
    from app.core.database import current_db_env, get_engine
    from app.integrations.r2 import bucket_name, check_r2

    database_name = required("DB_NAME")
    expected_bucket = "kallah" if environment == "prd" else f"kallah-{environment}"
    if current_db_env() != environment or bucket_name() != expected_bucket:
        raise RuntimeError("Unexpected database environment or R2 bucket")
    try:
        with get_engine().connect() as conn:
            selected = conn.execute(text("SELECT DATABASE()")).scalar_one()
    except Exception:
        raise RuntimeError("Database connection failed") from None
    if selected != database_name:
        raise RuntimeError("Connected to an unexpected database")
    print("DATABASE_OK")
    try:
        connected = check_r2()
    except Exception:
        raise RuntimeError("R2 bucket read failed") from None
    if not connected:
        raise RuntimeError("R2 bucket read failed")
    print("R2_OK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=("DEV", "TST", "PRD"))
    args = parser.parse_args()
    environment = args.environment.lower() if args.environment else None
    if environment and (PROJECT_ROOT.name != environment or PROJECT_ROOT.parent.name != "api.kallah.in"):
        print("API_CHECK_FAILED: unexpected environment checkout")
        return 1

    try:
        from passenger_wsgi import application
    except Exception:
        print("API_IMPORT_FAILED: check the scoped .env and Passenger Python dependencies")
        return 1
    print("API_IMPORT_OK")

    with application.test_client() as client:
        health = client.get("/api/v1/health")
        payload = health.get_json(silent=True) or {}
        data = payload.get("data") or {}
        if health.status_code != 200 or data.get("status") != "ok":
            print(f"API_HEALTH_FAILED: HTTP {health.status_code}")
            return 1
        if environment and (
            os.getenv("KALLAH_DEPLOY_ENV") != environment
            or data.get("environment") != environment
            or data.get("api_base_url") != f"https://api.kallah.in/{environment}"
        ):
            print("API_HEALTH_FAILED: unexpected deployment identity")
            return 1
        print("API_HEALTH_OK")

        if client.get("/api/v1/diagnostics/connections").status_code != 401:
            print("API_SECURITY_FAILED: unauthenticated diagnostics were not rejected")
            return 1
        print("API_PROTECTED_DIAGNOSTICS_OK")

        if environment:
            wrong = "tst" if environment == "dev" else "dev"
            response = client.get("/api/v1/health", headers={"X-Kallah-Env": wrong})
            if response.status_code != 409:
                print("API_SECURITY_FAILED: wrong environment header was not rejected")
                return 1
            print("API_ENVIRONMENT_HEADER_OK")

    if environment:
        try:
            check_resources(environment)
        except RuntimeError as exc:
            print(f"API_CHECK_FAILED: {exc}")
            return 1
    print("API_LOCAL_SMOKE_TEST_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
