"""Branch Customer reference changes. Never settle, delete bills or infer consent."""
import re
from uuid import NAMESPACE_URL, uuid5
from sqlalchemy import text
from app.core.errors import ApiError
from app.modules.sync import service as sync

FIELDS = {'customer_code': 50, 'customer_name': 140, 'contact_name': 120,
          'phone_e164': 20, 'email': 191, 'address_line': 255, 'gstin': 15, 'status': 16}


def legacy_client(scope, customer_id):
    return str(uuid5(NAMESPACE_URL, f"kallah:customer:{scope['tid']}:{scope['bid']}:{customer_id}"))


def projection(scope, row):
    data = dict(row)
    data.update(tenant_id=scope['tid'], branch_id=scope['bid'],
                client_record_id=row['client_record_id'] or legacy_client(scope, row['customer_id']))
    if 'marketing_opt_in' in data:
        data['marketing_opt_in'] = bool(data['marketing_opt_in'])
    if data.get('marketing_opt_in_at') is not None:
        from app.modules.purchases.service import _timestamp
        data['marketing_opt_in_at'] = _timestamp(data['marketing_opt_in_at'])
    return data


def fields(raw):
    if not isinstance(raw, dict) or set(raw) != set(FIELDS):
        raise ApiError(400, 'INVALID_CUSTOMER', 'Complete customer reference fields required')
    result = {}
    for name, maximum in FIELDS.items():
        value = raw[name]
        required = name in ('customer_code', 'customer_name', 'status')
        if value is None and not required:
            result[name] = None
            continue
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
            raise ApiError(400, 'INVALID_CUSTOMER', 'Invalid customer field')
        value = value.strip()
        if required and not value:
            raise ApiError(400, 'INVALID_CUSTOMER', 'Customer name, code and status required')
        result[name] = value or None
    if result['status'] not in ('active', 'disabled'):
        raise ApiError(400, 'INVALID_CUSTOMER', 'Use active or disabled; archive is a separate action')
    if result['phone_e164'] and not re.fullmatch(r'\+[1-9][0-9]{6,14}', result['phone_e164']):
        raise ApiError(400, 'INVALID_CUSTOMER', 'Phone must use international +country-code format')
    if result['email'] and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', result['email']):
        raise ApiError(400, 'INVALID_CUSTOMER', 'Invalid email format')
    if result['gstin'] and not re.fullmatch(r'[A-Z0-9]{15}', result['gstin']):
        raise ApiError(400, 'INVALID_CUSTOMER', 'GSTIN requires 15 uppercase letters/digits; this does not verify registration')
    return result


def change(db, scope, kind, payload, engine):
    create = kind == 'customer_create'
    required = {'client_record_id', 'fields'} if create else {'customer_id', 'expected_version'}
    if kind == 'customer_update':
        required |= {'client_record_id', 'fields'}
    if kind == 'customer_consent':
        required.add('marketing_opt_in')
    if set(payload) != required:
        raise ApiError(400, 'INVALID_CUSTOMER', 'Exact customer action fields required')
    row = None
    if not create:
        cid = sync._positive(payload['customer_id'], 'customer_id')
        expected = sync._positive(payload['expected_version'], 'expected_version')
        row = db.execute(text('SELECT * FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid' + sync._lock_clause(engine)),
                         {**scope, 'cid': cid}).mappings().first()
        if row is None or row['status'] == 'deleted':
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Customer unavailable in this branch')
        if row['record_version'] != expected:
            raise ApiError(409, 'CUSTOMER_VERSION_CONFLICT', 'Customer changed; review its current version')
    if create or kind == 'customer_update':
        normalized = fields(payload['fields'])
        client = sync._uuid(payload['client_record_id'])
        if row is not None and client != (row['client_record_id'] or legacy_client(scope, cid)):
            raise ApiError(409, 'CUSTOMER_IDENTITY_CONFLICT', 'Customer client identity changed')
        duplicate = db.execute(text('SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id<>:cid AND (customer_code=:code OR client_record_id=:client)'),
                               {**scope, 'cid': 0 if create else cid, 'code': normalized['customer_code'], 'client': client}).first()
        if duplicate:
            raise ApiError(409, 'CUSTOMER_IDENTITY_CONFLICT', 'Customer code or client identity already exists in this branch')
        args = {**scope, **normalized, 'client': client}
        if create:
            cid = db.execute(text('INSERT INTO mst_customers(tenant_id,branch_id,client_record_id,' + ','.join(FIELDS) +
                ',record_version,marketing_opt_in) VALUES(:tid,:bid,:client,' + ','.join(':' + f for f in FIELDS) + ',1,0)'), args).lastrowid
            return cid, 1
        db.execute(text('UPDATE mst_customers SET client_record_id=:client,' + ','.join(f + '=:' + f for f in FIELDS) +
                        ',record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid'), {**args, 'cid': cid})
    elif kind == 'customer_archive':
        db.execute(text("UPDATE mst_customers SET status='deleted',record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid"), {**scope, 'cid': cid})
    elif kind == 'customer_consent':
        consent = payload['marketing_opt_in']
        if type(consent) is not bool:
            raise ApiError(400, 'INVALID_CUSTOMER', 'Explicit customer contact consent boolean required')
        db.execute(text('UPDATE mst_customers SET marketing_opt_in=:consent,marketing_opt_in_at=CASE WHEN :consent=1 THEN UTC_TIMESTAMP() ELSE NULL END,record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid'),
                   {**scope, 'cid': cid, 'consent': consent})
    else:
        raise ApiError(400, 'ACTION_UNSUPPORTED', 'Unsupported customer action')
    return cid, expected + 1


def history(session, customer_id, *, before_document_id='0', limit='30'):
    from app.core.business_access import require_business_read
    from .service import _sale_document
    cid = sync._positive(customer_id, 'customer_id')
    before = sync._positive(before_document_id, 'before_document_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'customer.purchase_history')
        require_business_read(db, session, 'sales.history')
        if not db.execute(text('SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid'), {**scope, 'cid': cid}).first():
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Customer history is outside this branch')
        rows = db.execute(text("""SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
            AND customer_id=:cid AND doc_type='sale' AND (:before=0 OR document_id<:before)
            ORDER BY document_id DESC LIMIT :size"""), {**scope, 'cid': cid, 'before': before, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'customer_id': cid,
                'documents': [_sale_document(db, scope, row) for row in rows[:size]],
                'next_before_document_id': int(rows[size - 1]['document_id']) if len(rows) > size else None}
