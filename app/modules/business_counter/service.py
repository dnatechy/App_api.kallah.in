"""Online, explicitly entitled counter operations. No offline or UPI override.

Branch serialization, original actor/device receipts, exact money, current stock
versions and immutable posted documents are shared across all commercial plans.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from sqlalchemy import text
from app.core.business_access import require_business_read as require_action
from app.core.business_catalog import product
from app.core.errors import ApiError
from app.modules.inventory import stock
from app.modules.phase1 import service as finance
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync

FEATURES = {
    'branch_contact_update': ('branches.branch_contact', 'branches.manage'),
    'branch_hours_update': ('branches.branch_business_hours', 'branches.manage'),
    'pos_receipt_update': ('admin.receipt_template', 'admin.manage'),
    'branch_profile_update': ('branches.manage', 'branches.branch_profile'),
    'asset_maintenance_expense_link': ('assets.manage', 'assets.maintenance_log', 'assets.repair_expenses', 'expense.view'),
    'branch_price': ('inventory.branch_price_update',),
    'branch_availability': ('inventory.branch_availability_update',),
    'cash_open': ('cash.shift_opening', 'cash.opening_balance'),
    'cash_close': ('cash.shift_closing',),
    'cash_in': ('cash.cash_in',),
    'cash_out': ('cash.cash_out',),
    'sale_cash': ('sales.create', 'sales.post', 'sales.checkout_cash', 'cash.cash_sale_entry'),
    'sale_upi_pending': ('sales.create', 'sales.post'),
    'sale_metadata_update': ('sales.view', 'sales.post', 'sales.draft_edit'),
    'sale_draft_update': ('sales.view', 'sales.post', 'sales.draft_edit', 'inventory.view'),
    'sale_cancel_pending': ('sales.view', 'sales.post', 'sales.draft_edit'),
    'customer_create': ('customer.manage',),
    'customer_update': ('customer.manage',),
    'customer_archive': ('customer.manage',),
    'customer_consent': ('customer.contact_preferences',),
    'asset_create': ('assets.manage',),
    'asset_update': ('assets.manage',),
    'asset_purchase_details': ('assets.manage', 'assets.purchase_details'),
    'asset_maintenance_create': ('assets.manage', 'assets.maintenance_log', 'assets.service_reminders'),
    'asset_maintenance_update': ('assets.manage', 'assets.maintenance_log', 'assets.service_reminders'),
    'employee_profile_create': ('employee.manage', 'employee.profile'),
    'employee_profile_update': ('employee.manage', 'employee.profile'),
    'employee_clock_in': ('employee.attendance', 'employee.clock_in_out'),
    'employee_clock_out': ('employee.attendance', 'employee.clock_in_out'),
    'order_create': ('orders.create', 'inventory.view'),
    'order_update': ('orders.manage', 'inventory.view'),
    'order_cancel': ('orders.manage', 'orders.status_update'),
    'order_accept': ('orders.manage', 'orders.status_update'),
    'order_prepare': ('orders.manage', 'orders.status_update', 'orders.preparation_queue'),
    'order_ready': ('orders.manage', 'orders.status_update', 'orders.preparation_queue'),
    'order_convert_cash': ('orders.manage', 'orders.order_detail', 'orders.order_to_invoice', 'inventory.view', 'sales.create', 'sales.post', 'sales.checkout_cash', 'cash.cash_sale_entry'),
    'expense_create': ('expense.create',),
    'expense_update': ('expense.create',),
    'expense_void': ('expense.create',),
}


def authorize(db, session, kind):
    result = None
    for feature in FEATURES[kind]:
        result = require_action(db, session, feature)
    return result


def _cash_summary(db, scope, row):
    entries = db.execute(text("""SELECT e.*,p.payment_method,p.payment_status,p.direction AS payment_direction,
        p.amount AS payment_amount,d.doc_status FROM fin_cash_entries e
        LEFT JOIN fin_payments p ON p.payment_id=e.source_payment_id AND p.tenant_id=e.tenant_id AND p.branch_id=e.branch_id
        LEFT JOIN ops_documents d ON d.document_id=p.document_id AND d.tenant_id=e.tenant_id AND d.branch_id=e.branch_id
        WHERE e.session_id=:sid AND e.tenant_id=:tid AND e.branch_id=:bid"""), {**scope, 'sid': row['session_id']}).mappings()
    for entry in entries:
        invalid = finance.paise(entry['amount']) <= 0 or entry['direction'] not in ('in', 'out')
        if entry['entry_kind'] == 'payment':
            invalid |= (entry['source_payment_id'] is None or entry['payment_method'] != 'cash' or
                        entry.get('source_expense_id') is not None or
                        entry['payment_status'] != 'confirmed' or entry['doc_status'] != 'posted' or
                        entry['payment_direction'] != entry['direction'] or entry['payment_amount'] is None or
                        finance.paise(entry['payment_amount']) != finance.paise(entry['amount']))
        elif entry['entry_kind'] == 'expense':
            from .cash_sources import expense_entry_valid
            invalid |= not expense_entry_valid(db, scope, entry)
        elif entry['entry_kind'] in ('manual_in', 'manual_out'):
            invalid |= (entry['source_payment_id'] is not None or
                        entry.get('source_expense_id') is not None or
                        entry['direction'] != ('in' if entry['entry_kind'] == 'manual_in' else 'out') or
                        not isinstance(entry['note'], str) or not entry['note'].strip())
        else:
            invalid = True
        if invalid:
            raise ApiError(409, 'CASH_RECONCILIATION_REQUIRED', 'Cash source records require authoritative review')
    if finance.paise(row['opening_amount']) < 0:
        raise ApiError(409, 'CASH_RECONCILIATION_REQUIRED', 'Opening balance requires review')
    expected = finance.expected_cash(db, row)
    counted = None if row['counted_close_amount'] is None else finance.paise(row['counted_close_amount'])
    last = int(db.execute(text('SELECT COALESCE(MAX(cash_entry_id),0) FROM fin_cash_entries WHERE tenant_id=:tid AND branch_id=:bid AND session_id=:sid'),
                          {**scope, 'sid': row['session_id']}).scalar())
    summary = {'session_id': int(row['session_id']), 'status': row['session_status'],
               'opening_paise': finance.paise(row['opening_amount']), 'expected_paise': expected,
               'counted_paise': counted, 'variance_paise': None if counted is None else counted - expected,
               'last_entry_id': last}
    summary['snapshot'] = hashlib.sha256(json.dumps(summary, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return summary


def cash_sessions(session, *, before_session_id='0', limit='30'):
    before = sync._positive(before_session_id, 'before_session_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=50)
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, authorization = require_action(db, session, 'cash.view')
        sync._branch(db, scope, lock=True, engine=engine)
        rows = db.execute(text("SELECT * FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid AND (:before=0 OR session_id<:before) ORDER BY session_id DESC LIMIT :size"),
                          {**scope, 'before': before, 'size': size + 1}).mappings().all()
        active = finance.active_cash(db, scope, required=False)
        return {'authorization': authorization, 'sessions': [_cash_summary(db, scope, row) for row in rows[:size]],
                'active_session': None if active is None else _cash_summary(db, scope, active),
                'next_before_session_id': int(rows[size - 1]['session_id']) if len(rows) > size else None}


def cash_entries(session, sid, *, after_entry_id='0', limit='50', snapshot=None):
    sid = sync._positive(sid, 'session_id')
    after = sync._positive(after_entry_id, 'after_entry_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, authorization = require_action(db, session, 'cash.ledger')
        sync._branch(db, scope, lock=True, engine=engine)
        row = db.execute(text('SELECT * FROM fin_cash_sessions WHERE tenant_id=:tid AND branch_id=:bid AND session_id=:sid'), {**scope, 'sid': sid}).mappings().first()
        if row is None:
            raise ApiError(404, 'CASH_SESSION_UNAVAILABLE', 'Cash session is outside this branch')
        summary = _cash_summary(db, scope, row)
        if (after and snapshot is None) or (snapshot is not None and snapshot != summary['snapshot']):
            raise ApiError(409, 'CASH_SNAPSHOT_CHANGED', 'Cash changed; restart the ledger')
        if after > summary['last_entry_id']:
            raise ApiError(400, 'INVALID_INPUT', 'Cash cursor is outside this ledger')
        rows = db.execute(text("""SELECT e.cash_entry_id,e.entry_kind,e.direction,e.amount,e.note,
            e.source_payment_id,p.document_id,d.doc_number FROM fin_cash_entries e
            LEFT JOIN fin_payments p ON p.payment_id=e.source_payment_id AND p.tenant_id=e.tenant_id AND p.branch_id=e.branch_id
            LEFT JOIN ops_documents d ON d.document_id=p.document_id AND d.tenant_id=e.tenant_id AND d.branch_id=e.branch_id
            WHERE e.session_id=:sid AND e.tenant_id=:tid AND e.branch_id=:bid AND e.cash_entry_id>:after
            ORDER BY e.cash_entry_id LIMIT :size"""), {**scope, 'sid': sid, 'after': after, 'size': size + 1}).mappings().all()
        entries = [{'entry_id': int(r['cash_entry_id']), 'kind': r['entry_kind'], 'direction': r['direction'],
                    'amount_paise': finance.paise(r['amount']), 'note': r['note'], 'payment_id': r['source_payment_id'],
                    'document_id': r['document_id'], 'document_number': r['doc_number']} for r in rows[:size]]
        return {'authorization': authorization, 'session': summary, 'entries': entries,
                'next_after_entry_id': entries[-1]['entry_id'] if len(rows) > size else None}


def _current_cash(db, scope, payload):
    row = finance.active_cash(db, scope, sync._positive(payload.get('session_id'), 'session_id'))
    if payload.get('expected_snapshot') != _cash_summary(db, scope, row)['snapshot']:
        raise ApiError(409, 'CASH_SNAPSHOT_CHANGED', 'Review the current cash session before posting')
    return row


def _cash(db, scope, opid, kind, payload):
    if kind == 'cash_open':
        return finance.cash_action(db, scope, opid, kind, payload)
    row = _current_cash(db, scope, payload)
    value = {key: item for key, item in payload.items() if key != 'expected_snapshot'}
    if kind == 'cash_out' and finance.integer(value.get('amount_paise'), 'amount_paise', zero=False) > finance.expected_cash(db, row):
        raise ApiError(409, 'NEGATIVE_CASH_BLOCKED', 'Cash out exceeds the current drawer balance')
    return finance.cash_action(db, scope, opid, {'cash_in': 'cash_manual_in', 'cash_out': 'cash_manual_out'}.get(kind, kind), value)


def _branch_product(db, scope, kind, payload):
    field = 'selling_price_paise' if kind == 'branch_price' else 'is_available'
    if set(payload) != {'product_id', 'expected_version', field}:
        raise ApiError(400, 'INVALID_OPERATION', 'Exact branch product fields required')
    pid = sync._positive(payload['product_id'], 'product_id')
    expected = sync._positive(payload['expected_version'], 'expected_version')
    row = product(db, scope, pid)
    if row['record_version'] != expected:
        raise ApiError(409, 'BRANCH_PRODUCT_VERSION_CONFLICT', 'Branch product changed; review its current version')
    if kind == 'branch_price':
        value = finance.money(finance.integer(payload[field], field))
        column = 'selling_price'
    else:
        if type(payload[field]) is not bool:
            raise ApiError(400, 'INVALID_OPERATION', 'Availability must be a boolean')
        value, column = payload[field], 'is_available'
    db.execute(text('UPDATE mst_branch_products SET ' + column + '=:value,record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid'),
               {**scope, 'pid': pid, 'value': value})
    return pid, expected + 1


def _sale_number(db, scope, payload, opid):
    # Legacy clients retain their original immutable UUID document numbers.
    number = payload.get('sale_number')
    if 'sale_number' not in payload:
        return 'S-' + opid
    match = re.fullmatch(r'([1-9][0-9]{0,15})-S-([0-9]{6})-([0-9]{3})', number) if isinstance(number, str) else None
    if match is None or match[1] != str(scope['did']):
        raise ApiError(400, 'INVALID_SALE_NUMBER', 'Sales number must belong to the authenticated device')
    try:
        datetime.strptime(match[2], '%d%m%y')
    except ValueError as error:
        raise ApiError(400, 'INVALID_SALE_NUMBER', 'Invalid Sales number date') from error
    # post() already holds this branch's write lock; a second operation cannot
    # steal a reserved number. Retries return the original receipt before here.
    if db.execute(text("SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type='sale' AND doc_number=:number"),
                  {**scope, 'number': number}).first():
        raise ApiError(409, 'SALE_NUMBER_CONFLICT', 'Sales number is already recorded; review the existing receipt')
    return number


def _sale(db, scope, session, opid, kind, payload, engine):
    pending = kind == 'sale_upi_pending'
    expected_keys = {'lines', 'customer_id'} | (set() if pending else {'session_id', 'expected_snapshot'})
    if 'sale_number' in payload:
        expected_keys.add('sale_number')
    if set(payload) != expected_keys or not isinstance(payload['lines'], list) or not 1 <= len(payload['lines']) <= 100:
        raise ApiError(400, 'INVALID_DOCUMENT', 'Exact sale fields and 1 to 100 lines required')
    customer = payload['customer_id']
    if customer is not None:
        require_action(db, session, 'sales.customer_attach')
        require_action(db, session, 'customer.view')
        customer = sync._positive(customer, 'customer_id')
        if not db.execute(text("SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid AND status='active'"), {**scope, 'cid': customer}).first():
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Active customer in this branch required')
    cash = None if pending else _current_cash(db, scope, payload)
    lines, seen, total = [], set(), 0
    for raw in sorted(payload['lines'], key=lambda row: row.get('product_id', 0) if isinstance(row, dict) and type(row.get('product_id')) is int else 0):
        if not isinstance(raw, dict) or set(raw) != {'product_id', 'quantity', 'unit_price_paise', 'balance_version', 'product_version'}:
            raise ApiError(400, 'INVALID_DOCUMENT', 'Invalid sale item fields')
        pid = sync._positive(raw['product_id'], 'product_id')
        if pid in seen:
            raise ApiError(400, 'INVALID_DOCUMENT', 'Combine duplicate product lines')
        seen.add(pid)
        current = product(db, scope, pid)
        price = finance.integer(raw['unit_price_paise'], 'unit_price_paise')
        if (current['selling_price'] is None or not current['is_available'] or
                sync._positive(raw['product_version'], 'product_version') != current['record_version'] or
                finance.paise(current['selling_price']) != price):
            raise ApiError(409, 'PRICE_CHANGED', 'Use current available branch products and prices')
        qty = stock.quantity(raw['quantity'], current['quantity_decimals'])
        if qty <= 0 or qty * price % 1000:
            raise ApiError(400, 'INVALID_QUANTITY', 'Use positive unit quantities without fractional paise')
        amount = finance.integer(qty * price // 1000, 'line total')
        total = finance.integer(total + amount, 'sale total')
        before, version = stock._balance(db, scope, pid, engine, lock=True) if current['track_stock'] else (0, 0)
        if sync._positive(raw['balance_version'], 'balance_version', allow_zero=True) != version:
            raise ApiError(409, 'STOCK_VERSION_CONFLICT', 'Stock changed; review the current quantity')
        if current['track_stock'] and before < qty:
            raise ApiError(409, 'NEGATIVE_STOCK_BLOCKED', 'Insufficient verified stock')
        lines.append((pid, qty, price, amount, current, version, before - qty))
    if total <= 0:
        raise ApiError(400, 'INVALID_AMOUNT', 'Sale total must be positive')
    number = _sale_number(db, scope, payload, opid)
    stamp = datetime.now(timezone.utc).replace(tzinfo=None)
    doc = db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,
        doc_status,customer_id,created_by_user_id,document_note,subtotal_amount,grand_total_amount,document_at,posted_at)
        VALUES(:tid,:bid,'sale',:number,:key,:status,:customer,:uid,:note,:total,:total,:stamp,:posted)"""),
        {**scope, 'number': number, 'key': 'sale:' + opid, 'status': 'confirmed' if pending else 'posted',
         'customer': customer, 'note': 'UPI pending trusted provider verification' if pending else 'Cash received; zero tax/discount',
         'total': finance.money(total), 'stamp': stamp, 'posted': None if pending else stamp}).lastrowid
    events = []
    for index, (pid, qty, price, amount, current, version, after) in enumerate(lines, 1):
        line = db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,
            product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,line_total)
            VALUES(:doc,:tid,:bid,:line,:pid,:name,:unit,:qty,:price,:amount,:amount)"""),
            {**scope, 'doc': doc, 'line': index, 'pid': pid, 'name': current['product_name'], 'unit': current['unit_symbol'],
             'qty': stock.decimal_text(qty), 'price': finance.money(price), 'amount': finance.money(amount)}).lastrowid
        if not pending and current['track_stock']:
            db.execute(text("""INSERT INTO inv_stock_movements(document_id,document_line_id,tenant_id,branch_id,
                product_id,movement_type,quantity_change) VALUES(:doc,:line,:tid,:bid,:pid,'sale_out',:qty)"""),
                {**scope, 'doc': doc, 'line': line, 'pid': pid, 'qty': stock.decimal_text(-qty)})
            db.execute(text('UPDATE inv_stock_balances SET on_hand_qty=:qty,balance_version=balance_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid'),
                       {**scope, 'pid': pid, 'qty': stock.decimal_text(after)})
            events.append(('stock_balance', str(pid), version + 1))
    payment = db.execute(text("""INSERT INTO fin_payments(document_id,tenant_id,branch_id,payment_request_key,
        direction,payment_method,payment_status,amount,confirmed_at) VALUES(:doc,:tid,:bid,:opid,'in',:method,:status,:total,:stamp)"""),
        {**scope, 'doc': doc, 'opid': opid, 'method': 'upi' if pending else 'cash', 'status': 'pending' if pending else 'confirmed',
         'total': finance.money(total), 'stamp': None if pending else stamp}).lastrowid
    if not pending:
        db.execute(text("""INSERT INTO fin_cash_entries(session_id,tenant_id,branch_id,entry_key,entry_kind,
            direction,amount,source_payment_id,entered_by_user_id) VALUES(:sid,:tid,:bid,:opid,'payment','in',:total,:payment,:uid)"""),
            {**scope, 'sid': cash['session_id'], 'opid': opid, 'total': finance.money(total), 'payment': payment})
        events.append(('cash_session', str(cash['session_id']), 1))
    return doc, events


def _sale_metadata_update(db, scope, session, payload):
    """Correct nonfinancial Sale information in place, preserving immutable facts.

    Never mutate document identity, date, items, stock, payment, cash or total.
    Version-checked under the same branch lock as posting.
    """
    if set(payload) != {'document_id', 'expected_version', 'customer_id', 'note'}:
        raise ApiError(400, 'INVALID_DOCUMENT', 'Exact sale correction fields required')
    document_id = sync._positive(payload['document_id'], 'document_id')
    expected = sync._positive(payload['expected_version'], 'expected_version')
    note = payload['note']
    if not isinstance(note, str) or len(note) > 255 or any(ord(c) < 32 and c not in '\n\t' for c in note):
        raise ApiError(400, 'INVALID_DOCUMENT', 'A safe Sale note up to 255 characters is required')
    customer = payload['customer_id']
    if customer is not None:
        customer = sync._positive(customer, 'customer_id')
    row = db.execute(text("""
        SELECT document_id,record_version,customer_id,document_note,doc_status
        FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND document_id=:doc AND doc_type='sale'
    """), {**scope, 'doc': document_id}).mappings().first()
    if row is None:
        raise ApiError(404, 'SALE_NOT_FOUND', 'Sale does not belong to this branch')
    if int(row['record_version']) != expected:
        raise ApiError(409, 'SALE_VERSION_CONFLICT', 'Bill version differs from the saved edit; refresh before editing')
    if row['doc_status'] not in ('draft', 'confirmed', 'posted'):
        raise ApiError(409, 'SALE_NOT_EDITABLE', 'This sale status is not editable')
    if row['customer_id'] == customer and (row['document_note'] or '') == note:
        raise ApiError(409, 'SALE_UNCHANGED', 'No Sale details were changed')
    if row['customer_id'] != customer:
        require_action(db, session, 'sales.customer_attach')
        require_action(db, session, 'customer.view')
        if customer is not None and not db.execute(text("""
            SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid
              AND customer_id=:cid AND status='active'
        """), {**scope, 'cid': customer}).first():
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Active branch customer required')
    db.execute(text("""
        UPDATE ops_documents SET customer_id=:cid,document_note=:note,
          record_version=record_version+1,updated_at=UTC_TIMESTAMP()
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
          AND record_version=:expected AND doc_type='sale'
    """), {**scope, 'doc': document_id, 'expected': expected, 'cid': customer, 'note': note})
    return document_id, expected + 1


def _sale_cancel_pending(db, scope, payload):
    """Versioned cancellation, never destructive removal of posted financial data.

    Only a recorded unpaid UPI sale, no paid funds, no cash ledger,
    no stock movements and no dependent documents can be cancelled. The bill
    identity, lines and payment evidence remain available for audit/recovery.
    """
    if set(payload) != {'document_id', 'expected_version'}:
        raise ApiError(400, 'INVALID_DOCUMENT', 'Exact sale cancellation fields required')
    document_id = sync._positive(payload['document_id'], 'document_id')
    expected = sync._positive(payload['expected_version'], 'expected_version')
    args = {**scope, 'doc': document_id}
    bill = db.execute(text("""
        SELECT document_id,record_version,doc_status,posted_at
        FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND document_id=:doc AND doc_type='sale'
    """), args).mappings().first()
    if bill is None:
        raise ApiError(404, 'SALE_NOT_FOUND', 'Bill not found in this branch')
    if int(bill['record_version']) != expected:
        raise ApiError(409, 'SALE_VERSION_CONFLICT', 'Bill version differs from the saved cancellation; refresh first')
    if bill['doc_status'] not in ('draft', 'confirmed') or bill['posted_at'] is not None:
        raise ApiError(409, 'SALE_DELETE_REQUIRES_REVERSAL',
                       'Posted or paid sales require an audited refund/reversal, not Delete')
    payments = db.execute(text("""
        SELECT payment_id,payment_method,payment_status,direction,
               provider_name,payment_reference,confirmed_at
        FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid
          AND document_id=:doc
    """), args).mappings().all()
    if len(payments) != 1 or any(
        p['payment_method'] != 'upi' or p['payment_status'] != 'pending'
        or p['direction'] != 'in' or p['provider_name'] or p['payment_reference']
        or p['confirmed_at'] is not None for p in payments
    ):
        raise ApiError(409, 'SALE_DELETE_REQUIRES_REVERSAL',
                       'Only unverified UPI sales can be cancelled')
    has_cash = db.execute(text("""
        SELECT 1 FROM fin_cash_entries e
        JOIN fin_payments p ON p.payment_id=e.source_payment_id
          AND p.tenant_id=e.tenant_id AND p.branch_id=e.branch_id
        WHERE p.tenant_id=:tid AND p.branch_id=:bid AND p.document_id=:doc
        LIMIT 1
    """), args).first()
    has_stock = db.execute(text("""
        SELECT 1 FROM inv_stock_movements WHERE tenant_id=:tid
          AND branch_id=:bid AND document_id=:doc LIMIT 1
    """), args).first()
    has_dependent = db.execute(text("""
        SELECT 1 FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND source_document_id=:doc LIMIT 1
    """), args).first()
    if has_cash or has_stock or has_dependent:
        raise ApiError(409, 'SALE_DELETE_REQUIRES_REVERSAL',
                       'Bill already has linked financial, stock or return activity')
    db.execute(text("""
        UPDATE fin_payments SET payment_status='void',updated_at=UTC_TIMESTAMP()
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
          AND direction='in' AND payment_method='upi' AND payment_status='pending'
    """), args)
    db.execute(text("""
        UPDATE ops_documents SET doc_status='cancelled',
          record_version=record_version+1,updated_at=UTC_TIMESTAMP()
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
          AND doc_type='sale' AND doc_status IN ('draft','confirmed') AND record_version=:ver
    """), {**args, 'ver': expected})
    return document_id, expected+1


def _sale_draft_update(db, scope, session, payload, engine):
    """Edit an *unpaid* UPI draft in-place, before any provider acceptance.

    Original doc ID/number and payment ID remain stable. No stock or cash
    movement is performed. A provider-linked or confirmed payment is NEVER
    repriced, and every mutation is versioned and audited by post().
    """
    if set(payload) != {'document_id', 'expected_version', 'customer_id', 'note', 'lines'}:
        raise ApiError(400, 'INVALID_DOCUMENT', 'Exact versioned UPI draft fields required')
    doc = sync._positive(payload['document_id'], 'document_id')
    expected = sync._positive(payload['expected_version'], 'expected_version')
    note = payload['note']
    if not isinstance(note, str) or len(note) > 255 or any(ord(c) < 32 and c not in ('\n', '\t') for c in note):
        raise ApiError(400, 'INVALID_DOCUMENT', 'Invalid draft note')
    source = payload['lines']
    if not isinstance(source, list) or not 1 <= len(source) <= 100:
        raise ApiError(400, 'INVALID_DOCUMENT', 'Recorded UPI Sale requires 1 to 100 products')
    args = {**scope, 'doc': doc}
    bill = db.execute(text("""
        SELECT document_id,record_version,doc_status,posted_at,customer_id,
               document_note,grand_total_amount
        FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND document_id=:doc AND doc_type='sale'
    """), args).mappings().first()
    if bill is None:
        raise ApiError(404, 'SALE_NOT_FOUND', 'Bill unavailable in current branch')
    if int(bill['record_version']) != expected:
        raise ApiError(409, 'SALE_VERSION_CONFLICT', 'Sale changed; reopen the current bill')
    if bill['doc_status'] not in ('draft', 'confirmed') or bill['posted_at'] is not None:
        raise ApiError(409, 'SALE_DRAFT_NOT_EDITABLE', 'Only unverified UPI sales are editable here')
    payments = db.execute(text("""
        SELECT payment_id,payment_method,payment_status,direction,
               provider_name,payment_reference,confirmed_at
        FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
    """), args).mappings().all()
    if len(payments) != 1 or any(
        p['payment_method'] != 'upi' or p['payment_status'] != 'pending'
        or p['direction'] != 'in' or p['provider_name'] or p['payment_reference']
        or p['confirmed_at'] is not None for p in payments
    ):
        raise ApiError(409, 'UPI_PAYMENT_REVIEW_REQUIRED',
                       'Linked or confirmed UPI payment cannot be changed')
    if db.execute(text("""
        SELECT 1 FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid
          AND document_id=:doc LIMIT 1
    """), args).first() or db.execute(text("""
        SELECT 1 FROM fin_cash_entries e JOIN fin_payments p
          ON e.source_payment_id=p.payment_id AND e.tenant_id=p.tenant_id
          AND e.branch_id=p.branch_id
        WHERE p.tenant_id=:tid AND p.branch_id=:bid AND p.document_id=:doc LIMIT 1
    """), args).first() or db.execute(text("""
        SELECT 1 FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
          AND source_document_id=:doc LIMIT 1
    """), args).first():
        raise ApiError(409, 'SALE_DRAFT_NOT_EDITABLE', 'Financially linked UPI Sale cannot be changed')
    customer = payload['customer_id']
    if customer is not None:
        customer = sync._positive(customer, 'customer_id')
    if customer != bill['customer_id']:
        require_action(db, session, 'sales.customer_attach')
        require_action(db, session, 'customer.view')
        if customer is not None and not db.execute(text("""
            SELECT 1 FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid
              AND customer_id=:cid AND status='active'
        """), {**scope, 'cid': customer}).first():
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Active customer required')
    original = db.execute(text("""
        SELECT product_id,quantity,unit_price FROM ops_document_items
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
        ORDER BY line_number
    """), args).mappings().all()
    current_signature = [(int(x['product_id']), stock.decimal_text(stock.quantity(str(x['quantity']))),
                          finance.paise(x['unit_price'])) for x in original]
    lines, seen, total = [], set(), 0
    for raw in source:
        if not isinstance(raw, dict) or set(raw) != {
            'product_id', 'quantity', 'unit_price_paise', 'product_version', 'balance_version'
        }:
            raise ApiError(400, 'INVALID_DOCUMENT', 'Exact product, quantity and price required')
        pid = sync._positive(raw['product_id'], 'product_id')
        if pid in seen:
            raise ApiError(400, 'INVALID_DOCUMENT', 'Combine duplicate UPI Sale items')
        seen.add(pid)
        current = product(db, scope, pid)
        price = finance.integer(raw['unit_price_paise'], 'unit_price_paise')
        if (not current['is_available'] or current['selling_price'] is None
                or sync._positive(raw['product_version'], 'product_version') != current['record_version']
                or finance.paise(current['selling_price']) != price):
            raise ApiError(409, 'PRICE_CHANGED', 'Product price or availability changed; reopen draft')
        qty = stock.quantity(raw['quantity'], current['quantity_decimals'])
        if qty <= 0 or qty * price % 1000:
            raise ApiError(400, 'INVALID_QUANTITY', 'Exact positive quantity required')
        amount = finance.integer(qty * price // 1000, 'line total')
        total = finance.integer(total + amount, 'draft total')
        before, balance = stock._balance(db, scope, pid, engine, lock=True) if current['track_stock'] else (0, 0)
        if sync._positive(raw['balance_version'], 'balance_version', allow_zero=True) != balance:
            raise ApiError(409, 'STOCK_VERSION_CONFLICT', 'Stock baseline changed; reload product')
        if current['track_stock'] and before < qty:
            raise ApiError(409, 'NEGATIVE_STOCK_BLOCKED', 'Insufficient stock for UPI Sale')
        lines.append((pid, stock.decimal_text(qty), price, amount, current))
    if total <= 0:
        raise ApiError(400, 'INVALID_AMOUNT', 'Draft total must be positive')
    new_signature = [(line[0], line[1], line[2]) for line in lines]
    if (new_signature == current_signature and customer == bill['customer_id']
            and note == (bill['document_note'] or '')):
        raise ApiError(409, 'SALE_UNCHANGED', 'No UPI Sale details changed')
    # Replacing unpaid draft lines is safe only after all checks above. It is
    # NOT a posted-sale refund or an inventory adjustment.
    db.execute(text("""
        DELETE FROM ops_document_items
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
    """), args)
    for index, (pid, qty, price, amount, current) in enumerate(lines, 1):
        db.execute(text("""
            INSERT INTO ops_document_items(
                document_id,tenant_id,branch_id,line_number,product_id,
                product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,
                line_subtotal,line_total
            ) VALUES (:doc,:tid,:bid,:line,:pid,:name,:unit,:qty,:price,:amount,:amount)
        """), {**args, 'line': index, 'pid': pid,
              'name': current['product_name'], 'unit': current['unit_symbol'],
              'qty': qty, 'price': finance.money(price), 'amount': finance.money(amount)})
    db.execute(text("""
        UPDATE fin_payments SET amount=:total,updated_at=UTC_TIMESTAMP()
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
          AND payment_id=:payment AND payment_status='pending'
    """), {**args, 'total': finance.money(total), 'payment': payments[0]['payment_id']})
    db.execute(text("""
        UPDATE ops_documents SET customer_id=:customer,document_note=:note,
          subtotal_amount=:total,grand_total_amount=:total,
          record_version=record_version+1,updated_at=UTC_TIMESTAMP()
        WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc
          AND doc_status IN ('draft','confirmed') AND record_version=:version
    """), {**args, 'customer': customer, 'note': note, 'total': finance.money(total), 'version': expected})
    return doc, expected + 1


def post(session, operation):
    if not isinstance(operation, dict) or set(operation) != {'operation_id', 'local_sequence', 'actor_user_id', 'kind', 'payload'}:
        raise ApiError(400, 'INVALID_OPERATION', 'Exact counter operation fields required')
    kind, payload = operation['kind'], operation['payload']
    if not isinstance(kind, str) or kind not in FEATURES or not isinstance(payload, dict):
        raise ApiError(400, 'ACTION_UNSUPPORTED', 'This business action is not approved')
    opid = sync._uuid(operation['operation_id'])
    sequence = sync._positive(operation['local_sequence'], 'local_sequence')
    actor = sync._positive(operation['actor_user_id'], 'actor_user_id')
    digest = hashlib.sha256(json.dumps(operation, sort_keys=True, separators=(',', ':')).encode()).digest()
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, _ = authorize(db, session, kind)
        if actor != scope['uid']:
            raise ApiError(403, 'ORIGINAL_ACTOR_REQUIRED', 'Original user must submit this counter operation')
        branch = sync._branch(db, scope, lock=True, engine=engine)
        authorize(db, session, kind)
        args = {**scope, 'opid': opid, 'local_seq': sequence}
        prior = sync._row(db, sync.OPERATION_SQL, args)
        if prior:
            if prior['device_id'] != scope['did'] or bytes(prior['request_sha256']) != digest or prior['result_code'] != 'BUSINESS_' + kind.upper():
                raise ApiError(409, 'OPERATION_CONFLICT', 'Counter operation identity changed')
            return _receipt(db, scope, opid)
        if sync._row(db, sync.SEQUENCE_SQL, args):
            raise ApiError(409, 'SEQUENCE_CONFLICT', 'Device sequence already used')
        if kind == 'sale_draft_update':
            entity, version = _sale_draft_update(db, scope, session, payload, engine)
            entity_type, events = 'sale_document', []
        elif kind == 'sale_cancel_pending':
            entity, version = _sale_cancel_pending(db, scope, payload)
            entity_type, events = 'sale_document', []
        elif kind == 'sale_metadata_update':
            entity, version = _sale_metadata_update(db, scope, session, payload)
            entity_type, events = 'sale_document', []
        elif kind.startswith('customer_'):
            from .customer import change
            entity, version = change(db, scope, kind, payload, engine)
            entity_type, events = 'customer', []
        elif kind.startswith('asset_'):
            from .assets import change
            entity, version, events = change(db, scope, kind, payload, engine, session)
            entity_type = 'asset'
        elif kind.startswith('employee_'):
            from .employees import change
            entity, version, entity_type = change(db, scope, kind, payload, engine, int(branch['sync_revision']) + 1)
            events = []
        elif kind.startswith('order_'):
            from .orders import change
            entity, version, events = change(db, scope, session, opid, kind, payload, engine)
            entity_type = 'order_document'
        elif kind.startswith('expense_'):
            from .expenses import change
            entity, version = change(db, scope, kind, payload, engine)
            entity_type, events = 'expense', []
        elif kind in ('branch_contact_update', 'branch_hours_update', 'pos_receipt_update'):
            from .preferences import change as preferences_change
            entity, version = preferences_change(db, scope, kind, payload)
            entity_type, events = 'branch_preferences', []
        elif kind == 'branch_profile_update':
            from .branches import change as branch_change
            entity, version = branch_change(db, scope, payload, branch)
            entity_type, events = 'branch_profile', []
        elif kind.startswith('branch_'):
            entity, version = _branch_product(db, scope, kind, payload)
            entity_type, events = 'branch_product', []
        elif kind.startswith('cash_'):
            entity = _cash(db, scope, opid, kind, payload)
            entity_type, version, events = 'cash_session', 1, []
        else:
            entity, events = _sale(db, scope, session, opid, kind, payload, engine)
            entity_type, version = 'sale_document', 1
        events.insert(0, (entity_type, str(entity), version))
        change = int(branch['sync_revision'])
        for event_type, key, record_version in events:
            change += 1
            db.execute(text("""INSERT INTO ops_sync_changes(tenant_id,branch_id,change_seq,entity_type,entity_key,
                record_version,change_kind,origin_operation_id,changed_at)
                VALUES(:tid,:bid,:change,:type,:key,:version,:change_kind,:opid,UTC_TIMESTAMP())"""),
                {**args, 'change': change, 'type': event_type, 'key': key, 'version': record_version,
                 'change_kind': 'tombstone' if kind == 'customer_archive' else 'upsert'})
        db.execute(text('UPDATE org_tenants SET sync_revision=:change WHERE tenant_id=:tid AND branch_id=:bid'), {**scope, 'change': change})
        authorize(db, session, kind)
        db.execute(text("""INSERT INTO ops_sync_operations(tenant_id,branch_id,device_id,user_id,operation_id,local_sequence,
            request_sha256,entity_type,entity_key,operation_kind,process_status,result_code,result_entity_key,last_change_seq)
            VALUES(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,:type,:key,:operation_kind,'applied',:code,:key,:change)"""),
            {**args, 'digest': digest, 'type': entity_type, 'key': str(entity), 'code': 'BUSINESS_' + kind.upper(), 'change': change,
             'operation_kind': 'create' if kind in ('customer_create', 'asset_create', 'asset_maintenance_create', 'employee_profile_create', 'employee_clock_in', 'order_create', 'expense_create') else 'delete' if kind in ('customer_archive', 'sale_cancel_pending') else 'post' if kind == 'order_convert_cash' else 'update' if kind in ('sale_metadata_update', 'sale_draft_update') or kind.startswith(('customer_', 'asset_', 'employee_', 'order_', 'expense_', 'branch_', 'pos_')) else 'post'})
        return _receipt(db, scope, opid, replayed=False)


def _receipt(db, scope, opid, *, replayed=True):
    row = db.execute(text("SELECT * FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid AND result_code LIKE 'BUSINESS_%'"), {**scope, 'opid': opid}).mappings().first()
    if row is None:
        raise ApiError(404, 'BUSINESS_RECEIPT_NOT_FOUND', 'No committed counter receipt exists')
    if row['device_id'] != scope['did'] or row['user_id'] != scope['uid']:
        raise ApiError(403, 'RECEIPT_NOT_ALLOWED', 'Counter receipt belongs to another actor or device')
    kind = row['result_code'][9:].lower()
    if kind not in FEATURES:
        raise ApiError(409, 'BUSINESS_RECEIPT_INVALID', 'Unsupported counter receipt')
    version = None
    if row['entity_type'] == 'branch_preferences' or kind == 'branch_profile_update' or kind.startswith(('customer_', 'asset_', 'employee_clock_', 'order_', 'expense_')) or kind in ('sale_metadata_update', 'sale_draft_update', 'sale_cancel_pending'):
        version = db.execute(text("SELECT record_version FROM ops_sync_changes WHERE tenant_id=:tid AND branch_id=:bid AND origin_operation_id=:opid AND entity_type=:type"), {**scope, 'opid': opid, 'type': row['entity_type']}).scalar_one()
    maintenance_id = None
    sale_document_id = None
    if kind == 'order_convert_cash':
        sale_document_id = int(db.execute(text("SELECT entity_key FROM ops_sync_changes WHERE tenant_id=:tid AND branch_id=:bid AND origin_operation_id=:opid AND entity_type='sale_document'"), {**scope, 'opid': opid}).scalar_one())
    if kind.startswith('asset_maintenance_'):
        maintenance_id = int(db.execute(text("SELECT entity_key FROM ops_sync_changes WHERE tenant_id=:tid AND branch_id=:bid AND origin_operation_id=:opid AND entity_type='asset_maintenance'"), {**scope, 'opid': opid}).scalar_one())
    return {'operation_id': opid, 'kind': kind, 'entity_id': int(row['result_entity_key']),
            'record_version': int(version) if version is not None else None,
            'maintenance_id': maintenance_id,
            'sale_document_id': sale_document_id,
            'entity_type': row['entity_type'], 'change_seq': int(row['last_change_seq']),
            'request_sha256': bytes(row['request_sha256']).hex(),
            'status': 'upi_pending' if kind == 'sale_upi_pending' else 'posted', 'replayed': replayed}


def receipt(session, operation_id):
    with write_transaction(sync.get_engine()) as db:
        # Receipt lookup still revalidates the session even when no receipt exists.
        from app.core.business_access import load_business_policy
        scope, _, _ = load_business_policy(db, session)
        result = _receipt(db, scope, sync._uuid(operation_id))
        authorize(db, session, result['kind'])
        return result


def sales(session, *, before_document_id='0', limit='30', search='', status=''):
    before = sync._positive(before_document_id, 'before_document_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if (not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search) or
            status not in ('', 'draft', 'posted', 'cancelled', 'confirmed')):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid sales filter')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    with sync.get_engine().begin() as db:
        scope, authorization = require_action(db, session, 'sales.history')
        rows = db.execute(text("""SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
            AND doc_type='sale' AND (:before=0 OR document_id<:before) AND (:status='' OR doc_status=:status)
            AND doc_number LIKE :search ESCAPE '!' ORDER BY document_id DESC LIMIT :size"""),
            {**scope, 'before': before, 'status': status, 'search': literal, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'documents': [_sale_document(db, scope, r) for r in rows[:size]],
                'next_before_document_id': int(rows[size - 1]['document_id']) if len(rows) > size else None}


def _sale_document(db, scope, row, *, detail=False):
    from app.modules.purchases.service import _timestamp
    result = {'document_id': int(row['document_id']), 'number': row['doc_number'], 'status': row['doc_status'],
              'record_version': int(row['record_version']), 'customer_id': row['customer_id'],
              'total_paise': finance.paise(row['grand_total_amount']), 'document_at': _timestamp(row['document_at']),
              'posted_at': _timestamp(row['posted_at']), 'note': row['document_note']}
    result['payments'] = [{'payment_id': int(r['payment_id']), 'method': r['payment_method'],
                           'status': r['payment_status'], 'amount_paise': finance.paise(r['amount'])}
                          for r in db.execute(text("SELECT * FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc AND direction='in' ORDER BY payment_id"),
                                              {**scope, 'doc': row['document_id']}).mappings()]
    if detail:
        result['lines'] = finance.document_lines(db, scope, row['document_id'])
        for column in ('subtotal_amount', 'item_discount_amount', 'bill_discount_amount', 'tax_amount'):
            result[column.replace('_amount', '_paise')] = finance.paise(row[column])
    return result


def sale_detail(session, document_id):
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_action(db, session, 'sales.receipt_view')
        row = db.execute(text("SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc AND doc_type='sale'"),
                         {**scope, 'doc': sync._positive(document_id, 'document_id')}).mappings().first()
        if row is None:
            raise ApiError(404, 'SALE_NOT_FOUND', 'Sale is unavailable in this branch')
        result = _sale_document(db, scope, row, detail=True)
        # Current display footer is separate from the immutable invoice values.
        # Sales receipt access exposes branding, not Admin settings or grants.
        from .preferences import receipt_footer
        result['current_receipt_footer'] = receipt_footer(db, scope)
        require_action(db, session, 'sales.receipt_view')
        return {'authorization': authorization, 'document': result}


def customers(session, *, search='', after_customer_id='0', limit='30'):
    after = sync._positive(after_customer_id, 'after_customer_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid customer search')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    with sync.get_engine().begin() as db:
        scope, authorization = require_action(db, session, 'customer.view')
        require_action(db, session, 'sales.customer_attach')
        rows = db.execute(text("""SELECT customer_id,customer_name FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid
            AND status='active' AND customer_id>:after AND customer_name LIKE :search ESCAPE '!'
            ORDER BY customer_id LIMIT :size"""), {**scope, 'after': after, 'search': literal, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'customers': [dict(r) for r in rows[:size]],
                'next_after_customer_id': int(rows[size - 1]['customer_id']) if len(rows) > size else None}

# Ordinary branch Customer directory: independent of the Sales attach grant.
# Customer identities are always derived from the current authenticated scope;
# deleted rows stay persisted for receipt history but are never returned here.
def customer_directory(session, *, search='', status='', after_customer_id='0', limit='30'):
    after = sync._positive(after_customer_id, 'after_customer_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid customer search')
    if status not in ('', 'active', 'disabled'):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid customer status')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_action(db, session, 'customer.view')
        rows = db.execute(text("""SELECT customer_id,client_record_id,customer_code,customer_name,status,record_version
            FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id>:after
              AND status IN ('active','disabled') AND (:status='' OR status=:status)
              AND (customer_name LIKE :search ESCAPE '!' OR customer_code LIKE :search ESCAPE '!' OR phone_e164 LIKE :search ESCAPE '!')
            ORDER BY customer_id LIMIT :size"""),
            {**scope, 'after': after, 'status': status, 'search': literal, 'size': size + 1}).mappings().all()
        from .customer import projection
        shown = [projection(scope, row) for row in rows[:size]]
        require_action(db, session, 'customer.view')
        return {'authorization': authorization, 'customers': shown,
                'next_after_customer_id': int(shown[-1]['customer_id']) if len(rows) > size else None}


def customer_detail(session, customer_id):
    customer_id = sync._positive(customer_id, 'customer_id')
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_action(db, session, 'customer.view')
        row = db.execute(text("""SELECT customer_id,client_record_id,customer_code,customer_name,contact_name,
            phone_e164,email,address_line,gstin,marketing_opt_in,marketing_opt_in_at,status,record_version
            FROM mst_customers
            WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:cid
              AND status IN ('active','disabled')"""),
            {**scope, 'cid': customer_id}).mappings().first()
        if row is None:
            raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Customer unavailable in this branch')
        from .customer import projection
        data = projection(scope, row)
        require_action(db, session, 'customer.view')
        return {'authorization': authorization, 'customer': data}

# Current branch assignments, not a platform-wide staff directory.
def employees(session, *, search='', after_assignment_id='0', limit='30'):
    after = sync._positive(after_assignment_id, 'after_assignment_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if not isinstance(search, str) or len(search) > 80 or any(ord(c) < 32 for c in search):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid employee search')
    literal = '%' + search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
    stamp = datetime.now(timezone.utc).replace(tzinfo=None)
    with sync.get_engine().begin() as db:
        scope, authorization = require_action(db, session, 'employee.view')
        rows = db.execute(text("""SELECT b.assignment_id,b.user_id,b.role_code,
                u.email,u.status AS user_status
            FROM org_user_branches b
            JOIN org_users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id
            WHERE b.tenant_id=:tid AND b.branch_id=:bid
              AND b.assignment_id>:after
              AND b.status='active' AND u.status IN ('active','disabled')
              AND b.access_from<=:now
              AND (b.access_until IS NULL OR b.access_until>:now)
              AND u.email LIKE :search ESCAPE '!'
            ORDER BY b.assignment_id LIMIT :size"""),
            {**scope, 'after': after, 'now': stamp, 'search': literal,
             'size': size + 1}).mappings().all()
        shown = [dict(row) for row in rows[:size]]
        return {'authorization': authorization, 'employees': shown,
                'next_after_assignment_id': int(shown[-1]['assignment_id']) if len(rows) > size else None}

