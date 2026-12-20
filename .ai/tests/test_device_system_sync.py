"""Hourly system-sync API contract tests (synthetic DB only).

No live hosting, no billing writes, no production MariaDB or device access.
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app import create_app
from app.core.errors import ApiError
from app.core.feature_policy import Decision, MODULE_GROUPS, module_from_group
from app.modules.devices import system_sync
from app.modules.devices import service as device_service


class DeviceVisibilityTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            for sql in (
                "CREATE TABLE org_devices(tenant_id,branch_id,device_id,status,revoked_at)",
                "INSERT INTO org_devices VALUES(1,2,3,'active',NULL),(1,2,4,'active',NULL),(1,8,5,'active',NULL),(7,2,6,'active',NULL),(1,2,7,'active',123)",
                "CREATE TABLE org_modules(module_key,module_title,status,display_order)",
                "INSERT INTO org_modules VALUES('sales','Sales','active',1),('dashboard','Home','active',2),('admin','Admin','active',3)",
                "CREATE TABLE ops_branch_settings(tenant_id,branch_id,record_uid,setting_code,owner_scope,config_version,value_json,record_version,modified_at_ms,deleted_at_ms,UNIQUE(tenant_id,branch_id,setting_code))",
            ):
                db.exec_driver_sql(sql)
        self.scope = dict(tid=1, bid=2, uid=9, did=3)
        self.engine = engine
        decisions = {'admin.access_security.function_permission_policy': Decision(True, 'OK', 'owner')}
        for mock in (patch.object(device_service, 'get_engine', return_value=engine),
                     patch.object(device_service, '_require_designated_owner_device',
                                  return_value=(self.scope, {}, decisions, {'authorized_owner_device_ids': [3]}))):
            mock.start()
            self.addCleanup(mock.stop)

    def test_per_device_visibility_and_revision(self):
        call = device_service.owner_module_visibility
        owner = {'role_code': 'owner'}
        call(owner, '4', {'version': 0, 'hidden': ['sales']})
        self.assertEqual(call(owner, '4', None)['hidden'], ['sales'])
        self.assertEqual(call(owner, '3', None)['hidden'], [])
        with self.engine.connect() as db:
            self.assertEqual(system_sync.read_branch_settings(db, self.scope), {})
        modules = [{'module_key': 'sales', 'enabled': True}, {'module_key': 'admin', 'enabled': False}]
        system_sync.apply_visibility(modules, {'sales'}, False)
        self.assertEqual([m['enabled'] for m in modules], [False, False])
        with self.assertRaises(ApiError):
            call(owner, '4', {'version': 0, 'hidden': []})
        call(owner, '4', {'version': 1, 'hidden': []})
        self.assertEqual(call(owner, '4', None)['version'], 2)

    def test_deny_other_scope_revoked_nonowner_and_protected_modules(self):
        call = device_service.owner_module_visibility
        for target in ('5', '6', '7', '-1'):
            with self.assertRaises(ApiError):
                call({'role_code': 'owner'}, target, None)
        for role, key in [('employee', 'sales'), ('owner', 'dashboard'), ('owner', 'admin'), ('owner', 'unknown')]:
            with self.assertRaises(ApiError):
                call({'role_code': role}, '3', {'version': 0, 'hidden': [key]})


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def one_or_none(self):
        assert len(self.rows) <= 1
        return self.first()

    def mappings(self):
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows


class _Connection:
    def __init__(self):
        self.device = {
            "platform": "android",
            "activation_claimed_at": datetime.now(timezone.utc),
            "status": "active",
            "revoked_at": None,
        }
        self.update_rows = []
        definitions = [
            ("Dashboard", "dashboard", "Dashboard", "YOUR SHOP", "space_dashboard", 1),
            ("Sales & Billing", "sales", "Sales & Billing", "YOUR SHOP", "point_of_sale", 3),
            ("Purchase", "purchase", "Purchase", "DAILY OPERATIONS", "shopping_bag", 5),
            ("Supplier", "suppliers", "Suppliers", "PEOPLE & PARTNERS", "local_shipping", 10),
            ("Customer", "customers", "Customers", "PEOPLE & PARTNERS", "groups", 9),
            ("Inventory & Stock", "inventory", "Inventory & Stock", "YOUR SHOP", "inventory", 2),
            ("Cash Handling", "cash", "Cash Handling", "DAILY OPERATIONS", "account_balance_wallet", 7),
            ("Asset & Maintenance", "assets", "Assets & Maintenance", "BUSINESS MANAGEMENT", "handyman", 13),
            ("Admin", "administration", "Administration", "BUSINESS MANAGEMENT", "admin_panel_settings", 14),
            ("Expense", "expenses", "Expenses", "DAILY OPERATIONS", "receipt_long", 8),
            ("Returns & Refunds", "returns", "Returns & Refunds", "DAILY OPERATIONS", "assignment_return", 6),
            ("Employee Management", "employees", "Employees", "PEOPLE & PARTNERS", "badge", 11),
            ("Orders Management", "orders", "Orders & Tables", "YOUR SHOP", "restaurant", 4),
            ("Branch Management", "branches", "Branches", "BUSINESS MANAGEMENT", "storefront", 12),
            ("Reports & Analytics", "reports", "Reports & Analytics", "BUSINESS MANAGEMENT", "bar_chart", 15),
        ]
        self.module_rows = [
            {"module_id": i, "module_code": module_from_group(group),
             "module_key": key, "module_title": title, "feature_group": group,
             "group_key": group_key, "icon_key": icon, "display_order": order,
             "status": "active"}
            for i, (group, key, title, group_key, icon, order) in enumerate(definitions, 1)
        ]
        self.feature_rows = [
            {"feature_code": f"{module['module_code']}.view",
             "feature_name": f"{module['module_title']} View",
             "feature_group": module["feature_group"],
             "module_code": module["module_code"], "module_key": module["module_key"],
             "module_feature_group": module["feature_group"],
             "module_status": module["status"]}
            for module in self.module_rows
        ]
        self.tenant_name = "Test Tenant"
        self.plan_row = {
            "plan_id": 3, "plan_code": "gold", "plan_name": "Gold",
            "device_limit": 4, "status": "active",
        }
        self.devices = [
            {"tenant_id": 11, "branch_id": 22, "device_id": did,
             "device_label": f"POS Device {did}", "platform": "android",
             "status": "active", "activation_claimed_at": True,
             "revoked_at": None} for did in (33, 34, 35, 36)
        ] + [{"tenant_id": 11, "branch_id": 99, "device_id": 99,
              "device_label": "OTHER BRANCH SECRET", "platform": "windows",
              "status": "active", "activation_claimed_at": True,
              "revoked_at": None}]
        self.users = [
            {"tenant_id": 11, "branch_id": 22, "user_id": 44,
             "role_code": "owner", "user_status": "active",
             "display_name": "Owner One", "assignment_status": "active"},
            {"tenant_id": 11, "branch_id": 22, "user_id": 45,
             "role_code": "employee", "user_status": "active",
             "display_name": "Staff Two", "assignment_status": "active"},
            {"tenant_id": 11, "branch_id": 99, "user_id": 46,
             "role_code": "manager", "user_status": "active",
             "display_name": "OTHER BRANCH SECRET", "assignment_status": "active"},
        ]
        self.queries = []

    def add_module(self, group, *, title=None, icon="widgets",
                   group_key="BUSINESS MANAGEMENT", order=999):
        code = module_from_group(group)
        module = {
            "module_id": max(row["module_id"] for row in self.module_rows) + 1,
            "module_code": code, "module_key": code,
            "module_title": title or group, "feature_group": group,
            "group_key": group_key, "icon_key": icon,
            "display_order": order, "status": "active",
        }
        self.module_rows.append(module)
        return module

    def add_feature(self, group, code, name):
        module = next(row for row in self.module_rows
                      if row["feature_group"] == group)
        self.feature_rows.append({
            "feature_code": code, "feature_name": name, "feature_group": group,
            "module_code": module["module_code"], "module_key": module["module_key"],
            "module_feature_group": module["feature_group"],
            "module_status": module["status"],
        })

    def execute(self, sql, params=None):
        self.queries.append((str(sql), params))
        if "FROM org_modules" in str(sql):
            return _Rows(sorted(self.module_rows,
                                key=lambda row: (row["display_order"], row["module_key"])))
        if "FROM org_features f" in str(sql):
            return _Rows(sorted(
                self.feature_rows,
                key=lambda row: (row["feature_group"], row["feature_code"]),
            ))
        if "FROM org_tenants" in str(sql):
            return _Rows([{"tenant_name": self.tenant_name}]
                         if params["tid"] == 11 and params["bid"] == 22 else [])
        if "SELECT device_id, device_label, platform, status" in str(sql):
            return _Rows([
                {"device_id": item["device_id"],
                 "device_label": item["device_label"],
                 "platform": item["platform"], "status": item["status"]}
                for item in self.devices
                if item["tenant_id"] == params["tid"]
                and item["branch_id"] == params["bid"]
                and item["status"] == "active"
                and item["revoked_at"] is None
            ][:params["size"]])
        if "FROM org_user_branches b" in str(sql):
            return _Rows([
                {"user_id": item["user_id"], "role_code": item["role_code"],
                 "user_status": item["user_status"],
                 "display_name": (None if "NULL AS display_name" in str(sql)
                                  else item["display_name"])}
                for item in self.users
                if item["tenant_id"] == params["tid"]
                and item["branch_id"] == params["bid"]
                and item["assignment_status"] == "active"
            ][:params["size"]])
        if "FROM org_plans WHERE plan_id=:pid" in str(sql):
            return _Rows([self.plan_row] if (
                self.plan_row and self.plan_row["plan_id"] == params["pid"]
                and self.plan_row["status"] == "active"
            ) else [])
        if "FROM org_devices" in str(sql):
            return _Rows([self.device] if self.device else [])
        if "FROM org_system_notices" in str(sql):
            return _Rows(self.update_rows)
        if "SELECT record_version,value_json FROM ops_branch_settings" in str(sql):
            return _Rows([])
        raise AssertionError(f"Unexpected SQL: {sql}")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Engine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return self.connection


class SystemSyncTests(unittest.TestCase):
    def setUp(self):
        self.db = _Connection()
        self.scope = {"tid": 11, "bid": 22, "did": 33, "uid": 44}
        self.session = {
            "tenant_id": 11, "branch_id": 22, "device_id": 33,
            "user_id": 44, "role_code": "owner", "session_id": "session",
        }
        self.plan = {
            "plan_id": 3,
            "plan_code": "gold",
            "license_valid_until": datetime.now(timezone.utc) + timedelta(days=45),
        }
        self.decisions = {
            "sales.view": Decision(True, "ROLE_GRANTED", "Allowed"),
            "cash.view": Decision(False, "ROLE_DENIED", "Denied"),
        }
        self.patches = [
            patch("app.modules.devices.system_sync.get_engine", return_value=_Engine(self.db)),
            patch("app.modules.devices.system_sync.load_business_policy",
                  side_effect=lambda db, session: (self.scope, self.plan, self.decisions)),
            patch("app.modules.devices.system_sync.inspect"),
        ]
        self.mocks = [p.start() for p in self.patches]
        self.mocks[-1].return_value.has_table.return_value = False
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])

    def test_initial_and_unchanged_revisions(self):
        first = system_sync.snapshot(self.session, app_version="1.0.0")
        self.assertTrue(first["activated"])
        self.assertEqual(first["device_id"], 33)
        self.assertEqual(first["current_user"],
                         {"user_id": 44, "role_code": "owner"})
        self.assertEqual(len(first["modules"]), 15)
        self.assertTrue(first["catalog_changed"])
        self.assertEqual(first["notices"], [])
        self.assertEqual(first["plan"]["code"], "gold")
        self.assertEqual(first["plan"]["name"], "Gold")
        self.assertEqual(first["plan"]["status"], "ACTIVE")
        self.assertEqual(first["plan"]["valid_until"], first["license_expires_at"])
        self.assertEqual(first["plan_limits"], {"devices": 4})
        self.assertEqual(first["business"], {"tenant_name": "Test Tenant"})
        self.assertNotIn("employees", first["plan_limits"])
        self.assertNotIn("products", first["plan_limits"])
        by_key = {row["module_key"]: row["enabled"] for row in first["modules"]}
        self.assertTrue(by_key["sales"])
        self.assertFalse(by_key["cash"])
        self.assertFalse(by_key["administration"])
        second = system_sync.snapshot(
            self.session, app_version="1.0.0",
            catalog_revision=first["catalog_revision"],
            notices_revision=first["notices_revision"],
        )
        self.assertFalse(second["catalog_changed"])
        self.assertFalse(second["notices_changed"])
        self.assertIsNone(second["modules"])
        self.assertIsNone(second["features"])
        self.assertIsNone(second["business"])
        self.assertIsNone(second["notices"])
        self.assertIsNone(second["plan"])
        self.assertIsNone(second["plan_limits"])
        self.assertEqual(second["current_user"],
                         {"user_id": 44, "role_code": "owner"})

    def test_tenant_name_is_branch_scoped_and_invalidates_catalog_revision(self):
        first = system_sync.snapshot(self.session)
        revision = first["catalog_revision"]
        self.db.tenant_name = "Renamed Test Tenant"
        changed = system_sync.snapshot(self.session, catalog_revision=revision)
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(changed["business"], {"tenant_name": "Renamed Test Tenant"})
        self.assertNotEqual(changed["catalog_revision"], revision)
        query, params = next((sql, params) for sql, params in self.db.queries
                             if "FROM org_tenants" in sql)
        self.assertIn("tenant_id=:tid", query)
        self.assertIn("branch_id=:bid", query)
        self.assertEqual((params["tid"], params["bid"]), (11, 22))

    def test_every_group_from_org_features_is_included_even_without_grants(self):
        first = system_sync.snapshot(self.session)
        self.assertEqual(len(first["modules"]), 15)
        self.db.add_module("Credit", title="Credit & Dues",
                           icon="account_balance_wallet", order=999)
        self.db.add_feature("Credit", "credit", "Credit & Dues")
        changed = system_sync.snapshot(
            self.session, catalog_revision=first["catalog_revision"])
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(len(changed["modules"]), 16)
        credit = next(x for x in changed["modules"] if x["module_key"] == "credit")
        self.assertEqual(credit["title"], "Credit & Dues")
        self.assertFalse(credit["enabled"])
        row = next(x for x in changed["features"] if x["feature_key"] == "credit")
        self.assertEqual(row["module_key"], "credit")
        self.assertEqual(row["feature_name"], "Credit & Dues")
        self.assertEqual(row["feature_group"], "Credit")
        self.assertFalse(row["enabled"])
        self.assertEqual(row["reason_code"], "POLICY_DECISION_MISSING")

        # Existing role/plan policy alone controls the 0/1 flag.
        self.decisions["credit"] = Decision(True, "ROLE_GRANTED", "Allowed")
        enabled = system_sync.snapshot(
            self.session, catalog_revision=changed["catalog_revision"])
        self.assertTrue(enabled["catalog_changed"])
        self.assertTrue(next(x for x in enabled["modules"]
                             if x["module_key"] == "credit")["enabled"])
        self.assertTrue(next(x for x in enabled["features"]
                             if x["feature_key"] == "credit")["enabled"])

    def test_renamed_and_unknown_groups_are_not_silently_filtered(self):
        self.db.add_module("Gift Cards & Vouchers")
        self.db.add_feature("Gift Cards & Vouchers", "gift_card.issue", "Issue Gift Card")
        first = system_sync.snapshot(self.session)
        group_code = module_from_group("Gift Cards & Vouchers")
        self.assertTrue(any(x["module_key"] == group_code
                            and x["title"] == "Gift Cards & Vouchers"
                            and x["enabled"] is False
                            for x in first["modules"]))
        self.assertTrue(any(x["feature_key"] == "gift_card.issue"
                            and x["module_key"] == group_code
                            for x in first["features"]))
        revision = first["catalog_revision"]
        self.db.add_module("Membership Rewards")
        replacement = self.db.module_rows[-1]
        self.db.feature_rows[-1].update(
            feature_group="Membership Rewards",
            module_code=replacement["module_code"],
            module_key=replacement["module_key"],
            module_feature_group=replacement["feature_group"],
        )
        changed = system_sync.snapshot(
            self.session, catalog_revision=revision)
        self.assertTrue(changed["catalog_changed"])
        self.assertTrue(any(x["title"] == "Membership Rewards"
                            for x in changed["modules"]))
        retired = next(x for x in changed["modules"]
                       if x["title"] == "Gift Cards & Vouchers")
        self.assertFalse(retired["enabled"])

    def test_all_feature_rows_sync_even_when_permission_denied(self):
        self.db.feature_rows.extend([
            {
                "feature_code": f"sales.synthetic_{i}",
                "feature_name": f"Synthetic Sales Option {i}",
                "feature_group": "Sales & Billing",
                "module_code": "sales", "module_key": "sales",
                "module_feature_group": "Sales & Billing", "module_status": "active",
            }
            for i in range(400)
        ])
        result = system_sync.snapshot(self.session)
        self.assertEqual(len(result["modules"]), 15)
        self.assertEqual(len(result["features"]), 415)
        self.assertEqual(sum(f["enabled"] for f in result["features"]), 1)
        self.assertTrue(any(f["feature_key"] == "sales.synthetic_399"
                            for f in result["features"]))

    def test_same_branch_four_devices_and_only_assigned_users(self):
        data = system_sync.snapshot(self.session, app_version="1.0.0")
        self.assertEqual([d["device_id"] for d in data["branch_devices"]],
                         [33, 34, 35, 36])
        self.assertEqual([u["user_id"] for u in data["branch_users"]],
                         [44, 45])
        self.assertEqual(data["branch_users"][0]["display_name"], "User 44")
        # Synthetic profile table is absent, so safe ID fallback is used.
        self.assertNotIn("email", str(data["branch_users"]))
        self.assertNotIn("OTHER BRANCH SECRET", str(data))
        self.assertTrue(any("branch_id=:bid" in q[0]
                            for q in self.db.queries
                            if "FROM org_user_branches b" in q[0]))
        self.assertTrue(any("branch_id=:bid" in q[0]
                            for q in self.db.queries
                            if "SELECT device_id, device_label" in q[0]))

    def test_authenticated_user_must_be_present_in_the_active_branch_roster(self):
        self.db.users = [item for item in self.db.users if item["user_id"] != 44]
        with self.assertRaises(ApiError) as error:
            system_sync.snapshot(self.session)
        self.assertEqual(error.exception.status, 403)
        self.assertEqual(error.exception.code, "CURRENT_USER_UNAVAILABLE")

    def test_staff_profile_display_names_when_available(self):
        self.mocks[-1].return_value.has_table.return_value = True
        result = system_sync.snapshot(self.session)
        self.assertEqual(result["branch_users"][0]["display_name"], "Owner One")
        self.assertEqual(result["branch_users"][1]["display_name"], "Staff Two")

    def test_device_labels_use_admin_name_never_numeric_id(self):
        self.db.devices[0]["device_label"] = "Main Cash Counter"
        self.db.devices[1]["device_label"] = None
        response = system_sync.snapshot(self.session)
        names = [row["label"] for row in response["branch_devices"]]
        self.assertEqual(names[0], "Main Cash Counter")
        self.assertEqual(names[1], "POS Device")
        self.assertNotIn("Device 34", names)

    def test_active_registered_device_without_activation_is_listed(self):
        self.db.devices[3]["activation_claimed_at"] = None
        roster = system_sync.snapshot(self.session)["branch_devices"]
        self.assertEqual([item["device_id"] for item in roster],
                         [33, 34, 35, 36])

    def test_roster_revision_detects_label_and_membership_changes(self):
        initial = system_sync.snapshot(self.session)
        previous = initial["catalog_revision"]
        unchanged = system_sync.snapshot(
            self.session, catalog_revision=previous)
        self.assertFalse(unchanged["catalog_changed"])
        self.assertIsNone(unchanged["branch_devices"])
        self.assertIsNone(unchanged["branch_users"])
        self.db.devices[1]["device_label"] = "Front Cash Counter"
        changed = system_sync.snapshot(
            self.session, catalog_revision=previous)
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(changed["branch_devices"][1]["label"],
                         "Front Cash Counter")
        self.db.users[1]["assignment_status"] = "revoked"
        changed_again = system_sync.snapshot(
            self.session, catalog_revision=changed["catalog_revision"])
        self.assertTrue(changed_again["catalog_changed"])
        self.assertEqual([u["user_id"] for u in changed_again["branch_users"]],
                         [44])

    def test_revoked_device_not_broadcast_and_same_tenant_other_branch_hidden(self):
        self.db.devices[2]["revoked_at"] = datetime.now(timezone.utc)
        data = system_sync.snapshot(self.session)
        self.assertEqual([v["device_id"] for v in data["branch_devices"]],
                         [33, 34, 36])
        self.assertEqual([v["user_id"] for v in data["branch_users"]],
                         [44, 45])
        self.assertNotIn("OTHER BRANCH SECRET", str(data))

    def test_branch_roster_bounds_do_not_silently_truncate(self):
        self.db.devices = [
            {"tenant_id": 11, "branch_id": 22, "device_id": did,
             "device_label": str(did), "platform": "android",
             "status": "active", "activation_claimed_at": True,
             "revoked_at": None}
            for did in range(1001, 1102)
        ]
        with self.assertRaises(ApiError) as error:
            system_sync.snapshot(self.session)
        self.assertEqual(error.exception.code, "SYSTEM_ROSTER_TOO_LARGE")

    def test_plan_revision_changes_when_limit_or_name_changes(self):
        first = system_sync.snapshot(self.session)
        revision = first["catalog_revision"]
        self.assertEqual(first["plan_limits"], {"devices": 4})

        self.db.plan_row["device_limit"] = 6
        changed = system_sync.snapshot(self.session, catalog_revision=revision)
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(changed["plan_limits"], {"devices": 6})
        self.assertNotEqual(changed["catalog_revision"], revision)

        revision = changed["catalog_revision"]
        self.db.plan_row["plan_name"] = "Gold Plus"
        changed = system_sync.snapshot(self.session, catalog_revision=revision)
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(changed["plan"]["name"], "Gold Plus")

    def test_license_extension_invalidates_plan_snapshot(self):
        first = system_sync.snapshot(self.session)
        revision = first["catalog_revision"]
        self.plan["license_valid_until"] += timedelta(days=30)
        changed = system_sync.snapshot(self.session, catalog_revision=revision)
        self.assertTrue(changed["catalog_changed"])
        self.assertEqual(changed["plan"]["valid_until"], changed["license_expires_at"])
        self.assertNotEqual(changed["catalog_revision"], revision)

    def test_plan_is_scoped_by_authorized_policy_plan_id(self):
        system_sync.snapshot(self.session)
        plan_queries = [
            (sql, params) for sql, params in self.db.queries
            if "FROM org_plans WHERE plan_id=:pid" in sql
        ]
        self.assertEqual(len(plan_queries), 1)
        self.assertEqual(plan_queries[0][1], {"pid": 3})
        self.assertNotIn("branch_id", plan_queries[0][1])
        self.assertTrue(any(
            "FROM org_devices" in sql and params == self.scope
            for sql, params in self.db.queries
        ))

    def test_missing_or_invalid_plan_data_fails_closed(self):
        for patch_data in [
            {"status": "disabled"},
            {"plan_code": "silver"},
            {"plan_name": ""},
            {"device_limit": 0},
            {"device_limit": None},
        ]:
            original = self.db.plan_row.copy()
            try:
                self.db.plan_row.update(patch_data)
                with self.assertRaises(ApiError) as err:
                    system_sync.snapshot(self.session)
                self.assertEqual(err.exception.status, 503)
                self.assertEqual(err.exception.code, "SYSTEM_PLAN_UNAVAILABLE")
            finally:
                self.db.plan_row = original

    def test_renewal_only_inside_thirty_days(self):
        self.plan["license_valid_until"] = datetime.now(timezone.utc) + timedelta(days=29)
        result = system_sync.snapshot(self.session, app_version="1.0.0")
        self.assertEqual(len(result["notices"]), 1)
        notice = result["notices"][0]
        self.assertEqual(notice["kind"], "license_renewal")
        self.assertEqual(notice["dismiss_policy"], "repeat")
        self.assertEqual(notice["condition"]["max_days_remaining"], 30)

    def test_update_notice_until_version_and_optional_migration(self):
        self.mocks[-1].return_value.has_table.return_value = True
        self.db.update_rows = [{
            "notice_key": "pos-release", "title": "App update",
            "message": "Install a newer version",
            "target_version": "1.0.2", "dismiss_policy": "repeat",
            "starts_at": None, "ends_at": None,
        }]
        below = system_sync.snapshot(self.session, app_version="1.0.1")
        self.assertTrue(below["app_updates_configured"])
        self.assertEqual(below["notices"][0]["kind"], "app_update")
        self.assertEqual(below["notices"][0]["condition"]["until_app_version"], "1.0.2")
        current = system_sync.snapshot(self.session, app_version="1.0.2")
        self.assertEqual(current["notices"], [])

    def test_invalid_version_and_scope_and_revoked_device(self):
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session, app_version="../../secret")
        self.assertEqual(bad.exception.status, 400)
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session, catalog_revision="not-a-sha")
        self.assertEqual(bad.exception.status, 400)
        self.db.device["status"] = "revoked"
        with self.assertRaises(ApiError) as bad:
            system_sync.snapshot(self.session)
        self.assertEqual(bad.exception.status, 403)


    def test_device_status_returns_authenticated_user_not_device_assignment(self):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        expiry = now + timedelta(days=45)
        status_row = {
            "device_id": 33, "tenant_id": 11, "branch_id": 22,
            "installation_instance_id": "installation-33",
            "install_key_digest": b"x" * 32,
            "activation_claimed_at": now, "revoked_at": None,
            "device_status": "active", "license_status": "active",
            "valid_from": now - timedelta(days=1), "valid_until": expiry,
            "tenant_status": "active", "branch_status": "active",
            "tenant_name": "Test Tenant", "branch_name": "Main Branch",
            "branch_code": "BR-1", "business_type": "retail",
            "plan_code": "gold",
        }

        class StatusConnection:
            def execute(self, sql, params=None):
                return _Rows([status_row])
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class StatusEngine:
            def connect(self):
                return StatusConnection()

        session = {
            "device_id": 33, "tenant_id": 11, "branch_id": 22,
            "user_id": 44, "role_code": "owner",
        }
        with patch.object(device_service.auth, "require_test_mode"), \
             patch.object(device_service, "get_engine", return_value=StatusEngine()), \
             patch.object(device_service, "_utc_now", return_value=now), \
             patch.object(device_service, "create_offline_lease",
                          return_value={"offline_lease": "v1.test",
                                        "offline_lease_expires_at": expiry.isoformat()}):
            result = device_service.get_status(session)
        self.assertEqual(result["current_user"],
                         {"user_id": 44, "role_code": "owner"})

    def test_route_requires_auth_and_rejects_unknown_query(self):
        client = create_app({"TESTING": True}).test_client()
        unauthed = client.get("/api/v1/devices/system-sync")
        self.assertEqual(unauthed.status_code, 401)
        with patch("app.modules.auth.service.authenticate_access_token",
                   return_value=self.session):
            wrong = client.get("/api/v1/devices/system-sync?device_id=999",
                               headers={"Authorization": "Bearer synthetic"})
            self.assertEqual(wrong.status_code, 400)
            ok = client.get("/api/v1/devices/system-sync?app_version=1.0.0",
                            headers={"Authorization": "Bearer synthetic"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json["data"]["device_id"], 33)
            self.assertEqual(ok.json["data"]["current_user"],
                             {"user_id": 44, "role_code": "owner"})


if __name__ == "__main__":
    unittest.main()
