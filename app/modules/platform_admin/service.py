"""Transactional platform identity, browser codes and immutable approvals."""
import base64
import re
import json
import hmac
from uuid import UUID
from contextlib import contextmanager
from sqlalchemy import select, update, insert, func, text
from sqlalchemy.exc import IntegrityError
from flask import current_app, g, request
from app.core.database import get_engine
from app.core.errors import ApiError
from . import tables as t, crypto as c


def browser_cookie(name):
    # Only the scoped UI opts in. The legacy site retains its original cookies.
    if request.headers.get("X-Kallah-Admin-UI") is None:
        return name
    from app.core.database import current_db_env
    env = current_db_env()
    if (request.headers.get("X-Kallah-Admin-UI") != "scoped"
            or env not in ("dev", "tst", "prd")
            or request.headers.get("X-Kallah-Env") != env):
        c.fail("ENVIRONMENT_MISMATCH", 403, "Select the matching Admin environment")
    if name == "__Host-kallah_admin":
        return "__Host-kallah_workspace"
    return name + "_" + env


def engine():
    # Injection exists only for an explicitly TESTING Flask app.
    if current_app.testing and current_app.config.get('ADMIN_TEST_ENGINE') is not None:
        return current_app.config['ADMIN_TEST_ENGINE']
    return get_engine()


def secret():
    value = current_app.config.get('ADMIN_CODE_SECRET', '')
    try:
        raw = bytes.fromhex(value)
    except (ValueError, TypeError):
        raw = b''
    if len(raw) != 32:
        c.fail('ADMIN_UNAVAILABLE', 503, 'Platform Admin setup is incomplete')
    return raw


@contextmanager
def transaction():
    with engine().begin() as db:
        if db.dialect.name == 'mysql' and db.execute(text('SELECT @@session.time_zone')).scalar_one() != '+00:00':
            c.fail('ADMIN_UNAVAILABLE', 503, 'Platform Admin requires reviewed UTC database connections')
        account = db.execute(select(t.admins).where(t.admins.c.admin_id == 1).with_for_update()).mappings().first()
        if not account or account['status'] != 'active' or account['schema_version'] != 5:
            c.fail('ADMIN_UNAVAILABLE', 503, 'Platform Admin setup is incomplete')
        yield db


def one(db, table, condition):
    row = db.execute(select(table).where(condition).with_for_update()).mappings().first()
    if not row:
        c.fail('NOT_FOUND', 404, 'Record not found')
    return dict(row)


def audit(db, event, target=None, outcome='completed', actor=None):
    actor = actor or {}
    db.execute(insert(t.audit).values(audit_id=c.uid(), session_id=actor.get('session_id'),
        installation_id=actor.get('installation_id'), event=event, target_id=target,
        outcome=outcome, request_id=g.get('request_id'), created_at=c.now()))


def limit(category, ip):
    # Separate committed transaction: failed requests cannot roll back budgets.
    stamp = c.now()
    # Independent five-minute editor budgets allow an entire 132-design pass.
    # Authentication, approvals and modification codes keep their existing caps.
    global_max, ip_max = {
        'authenticated-write': (120, 60),
        'print-template': (600, 300),
        'print-symbol': (600, 300),
        'print-chunk': (600, 300),
    }.get(category, (60, 12))
    with transaction() as db:
        for key, maximum in [('global:' + category, global_max), ('ip:' + category + ':' + ip, ip_max)]:
            bucket = c.mac(secret(), 'rate', key, '')
            row = db.execute(select(t.rates).where(t.rates.c.bucket == bucket).with_for_update()).mappings().first()
            if row and row['window_start'] > stamp - 300:
                if row['count'] >= maximum:
                    c.fail('RATE_LIMITED', 429, 'Please wait before retrying')
                db.execute(update(t.rates).where(t.rates.c.bucket == bucket).values(count=row['count'] + 1))
            elif row:
                db.execute(update(t.rates).where(t.rates.c.bucket == bucket).values(count=1, window_start=stamp))
            else:
                db.execute(insert(t.rates).values(bucket=bucket, count=1, window_start=stamp))


def device(db, installation_id):
    row = db.execute(select(t.devices).where(t.devices.c.installation_id == installation_id).with_for_update()).mappings().first()
    if not row or row['status'] != 'active' or row['revoked_at'] or row['admin_id'] != 1:
        c.fail('DEVICE_NOT_ENROLLED', 401, 'An active registered Admin phone is required')
    return dict(row)


def csrf(session_id):
    return c.mac(secret(), 'csrf', session_id, '')


def new_session(db, kind, phone_id, metadata):
    sid, bearer = c.uid(), c.token()
    stamp = c.now()
    row = dict(session_id=sid, admin_id=1, installation_id=phone_id, kind=kind,
        token_hash=c.digest(bearer), csrf_hash=c.digest(csrf(sid)), metadata=metadata,
        created_at=stamp, last_seen=stamp, expires_at=stamp + (3600 if kind == 'mobile' else 28800))
    db.execute(insert(t.sessions).values(**row))
    return {'session_id': sid, 'kind': kind, 'expires_at': row['expires_at'],
            'csrf_token': csrf(sid), 'token': bearer}


def workspace_identity():
    """Validate at the OTP issuer before locking the target database."""
    if (request.headers.get("X-Kallah-Admin-UI") != "scoped"
            or request.headers.get("Authorization")
            or request.path.endswith(("/browser-login/start", "/browser-login/verify", "/browser-login/status"))):
        return
    from app.core.database import current_db_env
    target = current_db_env()
    value = request.cookies.get(browser_cookie("__Host-kallah_admin"), "")
    if not value:
        return
    issuer, _, token = value.partition(".")
    if (issuer not in ("dev", "tst", "prd") or not re.fullmatch(r"[a-zA-Z0-9_-]{43}",token)
            or (target == "prd" and issuer != "prd")):
        c.fail("ADMIN_SESSION_REQUIRED", 401, "Approve access with the PRD Admin phone")
    if issuer == target:
        g.workspace_token = token
        return
    import os
    if os.getenv("KALLAH_DEPLOY_ENV") != target:
        c.fail("ADMIN_SESSION_REQUIRED", 401, "Hosted Admin session required")
    import requests
    # A fixed HTTPS destination, no redirects, no forwarded browser headers.
    try:
        reply = requests.get("https://api.kallah.in/" + issuer + "/api/v1/admin/me",
            headers={"X-Kallah-Env":issuer, "X-Kallah-Admin-UI":"scoped"},
            cookies={"__Host-kallah_workspace":value}, timeout=(3,5), allow_redirects=False)
        if reply.status_code in (401,403):
            c.fail("ADMIN_SESSION_REQUIRED",401,"Sign in with your Admin phone")
        if reply.status_code != 200:
            raise ValueError()
        identity = reply.json()["data"]
        if (identity["kind"] != "browser" or identity["role"] != "platform_admin"
                or identity["admin_id"] != "1" or int(identity["expires_at"]) <= c.now()
                or not identity["fingerprint"] or not identity["csrf_token"]):
            raise ValueError()
    except (requests.RequestException, ValueError, KeyError, TypeError):
        c.fail("ADMIN_UNAVAILABLE",503,"Cannot verify the original Admin session")
    g.workspace_identity = identity
    g.workspace_token = c.digest("workspace:" + target + ":" + value)
    g.workspace_issuer = issuer


def authenticate(db, mobile=False):
    header = request.headers.get('Authorization', '')
    bearer = header[7:] if header.startswith('Bearer ') else ''
    kind = 'mobile' if bearer else 'browser'
    if not bearer:
        bearer = (getattr(g,"workspace_token","") if request.headers.get("X-Kallah-Admin-UI")
                  else request.cookies.get(browser_cookie("__Host-kallah_admin"), ""))
    identity = getattr(g,"workspace_identity",None)
    if identity:
        local = db.execute(select(t.devices).where(t.devices.c.fingerprint == identity["fingerprint"])).mappings().first()
        if (not local or not hmac.compare_digest(local["fingerprint"],identity["fingerprint"])):
            c.fail("PHONE_REQUIRED",403,"Enrol the same Admin phone in this environment")
        device(db,local["installation_id"])
    row = db.execute(select(t.sessions).where(t.sessions.c.token_hash == c.digest(bearer)).with_for_update()).mappings().first()
    stamp = c.now()
    if identity and not row and request.method == "GET" and request.path.endswith("/me"):
        sid = c.uid()
        values = dict(session_id=sid, admin_id=1, installation_id=local["installation_id"],
            kind="browser", token_hash=c.digest(bearer), csrf_hash=c.digest(csrf(sid)),
            metadata="Workspace via " + g.workspace_issuer, created_at=stamp, last_seen=stamp,
            expires_at=int(identity["expires_at"]))
        db.execute(insert(t.sessions).values(**values))
        audit(db,"workspace.open",sid,actor=values)
        row = dict(values,revoked_at=None)
    if row and row["metadata"] in ("Workspace via dev","Workspace via tst","Workspace via prd") and not identity:
        c.fail("ADMIN_SESSION_REQUIRED",401,"Verify the original session")
    if identity and row and row["installation_id"] != local["installation_id"]:
        c.fail("PHONE_REQUIRED",403,"Admin phone changed")
    if (not bearer or not row or row['kind'] != kind or row['admin_id'] != 1 or row['revoked_at']
            or row['expires_at'] <= stamp or (not identity and row['last_seen'] <= stamp - 1200)):
        c.fail('ADMIN_SESSION_REQUIRED', 401, 'Sign in with your registered Admin phone')
    row = dict(row)
    device(db, row['installation_id'])  # Also invalidates browsers approved by a revoked phone.
    if mobile and kind != 'mobile':
        c.fail('PHONE_REQUIRED', 403, 'Registered Admin phone required')
    if kind == 'browser' and request.method not in ('GET', 'HEAD', 'OPTIONS'):
        if not hmac.compare_digest(c.digest(request.headers.get('X-CSRF-Token', '')), row['csrf_hash']):
            c.fail('CSRF_REQUIRED', 403, 'Refresh this browser session')
    db.execute(update(t.sessions).where(t.sessions.c.session_id == row['session_id']).values(last_seen=stamp))
    return row


def active_session(db, sid):
    row = one(db, t.sessions, t.sessions.c.session_id == sid)
    if row['revoked_at'] or row['expires_at'] <= c.now() or row['last_seen'] <= c.now() - 1200:
        c.fail('SESSION_REVOKED', 403, 'Initiating session is no longer active')
    device(db, row['installation_id'])
    return row


def challenge(db, phone_id, sid, action, target, binding, path):
    device(db, phone_id)
    cid, expires = c.uid(), c.now() + 60
    payload = c.canonical(dict(v=1, audience='kallah-platform-admin', admin_id=1,
        challenge_id=cid, installation_id=phone_id, session_id=sid, action=action,
        target_id=target, binding=binding, method='POST', path='/api/v1/admin' + path,
        nonce=c.token(), expires_at=expires))
    db.execute(insert(t.challenges).values(challenge_id=cid, installation_id=phone_id,
        session_id=sid, action=action, target_id=target, payload=payload, expires_at=expires))
    return {'challenge_id': cid, 'signing_payload': payload, 'expires_at': expires}


# An opt-in, short-lived delegation to a process-local P-256 key. The
# enrolled, biometric-per-use key remains the only authority to issue a grant.
# Neither a bearer session nor a client assertion of biometric success suffices.
STEP_UP_SECONDS = 60


def step_up_key(body):
    value = body.get('step_up_public_key')
    if not isinstance(value, str) or not 1 <= len(value) <= 256:
        c.fail('INVALID_PUBLIC_KEY', 400, 'A temporary P-256 public key is required')
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        c.fail('INVALID_PUBLIC_KEY', 400, 'Invalid temporary public key')
    c.public_key(raw)
    return base64.b64encode(raw).decode('ascii')


def grant_binding(phone_id, sid, key, expiry):
    return c.canonical({'phone': phone_id, 'session': sid, 'key': key,
                        'expires_at': expiry, 'scope': 'mobile-management-v1'})


def issue_step_up(phone_id, sid, key):
    expiry = c.now() + STEP_UP_SECONDS
    return {'public_key': key, 'expires_at': expiry,
            'mac': c.mac(secret(), 'admin-step-up-v1',
                         grant_binding(phone_id, sid, key, expiry), '')}


def verify_step_up(phone_id, sid, grant, payload, signature):
    if not isinstance(grant, dict) or not sid:
        c.fail('STEP_UP_REQUIRED', 403, 'Fresh fingerprint confirmation required')
    expiry, key, mac = (grant.get('expires_at'), grant.get('public_key'),
                        grant.get('mac'))
    now = c.now()
    if (type(expiry) is not int or not now < expiry <= now + STEP_UP_SECONDS
            or not isinstance(key, str) or not 1 <= len(key) <= 256
            or not isinstance(mac, str) or len(mac) != 64):
        c.fail('STEP_UP_REQUIRED', 403, 'Fingerprint confirmation expired; review and retry')
    expected = c.mac(secret(), 'admin-step-up-v1',
                     grant_binding(phone_id, sid, key, expiry), '')
    if not hmac.compare_digest(mac, expected):
        c.fail('STEP_UP_REQUIRED', 403, 'Fingerprint confirmation does not belong to this session')
    raw = base64.b64decode(step_up_key({'step_up_public_key': key}), validate=True)
    c.verify(raw, payload, signature)


def proof(db, body, phone_id, sid, action, target, binding, *, allow_step_up=False):
    cid = c.uuid(body.get('challenge_id'))
    row = one(db, t.challenges, t.challenges.c.challenge_id == cid)
    if (row['consumed_at'] or row['expires_at'] <= c.now() or row['installation_id'] != phone_id
            or row['session_id'] != sid or row['action'] != action or row['target_id'] != target
            or json.loads(row['payload'])['binding'] != binding):
        c.fail('CHALLENGE_INVALID', 409, 'Challenge expired, consumed or does not match this action')
    enrolled = device(db, phone_id)
    if 'step_up_grant' in body:
        if not allow_step_up:
            c.fail('FRESH_BIOMETRIC_REQUIRED', 403, 'This action requires a fresh fingerprint')
        verify_step_up(phone_id, sid, body['step_up_grant'], row['payload'],
                       body.get('signature'))
        audit(db, 'step_up.used', target, actor={'installation_id': phone_id, 'session_id': sid})
    else:
        c.verify(enrolled['public_key'], row['payload'], body.get('signature'))
    db.execute(update(t.challenges).where(t.challenges.c.challenge_id == cid).values(consumed_at=c.now()))


def mobile_challenge(db, body):
    phone = c.uuid(body.get('installation_id'))
    binding = {'step_up_public_key': step_up_key(body)} if 'step_up_public_key' in body else {}
    return challenge(db, phone, None, 'mobile.session', phone, binding, '/mobile/session')


def mobile_session(db, body):
    phone = c.uuid(body.get('installation_id'))
    binding = {'step_up_public_key': step_up_key(body)} if 'step_up_public_key' in body else {}
    proof(db, body, phone, None, 'mobile.session', phone, binding)
    result = new_session(db, 'mobile', phone, 'Enrolled Android Admin')
    if binding:
        result['step_up_grant'] = issue_step_up(phone, result['session_id'], binding['step_up_public_key'])
    audit(db, 'mobile.session', phone, actor={'installation_id': phone})
    return result


def step_up_challenge(db, actor, body):
    sid = actor['session_id']
    return challenge(db, actor['installation_id'], sid, 'mobile.step-up', sid,
                     {'step_up_public_key': step_up_key(body)}, '/mobile/step-up')


def refresh_step_up(db, actor, body):
    sid, phone = actor['session_id'], actor['installation_id']
    key = step_up_key(body)
    proof(db, body, phone, sid, 'mobile.step-up', sid, {'step_up_public_key': key})
    audit(db, 'step_up.issued', sid, actor=actor)
    return {'step_up_grant': issue_step_up(phone, sid, key)}


def start_login(db, metadata):
    # At most three pending logins account-wide, regardless of source IP.
    count = db.execute(select(func.count()).select_from(t.logins).where(
        t.logins.c.status.in_(['pending', 'confirmed']), t.logins.c.expires_at > c.now())).scalar_one()
    if count >= 3:
        c.fail('LOGIN_QUEUE_FULL', 429, 'Resolve pending browser sign-ins before retrying')
    lid, binding, csrf_token = c.uid(), c.token(), c.token()
    expires = c.now() + 90
    db.execute(insert(t.logins).values(login_id=lid, binding_hash=c.digest(binding),
        csrf_hash=c.digest(csrf_token), metadata=metadata, status='pending', attempts=0,
        next_attempt=0, expires_at=expires, created_at=c.now()))
    return {'login_id': lid, 'status': 'pending', 'expires_at': expires, 'csrf_token': csrf_token}, binding


def bound_login(db, lid, csrf_required=False):
    row = one(db, t.logins, t.logins.c.login_id == c.uuid(lid))
    if not hmac.compare_digest(row['binding_hash'], c.digest(request.cookies.get(browser_cookie('__Host-kallah_login'), ''))):
        c.fail()
    if csrf_required and not hmac.compare_digest(row['csrf_hash'], c.digest(request.headers.get('X-CSRF-Token', ''))):
        c.fail('CSRF_REQUIRED', 403, 'Refresh the browser sign-in request')
    return row


def login_binding(row, decision):
    return {'login_id': row['login_id'], 'browser_binding': row['binding_hash'],
            'metadata': row['metadata'], 'expires_at': row['expires_at'], 'decision': decision}


def login_challenge(db, actor, lid, decision):
    if decision not in ('confirm', 'reject'):
        c.fail('INVALID_INPUT', 400, 'Choose confirm or reject')
    row = one(db, t.logins, t.logins.c.login_id == c.uuid(lid))
    if row['status'] != 'pending' or row['expires_at'] <= c.now():
        c.fail('LOGIN_EXPIRED', 409, 'Browser sign-in is no longer pending')
    return challenge(db, actor['installation_id'], actor['session_id'], 'login.' + decision,
                     lid, login_binding(row, decision), '/browser-login/' + lid + '/' + decision)


def confirm_login(db, actor, lid, body, decision):
    row = one(db, t.logins, t.logins.c.login_id == c.uuid(lid))
    if row['status'] != 'pending' or row['expires_at'] <= c.now():
        c.fail('LOGIN_EXPIRED', 409, 'Browser sign-in is no longer pending')
    proof(db, body, actor['installation_id'], actor['session_id'], 'login.' + decision,
          lid, login_binding(row, decision))
    result = {'login_id': lid, 'status': 'rejected', 'expires_at': row['expires_at']}
    values = dict(status='rejected', phone_id=actor['installation_id'])
    if decision == 'confirm':
        # Generate/reveal only after fresh signed proof; plaintext never persisted.
        code, verifier = c.code_verifier(secret(), 'login4', lid + ':' + row['binding_hash'], 4)
        values.update(status='confirmed', code_hash=verifier)
        result.update(status='confirmed', code=code)
    db.execute(update(t.logins).where(t.logins.c.login_id == lid).values(**values))
    audit(db, 'browser.login.' + decision, lid, actor=actor)
    return result


def attempt(db, table, id_column, row, expected_status, code, purpose, binding, digits):
    if (row['status'] != expected_status or row['expires_at'] <= c.now()
            or row['attempts'] >= 3):
        return ApiError(409, 'CODE_UNAVAILABLE', 'Request expired, rejected or consumed')
    if row['next_attempt'] > c.now():
        return ApiError(429, 'RATE_LIMITED', 'Wait before retrying the code')
    if not c.code_matches(secret(), purpose, binding, code, row['code_hash'], digits):
        tries = row['attempts'] + 1
        db.execute(update(table).where(id_column == row[id_column.name]).values(
            attempts=tries, next_attempt=c.now() + (2 ** tries),
            status='locked' if tries >= 3 else row['status']))
        audit(db, purpose + '.failed', row[id_column.name], 'denied')
        return ApiError(401, 'INVALID_CODE', 'Incorrect code')
    return None


def verify_login(db, body):
    row = bound_login(db, body.get('login_id'), True)
    error = attempt(db, t.logins, t.logins.c.login_id, row, 'confirmed', body.get('code'),
                    'login4', row['login_id'] + ':' + row['binding_hash'], 4)
    if error:
        return error
    device(db, row['phone_id'])
    db.execute(update(t.logins).where(t.logins.c.login_id == row['login_id']).values(status='consumed', code_hash=None))
    result = new_session(db, 'browser', row['phone_id'], row['metadata'])
    audit(db, 'browser.session', result['session_id'])
    return result


def pos_secret_code_binding(row):
    return ':'.join(str(row[key]) for key in (
        'request_id', 'session_id', 'device_id', 'tenant_id',
        'branch_id', 'user_id', 'expires_at'))


def pos_secret_access_visible(row):
    return {
        'request_id': row['request_id'],
        'device_id': row['device_id'],
        'tenant_id': row['tenant_id'],
        'branch_id': row['branch_id'],
        'user_id': row['user_id'],
        'role_code': row['role_code'],
        'access_mode': 'recovery' if UUID(row['session_id']).version == 5 else 'active',
        'status': 'expired' if row['expires_at'] <= c.now() and row['status'] == 'pending'
                  else row['status'],
        'created_at': row['created_at'],
        'expires_at': row['expires_at'],
    }


def create_pos_secret_access(db, actor):
    # Bind to a server-verified POS session or isolated recovery identity.
    # Never trust a client-supplied device/user/tenant identifier.
    required = ('session_id', 'device_id', 'tenant_id', 'branch_id', 'user_id')
    if any(type(actor.get(key)) is not int or actor[key] <= 0
           for key in required[1:]) or not isinstance(actor.get('role_code'), str):
        c.fail('DEVICE_SESSION_REQUIRED', 401, 'An active POS device session is required')
    sid = c.uuid(actor.get('session_id'))
    if actor['role_code'] not in ('owner', 'manager', 'senior_employee', 'employee'):
        c.fail('DEVICE_SESSION_REQUIRED', 401, 'An active POS user session is required')

    existing = db.execute(select(t.pos_secret_access).where(
        t.pos_secret_access.c.session_id == sid,
        t.pos_secret_access.c.status == 'pending',
        t.pos_secret_access.c.expires_at > c.now()
    ).with_for_update()).mappings().first()
    if existing:
        return pos_secret_access_visible(existing)

    count = db.execute(select(func.count()).select_from(t.pos_secret_access).where(
        t.pos_secret_access.c.status.in_(['pending', 'confirmed']),
        t.pos_secret_access.c.expires_at > c.now()
    )).scalar_one()
    if count >= 3:
        c.fail('SECRET_ACCESS_QUEUE_FULL', 429,
               'Resolve existing POS Secret Access requests before retrying')

    stamp = c.now()
    row = {
        'request_id': c.uid(),
        'session_id': sid,
        'device_id': actor['device_id'],
        'tenant_id': actor['tenant_id'],
        'branch_id': actor['branch_id'],
        'user_id': actor['user_id'],
        'role_code': actor['role_code'],
        'status': 'pending',
        'code_hash': None,
        'phone_id': None,
        'attempts': 0,
        'next_attempt': 0,
        'expires_at': stamp + 90,
        'created_at': stamp,
        'confirmed_at': None,
        'consumed_at': None,
    }
    db.execute(insert(t.pos_secret_access).values(**row))
    audit(db, 'pos.secret_access.requested', row['request_id'], 'pending', actor)
    return pos_secret_access_visible(row)


def pending_pos_secret_access(db, actor):
    rows = db.execute(select(t.pos_secret_access).where(
        t.pos_secret_access.c.status == 'pending',
        t.pos_secret_access.c.expires_at > c.now()
    ).order_by(t.pos_secret_access.c.created_at).limit(3)).mappings()
    return {'items': [pos_secret_access_visible(row) for row in rows]}


def pos_secret_access_binding(row, decision):
    return {
        'request_id': row['request_id'],
        'pos_session_id': row['session_id'],
        'device_id': row['device_id'],
        'tenant_id': row['tenant_id'],
        'branch_id': row['branch_id'],
        'user_id': row['user_id'],
        'role_code': row['role_code'],
        'expires_at': row['expires_at'],
        'decision': decision,
    }


def pos_secret_access_challenge(db, actor, request_id, decision):
    if decision not in ('confirm', 'reject'):
        c.fail('INVALID_INPUT', 400, 'Choose confirm or reject')
    rid = c.uuid(request_id)
    row = one(db, t.pos_secret_access, t.pos_secret_access.c.request_id == rid)
    if row['status'] != 'pending' or row['expires_at'] <= c.now():
        c.fail('SECRET_ACCESS_EXPIRED', 409, 'POS Secret Access request is no longer pending')
    return challenge(
        db, actor['installation_id'], actor['session_id'],
        'pos-secret.' + decision, rid,
        pos_secret_access_binding(row, decision),
        '/pos-secret-access/' + rid + '/' + decision,
    )


def decide_pos_secret_access(db, actor, request_id, body, decision):
    rid = c.uuid(request_id)
    row = one(db, t.pos_secret_access, t.pos_secret_access.c.request_id == rid)
    if row['status'] != 'pending' or row['expires_at'] <= c.now():
        c.fail('SECRET_ACCESS_EXPIRED', 409, 'POS Secret Access request is no longer pending')
    proof(
        db, body, actor['installation_id'], actor['session_id'],
        'pos-secret.' + decision, rid,
        pos_secret_access_binding(row, decision),
    )
    if decision == 'reject':
        db.execute(update(t.pos_secret_access).where(
            t.pos_secret_access.c.request_id == rid
        ).values(status='rejected', phone_id=actor['installation_id'],
                 consumed_at=c.now()))
        audit(db, 'pos.secret_access.rejected', rid, 'rejected', actor)
        return {'request_id': rid, 'status': 'rejected'}

    code, verifier = c.code_verifier(
        secret(), 'pos-secret4', pos_secret_code_binding(row), 4)
    db.execute(update(t.pos_secret_access).where(
        t.pos_secret_access.c.request_id == rid
    ).values(status='confirmed', code_hash=verifier,
             phone_id=actor['installation_id'], confirmed_at=c.now()))
    audit(db, 'pos.secret_access.confirmed', rid, 'completed', actor)
    return {
        'request_id': rid,
        'status': 'confirmed',
        'code': code,
        'expires_at': row['expires_at'],
    }


def verify_pos_secret_access(db, actor, body):
    rid = c.uuid(body.get('request_id'))
    row = one(db, t.pos_secret_access, t.pos_secret_access.c.request_id == rid)
    matches = all(row[key] == actor.get(key) for key in (
        'session_id', 'device_id', 'tenant_id', 'branch_id', 'user_id'))
    if not matches:
        c.fail('CODE_UNAVAILABLE', 409,
               'Request does not belong to this POS device session')
    error = attempt(
        db, t.pos_secret_access, t.pos_secret_access.c.request_id,
        row, 'confirmed', body.get('code'), 'pos-secret4',
        pos_secret_code_binding(row), 4,
    )
    if error:
        return error
    if not row.get('phone_id'):
        c.fail('CODE_UNAVAILABLE', 409, 'Admin phone confirmation is required')
    device(db, row['phone_id'])
    db.execute(update(t.pos_secret_access).where(
        t.pos_secret_access.c.request_id == rid
    ).values(status='consumed', code_hash=None, consumed_at=c.now()))
    audit(db, 'pos.secret_access.verified', rid, 'completed', actor)
    return {'request_id': rid, 'verified': True, 'status': 'consumed'}


def public_change(payload):
    """Never expose password hashes or password material in approval listings/signatures."""
    change = json.loads(payload) if isinstance(payload, str) else dict(payload)
    # Only the verified image digest belongs on the phone and approval screens.
    change.pop('_shop_image', None)
    fields = dict(change.get('changes') or {})
    if '_password_hash' in fields:
        fields.pop('_password_hash')
        fields['password_configured'] = True
    return {**change, 'changes': fields}


def visible_approval(row):
    return {'approval_id': row['approval_id'], 'session_id': row['session_id'],
            'digest': row['digest'], 'change': public_change(row['payload']),
            'status': 'expired' if row['expires_at'] <= c.now() and row['status'] in ('pending', 'confirmed') else row['status'],
            'expires_at': row['expires_at'], 'created_at': row['created_at'],
            'result': json.loads(row['result']) if row['result'] else None}


PRINT_RESOURCES = ('vcard-template', 'vcard-batch', 'vcard-print-sale', 'vcard-print-payment')
SHOP_RESOURCES = ('vcard-products', 'vcard-dispatch', 'vcard-stand-sale', *PRINT_RESOURCES)


def vcard_shop(actor, action, *args):
    """The DEV overlay owns the VCard store. Never share customer auth or DB credentials."""
    import os
    if (os.getenv('KALLAH_DEPLOY_ENV') != 'dev' or os.getenv('R2_BUCKET') != 'kallah-dev'
            or request.headers.get('X-Kallah-Env') != 'dev'
            or request.headers.get('X-Kallah-Admin-UI') != 'scoped'
            or actor['kind'] != 'browser' or actor['admin_id'] != 1):
        c.fail('SHOP_SCOPE', 403, 'Open the DEV Admin workspace')
    try:
        from vCard.model import Denied
        from vCard.shop import manager
        store = manager.connect()
    except Exception:
        c.fail('SHOP_OFFLINE', 503, 'VCard Shop is not configured')
    try:
        # Keep the optional renderer and its dependencies off legacy Shop paths.
        if action in ('print', 'download') or (action in ('prepare', 'execute') and args[0]['resource'] in PRINT_RESOURCES):
            from vCard.shop import printing
            return {'print':printing.view, 'download':printing.download,
                    'prepare':printing.prepare, 'execute':printing.execute}[action](store, *args)
        return {'read':manager.read, 'prepare':manager.prepare, 'execute':manager.execute}[action](store, *args)
    except Denied as exc:
        message = {
            'PRINT_PNG':'Use one static PNG, up to 20 MB and 16 MP, 8 bits per channel or lower.',
            'PRINT_URL':'Enter a valid HTTP or HTTPS website URL.',
            'PRINT_COLOR':'Choose valid QR colours.',
            'PRINT_GEOMETRY':'Keep the four corners inside the image, clockwise, without crossing.',
            'PRINT_MARGIN':'Use a margin from 0 to 24 modules.',
            'PRINT_DENSITY':'Enlarge the QR. Each module needs at least three output pixels.',
            'PRINT_SCAN':'Scan failed. Increase size or contrast, use a solid background and leave four clear modules.',
            'PRINT_ID':'Choose a registered print record.',
            'PRINT_TEMPLATE':'Select an available template.',
            'PRINT_DUPLICATE':'Remove duplicate URLs or visiting IDs.',
            'PRINT_QUANTITY':'Select between 1 and 1,000 links per batch.',
            'PRINT_DESIGN':'Choose a registered design number.',
            'PRINT_MONEY':'Check totals, payment and print costs.',
            'PRINT_UNAVAILABLE':'Select verified, unsold images. Complete all files before ZIP download.',
            'PRINT_CHANGED':'This print request changed or expired. Refresh and review it.',
            'PRINT_ORDER':'Match the order design, product type and linked VCard before printing.',
            'PRINT_DEALER':'Enter the wholesale dealer name.',
            'PRINT_CHANNEL':'Check the sales channel and marketplace name.',
            'STALE_REVISION':'Another edit was saved. Refresh and review the latest version.',
            'TRANSITION':'Refresh the order and check its current status.',
            'TRACKING':'Enter a courier and a valid tracking ID.',
            'PHOTO':'Choose a smaller product photo.',
            'NO_CHANGE':'There are no changes to save.',
            'NOT_FOUND':'This order has no parcel or is unavailable.',
            'WAIT':'Too many key requests. Try again in five minutes.',
            'VISITING_ID':'Enter a visiting ID such as ABC-234.',
            'STAND_MISSING':'Stand not found. Refresh the inventory.',
            'KEY_RETIRED':'This key is no longer available. Refresh the inventory.',
            'KEY_OFFLINE':'No matching private key was found. Check the operator batch file.',
            'ORDER_REFERENCE':'Use a unique 3–90 character order line reference.',
            'DUPLICATE_SALE':'This sale reference is in use. Enter a unique order line reference.',
            'NOT_IN_STOCK':'This stand is no longer in stock. Refresh the inventory.',
            'ADDRESS_UNAVAILABLE':'The delivery address cannot be opened.',
        }.get(exc.code, 'Check the submitted Shop details.')
        c.fail(exc.code, exc.status, message)
    except Exception:
        c.fail('SHOP_OFFLINE', 503, 'Shop unavailable. Check the latest record before retrying.')


def stage(db, actor, body):
    from .management import prepare
    idem = c.uuid(body.get('idempotency_key'))
    request_hash = c.digest(c.canonical(body))
    old = db.execute(select(t.approvals).where(t.approvals.c.session_id == actor['session_id'],
        t.approvals.c.idempotency_key == idem).with_for_update()).mappings().first()
    if old:
        if old['request_hash'] != request_hash:
            c.fail('IDEMPOTENCY_CONFLICT', 409, 'Request key already used for another change')
        return visible_approval(old)
    pending = db.execute(select(func.count()).select_from(t.approvals).where(
        t.approvals.c.status.in_(['pending', 'confirmed']), t.approvals.c.expires_at > c.now())).scalar_one()
    if pending >= 20:
        c.fail('QUEUE_FULL', 429, 'Resolve existing pending changes')
    payload = c.canonical(vcard_shop(actor, 'prepare', body)
                          if body.get('resource') in SHOP_RESOURCES else prepare(db, body))
    row = dict(approval_id=c.uid(), session_id=actor['session_id'], idempotency_key=idem,
        request_hash=request_hash, payload=payload, digest=c.digest(payload), status='pending',
        attempts=0, next_attempt=0, expires_at=c.now() + 120, created_at=c.now(), result=None)
    db.execute(insert(t.approvals).values(**row))
    audit(db, 'change.staged', row['approval_id'], 'pending', actor)
    return visible_approval(row)


def approval_binding(row, decision, reason):
    return {'approval_id': row['approval_id'], 'digest': row['digest'],
            'change': public_change(row['payload']), 'initiating_session': row['session_id'],
            'expires_at': row['expires_at'], 'decision': decision, 'reason': reason}


def decision_values(body):
    decision, reason = body.get('decision'), body.get('reason', '')
    if decision not in ('approve', 'reject') or not isinstance(reason, str) or len(reason) > 300:
        c.fail('INVALID_INPUT', 400, 'Invalid decision or reason')
    if decision == 'reject' and not reason.strip():
        c.fail('REASON_REQUIRED', 400, 'Rejection reason required')
    return decision, reason.strip()


def pending_approval(db, aid):
    row = one(db, t.approvals, t.approvals.c.approval_id == c.uuid(aid))
    if row['status'] != 'pending' or row['expires_at'] <= c.now():
        c.fail('APPROVAL_UNAVAILABLE', 409, 'Change is no longer pending')
    active_session(db, row['session_id'])
    return row


def approval_challenge(db, actor, aid, body):
    row = pending_approval(db, aid)
    decision, reason = decision_values(body)
    return challenge(db, actor['installation_id'], actor['session_id'], 'change.' + decision,
        aid, approval_binding(row, decision, reason), '/approvals/' + aid + '/decide')


def execute_change(db, row, actor):
    from .management import execute
    if c.digest(row['payload']) != row['digest']:
        c.fail('PAYLOAD_MISMATCH', 409, 'Immutable change digest mismatch')
    # Nested transaction ensures even an SQL error cannot commit partial business writes.
    try:
        with db.begin_nested():
            change = json.loads(row['payload'])
            result = (vcard_shop(actor, 'execute', change, row['approval_id'])
                      if change['resource'] in SHOP_RESOURCES else execute(db, change))
    except (ApiError, IntegrityError) as error:
        if isinstance(error, IntegrityError):
            error = ApiError(409, 'CONSTRAINT_CONFLICT', 'Conflicting record or dependency; refresh before a new request')
        db.execute(update(t.approvals).where(t.approvals.c.approval_id == row['approval_id']).values(
            status='failed', code_hash=None, result=c.canonical({'code': error.code})))
        audit(db, 'change.failed', row['approval_id'], 'failed', actor)
        return error
    safe_result = {k: v for k, v in result.items() if k != 'one_time_key'}
    db.execute(update(t.approvals).where(t.approvals.c.approval_id == row['approval_id']).values(
        status='completed', code_hash=None, result=c.canonical(safe_result)))
    audit(db, 'change.committed', row['approval_id'], actor=actor)
    return {'approval_id': row['approval_id'], 'status': 'completed', **result}


def decide(db, actor, aid, body):
    row = pending_approval(db, aid)
    decision, reason = decision_values(body)
    # Only a change initiated by this same mobile session can use delegation.
    # Browser requests always require fresh enrolled-key proof, including OTPs.
    proof(db, body, actor['installation_id'], actor['session_id'], 'change.' + decision,
          aid, approval_binding(row, decision, reason),
          allow_step_up=row['session_id'] == actor['session_id'] and actor['kind'] == 'mobile')
    if decision == 'reject':
        db.execute(update(t.approvals).where(t.approvals.c.approval_id == aid).values(
            status='rejected', phone_id=actor['installation_id'], result=c.canonical({'reason': reason})))
        audit(db, 'change.rejected', aid, 'rejected', actor)
        return {'approval_id': aid, 'status': 'rejected'}
    initiator = active_session(db, row['session_id'])
    if initiator['kind'] == 'mobile':
        if initiator['installation_id'] != actor['installation_id'] or initiator['session_id'] != actor['session_id']:
            c.fail('INITIATING_PHONE_REQUIRED', 403, 'Confirm this change on its initiating phone session')
        return execute_change(db, row, actor)
    code, verifier = c.code_verifier(secret(), 'modify6', aid + ':' + row['session_id'] + ':' + row['digest'], 6)
    db.execute(update(t.approvals).where(t.approvals.c.approval_id == aid).values(
        status='confirmed', code_hash=verifier, phone_id=actor['installation_id']))
    audit(db, 'change.phone_confirmed', aid, 'pending', actor)
    return {'approval_id': aid, 'status': 'confirmed', 'code': code, 'expires_at': row['expires_at']}


def commit_browser(db, actor, aid, body):
    row = one(db, t.approvals, t.approvals.c.approval_id == c.uuid(aid))
    if actor['kind'] != 'browser' or row['session_id'] != actor['session_id']:
        c.fail()
    error = attempt(db, t.approvals, t.approvals.c.approval_id, row, 'confirmed', body.get('code'),
        'modify6', aid + ':' + row['session_id'] + ':' + row['digest'], 6)
    if error:
        return error
    device(db, row['phone_id'])
    result = execute_change(db, row, actor)
    # Browser approval commits may return a one-time device installation key
    # for the existing device flow. LICENSE activation keys, however, must
    # never be disclosed to browsers: they are recoverable only on a freshly
    # biometric-signed enrolled Admin phone.
    if isinstance(result, dict) and isinstance(result.get('one_time_key'), dict):
        if result['one_time_key'].get('type') == 'license_activation':
            result.pop('one_time_key', None)
    return result
