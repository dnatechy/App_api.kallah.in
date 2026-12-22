"""Local synthetic Android contract. Never uses hosting credentials or data."""
import unittest
import test_platform_admin as fixture
from app.modules.v05.identity import metadata
from app.modules.platform_admin import crypto as c


class NativeTest(unittest.TestCase):
    def setUp(self):
        self.a = a = fixture.AdminSecurityTests()
        a.setUp()
        self.addCleanup(a.tearDown)
        a.app.config["V05_TEST"]=True
        metadata.create_all(a.engine)
        with a.engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE org_tenants ADD replica_head_seq INTEGER DEFAULT 0")
            db.exec_driver_sql("""CREATE TABLE ops_replica_log (
                tenant_id,branch_id,record_uid,installation_uid,local_seq,aggregate_kind,
                aggregate_uid,actor_uid,policy_revision,base_revision,result_revision,
                result_code,request_hash,change_seq,event_body,processed_ms,record_version,
                modified_at_ms,PRIMARY KEY(branch_id,record_uid),UNIQUE(branch_id,installation_uid,local_seq))""")
        a.mobile()

    def post(self,path,data,token=None,status=200):
        r=self.a.web.post("/api/v1/v05/"+path,json=data,base_url="https://api.kallah.in",
            headers={"Authorization":"Bearer "+(token or "")})
        self.assertEqual(r.status_code,status,r.get_json())
        return r.get_json().get("data")

    def approved(self,number="9876543210"):
        a=self.a
        install=c.uid()
        data=self.post("login/request",dict(installation=install,mobile=number))
        self.assertNotIn("code",data)
        rid=data["request_id"]
        path="/pos-secret-access/"
        pending=a.data(a.call(path+"pending",method="GET",phone=True))["items"]
        self.assertIn(rid,[e["request_id"] for e in pending])
        path+=rid+"/"
        proof=a.signed(a.data(a.call(path+"challenge",{"decision":"confirm"},phone=True)))
        otp=a.data(a.call(path+"confirm",proof,phone=True))["code"]
        self.assertRegex(otp,r"^[0-9]{4}$")
        return dict(code=otp,proof=data["proof"],request_id=rid,installation=install)

    def test_binding_lock_and_expiry(self):
        body=self.approved()
        self.post("login/verify",dict(body,installation=c.uid()),status=403)
        self.post("login/verify",dict(body,proof="bad"),status=403)
        bad=dict(body,code=str((int(body["code"])+1)%10000).zfill(4))
        for i in range(3):
            self.post("login/verify",bad,status=401)
            self.a.now.return_value+=12
        self.post("login/verify",body,status=409)
        expired=self.approved("9876543211")
        self.a.now.return_value+=301
        self.post("login/verify",expired,status=409)

    def test_signup_peer_sync_and_revoke(self):
        body=self.approved()
        a=self.post("login/verify",body)["token"]
        self.post("login/verify",body,status=409)
        self.assertTrue(self.post("business",{},a)["new"])
        profile=self.post("business",dict(type="restaurant",shop="Test Kitchen"),a)
        self.assertEqual(profile["type"],"restaurant")
        self.a.now.return_value+=65
        b=self.post("login/verify",self.approved())["token"]
        self.assertEqual(self.post("business",{},b)["branch"],profile["branch"])
        sale=dict(kind="sale",id=c.uid(),name="Bill",amount=2000,time=123,
                  lines=[dict(name="Tea",id=c.uid(),qty=2,price=1000)])
        body=dict(cursor=0,items=[dict(seq=1,event=sale)])
        for _ in range(2):
            result=self.post("sync",body,a)
            self.assertEqual(result["cursor"],1)
            self.assertEqual(result["ack"],[sale["id"]])
        self.assertEqual(self.post("sync",dict(cursor=0,items=[]),b)["events"],[sale])
        self.post("sync",body,b,409)
        order=dict(sale,id=c.uid(),kind="kot")
        settle=dict(order,id=c.uid(),ref=order["id"],kind="settle")
        def upload(token,seq,*events):
            return self.post("sync",dict(cursor=1,items=[
                dict(seq=seq+i,event=event) for i,event in enumerate(events)]),token)
        self.assertEqual(upload(a,2,order,settle)["review"],[])
        loser=dict(settle,id=c.uid())
        next_bill=dict(sale,id=c.uid())
        peer=upload(b,1,loser,next_bill)
        self.assertEqual(peer["review"],[loser["id"]])
        self.assertEqual(peer["ack"],[next_bill["id"]])
        self.assertEqual(peer["events"],[order,settle,next_bill])
        refund=dict(sale,id=c.uid(),kind="return",ref=settle["id"])
        self.assertEqual(upload(b,3,refund)["ack"],[refund["id"]])
        duplicate=dict(refund,id=c.uid())
        self.assertEqual(upload(a,4,duplicate)["review"],[duplicate["id"]])
        other=self.post("login/verify",self.approved("9876543212"))["token"]
        self.post("business",dict(type="pharmacy",shop="QA Pharmacy"),other)
        self.assertEqual(self.post("sync",dict(cursor=0,items=[]),other)["events"],[])
        self.post("devices",dict(remove=int(profile["device"])),b)
        self.post("sync",body,a,401)

    def test_owner_invite_and_role_bound_sync(self):
        owner = self.post("login/verify", self.approved())["token"]
        self.post("business", dict(type="retail", shop="Counter QA"), owner)
        mobile = "9876543211"
        body = self.approved(mobile)
        invite = dict(request_id=body["request_id"], mobile=mobile, role="employee")
        self.post("team", dict(invite, role="owner"), owner, 400)
        self.post("team", invite, owner)
        token = self.post("login/verify", body)["token"]
        self.post("business", dict(role="owner"), token, 400)
        offer = self.post("business", dict(protocol=3), token)
        result = self.post("business", dict(join=offer["invite"], protocol=3), token)
        self.assertEqual(result["role"], "employee")
        self.post("devices", {}, token, 403)
        self.post("team", {}, token, 403)
        private = dict(id=c.uid(),kind="expense",name="Office",time=1,amount=100)
        page = dict(cursor=0, items=[dict(seq=1,event=private)])
        self.post("sync", page, owner)
        staff = dict(page, protocol=3, role="employee")
        self.post("sync", staff, token, 403)
        visible = self.post("sync",dict(staff, items=[]),token)
        self.assertEqual((visible["cursor"],visible["events"]), (1,[]))
        self.post("team", dict(disable=int(result["user"])), owner)
        self.post("sync", dict(staff, items=[]), token, 401)

    def test_invoice_math(self):
        token = self.post("login/verify",self.approved())["token"]
        self.post("business",dict(type="retail",shop="Pricing"),token)
        bill = dict(id=c.uid(), name="Sale", kind="sale", time=1, discount=100,
                    taxBps=1800, amount=1062, paid=500,
                    lines=[dict(id=c.uid(), name="Test", price=500, qty=2)])
        def page(**changes):
            return dict(items=[dict(seq=1,event=dict(bill,**changes))],cursor=0)
        self.post("sync",page(paid=1063),token,400)
        self.post("sync",page(amount=1000),token,400)
        self.assertEqual(self.post("sync",page(),token)["ack"],[bill["id"]])

    def test_party_identity_and_conflicting_receipts(self):
        token = self.post("login/verify", self.approved())["token"]
        self.post("business", dict(type="retail", shop="Directory"), token)
        def upload(seq, *events, status=200):
            items = [dict(seq=seq+i, event=event) for i, event in enumerate(events)]
            return self.post("sync", dict(cursor=0, items=items), token, status)
        customer = dict(id=c.uid(), name="Same name", kind="customer", time=1, amount=0)
        second = dict(customer, id=c.uid())
        bill = dict(id=c.uid(), name="Same name", partyId=customer["id"], kind="sale",
                    time=2, amount=500, paid=100, lines=[dict(id=c.uid(), name="Tea", price=500, qty=1)])
        upload(1, dict(bill, partyId=c.uid()), status=400)
        self.assertEqual(upload(1, customer, second, bill)["cursor"], 3)
        payment = dict(id=c.uid(), kind="payment", name="Receipt", invoice=bill["id"],
                       before=400, amount=250, time=3, supplier=False)
        self.assertEqual(upload(4, payment)["ack"], [payment["id"]])
        stale = dict(payment, id=c.uid())
        self.assertEqual(upload(5, stale)["review"], [stale["id"]])
        refund = dict(bill, id=c.uid(), ref=bill["id"], kind="return", paid=500)
        upload(6, dict(refund, partyId=second["id"]), status=400)
        self.assertEqual(upload(6, refund)["ack"], [refund["id"]])
        activity = dict(id=c.uid(), name="Service", kind="feedback", amount=0,
                        time=4, linked=customer["id"], stars=5)
        upload(7, dict(activity, linked=bill["id"]), status=400)
        upload(7, dict(activity, stars=0), status=400)
        self.assertEqual(upload(7, activity)["ack"], [activity["id"]])

    def test_sms_binding_delivery_once_and_no_downgrade(self):
        from unittest.mock import patch
        import os
        mobile = "9876543219"
        body = dict(protocol=4,mobile=mobile,installation=c.uid())
        with patch.dict(os.environ, {"KALLAH_V05_SMS":"sns","KALLAH_V05_SMS_TEST_MOBILES":mobile}), \
                patch("app.modules.v05.sms.deliver") as send:
            self.post("login/request",dict(body,mobile="9876543217"),status=403)
            result=self.post("login/request",body)
            self.assertNotIn("code",result)
            self.assertEqual(result["delivery"],"sms")
            self.post("login/request",body,status=429)
            send.assert_called_once()
            phone,code=send.call_args.args
            self.assertEqual(phone,mobile)
            self.assertRegex(code,"^[0-9]{6}$")
            check=dict(request_id=result["request_id"],proof=result["proof"],
                       installation=body["installation"],code=code)
            self.post("login/verify",dict(check,installation=c.uid()),status=403)
            self.assertIn("token",self.post("login/verify",check))
            self.post("login/verify",check,status=409)

    def test_weighed_invoice_and_split_payment(self):
        token=self.post("login/verify",self.approved())["token"]
        self.post("business",dict(type="vegetable_market",shop="Produce"),token)
        item=dict(id=c.uid(),time=1,name="Tomato",kind="product",amount=4550,stock=10000,scale=1000)
        line=dict(id=item["id"],name="Tomato",price=4550,qty=250,scale=1000)
        sale=dict(id=c.uid(),time=2,name="Bill",kind="sale",lines=[line],amount=1138,paid=1138,
                  mode="Split",tender={"Cash":1000,"UPI":138})
        def body(e):
            return dict(protocol=4,cursor=0,items=[dict(seq=1,event=item),dict(seq=2,event=e)])
        self.post("sync",body(dict(sale,tender={"Cash":1000,"UPI":139})),token,400)
        self.post("sync",body(dict(sale,lines=[dict(line,scale=100)])),token,400)
        self.assertEqual(self.post("sync",body(sale),token)["cursor"],2)
        self.post("sync",dict(protocol=3,cursor=0,items=[]),token,409)

    def test_two_devices_order_receipt_and_loyalty_conflicts(self):
        a=self.post("login/verify",self.approved())["token"]
        self.post("business",dict(shop="Retail",type="retail"),a)
        self.a.now.return_value+=65
        b=self.post("login/verify",self.approved())["token"]
        self.post("business",{},b)
        order=dict(kind="po",name="Supplier",amount=900,id=c.uid(),time=1,
                   lines=[dict(id=c.uid(),qty=2,price=450,name="Notebook")])
        customer=dict(kind="customer",name="QA",id=c.uid(),amount=0,time=1)
        def send(token,seq,*events,status=200):
            return self.post("sync",dict(protocol=4,cursor=0,items=[
                dict(seq=seq+i,event=e) for i,e in enumerate(events)]),token,status)
        send(a,1,order,customer)
        receipt=dict(order,id=c.uid(),kind="purchase",paid=0,mode="Credit",ref=order["id"])
        points=dict(kind="loyalty",id=c.uid(),time=2,amount=0,name="Reward",
                    linked=customer["id"],before=0,points=5)
        send(a,3,dict(points,points=-1),status=400)
        send(a,3,dict(receipt,name="Wrong supplier"),status=400)
        self.assertEqual(send(a,3,receipt,points)["cursor"],4)
        stale=[dict(e,id=c.uid()) for e in (receipt,points)]
        result=send(b,1,*stale)
        self.assertEqual(result["review"],[e["id"] for e in stale])
        self.assertEqual(result["cursor"],4)
        self.assertEqual(send(b,3,dict(points,id=c.uid(),before=5,points=-5))["cursor"],5)

    def test_sms_provider_failure_leaves_no_usable_request(self):
        import os
        from unittest.mock import patch
        from app.core.errors import ApiError
        mobile="9876543222"
        with patch.dict(os.environ,{"KALLAH_V05_SMS":"sns","KALLAH_V05_SMS_TEST_MOBILES":mobile}), \
                patch("app.modules.v05.sms.deliver",side_effect=ApiError(503,"SMS_DELIVERY","Unavailable")):
            self.post("login/request",dict(protocol=4,mobile=mobile,installation=c.uid()),status=503)
        with self.a.engine.begin() as db:
            self.assertEqual(db.exec_driver_sql("SELECT COUNT(*) FROM org_v05_access WHERE code_hash IS NOT NULL").scalar(),0)
