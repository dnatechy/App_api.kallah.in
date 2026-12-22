"""Run from the DEV checkout with the Passenger venv. Read-only by default."""
from pathlib import Path
import os
import sys

ROOT = Path(__file__).resolve().parents[2]
if ROOT != (Path.home() / "api.kallah.in" / "dev").resolve() or ROOT != Path.cwd():
    raise SystemExit("Stop: expected the hosted DEV checkout")
sys.path.insert(0, str(ROOT))
from app import create_app
from sqlalchemy import inspect, text
from app.modules.platform_admin import service
from app.modules.v05.identity import access


def check(value, msg):
    if not value:
        raise SystemExit("V05 stopped: " + msg)


def main():
    action = sys.argv[1:]
    check(action in ([], ["enable"], ["disable"]), "invalid option")
    flag = ROOT / ".v05-enabled"
    if action == ["disable"]:
        flag.unlink(missing_ok=True)
        print("DEV V05 marker removed, data preserved")
        return
    app = create_app()
    check(os.getenv("KALLAH_DEPLOY_ENV") == "dev" and
          os.getenv("DB_NAME") == "dnatechy_kallah" and
          os.getenv("R2_BUCKET") == "kallah-dev", "unexpected DEV configuration")
    check(app.config["PLATFORM_ADMIN_ENABLED"], "Admin disabled")
    with app.app_context(), service.engine().connect() as db:
        service.secret()
        check(db.scalar(text("SELECT DATABASE()")) == "dnatechy_kallah", "wrong DB")
        check(db.scalar(text("SELECT @@session.time_zone")) == "+00:00", "timezone")
        inspector = inspect(db)
        tables = set(inspector.get_table_names())
        print("Pinned DEV, table count", len(tables))
        required = {"org_users", "org_user_branches", "org_plans", "org_licenses",
                    "org_devices", "org_tenants", "org_admin_devices", "org_platform_admins",
                    "ops_replica_log"}
        check(not required-tables, "missing " + str(sorted(required-tables)))
        check(db.scalar(text("SELECT COUNT(*) FROM org_platform_admins WHERE admin_id=1 "
                             "AND status='active' AND schema_version=5")), "Admin schema")
        check(db.scalar(text("SELECT COUNT(*) FROM org_admin_devices WHERE admin_id=1 "
                             "AND status='active' AND revoked_at IS NULL")), "DEV Admin phone")
        for table, fields in {
            "org_tenants": "replica_head_seq business_type tenant_id branch_id",
            "ops_replica_log": "record_uid change_seq request_hash event_body policy_revision",
            "org_devices": "activation_claimed_at installation_instance_id activation_request_id"
        }.items():
            check(set(fields.split()) <= {col["name"] for col in inspector.get_columns(table)}, table)
        if "org_v05_access" not in tables and action:
            access.create(db, checkfirst=True)
        if "org_v05_access" in tables or action:
            check(set(access.c.keys()) == {col["name"] for col in inspect(db).get_columns(access.name)},
                  "access table mismatch")
        print("Preflight OK", "existing" if "org_v05_access" in tables else "new table")
    if action:
        flag.touch(mode=0o600)
        from app.modules.v05 import enabled
        with app.app_context():
            check(enabled(), "gate off")
        print("Enabled DEV V05")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit("V05 check stopped: " + type(error).__name__) from None
