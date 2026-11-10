"""Author-owned unposted Expense drafts only. No approval/payment/tax policy."""
import re
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.sync import service as sync
from app.modules.phase1 import service as finance
from app.modules.purchases.service import _timestamp

FIELDS = {'expense_code': 50, 'category_code': 40, 'expense_name': 120, 'expense_note': 255, 'payee_name': 140}


def _row(db, scope, eid, engine=None):
    row = db.execute(text('SELECT * FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:id' +
                         (sync._lock_clause(engine) if engine else '')), {**scope, 'id': eid}).mappings().first()
    if row is None:
        raise ApiError(404, 'EXPENSE_UNAVAILABLE', 'Expense is outside this branch')
    return row


def _editable(db, scope, row):
    return (row['client_record_id'] is not None and row['created_by_user_id'] == scope['uid'] and
            row['expense_status'] == 'draft' and finance.paise(row['tax_amount']) == 0 and
            all(row[k] is None for k in ('paid_method', 'payment_reference', 'paid_at')) and
            not db.execute(text('SELECT cash_entry_id FROM fin_cash_entries WHERE tenant_id=:tid AND branch_id=:bid AND source_expense_id=:id LIMIT 1'), {**scope, 'id': row['expense_id']}).first())


def _fields(raw, *, preserved_time=None):
    if not isinstance(raw, dict) or set(raw) != set(FIELDS) | {'amount_paise', 'expense_at'}:
        raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Exact zero-tax Expense draft fields required')
    result = {}
    for key, maximum in FIELDS.items():
        value = raw[key]
        optional = key in ('expense_note', 'payee_name')
        if optional and value is None:
            result[key] = None
            continue
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value) or (not optional and not value.strip()):
            raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Invalid Expense reference field')
        result[key] = value.strip() or None
    result['amount'] = finance.money(finance.integer(raw['amount_paise'], 'amount_paise', zero=False))
    stamp = raw['expense_at']
    if stamp is None and preserved_time is not None:
        result['expense_at'] = preserved_time
        return result
    if not isinstance(stamp, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', stamp):
        raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Enter Expense reference time explicitly in UTC YYYY-MM-DDTHH:MM:SSZ')
    try:
        result['expense_at'] = datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ')
        if result['expense_at'].year < 1000:
            raise ValueError('SQL datetime range')
    except ValueError:
        raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Invalid Expense UTC calendar time') from None
    return result


def change(db, scope, kind, payload, engine):
    create = kind == 'expense_create'
    exact = {'client_record_id', 'fields'} if create else {'expense_id', 'expected_version'}
    if kind == 'expense_update':
        exact |= {'client_record_id', 'fields', 'preserve_expense_time'}
    if set(payload) != exact:
        raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Exact draft fields required; posting/approval/payment fields are unavailable')
    if not create:
        eid = sync._positive(payload['expense_id'], 'expense_id')
        expected = sync._positive(payload['expected_version'], 'expected_version')
        row = _row(db, scope, eid, engine)
        if row['record_version'] != expected:
            raise ApiError(409, 'EXPENSE_VERSION_CONFLICT', 'Expense changed; reload before continuing')
        if not _editable(db, scope, row):
            raise ApiError(403, 'EXPENSE_DRAFT_RESTRICTED', 'Only your own new unposted draft can change; approved/paid/void/legacy records are retained')
    if create or kind == 'expense_update':
        client = sync._uuid(payload['client_record_id'])
        if not create and client != row['client_record_id']:
            raise ApiError(409, 'EXPENSE_IDENTITY_CONFLICT', 'Expense client identity changed')
        preserve = payload.get('preserve_expense_time', False)
        if type(preserve) is not bool or (preserve and (not isinstance(payload.get('fields'), dict) or payload['fields'].get('expense_at') is not None)):
            raise ApiError(400, 'INVALID_EXPENSE_DRAFT', 'Preserve the existing time or supply an explicit UTC replacement')
        fields = _fields(payload['fields'], preserved_time=row['expense_at'] if preserve else None)
        if db.execute(text('SELECT expense_id FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid AND expense_id<>:id AND (expense_code=:code OR client_record_id=:client)'), {**scope, 'id': 0 if create else eid, 'code': fields['expense_code'], 'client': client}).first():
            raise ApiError(409, 'EXPENSE_IDENTITY_CONFLICT', 'Expense code or client identity already exists in this branch')
        args = {**scope, **fields, 'client': client}
        if create:
            eid = db.execute(text('INSERT INTO fin_expenses(tenant_id,branch_id,client_record_id,created_by_user_id,' + ','.join(FIELDS) + ",amount,expense_at,expense_status,tax_amount,record_version) VALUES(:tid,:bid,:client,:uid," + ','.join(':' + f for f in FIELDS) + ",:amount,:expense_at,'draft',0,1)"), args).lastrowid
            return eid, 1
        db.execute(text('UPDATE fin_expenses SET ' + ','.join(f + '=:' + f for f in FIELDS) + ',amount=:amount,expense_at=:expense_at,record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:id'), {**args, 'id': eid})
    else:
        db.execute(text("UPDATE fin_expenses SET expense_status='void',record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:id"), {**scope, 'id': eid})
    return eid, expected + 1


def _projection(db, scope, row):
    return {**{key: row[key] for key in FIELDS}, 'tenant_id': scope['tid'], 'branch_id': scope['bid'],
            'expense_id': int(row['expense_id']), 'record_version': int(row['record_version']),
            'client_record_id': row['client_record_id'] or str(uuid5(NAMESPACE_URL, f"kallah:expense:{scope['tid']}:{scope['bid']}:{row['expense_id']}")),
            'amount_paise': finance.paise(row['amount']), 'expense_at': _timestamp(row['expense_at']),
            'expense_status': row['expense_status'], 'editable_draft': bool(_editable(db, scope, row)),
            'created_by_user_id': int(row['created_by_user_id'])}


def read(session, expense_id=None, *, search='', status='', before_expense_id='0', limit='30'):
    before = sync._positive(before_expense_id, 'before_expense_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search) or status not in ('', 'draft', 'approved', 'paid', 'void'):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid Expense filter')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'expense.view')
        if expense_id is not None:
            return {'authorization': authorization, 'expense': _projection(db, scope, _row(db, scope, sync._positive(expense_id, 'expense_id')))}
        if search.strip() or status:
            require_business_read(db, session, 'expense.expense_search')
        rows = db.execute(text("SELECT * FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid AND (:before=0 OR expense_id<:before) AND (:status='' OR expense_status=:status) AND (expense_code LIKE :search ESCAPE '!' OR expense_name LIKE :search ESCAPE '!' OR category_code LIKE :search ESCAPE '!') ORDER BY expense_id DESC LIMIT :size"), {**scope, 'before': before, 'status': status, 'search': literal, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'expenses': [_projection(db, scope, r) for r in rows[:size]],
                'next_before_expense_id': int(rows[size - 1]['expense_id']) if len(rows) > size else None}
