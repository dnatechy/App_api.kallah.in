"""Set DAIRY_FRESH_TEST=1 ONLY on an isolated disposable 10.11 instance."""

import base64
import json
import os
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from Dairy import create_app, hosted_app
from werkzeug.middleware.dispatcher import DispatcherMiddleware
from Dairy.provision import enrol, issue, link
from Dairy.store import BOOK, COM, CORE, MILK, SCOPE, now, one, transaction, uid
from flask import Flask

URL = "/dev/api/v1/Dairy"
TODAY = "2026-12-24"
dbtest = pytest.mark.skipif(
    os.getenv("DAIRY_FRESH_TEST") != "1", reason="disposable MariaDB required"
)


def test_mount(monkeypatch, tmp_path):
    host = Flask("existing")
    host.add_url_rule("/v05/ping", "ping", lambda: "original")
    monkeypatch.setenv("KALLAH_DEPLOY_ENV", "dev")
    monkeypatch.setenv("DAIRY_DEV_SECRET", "d" * 32)
    before = list(host.url_map.iter_rules())
    assert host.test_client().get("/api/v1/Dairy/health").status_code == 404
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("DAIRY_DEV_DB_USER", "DAIRY_DEV_DB_PASSWORD"):
        monkeypatch.setenv(name, "test")
    cfg = tmp_path / "private" / "kallah-dairy-dev" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps(dict(DAIRY_DEV_DB_USER="test",
                                   DAIRY_DEV_DB_PASSWORD="test",
                                   DAIRY_DEV_SECRET="d" * 32)))
    cfg.chmod(0o600)
    host.wsgi_app = DispatcherMiddleware(host.wsgi_app, {
        "/api/v1/Dairy": lambda e, s: hosted_app()(e, s)
    })
    hosted_app.cache_clear()
    assert list(host.url_map.iter_rules()) == before
    client = host.test_client()
    assert client.get("/v05/ping").text == "original"
    assert client.get("/api/v1/Dairy/health").json["environment"] == "dev"
    assert (
        client.get("/api/v1/Dairy/me", headers={"X-Kallah-Env": "prd"}).status_code == 403
    )
    hosted_app.cache_clear()
    cfg.chmod(0o644)
    assert client.get("/api/v1/Dairy/health").status_code == 503
    assert client.get("/v05/ping").text == "original"
    hosted_app.cache_clear()
    cfg.chmod(0o600)
    monkeypatch.setenv("KALLAH_DEPLOY_ENV", "prd")
    assert client.get("/api/v1/Dairy/health").status_code == 503
    assert client.get("/v05/ping").text == "original"
    hosted_app.cache_clear()


class Phone:
    def __init__(self):
        self.tenant, self.device, self.item, self.party = uid(), uid(), uid(), uid()
        key = ec.generate_private_key(ec.SECP256R1()).public_key()
        data = {
            "tenant_id": self.tenant,
            "member_id": uid(),
            "installation_id": self.device,
            "business_name": "பால் கடை",
            "public_key": base64.b64encode(
                key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
            ).decode(),
            "products": [
                {
                    "id": self.item,
                    "name": "Cow Milk",
                    "code": "COW_MILK",
                    "unit": "L",
                    "scale": 1000,
                    "sale": 6000,
                    "purchase": 4500,
                }
            ],
        }
        with transaction() as c:
            self.headers = {"Authorization": "Bearer " + issue(c, enrol(c, data))}
        self.app = create_app()
        self.app.testing = True
        self.scope = self.tenant, self.get("/me").json["branch_id"]

    def get(self, path, **query):
        return self.app.test_client().get(
            URL + path, headers=self.headers, query_string=query
        )

    def push(self, *ops):
        r = self.app.test_client().post(
            URL + "/sync/push",
            headers=self.headers,
            json={"device_id": self.device, "operations": list(ops)},
        )
        assert r.status_code == 200, r.text
        return r.json["results"]

    def customer(self):
        return op(
            "party",
            "create",
            self.party,
            display_name="ரவி",
            role="BOTH",
            route_order=1,
            product_id=self.item,
            am_plan_ml=500,
            effective_date=TODAY,
            opening_receivable_paise=100,
        )

    def bill(self, kind="SALE"):
        key = uid()
        return op(
            "ledger_document",
            "post",
            key,
            doc_type=kind,
            party_id=self.party,
            product_id=self.item,
            service_date=TODAY,
            session="AM",
            quantity_ml=1500.0,
            rate_paise_per_unit=6001,
            total_paise=9002,
            payment_mode="CREDIT",
            posting_key=f"{kind.lower()}:{self.tenant}:{key}",
        )


def op(entity, action, key, version=1, **data):
    return {
        "op_id": uid(),
        "entity_type": entity,
        "entity_id": key,
        "action": action,
        "base_version": version,
        "occurred_at": now().isoformat() + "Z",
        "payload": data,
    }


@dbtest
def test_ledger_replay_and_reversal():
    a = Phone()
    bill = a.bill()
    pay = op(
        "payment",
        "post",
        uid(),
        party_id=a.party,
        direction="RECEIPT_FROM_CUSTOMER",
        amount_paise=100,
        payment_mode="UPI",
        service_date=TODAY,
    )
    msg = op(
        "customer_request",
        "create",
        uid(),
        party_id=a.party,
        locale="ta-IN",
        message_text="நாளை வேண்டாம்",
    )
    stock = op(
        "stock_movement",
        "post",
        uid(),
        product_id=a.item,
        movement_type="WASTAGE",
        delta_ml=-100,
        reason="spill",
        service_date=TODAY,
    )
    stock["occurred_at"] = "2026-12-24T05:30:20.123456789Z"
    actions = [a.customer(), bill, pay, msg, stock, a.bill("PURCHASE")]
    res = a.push(*actions)
    assert [x["status"] for x in res] == ["applied"] * len(actions), res
    assert a.push(bill)[0]["status"] == "duplicate"
    bad = dict(bill, payload=dict(bill["payload"], total_paise=2))
    assert a.push(bad)[0]["error_code"] == "OP_ID_PAYLOAD_MISMATCH"
    assert a.push(dict(bad, op_id=uid()))[0]["error_code"] == "INVALID_TOTAL"
    assert a.push(dict(bill, op_id=uid()))[0]["status"] == "conflict"
    rev = op(
        "ledger_document",
        "reverse",
        bill["entity_id"],
        document_id=bill["entity_id"],
        reason="wrong",
    )
    assert a.push(rev)[0]["status"] == "applied"
    assert a.push(dict(rev, op_id=uid()))[0]["status"] == "conflict"
    report = a.get("/reports", from_date=TODAY, to_date=TODAY).json
    assert report["period_debit_minus_credit_paise"]["RECEIVABLE"] == 0
    assert sum(r["actual_ml"] for r in report["sessions"]) == 1500
    assert sum(r["recorded_expected_ml"] for r in report["sessions"]) == 500
    with transaction() as c:
        assert (
            one(
                c,
                f"SELECT SUM(quantity_delta) s FROM {COM}stock_movements WHERE {SCOPE}",
                a.scope,
            )["s"]
            == 1400
        )
        assert (
            one(
                c,
                f"SELECT SUM(IF(side='debit',amount_minor,-amount_minor)) s FROM {BOOK}book_journal_lines WHERE {SCOPE}",
                a.scope,
            )["s"]
            == 0
        )
        assert (
            one(
                c,
                f"SELECT COUNT(*) n FROM {MILK}customer_messages WHERE {SCOPE}",
                a.scope,
            )["n"]
            == 1
        )


@dbtest
def test_isolation_paging_revocation():
    a, b = Phone(), Phone()
    assert a.app.test_client().get(URL + "/me").status_code == 401
    assert (
        a.app.test_client()
        .post(
            URL + "/sync/push",
            headers=a.headers,
            json={"device_id": b.device, "operations": [a.customer()]},
        )
        .status_code
        == 403
    )
    assert a.push(a.customer(), a.bill())[1]["status"] == "applied"
    assert b.get("/sync/pull").json["changes"] == []
    assert b.push(a.bill())[0]["status"] == "retry"
    page = a.get("/sync/bootstrap", limit=1).json
    assert page["has_more"] and len(page["changes"]) == 1
    cursor = page["next_cursor"]
    assert b.get("/sync/pull", cursor=cursor).status_code == 410
    assert (
        a.get("/sync/pull", cursor=cursor).json["changes"][0]["entity_type"]
        == "ledger_document"
    )
    assert a.get("/sync/pull", cursor="bad").status_code == 410
    assert a.get("/portal/m/missing").status_code == 404
    with transaction() as c:
        c.execute(
            f"UPDATE {CORE}device_licences SET closed_at=UTC_TIMESTAMP(6) WHERE {SCOPE}",
            a.scope,
        )
    assert a.get("/me").status_code == 403


@dbtest
def test_concurrent_retry():
    a = Phone()
    a.push(a.customer())
    bill = a.bill()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: a.push(bill)[0]["status"], range(2)))
    assert sorted(results) == ["applied", "duplicate"]


@dbtest
def test_two_sided_trade():
    a, b = Phone(), Phone()
    trade = uid()
    proposal = op(
        "community_trade",
        "propose",
        trade,
        seller_tenant_id=a.tenant,
        buyer_tenant_id=b.tenant,
        quantity_ml=2000,
        rate_paise_per_litre=4000,
        service_date=TODAY,
        session="PM",
        product_id=a.item,
    )
    assert a.push(proposal)[0]["status"] == "rejected"
    with transaction() as c:
        link(c, a.device, b.device)
    assert a.get("/sync/pull").json["changes"][0]["data"]["tenant_id"] == b.tenant
    linked = a.get("/sync/pull").json["changes"][0]["entity_id"]
    edit = op("party", "update", linked, role="SUPPLIER", display_name="Linked partner", product_id=a.item)
    assert a.push(edit)[0]["status"] == "applied"
    # Local supplier-only sales stay disabled. Community acceptance remains two-sided.
    assert a.push(proposal)[0]["status"] == "applied"
    assert len(b.get("/trades/inbox").json["trades"]) == 1
    assert (
        b.get("/notifications").json["notifications"][0]["data"]["product_id"] == b.item
    )
    assert a.push(op("community_trade", "accept", trade))[0]["status"] == "rejected"
    assert (
        a.push(
            op(
                "community_trade",
                "update",
                trade,
                quantity_ml=3000,
                rate_paise_per_litre=4100,
            )
        )[0]["version"]
        == 2
    )
    assert b.push(op("community_trade", "accept", trade))[0]["status"] == "conflict"
    accept = op("community_trade", "accept", trade, 2)
    assert b.push(accept)[0]["status"] == "applied"
    assert b.push(accept)[0]["status"] == "duplicate"
    for phone, qty in ((a, -3000), (b, 3000)):
        assert (
            phone.get("/sync/pull").json["changes"][-1]["data"]["status"] == "accepted"
        )
        with transaction() as c:
            assert (
                one(
                    c,
                    f"SELECT SUM(quantity_delta) q FROM {COM}stock_movements WHERE {SCOPE}",
                    phone.scope,
                )["q"]
                == qty
            )
            assert (
                one(
                    c,
                    f"SELECT SUM(total_minor) a FROM {COM}documents WHERE {SCOPE}",
                    phone.scope,
                )["a"]
                == 12300
            )


@dbtest
def test_skip_correction_and_untrusted_amounts():
    a = Phone()
    skip = op(
        "ledger_document",
        "post",
        uid(),
        doc_type="SKIP",
        party_id=a.party,
        session="AM",
        service_date=TODAY,
        skip_reason="Holiday",
    )
    undo = op(
        "ledger_document",
        "reverse",
        skip["entity_id"],
        document_id=skip["entity_id"],
        reason="Returned",
    )
    assert [r["status"] for r in a.push(a.customer(), skip, undo, a.bill())] == [
        "applied"
    ] * 4
    bad = a.bill()
    for qty in (False, 1500.01, 0, -1000):
        bad["payload"]["quantity_ml"] = qty
        assert a.push(bad)[0]["status"] == "rejected"
    assert a.get("/sync/pull").json["has_more"] is False
    assert a.get("/reports", from_date="2020-01-01", to_date=TODAY).status_code == 422


@dbtest
def test_rollback_and_buyer_initiation():
    a, b = Phone(), Phone()
    with transaction() as c:
        link(c, a.device, b.device)
    key = uid()
    proposal = op(
        "community_trade",
        "propose",
        key,
        seller_tenant_id=a.tenant,
        buyer_tenant_id=b.tenant,
        quantity_ml=500,
        rate_paise_per_litre=5000,
        service_date=TODAY,
        session="PM",
        product_id=b.item,
    )
    assert b.push(proposal)[0]["status"] == "applied"
    with transaction() as c:
        c.execute(
            f"UPDATE {CORE}branch_catalog_items SET is_available=0 WHERE {SCOPE}",
            b.scope,
        )
    accept = op("community_trade", "accept", key)
    assert a.push(accept)[0]["status"] == "conflict"
    with transaction() as c:
        assert (
            one(c, f"SELECT COUNT(*) n FROM {COM}documents WHERE {SCOPE}", a.scope)["n"]
            == 0
        )
        assert (
            one(
                c, f"SELECT COUNT(*) n FROM {BOOK}book_journals WHERE {SCOPE}", a.scope
            )["n"]
            == 0
        )
        assert (
            one(c, f"SELECT COUNT(*) n FROM {MILK}milk_entries WHERE {SCOPE}", a.scope)[
                "n"
            ]
            == 0
        )
        assert (
            one(
                c, f"SELECT state FROM {MILK}trade_versions WHERE trade_uid=%s", (key,)
            )["state"]
            == "pending"
        )
    decline = op("community_trade", "decline", key, decline_reason="Wrong price")
    assert a.push(decline)[0]["status"] == "applied"
    assert b.get("/sync/pull").json["changes"][-1]["data"]["status"] == "declined"
    assert a.get("/trades/inbox").json["trades"] == []
    revise = op(
        "community_trade", "update", key, 2, quantity_ml=500, rate_paise_per_litre=4000
    )
    assert b.push(revise)[0]["version"] == 3
    assert b.push(op("community_trade", "withdraw", key, 3))[0]["status"] == "applied"
    assert a.get("/trades/inbox").json["trades"] == []


@dbtest
def test_two_party_phones_are_private_and_replay_safe():
    from Dairy.activation import unseal

    a = Phone()
    operation = a.customer()
    first, second = "+919800000001", "+919800000002"
    operation["payload"].update(phone_e164=first, secondary_phone_e164=second)
    assert a.push(operation)[0]["status"] == "applied"
    assert a.push(operation)[0]["status"] == "duplicate"
    with transaction() as c:
        r = one(c, f"SELECT contacts_ciphertext,primary_phone_lookup FROM {CORE}parties WHERE tenant_uid=%s AND party_uid=%s", (a.tenant, a.party))
        assert len(r["primary_phone_lookup"]) == 32
        assert first.encode() not in r["contacts_ciphertext"]
        assert json.loads(unseal(f"party:{a.tenant}:{a.party}", r["contacts_ciphertext"])) == {"primary": first, "secondary": second}
        event = one(c, f"SELECT event_payload FROM {CORE}change_events WHERE {SCOPE} AND entity_uid=%s", (*a.scope, a.party))
        assert first not in event["event_payload"] and second not in event["event_payload"]
    another = a.customer()
    another["entity_id"] = uid()
    another["payload"].update(phone_e164=first, secondary_phone_e164=first)
    assert a.push(another)[0]["error_code"] == "INVALID_PHONE"


@dbtest
def test_supplier_only_and_party_edits_do_not_repost_balances():
    a = Phone()
    original = a.customer()
    original["payload"].update(role="SUPPLIER", opening_receivable_paise=0,
                               opening_payable_paise=4000, sale_rate_paise=7200, purchase_rate_paise=5500)
    assert a.push(original)[0]["status"] == "applied"
    with transaction() as c:
        for table in ("delivery_plans", "milk_rate_cards"):
            assert not one(c, f"SELECT 1 FROM {MILK}{table} WHERE {SCOPE} AND party_uid=%s AND direction='sale'",
                           (*a.scope, a.party))
    assert a.push(a.bill("PURCHASE"))[0]["status"] == "applied"
    assert a.push(a.bill())[0]["error_code"] == "PARTY_ROLE_MISMATCH"
    body = dict(display_name="Revised", role="BOTH", product_id=a.item, effective_date=TODAY,
                phone_e164="+919123456789", address_text="Sample", route_name="West",
                aliases=["Ravi"], sale_rate_paise=7300, purchase_rate_paise=5700, am_plan_ml=500)
    update = op("party", "update", a.party, **body)
    assert a.push(update)[0]["version"] == 2
    assert a.push(update)[0]["status"] == "duplicate"
    assert a.push(dict(update, op_id=uid()))[0]["error_code"] == "STALE_VERSION"
    assert a.push(op("party", "update", a.party, version=2, opening_payable_paise=100,
                     **body))[0]["error_code"] == "OPENING_ALREADY_POSTED"
    assert a.push(a.bill())[0]["status"] == "applied"
    body.update(role="CUSTOMER", am_plan_ml=750)
    assert a.push(op("party", "update", a.party, version=2, **body))[0]["version"] == 3
    with transaction() as c:
        c.execute(f"SELECT expected_ml FROM {MILK}delivery_plans WHERE {SCOPE} AND party_uid=%s AND archived_at IS NULL",
                  (*a.scope, a.party))
        assert [r["expected_ml"] for r in c.fetchall()] == [750]
        row = one(c, f"SELECT * FROM {CORE}branch_parties WHERE {SCOPE} AND party_uid=%s", (*a.scope, a.party))
        assert row["is_customer"] and not row["is_supplier"]
        assert json.loads(row["terms_json"])["dairy_aliases"] == ["Ravi"]
    assert a.push(a.bill("PURCHASE"))[0]["error_code"] == "PARTY_ROLE_MISMATCH"


def owner_phone(device, mobile, slot=1):
    from Dairy.activation import lookup, seal
    from Dairy.store import insert
    member = device.get("/me").json["member_id"]
    with transaction() as c:
        c.execute(f"UPDATE {CORE}principals SET community_opt_in=1 WHERE principal_uid=%s", (member,))
        insert(c, CORE + "verified_phones", phone_uid=uid(), principal_uid=member, slot_no=slot,
               phone_lookup=lookup(mobile), phone_ciphertext=seal(f"phone:{member}:{slot}", mobile.encode()),
               verified_at=now())


def save_contact(device, mobile, role):
    key = uid()
    entry = op("party", "create", key, role=role, display_name="Manual contact", phone_e164="+91" + mobile)
    assert device.push(entry)[0]["status"] == "applied"
    return key


@dbtest
def test_three_existing_accounts_consent_and_post_only_once():
    a, b, c = Phone(), Phone(), Phone()
    nums = ("9000001101", "9000001102", "9000001103")
    for device, phone in zip((a, b, c), nums):
        owner_phone(device, phone)
    for sender, recipient, third, mine, theirs, qty in (
        (a, b, c, nums[0], nums[1], 1000), (b, c, a, nums[1], nums[2], 500),
        (c, a, b, nums[2], nums[0], 750)
    ):
        left = save_contact(sender, theirs, "CUSTOMER")
        right = save_contact(recipient, mine, "SUPPLIER")
        before = third.get("/sync/pull").json["changes"]
        ask = op("partner_request", "request", left)
        assert sender.push(ask)[0]["status"] == "applied"
        assert sender.push(ask)[0]["status"] == "duplicate"
        event = recipient.get("/notifications").json["notifications"][0]
        assert event["entity_id"] == right and event["data"]["state"] == "incoming"
        assert mine not in str(event) and theirs not in str(event)
        assert sender.push(op("partner_request", "accept", left, request_id=ask["op_id"]))[0]["status"] == "rejected"
        trade = uid()
        proposal = op("community_trade", "propose", trade, seller_tenant_id=sender.tenant,
                      buyer_tenant_id=recipient.tenant, product_id=sender.item, quantity_ml=qty,
                      rate_paise_per_litre=7200, service_date=TODAY, session="AM")
        assert sender.push(proposal)[0]["status"] == "rejected"
        accept = op("partner_request", "accept", right, request_id=ask["op_id"])
        assert recipient.push(accept)[0]["status"] == "applied"
        assert recipient.push(accept)[0]["status"] == "duplicate"
        for device, key, peer in ((sender, left, recipient), (recipient, right, sender)):
            event = device.get("/sync/pull").json["changes"][-1]
            assert event["entity_type"] == "partner_link" and event["entity_id"] == key
            assert event["data"]["tenant_id"] == peer.tenant
        assert sender.push(proposal)[0]["status"] == "applied"
        assert recipient.get("/trades/inbox").json["trades"][0]["trade_uid"] == trade
        assert third.get("/trades/inbox").json["trades"] == []
        assert third.push(op("community_trade", "accept", trade))[0]["status"] != "applied"
        decision = op("community_trade", "accept", trade)
        assert recipient.push(decision)[0]["status"] == "applied"
        assert recipient.push(decision)[0]["status"] == "duplicate"
        for device, key in ((sender, left), (recipient, right)):
            data = device.get("/sync/pull").json["changes"][-1]["data"]
            assert data["party_id"] == key and data["total_paise"] == qty * 7200 // 1000
            with transaction() as cur:
                assert one(cur, f"SELECT COUNT(*) n FROM {COM}documents WHERE {SCOPE} AND party_uid=%s",
                           (*device.scope, key))["n"] == 1
        assert third.get("/sync/pull").json["changes"] == before
    for device, expected in ((a, -250), (b, 500), (c, -250)):
        with transaction() as cur:
            assert one(cur, f"SELECT COUNT(*) n FROM {CORE}branch_parties WHERE {SCOPE}",
                       device.scope)["n"] == 2
            assert one(cur, f"SELECT SUM(quantity_delta) q FROM {COM}stock_movements WHERE {SCOPE}",
                       device.scope)["q"] == expected


@dbtest
def test_partner_consent_requires_current_unique_pair_and_live_request():
    a, b = Phone(), Phone()
    owner_phone(a, "9000001201")
    owner_phone(b, "9000001202")
    owner_phone(b, "9000001203", 2)
    left = save_contact(a, "9000001203", "BOTH")
    def ask():
        return op("partner_request", "request", left)
    original = ask()
    assert a.push(original)[0]["status"] == "applied"
    assert a.push(op("partner_request", "withdraw", left, request_id=original["op_id"]))[0]["status"] == "applied"
    right = save_contact(b, "9000001201", "CUSTOMER")
    first = ask()
    assert a.push(first)[0]["status"] == "applied"
    assert b.push(op("partner_request", "decline", right, request_id=first["op_id"]))[0]["status"] == "applied"
    second = ask()
    assert a.push(second)[0]["status"] == "applied"
    assert b.push(op("partner_request", "accept", right, request_id=first["op_id"]))[0]["error_code"] == "STALE_LINK"
    assert a.push(op("partner_request", "withdraw", left, request_id=second["op_id"]))[0]["status"] == "applied"
    third = ask()
    assert a.push(third)[0]["status"] == "applied"
    edit = op("party", "update", right, role="CUSTOMER", display_name="Edited", phone_e164="+919000001299")
    assert b.push(edit)[0]["status"] == "applied"
    assert b.push(op("partner_request", "accept", right, 2, request_id=third["op_id"]))[0]["status"] == "rejected"
    assert a.push(op("partner_request", "withdraw", left, request_id=third["op_id"]))[0]["status"] == "applied"
    save_contact(b, "9000001201", "BOTH")
    save_contact(b, "9000001201", "CUSTOMER")
    assert a.push(ask())[0]["error_code"] == "CHECK_BOTH_CONTACTS"


@dbtest
def test_discovery_scope_privacy_and_shared_limit():
    a, b = Phone(), Phone()
    owner_phone(a, "9000001301")
    owner_phone(b, "9000001302")
    owner_phone(b, "9000001303", 2)

    def check(phone, signed=True):
        return create_app().test_client().post(URL + "/members/resolve",
            headers=a.headers if signed else {}, json={"phone_e164": phone})

    assert check("+919000001302", False).status_code == 401
    assert check("invalid").status_code == 422
    for i, matched in [(1, False), (2, True), (3, True), (4, False)]:
        assert check("+91900000130" + str(i)).json == {"matched": matched}
    with transaction() as cur:
        cur.execute(f"UPDATE {CORE}principals SET community_opt_in=0 WHERE principal_uid=%s",
                    (b.get("/me").json["member_id"],))
    for _ in range(20):
        assert check("+919000001302").json == {"matched": False}
    assert check("+919000001302").status_code == 429


@dbtest
def test_one_sided_inbox_approval_replay_isolation_and_trade():
    a, b, outsider = Phone(), Phone(), Phone()
    owner_phone(a, "9000001401")
    owner_phone(b, "9000001402")
    left = save_contact(a, "9000001402", "SUPPLIER")

    def count():
        with transaction() as cur:
            return one(cur, f"SELECT COUNT(*) n FROM {CORE}branch_parties WHERE {SCOPE}", b.scope)["n"]

    def invite():
        ask = op("partner_request", "request", left)
        assert a.push(ask)[0]["status"] == "applied"
        assert a.push(ask)[0]["status"] == "duplicate"
        event = b.get("/sync/pull").json["changes"][-1]
        assert event["data"]["sender_phone"] == "+919000001401"
        assert "sealed_sender" not in event["data"]
        assert event["data"]["request_id"] == ask["op_id"]
        assert count() == 0
        return event["entity_id"], ask["op_id"]

    right, rid = invite()
    stale = op("partner_request", "accept", right, request_id=rid)
    assert b.push(op("partner_request", "decline", right, request_id=rid))[0]["status"] == "applied"
    assert count() == 0
    right, rid = invite()
    assert b.push(stale)[0]["status"] == "rejected"
    assert a.push(op("partner_request", "withdraw", left, request_id=rid))[0]["status"] == "applied"
    right, rid = invite()
    accept = op("partner_request", "accept", right, request_id=rid)
    assert outsider.get("/sync/pull").json["changes"] == []
    assert outsider.push(accept)[0]["status"] == "rejected"
    assert b.push(accept)[0]["status"] == "applied"
    assert b.push(accept)[0]["status"] == "duplicate"
    assert count() == 1
    with transaction() as cur:
        assert one(cur, f"SELECT COUNT(*) n FROM {COM}documents WHERE {SCOPE}", b.scope)["n"] == 0
        assert one(cur, f"SELECT COUNT(*) n FROM {CORE}change_events WHERE {SCOPE} AND event_payload LIKE %s",
                   (*b.scope, "%9000001401%"))["n"] == 0
    trade = uid()
    proposal = op("community_trade", "propose", trade, seller_tenant_id=b.tenant,
                  buyer_tenant_id=a.tenant, product_id=a.item, quantity_ml=500,
                  rate_paise_per_litre=7050, service_date=TODAY, session="PM")
    assert a.push(proposal)[0]["status"] == "applied"
    assert b.push(op("community_trade", "accept", trade))[0]["status"] == "applied"
    assert b.get("/sync/pull").json["changes"][-1]["data"]["party_id"] == right
    assert outsider.get("/sync/pull").json["changes"] == []


@dbtest
def test_contact_saved_while_pending_cannot_duplicate():
    a, b = Phone(), Phone()
    owner_phone(a, "9000001501")
    owner_phone(b, "9000001502")
    left = save_contact(a, "9000001502", "BOTH")
    request = op("partner_request", "request", left)
    assert a.push(request)[0]["status"] == "applied"
    pending = b.get("/sync/pull").json["changes"][-1]["entity_id"]
    right = save_contact(b, "9000001501", "CUSTOMER")
    assert b.push(op("partner_request", "request", right))[0]["status"] == "rejected"
    for action in ("accept", "decline"):
        result = b.push(op("partner_request", action, pending, request_id=request["op_id"]))[0]
        if action == "accept":
            assert result["error_code"] == "CONTACT_ADDED_RETRY"
        else:
            assert result["status"] == "applied"
    assert b.push(op("partner_request", "request", right))[0]["status"] == "applied"


@dbtest
def test_concurrent_requests_leave_only_one_invite():
    a, b = Phone(), Phone()
    owner_phone(a, "9000001601")
    owner_phone(b, "9000001602")
    key = save_contact(a, "9000001602", "BOTH")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: a.push(op("partner_request", "request", key))[0], range(2)))
    assert sorted(r["status"] for r in results) == ["applied", "rejected"]
    events = b.get("/notifications").json["notifications"]
    assert len(events) == 1
    assert "sender_phone" not in events[0]["data"]
    assert "sealed_sender" not in events[0]["data"]


@dbtest
def test_opted_profile_fetch_and_unpublish():
    a, b = Phone(), Phone()
    owner_phone(a, "9000008601")
    owner_phone(b, "9000008602")
    client = b.app.test_client()

    def lookup():
        return client.post(URL + "/members/resolve", headers=a.headers,
                           json=dict(phone_e164="+919000008602", profile=True)).json

    assert lookup() == {"matched": True}
    shop = client.post(URL + "/storefront/read", headers=b.headers, json={}).json
    assert lookup() == dict(matched=True, business_name="பால் கடை", area="")
    for published, share in [(True, True), (True, False), (False, True)]:
        shop.update(published=published, share_owner_name=share, name="Ravi Dairy", area="Trichy")
        response = client.post(URL + "/storefront/save", headers=b.headers, json=shop)
        assert response.status_code == 200, response.text
        shop = response.json
        expected = {"matched": True}
        if published:
            expected.update(business_name="Ravi Dairy", area="Trichy")
            if share:
                expected["owner_name"] = "பால் கடை"
        assert lookup() == expected


@dbtest
@pytest.mark.parametrize("unit,scale,qty,total,walk", [
    ("pack", 1, 2, 3000, False), ("kg", 1000, 250, 375, False),
    ("L", 1000, 500, 750, True), ("cup", 1, 1, 1500, True)])
def test_dairy_counter_and_catalog(unit, scale, qty, total, walk):
    a = Phone()
    if not walk:
        assert a.push(a.customer())[0]["status"] == "applied"
    item = uid()
    definition = dict(unit=unit, scale=scale, name="Dairy item", sale=1500, purchase=1000)
    bill = a.bill()
    key, p = bill["entity_id"], bill["payload"]
    p.update(product_id=item, catalog=definition, quantity_ml=qty,
             rate_paise_per_unit=1500, total_paise=total)
    if walk:
        del p["party_id"]
        p["walk_in"] = True
        assert a.push(bill)[0]["error_code"] == "INVALID_WALK_IN"
        p["payment_mode"] = "UPI"
    else:
        assert a.push(op("dairy_product", "create", item, **definition))[0]["status"] == "applied"
    res = a.push(bill)[0]
    assert res["status"] == "applied", res
    assert a.push(bill)[0]["status"] == "duplicate"
    with transaction() as c:
        row = one(c, f"SELECT party_uid,total_minor FROM {COM}documents WHERE tenant_uid=%s AND document_uid=%s",
                  (a.tenant, key))
        assert row == dict(party_uid=None if walk else a.party, total_minor=total)
        assert not one(c, f"SELECT 1 FROM {MILK}milk_entries WHERE tenant_uid=%s AND entry_uid=%s", (a.tenant, key))
    undo = op("ledger_document", "reverse", key, document_id=key, reason="test")
    assert a.push(undo)[0]["status"] == "applied"
    assert a.push(dict(undo, op_id=uid()))[0]["error_code"] == "ALREADY_FINAL"
    with transaction() as c:
        row = one(c, f"""SELECT COUNT(*) n,SUM(quantity_delta) balance FROM {COM}stock_movements
                  WHERE tenant_uid=%s AND item_uid=%s AND unit_code=%s AND quantity_scale=%s""",
                  (a.tenant, item, unit, scale))
        assert row["n"] == 2 and row["balance"] == 0


@dbtest
def test_scale_spoof_and_nonmilk_plan_rollback():
    a = Phone()
    assert a.push(a.customer())[0]["status"] == "applied"
    bad = a.bill()
    bad["payload"]["catalog"] = dict(name="Milk", unit="pack", scale=1)
    assert a.push(bad)[0]["error_code"] == "UNIT_MISMATCH"
    item = uid()
    sku = dict(unit="pack", scale=1, name="Paneer", sale=1200, purchase=800)
    assert a.push(op("dairy_product", "create", item, **sku))[0]["status"] == "applied"
    bad = a.customer()
    bad["entity_id"] = uid()
    bad["payload"].update(product_id=item)
    assert a.push(bad)[0]["error_code"] == "UNKNOWN_MILK_PRODUCT"
    stock = op("stock_movement", "post", uid(), product_id=item, delta_ml=3,
               movement_type="ADJUSTMENT", service_date=TODAY, reason="three packets")
    buy = a.bill("PURCHASE")
    buy["payload"].update(product_id=item, quantity_ml=2, total_paise=1600, rate_paise_per_unit=800)
    assert [r["status"] for r in a.push(stock, buy)] == ["applied", "applied"]
    with transaction() as c:
        assert one(c, f"SELECT SUM(quantity_delta) n FROM {COM}stock_movements WHERE tenant_uid=%s AND item_uid=%s",
                   (a.tenant, item))["n"] == 5


@dbtest
def test_product_price_archive_restore_and_scope():
    a, other = Phone(), Phone()
    key = uid()
    old = dict(unit="kg", scale=1000, name="Ghee", sale=60000, purchase=40000, available=True)
    assert a.push(op("dairy_product", "create", key, **old))[0]["status"] == "applied"
    new = dict(old, name="Fresh ghee", sale=66000, purchase=45000)
    change = op("dairy_product", "update", key, previous=old, **new)
    assert other.push(change)[0]["error_code"] == "UNKNOWN_PRODUCT"
    assert a.push(change)[0]["status"] == "applied"
    assert a.push(change)[0]["status"] == "duplicate"
    assert a.push(dict(change, op_id=uid()))[0]["error_code"] == "CATALOG_CHANGED"
    hidden = dict(new, available=False)
    assert a.push(op("dairy_product", "update", key, previous=new, **hidden))[0]["status"] == "applied"
    with transaction() as c:
        assert one(c, f"""SELECT is_available, sale_price_minor, base_name FROM {CORE}catalog_items
            JOIN {CORE}branch_catalog_items USING(tenant_uid,item_uid) WHERE {SCOPE} AND item_uid=%s""",
            (*a.scope, key)) == dict(is_available=0, sale_price_minor=66000, base_name="Fresh ghee")
    assert a.push(op("dairy_product", "update", key, previous=hidden, **new))[0]["status"] == "applied"
    milk = dict(unit="L", scale=1000, name="Cow Milk", sale=6000, purchase=4500, available=True)
    assert a.push(op("dairy_product", "update", a.item, previous=milk, **dict(milk, available=False)))[0]["error_code"] == "LAST_MILK"


@dbtest
def test_inbox_acknowledge_and_resolve():
    a, key = Phone(), uid()
    assert a.push(a.customer())[0]["status"] == "applied"
    create = op("customer_request", "create", key, party_id=a.party, locale="ta-IN", message_text="மாலை பால்")
    ack = op("customer_request", "update", key, status="acknowledged")
    done = op("customer_request", "update", key, status="resolved")
    assert [r["version"] for r in a.push(create, ack, done)] == [1, 2, 3]
    assert a.push(dict(ack, op_id=uid()))[0]["status"] == "conflict"
    assert a.push(done)[0]["status"] == "duplicate"
