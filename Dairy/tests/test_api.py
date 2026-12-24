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
