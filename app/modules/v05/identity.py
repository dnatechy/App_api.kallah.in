"""DEV phone challenges. A separate credential namespace from POS secret access."""
import re
import secrets
from sqlalchemy import (BigInteger, Column, Integer, MetaData, String, Table,
                        insert, select, update, func)
from app.modules.platform_admin import crypto as c, service as admin
from app.core.errors import ApiError
from . import enabled, sms

metadata = MetaData()
access = Table("org_v05_access", metadata,
    Column("request_id", String(36), primary_key=True),
    Column("mobile_mac", String(64), nullable=False, index=True),
    Column("suffix", String(4), nullable=False),
    Column("install", String(36), nullable=False),
    Column("proof_mac", String(64), nullable=False),
    Column("status", String(16), nullable=False, index=True),
    Column("code_hash", String(64)), Column("phone_id", String(36)),
    Column("attempts", Integer, nullable=False), Column("next_attempt", BigInteger, nullable=False),
    Column("created_at", BigInteger, nullable=False), Column("expires_at", BigInteger, nullable=False),
    Column("token_mac", String(64), unique=True), Column("device_id", BigInteger),
    Column("branch_id", BigInteger), Column("user_id", BigInteger),
    mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin")


def mac(kind, value):
    return c.mac(admin.secret(), "v05:" + kind, "", value)


def begin(db, body, delivery):
    phone = body.get("mobile")
    if not isinstance(phone, str) or not re.fullmatch("[6-9][0-9]{9}", phone):
        c.fail("MOBILE", 400, "Enter a valid Indian mobile number")
    install = c.uuid(body.get("installation"))
    now, mobile = c.now(), mac("mobile", phone)
    recent = db.execute(select(func.count()).select_from(access).where(
        access.c.mobile_mac == mobile, ~access.c.status.like("offer%"), access.c.status != "accepted", access.c.created_at > now - 600)).scalar_one()
    if recent >= 3 or db.execute(select(access.c.request_id).where(
            access.c.mobile_mac == mobile, ~access.c.status.like("offer%"), access.c.status != "accepted", access.c.created_at > now - 45)).first():
        c.fail("WAIT", 429, "Wait before requesting another code")
    if db.execute(select(func.count()).select_from(access).where(
            access.c.status == "pending", access.c.expires_at > now)).scalar_one() >= 10:
        c.fail("BUSY", 429, "Admin queue busy. Try again later.")
    rid, proof = c.uid(), secrets.token_urlsafe(32)
    use_sms = sms.selected(phone)
    digest = None
    if use_sms:
        if body.get("protocol") != 4:
            c.fail("UPGRADE",409,"Install DEV.4 for SMS access")
        status="sms_ready"
        code,digest = c.code_verifier(admin.secret(),"v05-sms6",rid+mac("proof",proof),6)
    else:
        status="pending"
    db.execute(insert(access).values(request_id=rid, mobile_mac=mobile, suffix=phone[-4:],
        install=install, proof_mac=mac("proof", proof), status=status, code_hash=digest, created_at=now,
        expires_at=now+300, attempts=0, next_attempt=0))
    if use_sms:
        delivery.append((phone,code))
    return dict(request_id=rid, proof=proof, expires_at=now+300, protocol=4,
                delivery="sms" if use_sms else "admin")


def pending(db):
    if not enabled():
        return []
    rows = db.execute(select(access).where(access.c.status == 'pending',
        access.c.expires_at > c.now()).order_by(access.c.created_at).limit(3)).mappings()
    return [dict(request_id=r.request_id, role_code="DEV V05 LOGIN ••••"+r.suffix,
                 access_mode="login", device_id=r.install[:8], tenant_id="V05",
                 branch_id="DEV", user_id="Mobile ending "+r.suffix, status=r.status,
                 created_at=r.created_at, expires_at=r.expires_at) for r in rows]


def approval(db, actor, rid, decision, body=None):
    if not enabled():
        return None
    row = db.execute(select(access).where(access.c.request_id == rid).with_for_update()).mappings().first()
    if not row:
        return None
    if decision not in ("confirm","reject") or row.status != "pending" or row.expires_at <= c.now():
        c.fail("EXPIRED",409,"Login expired or already reviewed")
    binding = dict(purpose="dev-v05-phone-login", mobile_mac=row.mobile_mac,
                   installation=row.install, decision=decision, expires=row.expires_at, request_id=rid)
    args = (db,actor["installation_id"],actor["session_id"],"pos-secret."+decision,rid,binding)
    if body is None:
        return admin.challenge(*args,"/pos-secret-access/"+rid+"/"+decision)
    admin.proof(db,body,*args[1:])
    result = dict(request_id=rid,status="rejected",expires_at=row.expires_at)
    digest = None
    if decision == "confirm":
        code,digest = c.code_verifier(admin.secret(),"v05-login4",rid+row.proof_mac,4)
        result.update(status="confirmed",code=code)
    db.execute(update(access).where(access.c.request_id == rid).values(
        status=result["status"],phone_id=actor["installation_id"],code_hash=digest))
    admin.audit(db,"v05.login."+decision,rid,"completed",actor)
    return result


def verify(db, body):
    import hmac
    rid = c.uuid(body.get("request_id"))
    row = db.execute(select(access).where(access.c.request_id==rid).with_for_update()).mappings().first()
    if not row:
        c.fail("DENIED",403,"Unknown login")
    proof = body.get("proof")
    if (not isinstance(proof,str) or not hmac.compare_digest(row.proof_mac,mac("proof",proof))
            or row.install != body.get("installation")):
        c.fail("DENIED",403,"Use the device that requested this code")
    if row.status == "pending" and row.expires_at > c.now():
        c.fail("PENDING",409,"Waiting for DEV Admin approval")
    direct = row.status == "sms_ready"
    error = admin.attempt(db,access,access.c.request_id,row,"sms_ready" if direct else "confirmed",
                          body.get("code"),"v05-sms6" if direct else "v05-login4",
                          rid+row.proof_mac,6 if direct else 4)
    if error:
        return error
    if not direct:
        admin.device(db,row.phone_id)
    token = secrets.token_urlsafe(36)
    db.execute(update(access).where(access.c.request_id==rid).values(
        status="verified",token_mac=mac("token",token),expires_at=c.now()+900,code_hash=None))
    return {"token":token}


def session(db, token, setup=False):
    row = db.execute(select(access).where(access.c.token_mac==mac("token",token))
                     .with_for_update()).mappings().first()
    if not row or row.status not in (["verified","active"] if setup else ["active"]) or row.expires_at<=c.now():
        raise ApiError(401,"SIGN_IN","Sign in again with the same mobile number")
    return row
