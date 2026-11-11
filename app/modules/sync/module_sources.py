"""Paged canonical entity generations for normal encrypted local READ models.

No cached response objects, secrets, credentials, posting or QA authority. A
content digest catches even master/Admin changes that lack branch change events.
"""
import hashlib
import json
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from sqlalchemy import text
from app.core import business_catalog as catalog
from app.core.business_access import load_business_policy, policy_snapshot, require_business_read
from app.core.errors import ApiError
from app.modules.business_counter import service as counter, expenses, assets, orders, reports
from app.modules.purchases import service as purchases
from app.modules.suppliers import directory as suppliers
from app.modules.suppliers.access import write_transaction
from . import service as sync

MAX_ENTITIES = 5000
FEATURES = {
    'inventory': ('inventory.view',),
    'sales': ('sales.view', 'sales.history'),
    'sale_receipts': ('sales.view', 'sales.history', 'sales.receipt_view'),
    'suppliers': ('supplier.view',),
    'purchases': ('purchase.view',),
    'expenses': ('expense.view',),
    'assets': ('assets.view',),
    'orders': ('orders.view', 'orders.order_queue'),
    'order_details': ('orders.view', 'orders.order_queue', 'orders.order_detail'),
    'returns': ('returns.view',),
    'employees': ('employee.view',),
    'branch_profile': ('branches.view', 'branches.branch_profile'),
    'cash_sessions': ('cash.view', 'cash.ledger'),
    **{'report_' + kind: ('reports.view', *features)
       for kind, features in reports.CONTRACTS.items()},
}


def _dataset(db, scope, domain, engine):
    """Only fixed, authorized public projections, never SELECT-* wire output."""
    params = {**scope, 'bound': MAX_ENTITIES + 1}
    suffix = ' ORDER BY {key} LIMIT :bound'
    if domain.startswith('report_'):
        # Canonical rows only. Totals are recalculated from encrypted SQLite by
        # the client. Full bounded history supports local calendar filtering.
        start = datetime(1000, 1, 1) if scope.get('_report_history') else datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        end = datetime(9999, 1, 1) if scope.get('_report_history') else start + timedelta(days=1)
        records, _, _ = reports._sources(db, scope, domain[7:], start, end)
        # Coverage stays explicit even for zero records. No denied historical
        # rows are transmitted when the effective date-range grant is absent.
        items = [(1, dict(report_id=1, date_from=start.date().isoformat(),
                          date_to=(end - timedelta(days=1)).date().isoformat(), records=records))]
    elif domain == 'cash_sessions':
        sessions = db.execute(text('SELECT * FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid ORDER BY session_id LIMIT :bound'), params).mappings().all()
        if db.execute(text('SELECT COUNT(*) FROM fin_cash_entries WHERE tenant_id=:tid AND branch_id=:bid'), scope).scalar() > MAX_ENTITIES:
            raise ApiError(413, 'SYNC_WINDOW_TOO_LARGE', 'Cash ledger exceeds complete generation bound')
        items = []
        for row in sessions:
            counter._cash_summary(db, scope, row)  # source checks, never a stored balance
            entries = db.execute(text('''SELECT e.cash_entry_id,e.entry_kind,e.direction,e.amount,e.note,
                e.source_payment_id,p.document_id,d.doc_number FROM fin_cash_entries e
                LEFT JOIN fin_payments p ON p.payment_id=e.source_payment_id AND p.tenant_id=e.tenant_id AND p.branch_id=e.branch_id
                LEFT JOIN ops_documents d ON d.document_id=p.document_id AND d.tenant_id=e.tenant_id AND d.branch_id=e.branch_id
                WHERE e.tenant_id=:tid AND e.branch_id=:bid AND e.session_id=:sid ORDER BY e.cash_entry_id'''), {**scope, 'sid': row['session_id']}).mappings().all()
            ledger = [dict(entry_id=int(e['cash_entry_id']), kind=e['entry_kind'], direction=e['direction'],
                amount_paise=counter.finance.paise(e['amount']), note=e['note'], payment_id=e['source_payment_id'],
                document_id=e['document_id'], document_number=e['doc_number']) for e in entries]
            items.append((int(row['session_id']), dict(session_id=int(row['session_id']), status=row['session_status'],
                opening_paise=counter.finance.paise(row['opening_amount']),
                counted_paise=None if row['counted_close_amount'] is None else counter.finance.paise(row['counted_close_amount']), entries=ledger)))
    elif domain == 'inventory':
        rows = db.execute(text(catalog.PRODUCT_SQL + suffix.format(key='p.product_id')), params).mappings().all()
        items = [(int(r['product_id']), catalog.projection(db, scope, r, engine)) for r in rows]
    elif domain in ('sales', 'sale_receipts', 'orders', 'order_details', 'returns'):
        kind = 'sale' if domain.startswith('sale') else 'order' if domain.startswith('order') else None
        condition = "doc_type IN ('sale_return','purchase_return')" if kind is None else 'doc_type=:kind'
        rows = db.execute(text('SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND ' + condition + suffix.format(key='document_id')), {**params, 'kind': kind}).mappings().all()
        def project(row):
            if kind == 'sale':
                value = counter._sale_document(db, scope, row, detail=domain == 'sale_receipts')
                if domain == 'sale_receipts':
                    from app.modules.business_counter.preferences import receipt_footer
                    value['current_receipt_footer'] = receipt_footer(db, scope)
                return value
            if kind == 'order':
                return orders._projection(db, scope, row, detail=domain == 'order_details')
            return dict(tenant_id=scope['tid'], branch_id=scope['bid'], document_id=int(row['document_id']),
                        number=row['doc_number'], type=row['doc_type'], status=row['doc_status'],
                        recorded_at=purchases._timestamp(row['document_at']), total_paise=counter.finance.paise(row['grand_total_amount']),
                        source_document_id=row['source_document_id'])
        items = [(int(r['document_id']), project(r)) for r in rows]
    elif domain == 'purchases':
        rows = db.execute(text(purchases.SELECT_DOCUMENT + suffix.format(key='d.document_id')), params).mappings().all()
        def purchase_record(row):
            value = purchases._document(row)
            args = {**scope, 'doc': row['document_id']}
            value['lines'] = []
            for line in db.execute(text('SELECT * FROM ops_document_items WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc ORDER BY line_number'), args).mappings():
                qty = Decimal(str(line['quantity']))
                if not qty.is_finite() or qty <= 0 or qty * 1000 != (qty * 1000).to_integral_value():
                    raise ApiError(409, 'PURCHASE_RECONCILIATION_REQUIRED', 'Invalid stored purchase quantity')
                item = dict(line_id=int(line['line_id']), line_number=int(line['line_number']), product_id=int(line['product_id']),
                            product_name=line['product_name_snapshot'], unit=line['unit_symbol_snapshot'], quantity=format(qty, '.3f'), tax_rate_pct=str(line['tax_rate_pct']))
                for key in ('unit_price', 'line_subtotal', 'line_discount_amount', 'line_tax_amount', 'line_total'):
                    item[key + '_paise'] = counter.finance.paise(line[key])
                value['lines'].append(item)
            value['payments'] = [dict(payment_id=int(p['payment_id']), direction=p['direction'], method=p['payment_method'], status=p['payment_status'],
                                      amount_paise=counter.finance.paise(p['amount']), confirmed_at=purchases._timestamp(p['confirmed_at']))
                                 for p in db.execute(text('SELECT * FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc ORDER BY payment_id'), args).mappings()]
            return value
        items = [(int(r['document_id']), purchase_record(r)) for r in rows]
    elif domain == 'suppliers':
        rows = db.execute(text('SELECT ' + suppliers.SELECT_COLUMNS + " FROM mst_suppliers WHERE tenant_id=:tid AND status IN ('active','disabled')" + suffix.format(key='supplier_id')), params).mappings().all()
        items = [(int(r['supplier_id']), suppliers._record(r)) for r in rows]
    elif domain in ('expenses', 'assets'):
        table, key = ('fin_expenses', 'expense_id') if domain == 'expenses' else ('ops_assets', 'asset_id')
        rows = db.execute(text(f'SELECT * FROM {table} WHERE tenant_id=:tid AND branch_id=:bid' + suffix.format(key=key)), params).mappings().all()
        items = [(int(r[key]), expenses._projection(db, scope, r) if domain == 'expenses' else assets.projection(scope, r)) for r in rows]
    elif domain == 'employees':
        rows = db.execute(text("""SELECT b.assignment_id,b.user_id,b.role_code,u.email,u.status AS user_status,
            b.access_from,b.access_until FROM org_user_branches b
            JOIN org_users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id
            WHERE b.tenant_id=:tid AND b.branch_id=:bid AND b.status='active'
            AND u.status IN ('active','disabled') AND b.access_from<=:now
            AND (b.access_until IS NULL OR b.access_until>:now)
            ORDER BY b.assignment_id LIMIT :bound"""), {**params, 'now': datetime.now(timezone.utc).replace(tzinfo=None)}).mappings().all()
        items = [(int(r['assignment_id']), {**{k:r[k] for k in ('assignment_id','user_id','role_code','email','user_status')},
                   'access_from':purchases._timestamp(r['access_from']), 'access_until':purchases._timestamp(r['access_until'])}) for r in rows]
    else:  # Only the activated branch, never other licensed branches or grants.
        row = db.execute(text('SELECT branch_code,branch_name,branch_status,sync_revision FROM org_tenants WHERE tenant_id=:tid AND branch_id=:bid'), scope).mappings().one()
        items = [(scope['bid'], dict(tenant_id=scope['tid'], branch_id=scope['bid'], **dict(row)))]
    if len(items) > MAX_ENTITIES:
        raise ApiError(413, 'SYNC_WINDOW_TOO_LARGE', 'Entity bound exceeded; no partial generation')
    records = []
    for key, record in items:
        value = dict(entity_id=key, record=record)
        digest = hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        records.append({**value, 'sha256': digest})
    fingerprint = ''.join(f"{r['entity_id']}:{r['sha256']}\n" for r in records)
    return records, hashlib.sha256(fingerprint.encode()).hexdigest()


def read(session, domain, *, policy_revision=None, after_id='0', limit='100', expected_snapshot=None, expected_cursor=None):
    if domain not in FEATURES:
        raise ApiError(404, 'SYNC_DOMAIN_UNSUPPORTED', 'Unknown entity projection')
    after = sync._positive(after_id, 'after_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        def authorize():
            scope, plan, decisions = load_business_policy(db, session)
            for feature in FEATURES[domain]:
                require_business_read(db, session, feature)
            identity, _, revision = policy_snapshot(scope, plan, decisions)
            if policy_revision != revision:
                raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Renew signed authorization before synchronization')
            history = decisions.get('reports.date_range')
            return {**scope, '_report_history': bool(history and history.allowed)}, identity, revision
        scope, identity, revision = authorize()
        branch = sync._branch(db, scope, lock=True, engine=engine)
        records, digest = _dataset(db, scope, domain, engine)
        cursor = int(branch['sync_revision'])
        if after and (expected_snapshot is None or expected_cursor is None):
            raise ApiError(400, 'INVALID_SYNC_CHECKPOINT', 'Continuation requires digest and cursor')
        if ((expected_snapshot is not None and expected_snapshot != digest) or
                (expected_cursor is not None and sync._positive(expected_cursor, 'expected_cursor', allow_zero=True) != cursor)):
            raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Source changed; retain local generation and restart staging')
        page = [r for r in records if r['entity_id'] > after][:size + 1]
        shown, more = page[:size], len(page) > size
        authorize()
        return dict(contract=1, domain=domain, scope=identity, policy_revision=revision,
                    snapshot=digest, server_cursor=cursor, source_count=len(records), after_id=after,
                    records=shown, has_more=more, next_after_id=shown[-1]['entity_id'] if more else None,
                    observed_at=datetime.now(timezone.utc).isoformat())
