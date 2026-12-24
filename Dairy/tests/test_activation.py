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
                (json.dumps({"recovery_request": {"id": rid, "until": until}}), active["licence_id"]),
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
