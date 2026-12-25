import base64
import json
import os
import secrets
from datetime import timedelta
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from Dairy import activation, backup, create_app
from Dairy.store import CORE, Problem, now, one, transaction, uid

pytestmark = pytest.mark.skipif(
    os.getenv("DAIRY_FRESH_TEST") != "1", reason="disposable DB only"
)


@pytest.fixture
def flow(monkeypatch):
    codes = {}

    def admin(b, verify=False):
        if not verify:
            rid = uid()
            codes[rid] = b["installation"]
            return dict(request_id=rid, proof=uid())
        if b["code"] != "1234" or codes.pop(b["request_id"], None) != b["installation"]:
            raise Problem("INVALID_CODE", 401)
        return True

    monkeypatch.setattr(activation, "admin_login", admin)
    client = create_app("").test_client()
    inst = uid()

    def post(path, data, status=200, token=""):
        res = client.post(
            "/" + path, json=data, headers={"Authorization": "Bearer " + token}
        )
        assert res.status_code == status, (
            res.status_code,
            res.json and res.json.get("error_code"),
        )
        return res.json

    def login(phone, other=""):
        challenge = post(
            "auth/otp/request",
            dict(
                mobile=phone,
                installation_id=inst,
                purpose="secondary" if other else "owner",
                owner_ticket=other,
            ),
        )["challenge"]
        form = dict(challenge=challenge, code="1234", installation_id=inst)
        post("auth/otp/verify", dict(form, code="0000"), 401)
        verified = post("auth/otp/verify", form)
        post("auth/otp/verify", form, 401)
        return verified["ticket"]

    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    encode = lambda k: base64.b64encode(k).decode()
    b = dict(
        owner="Owner",
        business="Test Dairy",
        location="Trichy",
        installation_id=inst,
        language="en-IN",
        mother="ta-IN",
        database_key=encode(secrets.token_bytes(32)),
        public_key=encode(
            key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        ),
        products=[
            dict(
                id=uid(),
                code="COW_MILK",
                name="Cow Milk",
                scale=1000,
                unit="L",
                sale=6000,
                purchase=4500,
            )
        ],
    )
    return client, post, login, b


def test_gate(flow):
    client, post, login, b = flow
    post("auth/otp/request", dict(mobile="12345", installation_id=uid()), 422)
    b["ticket"] = login("9888811111")
    b["additional"] = "9777711111"
    post("devices/activate", b, 401)
    b["additional_ticket"] = login(b["additional"], b["ticket"])
    first = post("devices/activate", b)
    assert 259195000 < first["expires_ms"] - first["server_ms"] <= 259200000
    again = post("devices/activate", b)
    assert again["expires_ms"] == first["expires_ms"]
    post("auth/refresh", first, 401)
    post("auth/refresh", dict(again, installation_id=uid()), 403)
    active = post("auth/refresh", again)
    assert active["tenant_id"] == first["tenant_id"] and "database_key" not in active
    with transaction() as c:
        lic = one(
            c,
            f"SELECT * FROM {CORE}device_licences WHERE licence_uid=%s",
            (first["licence_id"],),
        )
        assert b["database_key"] not in lic["settings_json"]
        assert activation.unseal(
            "db:" + first["tenant_id"], json.loads(lic["settings_json"])["key"]
        ) == base64.b64decode(b["database_key"])
        assert (
            one(
                c,
                f"SELECT COUNT(*) n FROM {CORE}verified_phones WHERE principal_uid=%s",
                (first["member_id"],),
            )["n"]
            == 2
        )
        c.execute(
            f"UPDATE {CORE}device_licences SET starts_at=%s,expires_at=%s WHERE licence_uid=%s",
            (now() - timedelta(days=4), now() - timedelta(days=1), first["licence_id"]),
        )
    post("auth/refresh", again, 402)
    post("devices/activate", b, 402)
    assert (
        client.get(
            "/me", headers={"Authorization": "Bearer " + active["access_token"]}
        ).status_code
        == 403
    )


def test_cloud(flow, monkeypatch):
    client, post, login, b = flow
    active = post("devices/activate", dict(b, ticket=login("9888822222")))
    r2 = Mock()
    r2.generate_presigned_url.return_value = "https://example.invalid/upload"
    monkeypatch.setattr(backup, "client", lambda: r2)
    token = active["access_token"]
    req = dict(bytes=8192, md5=base64.b64encode(bytes(16)).decode())
    assert active["recovery_request"] == ""
    post("backup/upload", req, 409, token)
    r2.generate_presigned_url.assert_not_called()
    rid = uid()

    def pending(until):
        with transaction() as c:
            c.execute(
                f"UPDATE {CORE}device_licences SET checkpoints_json=%s WHERE licence_uid=%s",
                (
                    json.dumps({"recovery_request": {"id": rid, "until": until}}),
                    active["licence_id"],
                ),
            )

    pending(1)
    post("backup/upload", dict(req, request_id=rid), 409, token)
    pending(int(backup.time.time()) + 86400)
    post("backup/upload", dict(req, request_id=uid()), 409, token)
    assert post("auth/refresh", active)["recovery_request"] == rid
    req["request_id"] = rid
    p = post("backup/upload", req, token=token)
    r2.head_object.return_value = dict(ContentLength=123, ETag="0" * 32)
    post("backup/complete", p, 409, token)
    r2.head_object.return_value["ContentLength"] = 8192
    assert post("backup/complete", p, token=token)["saved"]
    post("backup/complete", p, 409, token)
    post("backup/upload", req, 409, token)
    assert post("auth/refresh", active)["recovery_request"] == ""
    assert r2.generate_presigned_url.call_args.kwargs["Params"]["Key"].startswith(
        "dairy/private/" + active["tenant_id"] + "/"
    )


def test_page(flow):
    import re

    client, post, login, b = flow
    mobile = "9777788888"
    active = post("devices/activate", dict(b, ticket=login(mobile)))
    token = active["access_token"]
    slug = active["storefront_slug"]
    assert (
        re.fullmatch("[a-z0-9]{16}", slug) and not slug.isdigit() and not slug.isalpha()
    )
    assert post("auth/refresh", active)["storefront_slug"] == slug
    path = "/m/" + slug
    assert client.get(path).location == "https://book.kallah.in" + path
    assert client.get("/portal" + path).json["name"] == "Test Dairy"
    assert mobile not in client.get(path).text and "Trichy" not in client.get(path).text
    page = post("storefront/read", {}, token=token)
    assert page["published"] and not page["can_customize"]
    assert page["public_url"] == "https://book.kallah.in" + path
    assert post("storefront/read", {"book_profile": True}, token=token)["url"] == page["public_url"]
    page.update(
        tagline="<script>alert(1)</script>",
        instagram="https://instagram.com/example",
        whatsapp="9888822222",
        products=[dict(name="Curd", paise=5000, unit="kg")],
    )
    save = lambda data, status=200: post("storefront/save", data, status, token)
    save(dict(page, slug="my-dairy"), 403)
    save(dict(page, website="javascript:alert(1)"), 422)
    save(dict(page, photo="bad"), 422)
    page = save(page)
    html = client.get(path)
    assert html.status_code == 302 and html.location == "https://book.kallah.in" + path
    assert client.get("/portal" + path).json["products"][0]["name"] == "Curd"
    assert html.headers["Cache-Control"] == "no-store"
    save(dict(page, version=1), 409)
    page = save(dict(page, published=False))
    assert (
        client.get(path).status_code == client.get("/portal" + path).status_code == 404
    )
    with transaction() as c:
        c.execute(
            f"UPDATE {CORE}device_licences SET plan_code='monthly' WHERE licence_uid=%s",
            (active["licence_id"],),
        )
    page = save(dict(page, published=True, slug="my-dairy"))
    assert (
        client.get(path).status_code == 404
        and client.get("/m/my-dairy").location == "https://book.kallah.in/m/my-dairy"
    )
    with transaction() as c:
        c.execute(
            f"UPDATE {CORE}device_licences SET starts_at=%s,expires_at=%s WHERE licence_uid=%s",
            (
                now() - timedelta(days=4),
                now() - timedelta(days=1),
                active["licence_id"],
            ),
        )
    assert (
        client.get("/m/my-dairy").status_code
        == client.get("/portal/m/my-dairy").status_code
        == 404
    )
    save(page, 403)


def test_logout_restore(flow, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa, padding
    from cryptography.hazmat.primitives import hashes

    client, post, login, b = flow
    mobile = "9777788899"
    active = post("devices/activate", dict(b, ticket=login(mobile)))
    token = active["access_token"]
    r2 = Mock()
    r2.generate_presigned_url.return_value = "https://example.invalid/signed"
    monkeypatch.setattr(backup, "client", lambda: r2)
    upload = dict(
        bytes=8192, md5=base64.b64encode(bytes(16)).decode(), refresh=active["refresh"]
    )
    post("auth/logout/upload", dict(upload, refresh="bad"), 401, token)
    p = post("auth/logout/upload", upload, token=token)
    r2.head_object.return_value = dict(ContentLength=1, ETag="0" * 32)
    post("auth/logout/complete", p, 409, token)
    assert post("auth/refresh", active)["tenant_id"] == active["tenant_id"]
    r2.head_object.return_value["ContentLength"] = 8192
    for _ in range(2):
        assert post("auth/logout/complete", p, token=token)["saved"]
    post("auth/refresh", active, 403)
    assert (
        client.get("/me", headers={"Authorization": "Bearer " + token}).status_code
        == 403
    )
    assert client.get("/m/" + active["storefront_slug"]).status_code == 302
    new_id = uid()
    otp = post("auth/otp/request", dict(installation_id=new_id, mobile=mobile))
    verified = post(
        "auth/otp/verify",
        dict(installation_id=new_id, code="1234", challenge=otp["challenge"]),
    )
    assert verified["restore"]
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    wrap = base64.b64encode(
        private.public_key().public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo
        )
    ).decode()
    req = dict(
        installation_id=new_id,
        ticket=verified["ticket"],
        wrapping_key=wrap,
        public_key=b["public_key"],
    )
    post("auth/restore/open", dict(req, installation_id=uid()), 403)
    download = post("auth/restore/open", req)
    raw = private.decrypt(
        base64.b64decode(download["wrapped"]),
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
        ),
    )
    assert raw[:32] == base64.b64decode(b["database_key"])
    done = dict(
        receipt=download["receipt"],
        installation_id=new_id,
        challenge=base64.b64encode(raw[32:]).decode(),
    )
    post("auth/restore/complete", dict(done, challenge="invalid"), 403)
    new = post("auth/restore/complete", done)
    assert (
        new["tenant_id"] == active["tenant_id"]
        and new["expires_ms"] == active["expires_ms"]
    )
    assert new["installation_id"] == new_id
    post("auth/restore/complete", done, 401)
    assert post("auth/refresh", new)["installation_id"] == new_id
    post("auth/restore/open", req, 409)
    assert (
        client.get("/me", headers={"Authorization": "Bearer " + token}).status_code
        == 403
    )


def test_device_takeover_locks_old_device(flow):
    client, post, login, b = flow
    mobile = "9777788900"
    old_active = post("devices/activate", dict(b, ticket=login(mobile)))
    old_token = old_active["access_token"]
    assert client.get("/me", headers={"Authorization": "Bearer " + old_token}).status_code == 200

    new_id = uid()
    otp = post("auth/otp/request", dict(installation_id=new_id, mobile=mobile))
    verified = post(
        "auth/otp/verify",
        dict(installation_id=new_id, code="1234", challenge=otp["challenge"]),
    )
    assert verified["takeover_required"] is True
    assert verified["business"] == "Test Dairy"

    takeover_req = dict(
        ticket=verified["ticket"],
        installation_id=new_id,
        language="en-IN",
        mother="ta-IN",
        database_key=base64.b64encode(secrets.token_bytes(32)).decode(),
        public_key=b["public_key"],
    )
    post("auth/takeover", dict(takeover_req, installation_id=uid()), 403)
    switched = post("auth/takeover", takeover_req)
    assert switched["tenant_id"] == old_active["tenant_id"]
    assert switched["expires_ms"] == old_active["expires_ms"]
    assert switched["installation_id"] == new_id
    assert len(switched["products"]) == 1

    # Old device is immediately locked out on both API reads and refresh
    assert client.get("/me", headers={"Authorization": "Bearer " + old_token}).status_code == 403
    post("auth/refresh", old_active, 403)

    # New device works normally
    assert (
        client.get(
            "/me", headers={"Authorization": "Bearer " + switched["access_token"]}
        ).status_code
        == 200
    )
    assert post("auth/refresh", switched)["installation_id"] == new_id

