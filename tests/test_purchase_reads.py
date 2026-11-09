"""Normal read routes with actual SQL grants and invoices in disposable SQLite.

Fixtures are synthetic; these tests are not evidence about the hosted invoice.
"""
import unittest

from sqlalchemy import text

import test_supplier_workflow as auth_fixture
import test_phase1_workflow as finance_fixture


class PurchaseReadTests(unittest.TestCase):
    def setUp(self):
        self.base = auth_fixture.SupplierWorkflowTests()
        self.base.setUp()
        self.app, self.engine, self.client = self.base.app, self.base.engine, self.base.client
        self.app.config.update(APP_ENV="production", KALLAH_PHASE1_QA_ENABLED=False,
                               KALLAH_PHASE1_SUPPLIER_ENABLED=False, KALLAH_PHASE01_PILOT_ENABLED=False)
        with self.engine.begin() as db:
            for ddl in finance_fixture.DDL:
                db.execute(text(ddl))
            db.execute(text("ALTER TABLE org_users ADD COLUMN locked_until DATETIME"))
            db.execute(text("""CREATE TABLE org_tenant_role_permissions(tenant_id BIGINT,
                branch_id BIGINT,user_id BIGINT,role_code VARCHAR(24),feature_id BIGINT,is_allowed INT)"""))
            for column in ("item_discount_amount DECIMAL(14,2) DEFAULT 0", "bill_discount_amount DECIMAL(14,2) DEFAULT 0",
                           "tax_amount DECIMAL(14,2) DEFAULT 0", "record_version BIGINT DEFAULT 1", "document_at DATETIME"):
                db.execute(text("ALTER TABLE ops_documents ADD COLUMN " + column))
            for column in ("line_discount_amount DECIMAL(14,2) DEFAULT 0", "line_tax_amount DECIMAL(14,2) DEFAULT 0",
                           "tax_rate_pct DECIMAL(7,3) DEFAULT 0"):
                db.execute(text("ALTER TABLE ops_document_items ADD COLUMN " + column))
            db.execute(text("INSERT INTO org_features VALUES(500,'purchase.view','active',0)"))
            db.execute(text("INSERT INTO org_plan_entitlements VALUES(2,500,1)"))
            db.execute(text("""INSERT INTO mst_suppliers(supplier_id,tenant_id,supplier_code,supplier_name,status,record_version)
                VALUES(2002,7,'FIXTURE','Fixture Depot','deleted',1),
                (2003,8,'SECRET','Other Tenant Secret','active',1)"""))
            for doc, tenant, branch, kind, number in ((1,7,11,'purchase','FIXTURE-001'),
                  (2,7,11,'purchase','FIXTURE-002'),(3,7,12,'purchase','SECRET-BRANCH'),
                  (4,8,11,'purchase','SECRET-TENANT'),(5,7,11,'sale','SECRET-SALE')):
                db.execute(text("""INSERT INTO ops_documents(document_id,tenant_id,branch_id,doc_type,doc_number,
                    doc_status,supplier_id,subtotal_amount,item_discount_amount,bill_discount_amount,tax_amount,
                    grand_total_amount,document_at,posted_at,record_version)
                    VALUES(:doc,:tenant,:branch,:kind,:number,'posted',2002,1700,50,50,25,1625,
                    '2026-11-01 08:30:00','2026-11-01 08:30:00',3)"""),
                    dict(doc=doc,tenant=tenant,branch=branch,kind=kind,number=number))
            for line, qty, price, discount, tax in ((1,1,500,0,0),(2,2,500,0,0),(3,1,200,50,25)):
                db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,
                    product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,
                    line_discount_amount,line_tax_amount,line_total,tax_rate_pct)
                    VALUES(2,7,11,:line,10,:name,'pcs',:qty,:price,:subtotal,:discount,:tax,:total,0)"""),
                    dict(line=line,name="Fixture item " + str(line),qty=qty,price=price,
                         subtotal=qty*price,discount=discount,tax=tax,total=qty*price-discount+tax))
            # A corrupt/foreign line must not leak through a document join.
            db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,
                product_id,product_name_snapshot,quantity) VALUES(2,8,11,4,30,'SECRET LINE',1)"""))
            db.execute(text("""INSERT INTO fin_payments(document_id,tenant_id,branch_id,direction,
                payment_method,payment_status,amount) VALUES(2,7,11,'out','upi','pending',100),
                (2,8,11,'out','cash','confirmed',900)"""))

    def tearDown(self):
        self.base.tearDown()

    def get(self, suffix=""):
        return self.client.get("/api/v1/purchases" + suffix, headers={"Authorization":"Bearer fixture"})

    def sql(self, sql):
        with self.engine.begin() as db:
            db.execute(text(sql))

    def test_normal_production_reads_without_qa_gates_or_sales_cash_grants(self):
        response = self.get()
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual([r['document_id'] for r in response.json['data']['documents']], [2,1])
        self.assertEqual(response.json['data']['authorization']['permission'], 'purchase.view')
        detail = self.get('/2').json['data']['document']
        self.assertEqual(detail['supplier_name'], 'Fixture Depot')  # Historical deleted supplier retained.
        self.assertEqual((detail['grand_total_paise'],detail['tax_paise'],detail['bill_discount_paise']), (162500,2500,5000))
        self.assertEqual(len(detail['lines']), 3)
        self.assertEqual(detail['lines'][1]['quantity'], '2.000')
        self.assertEqual(detail['lines'][1]['unit_price_paise'], 50000)
        self.assertEqual(len(detail['payments']), 1)
        self.assertEqual(detail['payments'][0]['status'], 'pending')
        self.assertEqual(detail['record_version'], 3)
        self.assertEqual(detail['posted_at'], '2026-11-01 08:30:00')

    def test_each_plan_requires_explicit_configured_entitlement(self):
        for plan in ('mini','silver','gold','diamond'):
            with self.subTest(plan=plan):
                self.sql("UPDATE org_plans SET plan_code='" + plan + "'")
                self.assertEqual(self.get().status_code, 200)
                self.sql("UPDATE org_plan_entitlements SET is_enabled=0 WHERE feature_id=500")
                self.assertEqual(self.get().status_code, 403)
                self.sql("UPDATE org_plan_entitlements SET is_enabled=1 WHERE feature_id=500")

    def test_staff_requires_explicit_current_role_grant_and_specificity_matches_admin(self):
        for role in ('manager','senior_employee','employee'):
            with self.subTest(role=role):
                self.sql("UPDATE org_user_branches SET role_code='" + role + "'")
                self.sql("DELETE FROM org_tenant_role_permissions")
                self.assertEqual(self.get().status_code, 403)  # Token still says owner, ignored.
                self.sql("INSERT INTO org_tenant_role_permissions VALUES(7,0,0,'" + role + "',500,1)")
                self.assertEqual(self.get().status_code, 200)
                self.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,0,'" + role + "',500,0)")
                self.assertEqual(self.get().status_code, 403)
                self.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'" + role + "',500,1)")
                self.assertEqual(self.get().status_code, 200)
                self.sql("INSERT INTO org_tenant_role_permissions VALUES(7,11,31,'" + role + "',500,0)")
                self.assertEqual(self.get().status_code, 403)

    def test_foreign_and_wrong_role_grants_are_not_effective(self):
        self.sql("UPDATE org_user_branches SET role_code='employee'")
        self.sql("""INSERT INTO org_tenant_role_permissions VALUES
            (8,11,31,'employee',500,1),(7,12,31,'employee',500,1),
            (7,11,32,'employee',500,1),(7,11,31,'manager',500,1)""")
        self.assertEqual(self.get().status_code, 403)

    def test_revocations_and_missing_feature_are_denied(self):
        for change, undo in (
            ("UPDATE org_user_branches SET status='disabled'", "UPDATE org_user_branches SET status='active'"),
            ("UPDATE org_auth_sessions SET revoked_at='2026-01-01'", "UPDATE org_auth_sessions SET revoked_at=NULL"),
            ("UPDATE org_licenses SET valid_until='2020-01-01'", "UPDATE org_licenses SET valid_until=NULL"),
            ("UPDATE org_devices SET status='disabled'", "UPDATE org_devices SET status='active'"),
            ("UPDATE org_users SET locked_until='2099-01-01'", "UPDATE org_users SET locked_until=NULL"),
            ("UPDATE org_plans SET status='disabled'", "UPDATE org_plans SET status='active'"),
            ("UPDATE org_features SET status='disabled' WHERE feature_id=500", "UPDATE org_features SET status='active' WHERE feature_id=500"),
            ("UPDATE org_features SET is_system_owner_only=1 WHERE feature_id=500", "UPDATE org_features SET is_system_owner_only=0 WHERE feature_id=500")):
            with self.subTest(change=change):
                self.sql(change)
                self.assertEqual(self.get().status_code,403)
                self.sql(undo)
        self.sql('DELETE FROM org_plan_entitlements WHERE feature_id=500')
        self.assertEqual(self.get().status_code,403)

    def test_cross_branch_tenant_and_sale_are_unavailable(self):
        for doc in (3,4,5,999):
            self.assertEqual(self.get('/'+str(doc)).status_code,404)
        self.sql('UPDATE mst_suppliers SET tenant_id=8 WHERE supplier_id=2002')
        self.assertIsNone(self.get('/2').json['data']['document']['supplier_name'])

    def test_bounded_pagination_and_literal_search(self):
        page=self.get('?limit=1').json['data']
        self.assertEqual([r['document_id'] for r in page['documents']],[2])
        self.assertEqual(page['next_before_document_id'],2)
        last=self.get('?limit=1&before_document_id=2').json['data']
        self.assertEqual([r['document_id'] for r in last['documents']],[1])
        self.assertIsNone(last['next_before_document_id'])
        self.assertEqual(len(self.get('?search=Depot&status=posted&supplier_id=2002').json['data']['documents']),2)
        for query in ('search=%25','search=%27%20OR%201%3D1','status=draft','supplier_id=2003'):
            self.assertEqual(self.get('?'+query).json['data']['documents'],[])

    def test_invalid_queries_and_scope_overrides_are_rejected(self):
        for suffix in ('?limit=0','?limit=101','?limit=-1','?limit=1.5','?before_document_id=-1',
                       '?status=invalid','?supplier_id=0','?tenant_id=8','?limit=1&limit=2',
                       '?search='+('a'*81),'/2?branch_id=12'):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.get(suffix).status_code,400)

    def test_no_mutation_route_or_unauthenticated_read(self):
        self.assertEqual(self.client.get('/api/v1/purchases').status_code,401)
        self.assertEqual(self.client.post('/api/v1/purchases',json={}).status_code,405)
        self.assertEqual(self.client.post('/api/v1/purchases/2',json={}).status_code,405)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(text('SELECT count(*) FROM ops_sync_operations')).scalar(),0)
            self.assertEqual(db.execute(text('SELECT count(*) FROM inv_stock_movements')).scalar(),0)


if __name__ == '__main__':
    unittest.main()
