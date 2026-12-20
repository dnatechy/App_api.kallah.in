"""Normal production supplier reads; explicitly configured grants, no QA bypass."""
import unittest

from sqlalchemy import text
import test_purchase_reads as purchase_fixture


class SupplierDirectoryReadTests(unittest.TestCase):
    def setUp(self):
        self.base = purchase_fixture.PurchaseReadTests()
        self.base.setUp()
        self.client, self.engine = self.base.client, self.base.engine
        self.base.sql("INSERT INTO org_features(feature_id,feature_code,status,is_system_owner_only) VALUES(501,'supplier.view','active',0)")
        self.base.sql("INSERT INTO org_plan_entitlements VALUES(2,501,1)")
        with self.engine.begin() as db:
            for sid, tenant, code, name, status in (
                (2004, 7, "TEA", "Tea Depot", "active"),
                (2005, 7, "MILK", "Milk Depot", "disabled"),
                (2006, 7, "OLD", "Deleted vendor", "deleted"),
                (2007, 8, "OTHER", "Foreign vendor", "active"),
            ):
                db.execute(text("""INSERT INTO mst_suppliers
                    (supplier_id,tenant_id,supplier_code,supplier_name,status,record_version)
                    VALUES(:sid,:tid,:code,:name,:status,1)"""),
                    {"sid": sid, "tid": tenant, "code": code, "name": name, "status": status})

    def tearDown(self):
        self.base.tearDown()

    def get(self, path=""):
        return self.client.get("/api/v1/supplier-directory" + path,
                               headers={"Authorization": "Bearer fixture"})

    def test_real_list_and_details_exclude_deleted_and_other_tenants(self):
        response = self.get()
        self.assertEqual(response.status_code, 200, response.json)
        data = response.json["data"]
        self.assertEqual([s["supplier_id"] for s in data["suppliers"]], [2004, 2005])
        self.assertEqual(data["authorization"]["permission"], "supplier.view")
        self.assertEqual(data["next_after_supplier_id"], None)
        self.assertEqual(self.get("/2004").json["data"]["supplier"]["supplier_name"], "Tea Depot")
        self.assertEqual(self.get("/2005").status_code, 200)
        for sid in (2002, 2006, 2007, 999):
            self.assertEqual(self.get("/" + str(sid)).status_code, 404)
        self.assertEqual(self.get("?status=deleted").status_code, 400)

    def test_search_status_and_cursor_are_server_scoped(self):
        self.assertEqual([r["supplier_id"] for r in self.get("?limit=1").json["data"]["suppliers"]], [2004])
        first = self.get("?limit=1").json["data"]
        self.assertEqual(first["next_after_supplier_id"], 2004)
        self.assertEqual([r["supplier_id"] for r in self.get("?limit=1&after_supplier_id=2004").json["data"]["suppliers"]], [2005])
        self.assertEqual([r["supplier_id"] for r in self.get("?search=Tea").json["data"]["suppliers"]], [2004])
        self.assertEqual([r["supplier_id"] for r in self.get("?status=disabled").json["data"]["suppliers"]], [2005])
        self.assertEqual(self.get("?search=%25").json["data"]["suppliers"], [])
        self.assertEqual(self.get("?search=_").json["data"]["suppliers"], [])

    def test_requires_plan_and_role_rights_not_qa(self):
        self.base.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=501")
        self.assertEqual(self.get().status_code, 403)
        self.base.sql("UPDATE org_plan_entitlements SET is_enabled=1 WHERE feature_id=501")
        self.base.sql("UPDATE org_user_branches SET role_code='employee'")
        self.assertEqual(self.get().status_code, 403)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',501,1)")
        self.assertEqual(self.get().status_code, 200)
        self.base.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'employee',501,0)")
        self.assertEqual(self.get().status_code, 403)

    def test_invalid_query_and_read_only_contract(self):
        for path in ("?tenant_id=8", "?branch_id=12", "?limit=0", "?limit=101",
                     "?after_supplier_id=-2", "?search=" + "a" * 81,
                     "?limit=1&limit=2", "?status=deleted", "/2004?tenant_id=8"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path).status_code, 400)
        self.assertEqual(self.client.get("/api/v1/supplier-directory").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/supplier-directory", json={}).status_code, 405)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text("SELECT COUNT(*) FROM ops_sync_operations")).scalar(), 0)

    def test_shared_branch_tier_session_policy_protects_list_and_details(self):
        self.base.sql('INSERT INTO org_branch_feature_overrides VALUES(7,11,501,0)')
        for suffix in ('', '/2004'):
            self.assertEqual(self.get(suffix).status_code, 403)
        self.base.sql('UPDATE org_branch_feature_overrides SET is_enabled=1')
        self.assertEqual(self.get('/2004').status_code, 200)
        self.base.sql("DELETE FROM org_branch_feature_overrides WHERE feature_id=501")
        self.base.sql("UPDATE org_plans SET plan_code='mini'")
        self.base.sql('UPDATE org_features SET min_plan_level=4 WHERE feature_id=501')
        self.assertEqual(self.get().status_code, 403)
        self.base.sql("UPDATE org_plans SET plan_code='diamond'")
        self.assertEqual(self.get().status_code, 200)
        self.base.sql("UPDATE org_auth_sessions SET revoked_at='2026-01-01'")
        self.assertEqual(self.get('/2004').status_code, 403)


if __name__ == "__main__":
    unittest.main()
