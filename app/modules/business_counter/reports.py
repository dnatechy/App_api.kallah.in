"""Bounded, uncached source reports. Stored DATETIME is never reinterpreted.

Each total covers the entire returned snapshot (at most 5,000 source records),
not one display page. Header totals never join lines; no cache or profit math.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.phase1.service import paise
from app.modules.inventory import stock
from app.modules.purchases.service import _timestamp
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync

CONTRACTS = {
    'sales': ('reports.daily_sales', 'sales.history'),
    'payments': ('reports.payment_summary', 'sales.history'),
    'purchases': ('reports.purchase', 'purchase.history'),
    'expenses': ('reports.expense', 'expense.view'),
    'items': ('reports.item_sales', 'sales.history', 'sales.receipt_view'),
}
DASHBOARD_CONTRACTS = {
    'sales': ('dashboard.today_sales', 'sales.history'),
    'payments': ('dashboard.today_collections', 'sales.history'),
    'expenses': ('dashboard.today_expenses', 'expense.view'),
}
MAX_RECORDS = 5000
TIME_BASIS = 'stored_datetime_unconverted'


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ApiError(400, 'INVALID_REPORT_PERIOD', 'Use exact YYYY-MM-DD dates')
    try:
        result = datetime.strptime(value, '%Y-%m-%d')
        if not 1000 <= result.year < 9999:
            raise ValueError('SQL date range')
        return result
    except ValueError:
        raise ApiError(400, 'INVALID_REPORT_PERIOD', 'Invalid report calendar date') from None


def _authorize(db, session, kind, custom, contracts):
    scope, authorization = require_business_read(db, session, contracts[kind][0])
    for feature in contracts[kind][1:]:
        require_business_read(db, session, feature)
    if custom:
        require_business_read(db, session, 'reports.date_range')
    return scope, authorization


def _sources(db, scope, kind, start, end):
    args = {**scope, 'start': start.strftime('%Y-%m-%d %H:%M:%S'),
            'end': end.strftime('%Y-%m-%d %H:%M:%S'), 'size': MAX_RECORDS + 1}
    if kind in ('sales', 'purchases'):
        args['kind'] = 'sale' if kind == 'sales' else 'purchase'
        rows = db.execute(text("""SELECT document_id,doc_number,document_at,grand_total_amount
            FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
            AND doc_type=:kind AND doc_status='posted'
            AND document_at>=:start AND document_at<:end ORDER BY document_id LIMIT :size"""), args).mappings().all()
        records = [{'id': int(r['document_id']), 'reference': r['doc_number'], 'recorded_at': _timestamp(r['document_at']),
                    'status': 'posted', 'amount_paise': str(paise(r['grand_total_amount']))} for r in rows]
        totals = {'posted_document_count': str(len(records)),
                  'posted_gross_paise': str(sum(int(r['amount_paise']) for r in records))}
        event = 'document_at'
    elif kind == 'items':
        rows = db.execute(text("""SELECT i.line_id,i.document_id,i.product_id,i.product_name_snapshot,
            i.unit_symbol_snapshot,i.quantity,i.line_total,d.doc_number,d.document_at
            FROM ops_document_items i JOIN ops_documents d ON d.document_id=i.document_id
              AND d.tenant_id=i.tenant_id AND d.branch_id=i.branch_id
            WHERE i.tenant_id=:tid AND i.branch_id=:bid AND d.doc_type='sale' AND d.doc_status='posted'
              AND d.document_at>=:start AND d.document_at<:end ORDER BY i.line_id LIMIT :size"""), args).mappings().all()
        records = []
        for row in rows:
            try:
                quantity = stock.quantity(str(row['quantity']))
            except ApiError:
                raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Stored line quantity requires review') from None
            if quantity <= 0 or not row['product_name_snapshot'] or not row['unit_symbol_snapshot']:
                raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Stored line context requires review')
            records.append({'id': int(row['line_id']), 'document_id': int(row['document_id']),
                'product_id': int(row['product_id']), 'product_name': row['product_name_snapshot'],
                'quantity': stock.decimal_text(quantity), 'unit': row['unit_symbol_snapshot'],
                'reference': row['doc_number'], 'recorded_at': _timestamp(row['document_at']),
                'status': 'posted', 'amount_paise': str(paise(row['line_total']))})
        totals = {'posted_line_count': str(len(records)),
                  'line_total_paise': str(sum(int(r['amount_paise']) for r in records))}
        # Bill-level discount allocations, returns, COGS and unit conversions are
        # separate policies. Never sum incompatible unit quantities as a KPI.
        event = 'document_at'
    elif kind == 'payments':
        # This report is Sales collections only. Purchases/returns require their
        # separate domain grants and must never leak through a payment join.
        rows = db.execute(text("""SELECT p.payment_id,p.payment_at,p.payment_status,p.payment_method,p.direction,
            p.amount,d.doc_status,d.doc_number FROM fin_payments p
            JOIN ops_documents d ON d.document_id=p.document_id AND d.tenant_id=p.tenant_id AND d.branch_id=p.branch_id
            WHERE p.tenant_id=:tid AND p.branch_id=:bid AND d.doc_type='sale'
            AND p.payment_at>=:start AND p.payment_at<:end ORDER BY p.payment_id LIMIT :size"""), args).mappings().all()
        records = [{'id': int(r['payment_id']), 'reference': r['doc_number'], 'recorded_at': _timestamp(r['payment_at']),
                    'status': r['payment_status'], 'method': r['payment_method'], 'direction': r['direction'],
                    'document_status': r['doc_status'], 'amount_paise': str(paise(r['amount']))} for r in rows]
        totals = {key: '0' for key in ('confirmed_in_paise', 'confirmed_out_paise', 'pending_in_paise', 'pending_out_paise', 'unposted_confirmed_count')}
        for r in records:
            if r['direction'] not in ('in', 'out') or r['status'] not in ('confirmed', 'pending', 'failed', 'void'):
                raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Payment source state requires review')
            prefix = 'confirmed' if r['status'] == 'confirmed' and r['document_status'] == 'posted' else 'pending' if r['status'] == 'pending' else None
            if prefix:
                key = prefix + '_' + r['direction'] + '_paise'
                totals[key] = str(int(totals[key]) + int(r['amount_paise']))
            elif r['status'] == 'confirmed' and r['document_status'] != 'posted':
                totals['unposted_confirmed_count'] = str(int(totals['unposted_confirmed_count']) + 1)
        event = 'payment_at'
    else:
        rows = db.execute(text("""SELECT expense_id,expense_code,expense_at,expense_status,amount
            FROM fin_expenses WHERE tenant_id=:tid AND branch_id=:bid
            AND expense_at>=:start AND expense_at<:end ORDER BY expense_id LIMIT :size"""), args).mappings().all()
        records = [{'id': int(r['expense_id']), 'reference': r['expense_code'], 'recorded_at': _timestamp(r['expense_at']),
                    'status': r['expense_status'], 'amount_paise': str(paise(r['amount']))} for r in rows]
        totals = {status + '_reference_paise': '0' for status in ('draft', 'approved', 'paid', 'void')}
        for r in records:
            key = r['status'] + '_reference_paise'
            if key not in totals:
                raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Expense source state requires review')
            totals[key] = str(int(totals[key]) + int(r['amount_paise']))
        # These are recorded reference amounts by expense_at, not payment-at
        # cash outflow or a verified amount+tax accounting policy.
        event = 'expense_at'
    if len(records) > MAX_RECORDS:
        raise ApiError(413, 'REPORT_WINDOW_TOO_LARGE', 'More than 5000 source records; choose a smaller date window')
    if any(int(r['amount_paise']) < 0 for r in records):
        raise ApiError(409, 'REPORT_RECONCILIATION_REQUIRED', 'Negative source amount requires review')
    return records, totals, event


def _read(session, kind, *, contracts, date_from=None, date_to=None, offset='0', limit='50', snapshot=None):
    if kind not in contracts:
        raise ApiError(404, 'REPORT_UNAVAILABLE', 'Unsupported source report')
    custom = date_from is not None or date_to is not None
    today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    if custom and (date_from is None or date_to is None):
        raise ApiError(400, 'INVALID_REPORT_PERIOD', 'Supply both report dates')
    start, last = _date(date_from if custom else today), _date(date_to if custom else today)
    if not 0 <= (last - start).days <= 30:
        raise ApiError(400, 'INVALID_REPORT_PERIOD', 'Use an ordered period of at most 31 calendar dates')
    after = last + timedelta(days=1)
    position = sync._positive(offset, 'offset', allow_zero=True, maximum=MAX_RECORDS)
    size = sync._positive(limit, 'limit', maximum=100)
    if (position and snapshot is None) or (snapshot is not None and (not isinstance(snapshot, str) or not re.fullmatch(r'[a-f0-9]{64}', snapshot))):
        raise ApiError(400, 'INVALID_REPORT_SNAPSHOT', 'Continuation requires the original report snapshot')
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, _ = _authorize(db, session, kind, custom, contracts)
        sync._branch(db, scope, lock=True, engine=engine)
        _authorize(db, session, kind, custom, contracts)
        records, totals, event = _sources(db, scope, kind, start, after)
        metadata = {'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'kind': kind,
                    'date_from': start.strftime('%Y-%m-%d'), 'date_to': last.strftime('%Y-%m-%d'),
                    'time_basis': TIME_BASIS, 'event_field': event, 'totals': totals, 'source_count': len(records)}
        digest = hashlib.sha256(json.dumps({**metadata, 'records': records}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if snapshot is not None and digest != snapshot:
            raise ApiError(409, 'REPORT_SNAPSHOT_CHANGED', 'Source records changed; refresh the complete report')
        if position > len(records):
            raise ApiError(400, 'INVALID_REPORT_SNAPSHOT', 'Cursor is outside this source snapshot')
        _, authorization = _authorize(db, session, kind, custom, contracts)
        return {'authorization': authorization, **metadata, 'snapshot': digest,
                'generated_at_utc': datetime.now(timezone.utc).isoformat(), 'cached': False,
                'records': records[position:position + size],
                'next_offset': position + size if position + size < len(records) else None}


def read(session, kind, **query):
    return _read(session, kind, contracts=CONTRACTS, **query)


def dashboard(session, kind):
    # A separately granted Dashboard action exposes only the same bounded current
    # date computation. It cannot accept custom periods or report/export grants.
    return _read(session, kind, contracts=DASHBOARD_CONTRACTS)
