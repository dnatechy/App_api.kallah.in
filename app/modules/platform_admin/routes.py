"""HTTPS-only, narrow CORS Platform Admin routes and scoped workspace operations."""
from functools import wraps
from flask import g, Blueprint, request, current_app, make_response
from sqlalchemy import select, update, func
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
from app.core.errors import ApiError
from app.core.response import success, failure
from . import service as s, tables as t, crypto as c, management as m

blueprint = Blueprint('platform_admin', __name__)


def origins():
    return current_app.config['ADMIN_ALLOWED_ORIGINS']


@blueprint.before_request
def boundary():
    origin = request.headers.get('Origin')
    if origin and origin not in origins():
        c.fail('ORIGIN_DENIED', 403, 'Browser origin is not allowed')
    if request.method == 'OPTIONS':
        if not origin:
            c.fail('ORIGIN_DENIED', 403, 'Browser origin required')
        return '', 204
    if not current_app.config.get('PLATFORM_ADMIN_ENABLED'):
        c.fail('ADMIN_DISABLED', 503, 'Platform Admin is not enabled')
    s.secret()
    if not request.is_secure:
        c.fail('HTTPS_REQUIRED', 403, 'HTTPS is required')
    # Keep all print transfers below the 2 MiB gateway cap.
    maximum = 60000 if request.endpoint == 'platform_admin.shop_product_approval' else 32768
    if request.endpoint in ('platform_admin.print_approval', 'platform_admin.print_chunk',
                            'platform_admin.print_template'):
        maximum = 2 * 1024 * 1024
    if request.content_length and request.content_length > maximum:
        c.fail('REQUEST_TOO_LARGE', 413, 'Admin request exceeds the size limit')
    if request.method not in ('GET', 'HEAD') and not request.headers.get('Authorization', '').startswith('Bearer '):
        if request.path not in ('/api/v1/admin/mobile/challenge', '/api/v1/admin/mobile/session') and not origin:
            c.fail('ORIGIN_REQUIRED', 403, 'Browser origin required')


@blueprint.before_request
def workspace():
    s.workspace_identity()


@blueprint.after_request
def cors(response):
    origin = request.headers.get('Origin')
    if origin in origins():
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-CSRF-Token, Authorization, X-Kallah-Env, X-Kallah-Admin-UI'
        response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PATCH, OPTIONS'
        response.headers['Vary'] = 'Origin'
    if request.path.endswith('/logout') and response.status_code == 200:
        issuer = getattr(g, 'workspace_issuer', None)
        if issuer:
            import requests
            try:
                revoked = requests.post('https://api.kallah.in/' + issuer + '/api/v1/admin/logout',
                    headers={'X-Kallah-Env': issuer, 'X-Kallah-Admin-UI': 'scoped',
                             'Origin': request.headers['Origin'],
                             'X-CSRF-Token': g.workspace_identity['csrf_token']},
                    cookies={'__Host-kallah_workspace':request.cookies['__Host-kallah_workspace']},
                    allow_redirects=False, timeout=(3,5))
                if revoked.status_code not in (200,401):
                    response.status_code=503
            except requests.RequestException:
                response.status_code=503
        cookie(response, '__Host-kallah_admin', '', 0)
    response.headers['Cache-Control'] = 'no-store'
    return response


@blueprint.errorhandler(SQLAlchemyError)
def database_error(error):
    if isinstance(error, IntegrityError):
        return failure('CONSTRAINT_CONFLICT', 'A conflicting record or dependency prevents this change', 409)
    return failure('ADMIN_UNAVAILABLE', 'Platform Admin database setup or connection is unavailable', 503)


@blueprint.errorhandler(RuntimeError)
def configuration_error(error):
    return failure('ADMIN_UNAVAILABLE', 'Platform Admin setup is incomplete', 503)


def body():
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        c.fail('INVALID_JSON', 400, 'A JSON object is required')
    return value


def reply(value, status=200):
    # Returned errors are raised AFTER the transaction commits failed-attempt state.
    if isinstance(value, ApiError):
        raise value
    return success(value, status)


def cookie(response, name, value, seconds):
    response.set_cookie(s.browser_cookie(name), value, max_age=seconds, secure=True, httponly=True, samesite='Strict', path='/')


def budget(category):
    s.limit(category, request.remote_addr or 'unknown')  # Never trust arbitrary X-Forwarded-For.


def authenticated(mobile=False):
    def decorate(fn):
        @wraps(fn)
        def call(*args, **kwargs):
            if request.method != 'GET':
                category = 'modification-code' if request.path.endswith('/commit') else 'authenticated-write'
                # An edit includes a QR preview and possibly several PNG chunks.
                # Keep those requests separate from approval and code attempt limits.
                if fn.__name__ == 'print_template':
                    category = 'print-template'
                elif fn.__name__ == 'print_chunk':
                    category = 'print-chunk'
                elif fn.__name__ == 'print_operation' and kwargs.get('action') == 'symbol':
                    category = 'print-symbol'
                budget(category)
            with s.transaction() as db:
                actor = s.authenticate(db, mobile)
                result = fn(db, actor, *args, **kwargs)
            return result if isinstance(result, current_app.response_class) else reply(result)
        return call
    return decorate


@blueprint.post('/mobile/challenge')
def mobile_challenge():
    budget('mobile-auth')
    with s.transaction() as db:
        result = s.mobile_challenge(db, body())
    return reply(result)


@blueprint.post('/mobile/session')
def mobile_session():
    budget('mobile-auth')
    with s.transaction() as db:
        result = s.mobile_session(db, body())
    return reply(result)


@blueprint.post('/mobile/step-up/challenge')
@authenticated(mobile=True)
def mobile_step_up_challenge(db, actor):
    return s.step_up_challenge(db, actor, body())


@blueprint.post('/mobile/step-up')
@authenticated(mobile=True)
def mobile_step_up(db, actor):
    return s.refresh_step_up(db, actor, body())


@blueprint.get('/me')
@authenticated()
def me(db, actor):
    phone = s.device(db, actor['installation_id'])
    return {'admin_id': '1', 'role': 'platform_admin', 'kind': actor['kind'],
            'session_id': actor['session_id'], 'installation_id': actor['installation_id'],
            'fingerprint': phone['fingerprint'], 'expires_at': actor['expires_at'],
            'csrf_token': s.csrf(actor['session_id'])}


@blueprint.post('/logout')
@blueprint.post('/mobile/logout')
@blueprint.post('/browser-login/logout')
@authenticated()
def logout(db, actor):
    db.execute(update(t.sessions).where(t.sessions.c.session_id == actor['session_id']).values(revoked_at=c.now()))
    s.audit(db, 'session.logout', actor['session_id'], actor=actor)
    return {'status': 'revoked'}


@blueprint.post('/browser-login/start')
def start():
    budget('browser-login')
    metadata = ''.join(ch for ch in request.headers.get('User-Agent', '') if 32 <= ord(ch) < 127)[:200]
    # Metadata is descriptive only, never an identity/authorization factor.
    with s.transaction() as db:
        result, binding = s.start_login(db, metadata)
    response = make_response(*success(result))
    cookie(response, '__Host-kallah_login', binding, 90)
    return response


@blueprint.post('/browser-login/verify')
def verify():
    budget('browser-code')
    with s.transaction() as db:
        result = s.verify_login(db, body())
    if isinstance(result, ApiError):
        raise result
    token = result.pop('token')
    response = make_response(*success(result))
    if request.headers.get('X-Kallah-Admin-UI') == 'scoped':
        from app.core.database import current_db_env
        token = current_db_env() + '.' + token
    cookie(response, '__Host-kallah_admin', token, 28800)
    cookie(response, '__Host-kallah_login', '', 0)
    return response


@blueprint.get('/browser-login/status')
def login_status():
    with s.transaction() as db:
        row = s.bound_login(db, request.args.get('login_id'))
        result = {k: row[k] for k in ('login_id', 'status', 'expires_at')}
        if row['expires_at'] <= c.now() and row['status'] not in ('consumed', 'rejected'):
            result['status'] = 'expired'
    return reply(result)


@blueprint.get('/browser-login/pending')
@authenticated(mobile=True)
def pending_logins(db, actor):
    rows = db.execute(select(t.logins.c.login_id, t.logins.c.metadata, t.logins.c.expires_at).where(
        t.logins.c.status == 'pending', t.logins.c.expires_at > c.now()).order_by(t.logins.c.created_at).limit(3)).mappings()
    return {'items': [dict(row) for row in rows]}


@blueprint.post('/browser-login/<lid>/challenge')
@authenticated(mobile=True)
def login_challenge(db, actor, lid):
    return s.login_challenge(db, actor, lid, body().get('decision'))


@blueprint.post('/browser-login/<lid>/confirm')
@authenticated(mobile=True)
def confirm(db, actor, lid):
    return s.confirm_login(db, actor, lid, body(), 'confirm')


@blueprint.post('/browser-login/<lid>/reject')
@authenticated(mobile=True)
def reject(db, actor, lid):
    return s.confirm_login(db, actor, lid, body(), 'reject')


@blueprint.get('/pos-secret-access/pending')
@authenticated(mobile=True)
def pending_pos_secret_access(db, actor):
    from app.modules.v05.identity import pending
    result = s.pending_pos_secret_access(db, actor)
    result['items'].extend(pending(db))
    return result


@blueprint.post('/pos-secret-access/<rid>/challenge')
@authenticated(mobile=True)
def pos_secret_access_challenge(db, actor, rid):
    from app.modules.v05.identity import approval
    login = approval(db, actor, rid, body().get('decision'))
    if login is not None:
        return login
    return s.pos_secret_access_challenge(db, actor, rid, body().get('decision'))


@blueprint.post('/pos-secret-access/<rid>/confirm')
@authenticated(mobile=True)
def pos_secret_access_confirm(db, actor, rid):
    from app.modules.v05.identity import approval
    login = approval(db, actor, rid, 'confirm', body())
    if login is not None:
        return login
    return s.decide_pos_secret_access(db, actor, rid, body(), 'confirm')


@blueprint.post('/pos-secret-access/<rid>/reject')
@authenticated(mobile=True)
def pos_secret_access_reject(db, actor, rid):
    from app.modules.v05.identity import approval
    login = approval(db, actor, rid, 'reject', body())
    if login is not None:
        return login
    return s.decide_pos_secret_access(db, actor, rid, body(), 'reject')


@blueprint.get('/sessions')
@authenticated(mobile=True)
def sessions(db, actor):
    rows = db.execute(select(t.sessions.c.session_id, t.sessions.c.kind, t.sessions.c.metadata,
        t.sessions.c.created_at, t.sessions.c.last_seen, t.sessions.c.expires_at, t.sessions.c.revoked_at)
        .where(t.sessions.c.revoked_at.is_(None), t.sessions.c.expires_at > c.now()).order_by(t.sessions.c.created_at.desc()).limit(50)).mappings()
    return {'items': [dict(r) for r in rows]}


@blueprint.post('/sessions/<sid>/challenge')
@authenticated(mobile=True)
def revoke_challenge(db, actor, sid):
    s.active_session(db, c.uuid(sid))
    return s.challenge(db, actor['installation_id'], actor['session_id'], 'session.revoke', sid,
                       {'session_id': sid}, '/sessions/' + sid + '/revoke')


@blueprint.post('/sessions/<sid>/revoke')
@authenticated(mobile=True)
def revoke(db, actor, sid):
    s.proof(db, body(), actor['installation_id'], actor['session_id'], 'session.revoke', sid, {'session_id': sid}, allow_step_up=True)
    db.execute(update(t.sessions).where(t.sessions.c.session_id == sid).values(revoked_at=c.now()))
    s.audit(db, 'session.revoke', sid, actor=actor)
    return {'status': 'revoked'}


@blueprint.get('/dashboard')
@authenticated()
def dashboard(db, actor):
    return m.dashboard(db)


@blueprint.get('/system/providers')
@authenticated()
def providers(db, actor):
    return {'database': 'connected', 'r2': 'not_probed', 'admin_enabled': True,
            'schema_version': 5, 'timestamp': c.now()}


@blueprint.get('/audit')
@authenticated()
def audit(db, actor):
    page = m.number(request.args.get('page', 1))
    if page > 10000:
        c.fail('INVALID_INPUT', 400, 'Page out of range')
    size = min(m.number(request.args.get('page_size', 20)), 50)
    query = select(t.audit)
    count_query = select(func.count()).select_from(t.audit)
    clauses = []
    if request.args.get('status'):
        clauses.append(t.audit.c.outcome == request.args['status'][:16])
    if request.args.get('q'):
        from sqlalchemy import or_
        term = request.args['q'][:100].replace('!', '!!').replace('%','!%').replace('_','!_')
        clauses.append(or_(*(column.like('%'+term+'%', escape='!') for column in
            (t.audit.c.event, t.audit.c.target_id, t.audit.c.request_id, t.audit.c.session_id, t.audit.c.installation_id))))
    rows = db.execute(query.where(*clauses).order_by(t.audit.c.created_at.desc(), t.audit.c.audit_id).limit(size).offset((page-1)*size)).mappings()
    total = db.execute(count_query.where(*clauses)).scalar_one()
    return {'items': [dict(r) for r in rows], 'page': page, 'page_size': size, 'total': total}




def _license_reveal_binding(row):
    # Bind proof to this exact key digest; rotation invalidates older challenges.
    if row.get('status') in ('revoked', 'deleted'):
        c.fail('LICENSE_INACTIVE', 409, 'Archived/revoked license cannot reveal a key')
    return {'license_id': str(row['license_id']),
            'key_revision': c.mac(s.secret(), 'license-reveal',
                                  str(row['license_id']),
                                  bytes(row['activation_key_digest']).hex())}


@blueprint.post('/licenses/<int:license_id>/reveal-challenge')
@authenticated(mobile=True)
def license_reveal_challenge(db, actor, license_id):
    row = s.one(db, m.licenses, m.licenses.c.license_id == license_id)
    if row['activation_key_wrapped'] is None:
        c.fail('LEGACY_KEY_NOT_RECOVERABLE', 409,
               'This key was previously stored as a one-way digest. '
               'Use approved license key rotation before attempting reveal.')
    return s.challenge(db, actor['installation_id'], actor['session_id'],
                       'license.reveal', str(license_id),
                       _license_reveal_binding(row),
                       '/licenses/' + str(license_id) + '/reveal')


@blueprint.post('/licenses/<int:license_id>/reveal')
@authenticated(mobile=True)
def license_reveal(db, actor, license_id):
    from .license_key_vault import unwrap_license_key
    row = s.one(db, m.licenses, m.licenses.c.license_id == license_id)
    if row['activation_key_wrapped'] is None:
        c.fail('LEGACY_KEY_NOT_RECOVERABLE', 409,
               'Legacy key unavailable; use a separately approved rotation.')
    s.proof(db, body(), actor['installation_id'], actor['session_id'],
            'license.reveal', str(license_id), _license_reveal_binding(row))
    value = unwrap_license_key(row['activation_key_wrapped'],
                               row['activation_key_digest'],
                               row['license_id'], row['tenant_id'], row['branch_id'])
    s.audit(db, 'license.key.revealed', str(license_id), actor=actor)
    return {'license_id': str(license_id), 'activation_key': value,
            'display_seconds': 30}


@blueprint.post('/approvals')
@authenticated()
def stage(db, actor):
    return s.stage(db, actor, body())


@blueprint.get('/approvals')
@blueprint.get('/approvals/pending')
@authenticated()
def approvals(db, actor):
    query = select(t.approvals)
    if actor['kind'] != 'mobile':
        query = query.where(t.approvals.c.session_id == actor['session_id'])
    if request.path.endswith('/pending'):
        query = query.where(t.approvals.c.status == 'pending', t.approvals.c.expires_at > c.now())
    page = m.number(request.args.get('page', 1))
    rows = db.execute(query.order_by(t.approvals.c.created_at.desc()).limit(20).offset((page-1)*20)).mappings()
    return {'items': [s.visible_approval(row) for row in rows], 'page': page, 'page_size': 20}


@blueprint.get('/approvals/<aid>')
@authenticated()
def approval(db, actor, aid):
    row = s.one(db, t.approvals, t.approvals.c.approval_id == c.uuid(aid))
    if actor['kind'] != 'mobile' and row['session_id'] != actor['session_id']:
        c.fail()
    return s.visible_approval(row)


@blueprint.post('/approvals/<aid>/challenge')
@authenticated(mobile=True)
def approval_challenge(db, actor, aid):
    return s.approval_challenge(db, actor, aid, body())


@blueprint.post('/approvals/<aid>/decide')
@authenticated(mobile=True)
def decide(db, actor, aid):
    return s.decide(db, actor, aid, body())


@blueprint.post('/approvals/<aid>/commit')
@authenticated()
def commit(db, actor, aid):
    return s.commit_browser(db, actor, aid, body())


@blueprint.get('/tenants/next-code')
@authenticated()
def tenant_next_code(db, actor):
    return {'tenant_code': m.next_tenant_code(db),
            'note': 'Preview only; code is allocated atomically by the server on approval commit'}


@blueprint.get('/tenants/<tid>/branches')
@authenticated()
def tenant_branches(db, actor, tid):
    return m.listing(db, 'branches', {**request.args, 'tenant_id': tid})


@blueprint.get('/plans/overview')
@authenticated()
def plan_overview(db, actor):
    return m.commercial_plan_overview(db)


@blueprint.route('/plans/<pid>/entitlements', methods=['GET', 'PATCH'])
@authenticated()
def plan_entitlements(db, actor, pid):
    if request.method == 'GET':
        return m.listing(db, 'entitlements', {**request.args, 'plan_id': pid})
    value = body()
    target = str(m.number(pid)) + '~' + str(m.number(value.pop('feature_id', None)))
    return s.stage(db, actor, {**value, 'resource': 'entitlements', 'operation': 'update', 'target_id': target})


@blueprint.route('/<name>', methods=['GET', 'POST'])
@authenticated()
def collection(db, actor, name):
    if request.method == 'GET':
        return m.listing(db, name, request.args)
    return s.stage(db, actor, {**body(), 'resource': name, 'operation': 'create'})


@blueprint.route('/<name>/<target>', methods=['GET', 'PATCH'])
@authenticated()
def record(db, actor, name, target):
    if request.method == 'GET':
        record = m.detail(db, name, target)
        status_key = ('tenant_status' if name == 'tenants' else
                      'branch_status' if name == 'branches' else 'status')
        if record.get(status_key) == 'deleted':
            c.fail('NOT_FOUND', 404, 'Record not found')
        return record
    return s.stage(db, actor, {**body(), 'resource': name, 'operation': 'update', 'target_id': target})


@blueprint.post('/devices/register')
@authenticated()
def register_device(db, actor):
    return s.stage(db, actor, {**body(), 'resource': 'devices', 'operation': 'create'})


@blueprint.post('/licenses/<target>/renew')
@authenticated()
def renew(db, actor, target):
    return s.stage(db, actor, {**body(), 'resource': 'licenses', 'operation': 'update', 'target_id': target})


@blueprint.post('/licenses/<target>/rotate-key')
@blueprint.post('/devices/<target>/rotate-installation-key')
@authenticated()
def rotate(db, actor, target):
    name = 'licenses' if '/licenses/' in request.path else 'devices'
    return s.stage(db, actor, {**body(), 'resource': name, 'operation': 'rotate-key', 'target_id': target})


@blueprint.get('/permissions/effective')
@authenticated()
def effective_permissions(db, actor):
    return m.effective_permissions(db, request.args)


@blueprint.get('/branches/<int:branch_id>/owner-device-policy')
@authenticated()
def get_branch_owner_device_policy(db, actor, branch_id):
    return m.get_owner_device_policy(db, branch_id)


@blueprint.post('/branches/<int:branch_id>/owner-device-policy/challenge')
@authenticated(mobile=True)
def branch_owner_device_policy_challenge(db, actor, branch_id):
    payload = body()
    prepared = m.prepare_owner_device_policy(db, {
        'resource': 'owner-device-policy',
        'operation': 'update',
        'target_id': str(branch_id),
        'expected_revision': payload.get('expected_revision'),
        'changes': payload.get('changes'),
        'reason': payload.get('reason'),
    })
    binding = {
        'branch_id': str(branch_id),
        'expected_revision': prepared['expected_revision'],
        'changes': prepared['changes'],
        'reason': prepared['reason'],
    }
    return s.challenge(
        db, actor['installation_id'], actor['session_id'],
        'owner-device-policy.update', str(branch_id),
        binding, f'/branches/{branch_id}/owner-device-policy',
    )


@blueprint.post('/branches/<int:branch_id>/owner-device-policy')
@authenticated(mobile=True)
def update_branch_owner_device_policy(db, actor, branch_id):
    payload = body()
    prepared = m.prepare_owner_device_policy(db, {
        'resource': 'owner-device-policy',
        'operation': 'update',
        'target_id': str(branch_id),
        'expected_revision': payload.get('expected_revision'),
        'changes': payload.get('changes'),
        'reason': payload.get('reason'),
    })
    binding = {
        'branch_id': str(branch_id),
        'expected_revision': prepared['expected_revision'],
        'changes': prepared['changes'],
        'reason': prepared['reason'],
    }
    s.proof(
        db, payload, actor['installation_id'], actor['session_id'],
        'owner-device-policy.update', str(branch_id), binding, allow_step_up=True,
    )
    result = m.execute_owner_device_policy(
        db, prepared, actor_label=f"platform_admin:{actor['installation_id']}",
    )
    s.audit(db, 'branch.owner_device_policy.update', str(branch_id), 'completed', actor)
    return result['record']


@blueprint.post('/devices/<int:device_id>/sqlite-repair')
@authenticated()
def queue_device_sqlite_repair(db, actor, device_id):
    from app.modules.devices import service as device_service
    payload = body()
    result = device_service.admin_create_device_sqlite_repair(db, actor, device_id, payload)
    s.audit(db, 'device.sqlite_repair.queue', str(device_id), 'queued', actor)
    return result


@blueprint.post('/devices/<int:device_id>/db-snapshot')
@authenticated()
def queue_device_db_snapshot(db, actor, device_id):
    from app.modules.devices import service as device_service
    payload = body()
    result = device_service.admin_create_device_db_snapshot(db, actor, device_id, payload)
    s.audit(db, 'device.db_snapshot.queue', str(device_id), 'queued', actor)
    return result


@blueprint.get('/devices/<int:device_id>/commands')
@authenticated()
def list_device_commands(db, actor, device_id):
    from app.modules.devices import service as device_service
    try:
        limit = int(request.args.get('limit', '20'))
    except ValueError:
        limit = 20
    return device_service.admin_list_device_commands(db, device_id, limit=limit)


@blueprint.get('/devices/commands/<request_uid>')
@authenticated()
def get_device_command_status(db, actor, request_uid):
    from app.modules.devices import service as device_service
    return device_service.admin_get_device_command(db, request_uid)


from admin.sync.api import register as register_sync_console
register_sync_console(blueprint, authenticated, body)


@blueprint.get('/vcard-shop/<view>')
@authenticated()
def shop_workspace(db, actor, view):
    if view not in ('orders', 'detail', 'products'):
        c.fail('NOT_FOUND', 404, 'Unknown Shop view')
    result = s.vcard_shop(actor, 'read', view, request.args)
    if view == 'detail':
        s.audit(db, 'vcard.order.opened', result['receipt'], actor=actor)
    return result


@blueprint.post('/vcard-shop/orders')
@authenticated()
def shop_order_search(db, actor):
    # Keep customer numbers out of query strings, referrers and access logs.
    data = body()
    if not set(data) <= {'page', 'status', 'search'}:
        c.fail('INVALID_INPUT', 400, 'Unknown search field')
    return s.vcard_shop(actor, 'read', 'orders', data)


@blueprint.post('/vcard-shop/product-approval')
@authenticated()
def shop_product_approval(db, actor):
    data = body()
    if data.get('resource') != 'vcard-products':
        c.fail('INVALID_INPUT', 400, 'A VCard product is required')
    return s.stage(db, actor, data)


@blueprint.post('/vcard-shop/stands')
@blueprint.post('/vcard-shop/stand-detail')
@blueprint.post('/vcard-shop/stand-key')
@authenticated()
def shop_stands(db, actor):
    # Never include an activation key, mobile or search term in a URL or audit entry.
    view = request.path.rsplit('/', 1)[-1]
    data = body()
    result = s.vcard_shop(actor, 'read', view, data)
    if view != 'stands':
        event = 'vcard.stand.key' if view == 'stand-key' else 'vcard.stand.opened'
        s.audit(db, event, result['code'], actor=actor)
    return result


@blueprint.post('/vcard-shop/print/chunk')
@authenticated()
def print_chunk(db, actor):
    return s.vcard_shop(actor, 'print', 'chunk', {'session':actor['session_id'], 'block':body().get('block')})


def assemble_print_upload(actor, data):
    changes = data.get('changes')
    if isinstance(changes, dict) and 'chunks' in changes:
        if data['resource'] != 'vcard-template' or 'png' in changes:
            c.fail('INVALID_INPUT', 400, 'Unexpected attachment')
        changes['png'] = s.vcard_shop(actor, 'print', 'assemble',
                                      {'session':actor['session_id'], 'chunks':changes.pop('chunks')})


@blueprint.post('/vcard-shop/print/template')
@authenticated()
def print_template(db, actor):
    """Only template writes use the active DEV owner session as authorization."""
    data = body()
    changes = data.get('changes')
    revision = data.get('expected_revision')
    if (set(data) != {'target_id', 'expected_revision', 'changes'} or
            not isinstance(changes, dict) or type(revision) is not int or revision < 0):
        c.fail('INVALID_INPUT', 400, 'A template and its current revision are required')
    if 'delete' in changes:
        if not revision or changes.get('delete') is not True or len(changes) != 1:
            c.fail('INVALID_INPUT', 400, 'Choose one saved template to delete')
        event = 'archived'
    else:
        sources = {'png', 'chunks', 'source', 'original_sha256'}
        allowed = sources | {'name', 'design_id', 'category', 'url', 'qr', 'source_revision'}
        if set(changes) - allowed or len(sources.intersection(changes)) != 1:
            c.fail('INVALID_INPUT', 400, 'Choose one original for this template')
        event = 'updated' if revision else 'created'

    # Resource, operation, change reference and prepared data are server-owned.
    # Both steps use the same scoped Shop checks and versioned renderer as before.
    data.update(resource='vcard-template', operation='update' if revision else 'create')
    assemble_print_upload(actor, data)
    prepared = s.vcard_shop(actor, 'prepare', data)
    change_id = c.uid()
    result = s.vcard_shop(actor, 'execute', prepared, change_id)
    s.audit(db, 'vcard.template.' + event, result['target_id'], actor=actor)
    return result


@blueprint.post('/vcard-shop/print/approval')
@authenticated()
def print_approval(db, actor):
    data = body()
    if data.get('resource') not in s.PRINT_RESOURCES:
        c.fail('INVALID_INPUT', 400, 'A print request is required')
    assemble_print_upload(actor, data)
    return s.stage(db, actor, data)


@blueprint.post('/vcard-shop/print/<action>')
@authenticated()
def print_operation(db, actor, action):
    if action not in ('advance', 'symbol', 'history'):
        c.fail('NOT_FOUND', 404, 'Unknown print action')
    data = body()
    result = s.vcard_shop(actor, 'print', action, data)
    if action == 'advance':
        s.audit(db, 'vcard.print.render', data['id'], actor=actor)
    return result


@blueprint.get('/vcard-shop/print/<view>')
@authenticated()
def print_workspace(db, actor, view):
    if view not in ('templates', 'config', 'batch', 'sale'):
        c.fail('NOT_FOUND', 404, 'Unknown print view')
    result = s.vcard_shop(actor, 'print', view, request.args)
    if view != 'templates':
        s.audit(db, 'vcard.print.' + view, request.args['id'], actor=actor)
    return result


@blueprint.get('/vcard-shop/print/files/<which>/<key>/<int:seq>')
@authenticated()
def print_download(db, actor, which, key, seq):
    from io import BytesIO
    from flask import send_file
    data, name = s.vcard_shop(actor, 'download', which, key, seq)
    if which not in ('thumbnail', 'small'):
        s.audit(db, 'vcard.print.' + which, key, actor=actor)
    if which == 'zip':
        response = current_app.response_class(data, mimetype='application/zip')
        response.headers.set('Content-Disposition','attachment',filename=name)
    else:
        response = send_file(BytesIO(data), as_attachment=True, download_name=name,
                             mimetype='image/png', conditional=False, etag=False, max_age=0)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response
