"""General customer orders. No table/KOT, reservation, advance or partial posting."""
from datetime import datetime, timezone
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.business_catalog import product
from app.core.errors import ApiError
from app.modules.inventory import stock
from app.modules.phase1 import service as finance
from app.modules.sync import service as sync
from app.modules.purchases.service import _timestamp


def _row(db, scope, oid, engine=None):
    row = db.execute(text("SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id AND doc_type='order'" + (sync._lock_clause(engine) if engine else '')), {**scope, 'id': oid}).mappings().first()
    if row is None:
        raise ApiError(404, 'ORDER_UNAVAILABLE', 'Order is outside this branch')
    return row


def _lines(db, scope, oid):
    return db.execute(text('SELECT * FROM ops_document_items WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id ORDER BY line_number'), {**scope, 'id': oid}).mappings().all()


def _linked(db, scope, oid):
    rows = db.execute(text("SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND source_document_id=:id AND doc_type='sale' ORDER BY document_id"), {**scope, 'id': oid}).scalars().all()
    if len(rows) > 1:
        raise ApiError(409, 'ORDER_RECONCILIATION_REQUIRED', 'Multiple sales link to this order; authoritative review required')
    return int(rows[0]) if rows else None


def _supported(db, scope, row):
    if (not str(row['request_key']).startswith('order:') or row['source_document_id'] is not None or
            any(finance.paise(row[k]) != 0 for k in ('item_discount_amount', 'bill_discount_amount', 'tax_amount')) or
            db.execute(text('SELECT payment_id FROM fin_payments WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id LIMIT 1'), {**scope, 'id': row['document_id']}).first()):
        raise ApiError(409, 'ORDER_WORKFLOW_UNSUPPORTED', 'Legacy, tax/discount, advance or linked orders require their approved workflow')
    lines = _lines(db, scope, row['document_id'])
    total = 0
    seen = set()
    for line in lines:
        qty, price = stock.quantity(str(line['quantity'])), finance.paise(line['unit_price'])
        if (line['product_id'] is None or line['product_id'] in seen or qty <= 0 or price < 0 or qty * price % 1000 or
                finance.paise(line['line_discount_amount']) != 0 or finance.paise(line['line_tax_amount']) != 0 or
                qty * price // 1000 != finance.paise(line['line_subtotal']) or
                finance.paise(line['line_total']) != finance.paise(line['line_subtotal'])):
            raise ApiError(409, 'ORDER_RECONCILIATION_REQUIRED', 'Original order lines require authoritative review')
        seen.add(line['product_id'])
        total += qty * price // 1000
    if not 1 <= len(lines) <= 100 or total <= 0 or total != finance.paise(row['grand_total_amount']) or total != finance.paise(row['subtotal_amount']):
        raise ApiError(409, 'ORDER_RECONCILIATION_REQUIRED', 'Original order totals require authoritative review')
    if row['doc_status'] in ('posted', 'cancelled') or _linked(db, scope, row['document_id']) is not None:
        raise ApiError(409, 'ORDER_IMMUTABLE', 'Fulfilled/cancelled orders cannot be changed')


def change(db, scope, session, opid, kind, payload, engine):
    create = kind == 'order_create'
    exact = set() if create else {'order_id', 'expected_version'}
    if kind in ('order_create', 'order_update'):
        exact |= {'customer_id', 'lines'}
    elif kind == 'order_convert_cash':
        exact |= {'lines', 'session_id', 'expected_snapshot'}
    if set(payload) != exact:
        raise ApiError(400, 'INVALID_ORDER', 'Exact order fields required; unsupported restaurant/financial fields are blocked')
    row, oid, events = None, None, []
    if not create:
        oid = sync._positive(payload['order_id'], 'order_id')
        row = _row(db, scope, oid, engine)
        expected = sync._positive(payload['expected_version'], 'expected_version')
        if expected != row['record_version']:
            raise ApiError(409, 'ORDER_VERSION_CONFLICT', 'Order changed; reload before continuing')
        _supported(db, scope, row)
    if kind in ('order_create', 'order_update'):
        if row is not None and row['doc_status'] != 'draft':
            raise ApiError(409, 'ORDER_IMMUTABLE', 'Only a draft order can replace its lines')
        customer = payload['customer_id']
        if customer is not None:
            require_business_read(db, session, 'customer.view')
            customer = sync._positive(customer, 'customer_id')
            if not db.execute(text("SELECT customer_id FROM mst_customers WHERE tenant_id=:tid AND branch_id=:bid AND customer_id=:customer AND status='active'"), {**scope, 'customer': customer}).first():
                raise ApiError(404, 'CUSTOMER_UNAVAILABLE', 'Active current-branch customer required')
        raw_lines = payload['lines']
        if not isinstance(raw_lines, list) or not 1 <= len(raw_lines) <= 100:
            raise ApiError(400, 'INVALID_ORDER', 'Order requires 1 to 100 product lines')
        total, seen, lines = 0, set(), []
        for raw in raw_lines:
            if not isinstance(raw, dict) or set(raw) != {'product_id', 'quantity', 'unit_price_paise', 'product_version'}:
                raise ApiError(400, 'INVALID_ORDER', 'Use current branch products and exact order line fields')
            pid = sync._positive(raw['product_id'], 'product_id')
            current = product(db, scope, pid)
            price = finance.integer(raw['unit_price_paise'], 'unit_price_paise')
            if pid in seen or not current['is_available'] or current['selling_price'] is None or finance.paise(current['selling_price']) != price or sync._positive(raw['product_version'], 'product_version') != current['record_version']:
                raise ApiError(409, 'ORDER_PRODUCT_CHANGED', 'Use distinct available products at current branch prices')
            seen.add(pid)
            qty = stock.quantity(raw['quantity'], current['quantity_decimals'])
            if qty <= 0 or qty * price % 1000:
                raise ApiError(400, 'INVALID_QUANTITY', 'Use positive exact quantities without fractional paise')
            amount = finance.integer(qty * price // 1000, 'line total')
            total = finance.integer(total + amount, 'order total')
            lines.append((pid, current, qty, price, amount))
        if total <= 0:
            raise ApiError(400, 'INVALID_AMOUNT', 'Order total must be positive')
        args = {**scope, 'customer': customer, 'total': finance.money(total)}
        if create:
            oid = db.execute(text("INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,doc_status,order_stage,customer_id,created_by_user_id,subtotal_amount,grand_total_amount,document_at) VALUES(:tid,:bid,'order',:number,:key,'draft','new',:customer,:uid,:total,:total,:stamp)"),
                             {**args, 'number': 'O-' + opid, 'key': 'order:' + opid, 'stamp': datetime.now(timezone.utc).replace(tzinfo=None)}).lastrowid
        else:
            db.execute(text('UPDATE ops_documents SET customer_id=:customer,subtotal_amount=:total,grand_total_amount=:total WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id'), {**args, 'id': oid})
            db.execute(text('DELETE FROM ops_document_items WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id'), {**scope, 'id': oid})
        for index, (pid, current, qty, price, amount) in enumerate(lines, 1):
            db.execute(text('INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,line_total) VALUES(:id,:tid,:bid,:line,:pid,:name,:unit,:qty,:price,:amount,:amount)'),
                       {**scope, 'id': oid, 'line': index, 'pid': pid, 'name': current['product_name'], 'unit': current['unit_symbol'], 'qty': stock.decimal_text(qty), 'price': finance.money(price), 'amount': finance.money(amount)})
        if create:
            return oid, 1, events
    elif kind == 'order_cancel':
        db.execute(text("UPDATE ops_documents SET doc_status='cancelled' WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"), {**scope, 'id': oid})
    elif kind in ('order_accept', 'order_prepare', 'order_ready'):
        allowed = (row['doc_status'] == 'draft' and row['order_stage'] == 'new') if kind == 'order_accept' else (row['doc_status'] == 'confirmed' and row['order_stage'] in (('accepted',) if kind == 'order_prepare' else ('accepted', 'preparing')))
        if not allowed:
            raise ApiError(409, 'ORDER_STAGE_CONFLICT', 'Order stage changed or transition is unsupported')
        db.execute(text("UPDATE ops_documents SET doc_status='confirmed',order_stage=:stage WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"), {**scope, 'id': oid, 'stage': {'order_accept': 'accepted', 'order_prepare': 'preparing', 'order_ready': 'ready'}[kind]})
    else:
        if row['doc_status'] != 'confirmed' or row['order_stage'] not in ('accepted', 'preparing', 'ready'):
            raise ApiError(409, 'ORDER_STAGE_CONFLICT', 'Accept the current order before cash invoicing')
        stored = _lines(db, scope, oid)
        supplied = payload['lines']
        if not isinstance(supplied, list) or len(supplied) != len(stored):
            raise ApiError(409, 'ORDER_LINES_CHANGED', 'Invoice every original order line exactly once')
        expected_lines = {r['product_id']: (stock.quantity(str(r['quantity'])), finance.paise(r['unit_price'])) for r in stored}
        if len(expected_lines) != len(stored):
            raise ApiError(409, 'ORDER_RECONCILIATION_REQUIRED', 'Order has duplicate or unsupported product lines')
        seen = set()
        for line in supplied:
            if not isinstance(line, dict):
                raise ApiError(400, 'INVALID_ORDER', 'Invalid checkout line')
            pid = sync._positive(line.get('product_id'), 'product_id')
            if pid in seen or expected_lines.get(pid) != (stock.quantity(line.get('quantity')), finance.integer(line.get('unit_price_paise'), 'unit_price_paise')):
                raise ApiError(409, 'ORDER_LINES_CHANGED', 'Checkout must preserve all order quantities and quoted prices')
            seen.add(pid)
        from .service import _sale
        sale, events = _sale(db, scope, session, opid, 'sale_cash', {k: v for k, v in payload.items() if k not in ('order_id', 'expected_version')} | {'customer_id': row['customer_id']}, engine)
        actual = db.execute(text('SELECT grand_total_amount FROM ops_documents WHERE document_id=:id AND tenant_id=:tid AND branch_id=:bid'), {**scope, 'id': sale}).scalar_one()
        if finance.paise(actual) != finance.paise(row['grand_total_amount']):
            raise ApiError(409, 'ORDER_TOTAL_CHANGED', 'Order total requires authoritative review')
        db.execute(text('UPDATE ops_documents SET source_document_id=:order WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id'), {**scope, 'order': oid, 'id': sale})
        db.execute(text("UPDATE ops_documents SET doc_status='posted',order_stage='fulfilled',posted_at=:stamp WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id"), {**scope, 'id': oid, 'stamp': datetime.now(timezone.utc).replace(tzinfo=None)})
        events.insert(0, ('sale_document', str(sale), 1))
    db.execute(text('UPDATE ops_documents SET record_version=record_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id'), {**scope, 'id': oid})
    return oid, expected + 1, events


def _projection(db, scope, row, *, detail=False):
    data = {**{k: row[k] for k in ('doc_number', 'doc_status', 'order_stage', 'customer_id', 'record_version')},
            'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'order_id': int(row['document_id']),
            'total_paise': finance.paise(row['grand_total_amount']), 'document_at': _timestamp(row['document_at']),
            'linked_sale_id': _linked(db, scope, row['document_id']), 'normal_order': str(row['request_key']).startswith('order:')}
    if detail:
        data['lines'] = [{'product_id': r['product_id'], 'name': r['product_name_snapshot'], 'unit': r['unit_symbol_snapshot'],
                          'quantity': str(r['quantity']), 'unit_price_paise': finance.paise(r['unit_price']), 'total_paise': finance.paise(r['line_total'])} for r in _lines(db, scope, row['document_id'])]
    return data


def read(session, order_id=None, *, before_order_id='0', status='', limit='30'):
    before = sync._positive(before_order_id, 'before_order_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    if status not in ('', 'draft', 'confirmed', 'posted', 'cancelled'):
        raise ApiError(400, 'INVALID_INPUT', 'Invalid order status')
    with sync.get_engine().begin() as db:
        scope, authorization = require_business_read(db, session, 'orders.order_detail' if order_id is not None else 'orders.order_queue')
        if order_id is not None:
            return {'authorization': authorization, 'order': _projection(db, scope, _row(db, scope, sync._positive(order_id, 'order_id')), detail=True)}
        rows = db.execute(text("SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type='order' AND (:before=0 OR document_id<:before) AND (:status='' OR doc_status=:status) ORDER BY document_id DESC LIMIT :size"), {**scope, 'before': before, 'status': status, 'size': size + 1}).mappings().all()
        return {'authorization': authorization, 'orders': [_projection(db, scope, r) for r in rows[:size]],
                'next_before_order_id': int(rows[size - 1]['document_id']) if len(rows) > size else None}
