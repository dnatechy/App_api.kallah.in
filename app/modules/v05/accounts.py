"""Provision only new V05 owners. Never claim a legacy tenant by phone or email."""
import secrets
from datetime import timedelta
from sqlalchemy import select, update, insert, func
from werkzeug.security import generate_password_hash
from app.modules.platform_admin import management as m, crypto as c
from .identity import access
from . import roles

TYPES = {"restaurant","supermarket","retail","pharmacy","bakery","tea","textiles",
         "vegetable_market","hardware","wholesale","service","token","manufacturing","custom"}


def profile(db, row):
    branch = db.execute(select(m.branches).where(
        m.branches.c.branch_id == row.branch_id, m.branches.c.tenant_status == 'active',
        m.branches.c.branch_status == 'active')).mappings().first()
    if not branch:
        c.fail("BRANCH",403,"Branch unavailable")
    return branch


def checked(db, row):
    branch = profile(db,row)
    device = db.execute(select(m.devices).where(
        m.devices.c.device_id==row.device_id, m.devices.c.branch_id==row.branch_id,
        m.devices.c.installation_instance_id==row.install, m.devices.c.status=='active',
        m.devices.c.revoked_at.is_(None))).mappings().first()
    now = m.utc()
    if not device or not db.execute(select(m.licenses.c.license_id).where(
            m.licenses.c.license_id==device.license_id, m.licenses.c.branch_id==row.branch_id,
            m.licenses.c.status=='active', m.licenses.c.valid_from<=now,
            m.licenses.c.valid_until>now)).first():
        c.fail("DEVICE",403,"Device or subscription disabled")
    roles.current(db, row)
    return branch


def view(db,row):
    b = checked(db,row)
    role=roles.current(db,row)
    return dict(shop=b.tenant_name, type=b.business_type, branch=str(b.branch_id),
                device=str(row.device_id), user=str(row.user_id), role=role,
                expires=row.expires_at, protocol=4,
                owner=str(row.user_id) if role == "owner" else None)


def setup(db,row,body):
    if row.status=="active":
        return view(db,row)
    prior = db.execute(select(access).where(access.c.mobile_mac==row.mobile_mac,
        access.c.device_id.is_not(None), access.c.branch_id.is_not(None))
        .order_by(access.c.created_at.desc()).with_for_update()).mappings().first()
    now=m.utc()
    if "role" in body or "user" in body or "branch" in body:
        c.fail("ROLE", 400, "Use the assigned branch and role")
    invite = roles.invitation(db, row, body) if not prior else None
    if isinstance(invite, dict):
        return invite
    if invite:
        tid, bid, uid = invite
    elif not prior:
        name=body.get("shop","")
        kind=body.get("type","")
        if not name and not kind:
            return {"new":True}
        if not isinstance(name,str) or not 2<=len(name.strip())<=75 or not isinstance(kind,str) or kind not in TYPES:
            c.fail("PROFILE",400,"Choose a business and enter the shop name")
        result=m.execute(db,dict(resource="tenants",operation="create",target_id=None,changes=dict(
            tenant_name=name.strip(),branch_name="Main",business_type=kind,tenant_status="active",
            owner_email="v05-"+secrets.token_hex(12)+"@example.invalid",
            _password_hash=generate_password_hash(secrets.token_urlsafe(32),method="pbkdf2:sha256:1000000"),plan_code="silver")))
        tid=int(result["target_id"])
        bid=db.execute(select(m.branches.c.branch_id).where(m.branches.c.tenant_id==tid)).scalar_one()
        uid=db.execute(select(m.users.c.user_id).where(m.users.c.tenant_id==tid)).scalar_one()
        db.execute(update(m.licenses).where(m.licenses.c.branch_id==bid,
            m.licenses.c.status=="draft").values(status="active",valid_from=now,
            valid_until=now+timedelta(days=30),updated_at=now))
    else:
        role = roles.current(db, prior)
        if role != "owner" and body.get("protocol") not in (3,4):
            c.fail("UPGRADE",409,"Install the current V05 app for staff access")
        bid,uid=prior.branch_id,prior.user_id
        tid=profile(db,prior).tenant_id
    lic=db.execute(select(m.licenses).where(m.licenses.c.branch_id==bid,
        m.licenses.c.status=="active",m.licenses.c.valid_from<=now,
        m.licenses.c.valid_until>now).with_for_update()).mappings().first()
    if not lic:
        c.fail("PLAN",403,"DEV plan expired or inactive")
    existing=db.execute(select(m.devices).where(
        m.devices.c.installation_instance_id==row.install)).mappings().first()
    if existing:
        bound = db.execute(select(access.c.user_id).where(
            access.c.device_id == existing.device_id, access.c.user_id == uid)).first()
        if not bound or existing.branch_id!=bid or existing.status!="active" or existing.revoked_at:
            c.fail("DEVICE",403,"This installation cannot join this shop")
        did=existing.device_id
    else:
        limit=db.execute(select(m.plans.c.device_limit).where(m.plans.c.plan_id==lic.plan_id,
            m.plans.c.status=="active")).scalar_one()
        count=db.execute(select(func.count()).select_from(m.devices).where(
            m.devices.c.branch_id==bid,m.devices.c.status=="active",m.devices.c.revoked_at.is_(None))).scalar()
        if count>=limit:
            c.fail("DEVICE_LIMIT",409,"Device limit reached. Remove a device first.")
        did=db.execute(insert(m.devices).values(tenant_id=tid,branch_id=bid,license_id=lic.license_id,
            platform="android",device_label="V05 "+row.install[:8],install_key_digest=secrets.token_bytes(32),
            installation_instance_id=row.install,activation_request_id=row.request_id,
            activated_at=now,activation_claimed_at=now,last_verified_at=now,status="active",
            updated_at=now)).inserted_primary_key[0]
    db.execute(update(access).where(access.c.device_id==did,access.c.status=="active")
               .values(status="replaced",token_mac=None))
    db.execute(update(access).where(access.c.request_id==row.request_id).values(
        device_id=did,branch_id=bid,user_id=uid,status="active",expires_at=c.now()+30*86400))
    return view(db,db.execute(select(access).where(access.c.request_id==row.request_id)).mappings().one())


def devices(db,row,body):
    checked(db,row)
    roles.require_owner(db,row)
    active=select(m.devices).where(m.devices.c.branch_id==row.branch_id,
        m.devices.c.status=="active",m.devices.c.device_id.in_(
            select(access.c.device_id).where(access.c.mobile_mac==row.mobile_mac,access.c.user_id==row.user_id)))
    if "remove" in body:
        did=body["remove"]
        if type(did)!=int or did==row.device_id or not db.execute(active.where(
                m.devices.c.device_id==did)).first():
            c.fail("DEVICE",403,"Only another linked device can be removed")
        db.execute(update(m.devices).where(m.devices.c.device_id==did).values(
            status="revoked",revoked_at=m.utc(),updated_at=m.utc()))
        db.execute(update(access).where(access.c.device_id==did).values(status="revoked",token_mac=None))
    return {"devices":[dict(id=str(d.device_id),label=d.device_label,current=d.device_id==row.device_id)
                       for d in db.execute(active).mappings()]}
