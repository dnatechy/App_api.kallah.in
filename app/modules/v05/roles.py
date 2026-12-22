"""V05 branch membership. The signed-in user never supplies their own role."""
import re
import secrets

from sqlalchemy import insert, select, update
from werkzeug.security import generate_password_hash

from app.modules.platform_admin import crypto as c, management as m
from .identity import access, mac

OFFERS = {"offer_cashier": "employee", "offer_senior": "senior_employee",
          "offer_manager": "manager"}
COUNTER = frozenset("sale order kot ready settle quote customer booking".split())
SENIOR = COUNTER | {"return", "payment", "feedback", "followup"}
MANAGER = SENIOR | set("supplier product purchase stock expense cash asset po maintenance attendance loyalty vendorquote assignment warranty lifecycle".split())
WRITES = {"employee": COUNTER, "senior_employee": SENIOR,
          "manager": MANAGER, "owner": MANAGER | {"staff", "branch", "leave", "payroll", "incentive"}}


def current(db, row):
    now = m.utc()
    a, u, b = m.assignments.c, m.users.c, m.branches.c
    query = select(a.role_code).select_from(m.assignments.join(
        m.users, (u.user_id == a.user_id) & (u.tenant_id == a.tenant_id)).join(
        m.branches, (b.tenant_id == a.tenant_id) & (b.branch_id == a.branch_id))).where(
        a.branch_id == row.branch_id, a.user_id == row.user_id,
        a.status == "active", u.status == "active", a.access_from <= now,
        (a.access_until.is_(None)) | (a.access_until > now))
    found = db.execute(query).scalars().all()
    if len(found) != 1 or found[0] not in WRITES:
        c.fail("ROLE", 403, "Branch membership unavailable")
    return found[0]


def require_owner(db, row):
    if current(db, row) != "owner":
        c.fail("OWNER", 403, "Only the owner can manage this shop")


def visible(role, event):
    kind = event["kind"]
    if kind == "payment" and event.get("supplier") and role not in ("owner", "manager"):
        return None
    if role == "owner" or kind in WRITES[role] or kind == "product":
        return event
    # Counter devices need stock deltas without supplier names, costs or refunds.
    if kind in {"purchase", "return", "stock"}:
        return dict(id=event["id"], kind="movement", time=event["time"],
                    name="Stock movement", amount=0, direction=event.get("direction", 1)
                    if kind == "stock" else 1, source=kind,
                    ref=event.get("ref", "") if kind == "return" else "",
                    lines=[dict(id=x["id"], qty=x["qty"], scale=x.get("scale",1), track=x.get("track", True))
                           for x in event.get("lines", [])])
    return None


def team(db, owner, body):
    require_owner(db, owner)
    if "request_id" in body:
        rid = c.uuid(body["request_id"])
        phone = body.get("mobile")
        code = next((k for k, v in OFFERS.items() if v == body.get("role")), None)
        if not code or not isinstance(phone, str) or not re.fullmatch("[6-9][0-9]{9}", phone):
            c.fail("INVITE", 400, "Enter the staff mobile, login request and role")
        target = db.execute(select(access).where(access.c.request_id == rid)
                            .with_for_update()).mappings().first()
        now = c.now()
        if (not target or target.mobile_mac != mac("mobile", phone) or
                target.status not in ("pending", "confirmed", "verified", "sms_ready") or
                target.expires_at <= now or target.mobile_mac == owner.mobile_mac):
            c.fail("INVITE", 409, "Request unavailable or expired")
        if db.execute(select(access.c.request_id).where(
                access.c.mobile_mac == target.mobile_mac,
                (access.c.device_id.is_not(None)) | (access.c.install == rid))).first():
            c.fail("INVITE", 409, "This number or request is already linked")
        # A separate non-login row carries the offer. No bearer or OTP is issued.
        db.execute(insert(access).values(request_id=c.uid(), install=rid,
            mobile_mac=target.mobile_mac, suffix=target.suffix, user_id=owner.user_id,
            branch_id=owner.branch_id, status=code, attempts=0, next_attempt=0,
            proof_mac=mac("offer", rid), created_at=now, expires_at=target.expires_at))
    if "disable" in body:
        uid = body["disable"]
        if type(uid) is not int or uid <= 0 or uid == owner.user_id:
            c.fail("MEMBER", 400, "Choose an active team member")
        a = m.assignments.c
        member = db.execute(select(m.assignments).where(a.branch_id == owner.branch_id,
            a.user_id == uid, a.status == "active", a.role_code.in_(list(OFFERS.values())),
            a.user_id.in_(select(access.c.user_id).where(access.c.branch_id == owner.branch_id,
                access.c.device_id.is_not(None)))).with_for_update()).mappings().first()
        if not member:
            c.fail("MEMBER", 404, "Member not found")
        db.execute(update(m.assignments).where(a.assignment_id == member.assignment_id)
                   .values(status="disabled", updated_at=m.utc()))
        scope = (access.c.user_id == uid) & (access.c.branch_id == owner.branch_id)
        db.execute(update(m.devices).where(m.devices.c.branch_id == owner.branch_id,
            m.devices.c.device_id.in_(select(access.c.device_id).where(scope)))
            .values(status="revoked", revoked_at=m.utc(), updated_at=m.utc()))
        db.execute(update(access).where(scope).values(status="revoked", token_mac=None))
    a = m.assignments.c
    rows = db.execute(select(a.user_id, a.role_code, access.c.suffix).join_from(
        m.assignments, access, (a.user_id == access.c.user_id) &
        (a.branch_id == access.c.branch_id)).where(a.branch_id == owner.branch_id,
        a.status == "active", a.role_code != "owner", access.c.device_id.is_not(None)).distinct())
    return {"members": [dict(id=str(uid), role=role, suffix=suffix) for uid, role, suffix in rows]}


def invitation(db, row, body):
    offer = db.execute(select(access).where(access.c.install == row.request_id,
        access.c.mobile_mac == row.mobile_mac, access.c.status.in_(list(OFFERS)))
        .with_for_update()).mappings().first()
    if not offer:
        if "join" in body:
            c.fail("INVITE", 409, "Request a fresh invitation")
        return None
    if body.get("protocol") not in (3,4):
        c.fail("UPGRADE",409,"Use the new V05 app to accept an invitation")
    if offer.expires_at <= c.now():
        c.fail("INVITE", 409, "Invitation expired. Request another code")
    require_owner(db, offer)
    branch = db.execute(select(m.branches).where(m.branches.c.branch_id == offer.branch_id)
                        .with_for_update()).mappings().one()
    role = OFFERS[offer.status]
    if body.get("join") != offer.request_id:
        return dict(invite=offer.request_id, shop=branch.tenant_name, role=role)
    result = m.execute(db, dict(resource="users", operation="create", target_id=None,
        changes=dict(tenant_id=branch.tenant_id, branch_id=branch.branch_id, access_from=m.utc(),
            role_code=role, email="v05-"+secrets.token_hex(12)+"@example.invalid",
            _password_hash=generate_password_hash(secrets.token_urlsafe(32), method="pbkdf2:sha256:1000000"))))
    db.execute(update(access).where(access.c.request_id == offer.request_id).values(status="accepted"))
    return branch.tenant_id, branch.branch_id, int(result["target_id"])
