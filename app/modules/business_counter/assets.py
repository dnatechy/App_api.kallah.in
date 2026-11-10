"""Scoped fixed-asset references and maintenance; no stock or accounting posting."""
import re
from datetime import date, datetime, timezone
from uuid import NAMESPACE_URL, uuid5
from sqlalchemy import text
from app.core.errors import ApiError
from app.core.business_access import require_business_read
from app.modules.sync import service as sync
from app.modules.phase1 import service as finance

PROFILE = {'asset_code': 50, 'asset_name': 140, 'category_code': 40, 'serial_number': 100, 'asset_status': 24}
STATUSES = ('active', 'under_maintenance', 'retired', 'disposed')


def identity(scope, row):
    return row['client_record_id'] or str(uuid5(NAMESPACE_URL, f"kallah:asset:{scope['tid']}:{scope['bid']}:{row['asset_id']}"))


def _date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ApiError(400, 'INVALID_ASSET', 'Use an exact calendar date YYYY-MM-DD')
    try:
        parsed = date.fromisoformat(value)
        if parsed.year < 1000:
            raise ValueError('Outside SQL calendar range')
        return parsed.isoformat()
    except ValueError:
        raise ApiError(400, 'INVALID_ASSET', 'Invalid calendar date') from None


def profile(raw):
    if not isinstance(raw, dict) or set(raw) != set(PROFILE):
        raise ApiError(400, 'INVALID_ASSET', 'Exact asset profile fields required')
    fields = {}
    for key, maximum in PROFILE.items():
        value = raw[key]
        if key == 'serial_number' and value is None:
            fields[key] = None
            continue
        if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
            raise ApiError(400, 'INVALID_ASSET', 'Invalid asset profile field')
        fields[key] = value.strip() or None
        if fields[key] is None and key != 'serial_number':
            raise ApiError(400, 'INVALID_ASSET', 'Asset code, name, category and status required')
    if fields['asset_status'] not in STATUSES[:-1]:
        raise ApiError(403, 'ASSET_DISPOSAL_UNAVAILABLE', 'Disposal accounting requires an approved workflow')
    return fields


def _row(db, scope, asset_id, engine=None):
    row = db.execute(text('SELECT * FROM ops_assets WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id' +
                         (sync._lock_clause(engine) if engine else '')), {**scope, 'id': asset_id}).mappings().first()
    if row is None:
        raise ApiError(404, 'ASSET_UNAVAILABLE', 'Asset is outside this branch')
    return row


def change(db, scope, kind, payload, engine, session):
    create = kind == 'asset_create'
    exact = {'client_record_id', 'fields'} if create else {'asset_id', 'expected_version'}
    if kind == 'asset_update':
        exact |= {'client_record_id', 'fields'}
    elif kind == 'asset_purchase_details':
        exact |= {'supplier_id', 'purchased_on', 'purchase_cost_paise', 'warranty_until'}
    elif kind == 'asset_maintenance_expense_link':
        exact |= {'maintenance_id', 'expense_id'}
    elif kind in ('asset_maintenance_create', 'asset_maintenance_update'):
        exact |= {'maintenance_type', 'maintenance_status', 'scheduled_at', 'maintenance_note'}
        if kind.endswith('_update'):
            exact.add('maintenance_id')
            exact.add('preserve_schedule')
    if set(payload) != exact:
        raise ApiError(400, 'INVALID_ASSET', 'Exact asset action fields required')
    row, aid = None, None
    if not create:
        aid = sync._positive(payload['asset_id'], 'asset_id')
        row = _row(db, scope, aid, engine)
        expected = sync._positive(payload['expected_version'], 'expected_version')
        if row['record_version'] != expected:
            raise ApiError(409, 'ASSET_VERSION_CONFLICT', 'Asset or maintenance changed; reload before retrying')
        if row['asset_status'] == 'disposed':
            raise ApiError(403, 'ASSET_DISPOSAL_UNAVAILABLE', 'Disposed asset history is read only')
    events = []
    if create or kind == 'asset_update':
        fields = profile(payload['fields'])
        client = sync._uuid(payload['client_record_id'])
        if row is not None and client != identity(scope, row):
            raise ApiError(409, 'ASSET_IDENTITY_CONFLICT', 'Asset client identity changed')
        if fields['asset_status'] == 'retired' and row is not None and db.execute(text("SELECT maintenance_id FROM ops_asset_maintenance WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND maintenance_status IN ('scheduled','in_progress') LIMIT 1"), {**scope, 'id': aid}).first():
            raise ApiError(409, 'ASSET_HAS_OPEN_MAINTENANCE', 'Complete or cancel open jobs before retiring this asset')
        if db.execute(text('SELECT asset_id FROM ops_assets WHERE tenant_id=:tid AND branch_id=:bid AND asset_id<>:id AND (asset_code=:code OR client_record_id=:client)'),
                      {**scope, 'id': aid or 0, 'code': fields['asset_code'], 'client': client}).first():
            raise ApiError(409, 'ASSET_IDENTITY_CONFLICT', 'Asset code or client identity already exists')
        args = {**scope, **fields, 'client': client, 'id': aid}
        if create:
            aid = db.execute(text('INSERT INTO ops_assets(tenant_id,branch_id,client_record_id,' + ','.join(PROFILE) +
                ',record_version) VALUES(:tid,:bid,:client,' + ','.join(':' + f for f in PROFILE) + ',1)'), args).lastrowid
            return aid, 1, events
        db.execute(text('UPDATE ops_assets SET client_record_id=:client,' + ','.join(f + '=:' + f for f in PROFILE) +
                        ' WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id'), args)
    elif kind == 'asset_purchase_details':
        supplier = payload['supplier_id']
        if supplier is not None:
            supplier = sync._positive(supplier, 'supplier_id')
            if supplier != row['supplier_id']:
                require_business_read(db, session, 'supplier.view')
                if not db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid AND status='active'"), {**scope, 'sid': supplier}).first():
                    raise ApiError(404, 'SUPPLIER_UNAVAILABLE', 'Active tenant supplier required')
        purchased, warranty = _date(payload['purchased_on']), _date(payload['warranty_until'])
        if purchased and warranty and warranty < purchased:
            raise ApiError(400, 'INVALID_ASSET', 'Warranty cannot precede purchase date')
        cost = payload['purchase_cost_paise']
        if cost is not None:
            cost = finance.money(finance.integer(cost, 'purchase_cost_paise'))
        db.execute(text('UPDATE ops_assets SET supplier_id=:supplier,purchased_on=:purchased,purchase_cost=:cost,warranty_until=:warranty WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id'),
                   {**scope, 'id': aid, 'supplier': supplier, 'purchased': purchased, 'cost': cost, 'warranty': warranty})
    elif kind == 'asset_maintenance_expense_link':
        mid = sync._positive(payload['maintenance_id'], 'maintenance_id')
        eid = sync._positive(payload['expense_id'], 'expense_id')
        job = db.execute(text('SELECT * FROM ops_asset_maintenance WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND maintenance_id=:mid' + sync._lock_clause(engine)), {**scope, 'id': aid, 'mid': mid}).mappings().first()
        if job is None:
            raise ApiError(404, 'MAINTENANCE_UNAVAILABLE', 'Maintenance is outside this asset and branch')
        if row['asset_status'] == 'retired' or job['maintenance_status'] not in ('scheduled', 'in_progress') or job['expense_id'] is not None:
            raise ApiError(409, 'MAINTENANCE_IMMUTABLE', 'Only an open, unlinked job can gain an Expense reference')
        expense = db.execute(text('SELECT expense_status FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid AND expense_id=:eid' + sync._lock_clause(engine)), {**scope, 'eid': eid}).mappings().first()
        if expense is None or expense['expense_status'] == 'void':
            raise ApiError(404, 'EXPENSE_UNAVAILABLE', 'A non-void same-branch Expense reference is required')
        db.execute(text('UPDATE ops_asset_maintenance SET expense_id=:eid WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND maintenance_id=:mid'), {**scope, 'id': aid, 'mid': mid, 'eid': eid})
        events.append(('asset_maintenance', str(mid), expected + 1))
    else:
        if row['asset_status'] == 'retired':
            raise ApiError(409, 'ASSET_RETIRED', 'Re-activate the asset before maintenance')
        mtype, status, note = payload['maintenance_type'], payload['maintenance_status'], payload['maintenance_note']
        if mtype not in ('service', 'repair', 'inspection') or status not in ('scheduled', 'in_progress', 'completed', 'cancelled'):
            raise ApiError(400, 'INVALID_MAINTENANCE', 'Invalid maintenance type or status')
        if note is not None and (not isinstance(note, str) or len(note) > 255 or any(ord(c) < 32 for c in note)):
            raise ApiError(400, 'INVALID_MAINTENANCE', 'Invalid maintenance note')
        scheduled = payload['scheduled_at']
        preserve = payload.get('preserve_schedule', False)
        if type(preserve) is not bool or (preserve and scheduled is not None):
            raise ApiError(400, 'INVALID_MAINTENANCE', 'Preserving a schedule requires an explicit boolean and no replacement time')
        if scheduled is not None:
            if not isinstance(scheduled, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', scheduled):
                raise ApiError(400, 'INVALID_MAINTENANCE', 'Use scheduled time in UTC YYYY-MM-DDTHH:MM:SSZ')
            try:
                scheduled = datetime.strptime(scheduled, '%Y-%m-%dT%H:%M:%SZ')
                if scheduled.year < 1000:
                    raise ValueError('Outside SQL calendar range')
            except ValueError:
                raise ApiError(400, 'INVALID_MAINTENANCE', 'Invalid scheduled UTC time') from None
        completed = datetime.now(timezone.utc).replace(tzinfo=None) if status == 'completed' else None
        args = {**scope, 'id': aid, 'type': mtype, 'status': status, 'scheduled': scheduled,
                'completed': completed, 'note': note.strip() or None if note is not None else None}
        if kind == 'asset_maintenance_create':
            if status not in ('scheduled', 'in_progress'):
                raise ApiError(400, 'INVALID_MAINTENANCE', 'New maintenance must be scheduled or in progress')
            mid = db.execute(text('INSERT INTO ops_asset_maintenance(tenant_id,branch_id,asset_id,maintenance_type,maintenance_status,scheduled_at,completed_at,maintenance_note) VALUES(:tid,:bid,:id,:type,:status,:scheduled,:completed,:note)'), args).lastrowid
        else:
            mid = sync._positive(payload['maintenance_id'], 'maintenance_id')
            prior = db.execute(text('SELECT * FROM ops_asset_maintenance WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND maintenance_id=:mid' + sync._lock_clause(engine)), {**scope, 'id': aid, 'mid': mid}).mappings().first()
            if prior is None:
                raise ApiError(404, 'MAINTENANCE_UNAVAILABLE', 'Maintenance is outside this asset and branch')
            if prior['maintenance_status'] in ('completed', 'cancelled') or (prior['maintenance_status'] == 'in_progress' and status == 'scheduled'):
                raise ApiError(409, 'MAINTENANCE_IMMUTABLE', 'Final maintenance is immutable; create a follow-up job')
            if preserve:
                args['scheduled'] = prior['scheduled_at']
            db.execute(text('UPDATE ops_asset_maintenance SET maintenance_type=:type,maintenance_status=:status,scheduled_at=:scheduled,completed_at=:completed,maintenance_note=:note WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND maintenance_id=:mid'), {**args, 'mid': mid})
        events.append(('asset_maintenance', str(mid), expected + 1))
    db.execute(text('UPDATE ops_assets SET record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id'), {**scope, 'id': aid})
    return aid, expected + 1, events


def projection(scope, row):
    return {'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'asset_id': int(row['asset_id']),
            'client_record_id': identity(scope, row), 'record_version': int(row['record_version']),
            **{key: row[key] for key in PROFILE}}


def directory(session, *, search='', status='', after_asset_id='0', limit='30'):
    after = sync._positive(after_asset_id, 'after_asset_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search) or status not in ('', *STATUSES):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid asset filter')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'assets.view')
        rows = db.execute(text("SELECT * FROM ops_assets WHERE tenant_id=:tid AND branch_id=:bid AND asset_id>:after AND (:status='' OR asset_status=:status) AND (asset_code LIKE :search ESCAPE '!' OR asset_name LIKE :search ESCAPE '!' OR serial_number LIKE :search ESCAPE '!') ORDER BY asset_id LIMIT :size"),
                          {**scope, 'after': after, 'status': status, 'search': literal, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'assets': [projection(scope, r) for r in rows[:size]],
                'next_after_asset_id': int(rows[size - 1]['asset_id']) if len(rows) > size else None}


def detail(session, asset_id):
    aid = sync._positive(asset_id, 'asset_id')
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'assets.view')
        return {'authorization': authorization, 'asset': projection(scope, _row(db, scope, aid))}


def purchase_details(session, asset_id):
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'assets.purchase_details')
        row = _row(db, scope, sync._positive(asset_id, 'asset_id'))
        return {'authorization': authorization, 'asset_id': int(row['asset_id']), 'record_version': int(row['record_version']),
                'supplier_id': row['supplier_id'], 'purchased_on': str(row['purchased_on']) if row['purchased_on'] else None,
                'warranty_until': str(row['warranty_until']) if row['warranty_until'] else None,
                'purchase_cost_paise': finance.paise(row['purchase_cost']) if row['purchase_cost'] is not None else None}


def maintenance(session, asset_id, *, before_maintenance_id='0', limit='30'):
    aid = sync._positive(asset_id, 'asset_id')
    before = sync._positive(before_maintenance_id, 'before_maintenance_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    from app.modules.purchases.service import _timestamp
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'assets.maintenance_log')
        asset = _row(db, scope, aid)
        rows = db.execute(text('SELECT * FROM ops_asset_maintenance WHERE tenant_id=:tid AND branch_id=:bid AND asset_id=:id AND (:before=0 OR maintenance_id<:before) ORDER BY maintenance_id DESC LIMIT :size'),
                          {**scope, 'id': aid, 'before': before, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'asset_id': aid, 'record_version': int(asset['record_version']),
                'maintenance': [{**{k: r[k] for k in ('maintenance_id', 'maintenance_type', 'maintenance_status', 'maintenance_note', 'expense_id')},
                                 'scheduled_at': _timestamp(r['scheduled_at']), 'completed_at': _timestamp(r['completed_at'])} for r in rows[:size]],
                'next_before_maintenance_id': int(rows[size - 1]['maintenance_id']) if len(rows) > size else None}


def expenses(session, asset_id, *, after_expense_id='0', limit='30'):
    from .expenses import _projection
    from app.modules.suppliers.access import write_transaction
    after = sync._positive(after_expense_id, 'after_expense_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, 'assets.repair_expenses')
        require_business_read(db, session, 'expense.view')
        require_business_read(db, session, 'assets.maintenance_log')
        aid = sync._positive(asset_id, 'asset_id')
        _row(db, scope, aid)
        rows = db.execute(text('''SELECT e.* FROM fin_expenses e WHERE e.tenant_id=:tid AND e.branch_id=:bid AND e.expense_id>:after
            AND EXISTS(SELECT 1 FROM ops_asset_maintenance m WHERE m.tenant_id=e.tenant_id AND m.branch_id=e.branch_id
                AND m.expense_id=e.expense_id AND m.asset_id=:aid) ORDER BY e.expense_id LIMIT :size'''),
            {**scope, 'aid': aid, 'after': after, 'size': size + 1}).mappings().all()
        records = [_projection(db, scope, r) for r in rows[:size]]
        for feature in ('assets.repair_expenses', 'expense.view', 'assets.maintenance_log'):
            require_business_read(db, session, feature)
        return {'authorization': authorization, 'asset_id': aid, 'expenses': records,
                'next_after_expense_id': int(rows[size - 1]['expense_id']) if len(rows) > size else None}
