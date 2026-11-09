"""Normal durable Purchase drafts and full online receiving; no settlements.

Posted invoices/lines are immutable. No partial receipt, tax/discount, staff
posting limits, refunds or offline posting authority are inferred here.
"""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import text
from app.core.business_access import require_business_read as require_action
from app.core.business_catalog import product
from app.core.errors import ApiError
from app.modules.inventory import stock
from app.modules.phase1.service import integer, money, paise
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync

FEATURES = {'draft_create': 'purchase.create', 'draft_edit': 'purchase.draft_edit',
            'draft_cancel': 'purchase.draft_cancel', 'receive_full': 'purchase.receive_post'}
RESULTS = {'draft_create': 'PURCHASE_DRAFT_CREATED', 'draft_edit': 'PURCHASE_DRAFT_EDITED',
           'draft_cancel': 'PURCHASE_DRAFT_CANCELLED', 'receive_full': 'PURCHASE_RECEIVED'}


def _scope_args(scope, document_id):
    return {**scope, 'doc': document_id}


def _draft(db, scope, document_id, client_id, expected, engine):
    row = db.execute(text("""SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
        AND document_id=:doc AND doc_type='purchase'""" + sync._lock_clause(engine)),
        _scope_args(scope, document_id)).mappings().first()
    if row is None or row['request_key'] != 'purchase:' + client_id:
        raise ApiError(404, 'PURCHASE_NOT_FOUND', 'Purchase is unavailable in this branch')
    if row['doc_status'] != 'draft':
        raise ApiError(409, 'POSTED_DOCUMENT_IMMUTABLE', 'Only a draft purchase can change')
    if row['record_version'] != expected:
        raise ApiError(409, 'PURCHASE_VERSION_CONFLICT', 'Purchase changed; review the current version')
    if any(paise(row[key]) != 0 for key in ('item_discount_amount', 'bill_discount_amount', 'tax_amount')):
        raise ApiError(409, 'PURCHASE_POLICY_REVIEW_REQUIRED', 'Existing tax or discount requires approved review')
    if db.execute(text('SELECT movement_id FROM inv_stock_movements WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:doc LIMIT 1'),
                  _scope_args(scope, document_id)).first():
        raise ApiError(409, 'PURCHASE_RECONCILIATION_REQUIRED', 'Draft already has stock movements')
    return row


def _save_fields(db, scope, session, payload):
    if set(payload) != {'supplier_id', 'invoice', 'lines'}:
        raise ApiError(400, 'INVALID_PURCHASE_DRAFT', 'Supplier, invoice and full line list required')
    supplier = sync._positive(payload['supplier_id'], 'supplier_id')
    require_action(db, session, 'supplier.view')
    if not db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid AND status='active'"),
                      {**scope, 'sid': supplier}).first():
        raise ApiError(404, 'SUPPLIER_UNAVAILABLE', 'An active supplier in this tenant is required')
    invoice = payload['invoice']
    if not isinstance(invoice, str) or not invoice.strip() or any(ord(c) < 32 for c in invoice):
        raise ApiError(400, 'INVALID_INVOICE', 'Supplier invoice number required')
    number = 'P-' + str(supplier) + '-' + invoice.strip()
    if len(number) > 50:
        raise ApiError(400, 'INVALID_INVOICE', 'Supplier invoice number is too long')
    raw = payload['lines']
    if not isinstance(raw, list) or not 1 <= len(raw) <= 100:
        raise ApiError(400, 'INVALID_PURCHASE_DRAFT', 'Use 1 to 100 lines')
    lines, seen, total = [], set(), 0
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'product_id', 'quantity', 'unit_price_paise'}:
            raise ApiError(400, 'INVALID_PURCHASE_DRAFT', 'Invalid purchase line fields')
        pid = sync._positive(item['product_id'], 'product_id')
        if pid in seen:
            raise ApiError(400, 'INVALID_PURCHASE_DRAFT', 'Combine duplicate products')
        seen.add(pid)
        current = product(db, scope, pid)
        quantity = stock.quantity(item['quantity'], current['quantity_decimals'])
        price = integer(item['unit_price_paise'], 'unit_price_paise')
        if quantity <= 0:
            raise ApiError(400, 'INVALID_QUANTITY', 'Purchase quantity must be positive')
        if quantity * price % 1000:
            raise ApiError(400, 'FRACTIONAL_PAISE', 'No fractional-paise rounding policy approved')
        amount = integer(quantity * price // 1000, 'line total')
        total = integer(total + amount, 'purchase total')
        lines.append((pid, quantity, price, amount, current))
    return supplier, number, lines, total


def _lines(db, args, lines):
    for index, (pid, quantity, price, amount, current) in enumerate(lines, 1):
        db.execute(text("""INSERT INTO ops_document_items(document_id,tenant_id,branch_id,line_number,
            product_id,product_name_snapshot,unit_symbol_snapshot,quantity,unit_price,line_subtotal,line_total)
            VALUES(:doc,:tid,:bid,:line,:pid,:name,:unit,:quantity,:price,:amount,:amount)"""),
            {**args, 'line': index, 'pid': pid, 'name': current['product_name'], 'unit': current['unit_symbol'],
             'quantity': stock.decimal_text(quantity), 'price': money(price), 'amount': money(amount)})


def _receive(db, scope, row, payload, engine):
    if set(payload) != {'stock_versions'} or not isinstance(payload['stock_versions'], list):
        raise ApiError(400, 'FULL_RECEIPT_REQUIRED', 'Only full receiving with reviewed stock versions is supported')
    versions = {}
    for item in payload['stock_versions']:
        if not isinstance(item, dict) or set(item) != {'product_id', 'balance_version'}:
            raise ApiError(400, 'FULL_RECEIPT_REQUIRED', 'Invalid stock version fields')
        pid = sync._positive(item['product_id'], 'product_id')
        if pid in versions:
            raise ApiError(400, 'FULL_RECEIPT_REQUIRED', 'Duplicate stock version')
        versions[pid] = sync._positive(item['balance_version'], 'balance_version', allow_zero=True)
    args = _scope_args(scope, row['document_id'])
    if not db.execute(text("SELECT supplier_id FROM mst_suppliers WHERE tenant_id=:tid AND supplier_id=:sid AND status='active'"),
                      {**scope, 'sid': row['supplier_id']}).first():
        raise ApiError(409, 'SUPPLIER_UNAVAILABLE', 'Supplier changed; review the purchase')
    lines = db.execute(text('SELECT * FROM ops_document_items WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid ORDER BY product_id'), args).mappings().all()
    if not lines or set(versions) != {r['product_id'] for r in lines}:
        raise ApiError(400, 'FULL_RECEIPT_REQUIRED', 'Review every saved line; partial receiving is disabled')
    events, total = [], 0
    for line in lines:
        pid = line['product_id']
        current = product(db, scope, pid)
        quantity = stock.quantity(str(line['quantity']), current['quantity_decimals'])
        price = paise(line['unit_price'])
        if quantity <= 0 or price < 0 or quantity * price % 1000:
            raise ApiError(409, 'PURCHASE_RECONCILIATION_REQUIRED', 'Saved line amounts require review')
        amount = integer(quantity * price // 1000, 'line total')
        if (paise(line['line_subtotal']) != amount or paise(line['line_total']) != amount or
                paise(line['line_discount_amount']) != 0 or paise(line['line_tax_amount']) != 0):
            raise ApiError(409, 'PURCHASE_RECONCILIATION_REQUIRED', 'Saved line amounts require review')
        total = integer(total + amount, 'purchase total')
        if not current['track_stock']:
            if versions[pid] != 0:
                raise ApiError(409, 'STOCK_VERSION_CONFLICT', 'Non-stock line must use version zero')
            continue
        before, version = stock._balance(db, scope, pid, engine, lock=True)
        if versions[pid] != version:
            raise ApiError(409, 'STOCK_VERSION_CONFLICT', 'Stock changed; review current balances')
        after = before + quantity
        if after > stock.MAX_MILLI:
            raise ApiError(409, 'STOCK_RANGE_EXCEEDED', 'Received stock exceeds supported range')
        db.execute(text("""INSERT INTO inv_stock_movements(document_id,document_line_id,tenant_id,branch_id,
            product_id,movement_type,quantity_change) VALUES(:doc,:line,:tid,:bid,:pid,'purchase_in',:quantity)"""),
            {**args, 'line': line['line_id'], 'pid': pid, 'quantity': stock.decimal_text(quantity)})
        db.execute(text('UPDATE inv_stock_balances SET on_hand_qty=:quantity,balance_version=balance_version+1 WHERE tenant_id=:tid AND branch_id=:bid AND product_id=:pid'),
                   {**scope, 'pid': pid, 'quantity': stock.decimal_text(after)})
        events.append(('stock_balance', str(pid), version + 1))
    if total != paise(row['grand_total_amount']) or total != paise(row['subtotal_amount']):
        raise ApiError(409, 'PURCHASE_RECONCILIATION_REQUIRED', 'Saved total requires review')
    return events


def post(session, operation):
    required = {'operation_id', 'local_sequence', 'actor_user_id', 'action', 'client_document_id',
                'document_id', 'expected_version', 'payload'}
    if not isinstance(operation, dict) or set(operation) != required:
        raise ApiError(400, 'INVALID_PURCHASE_OPERATION', 'Exact purchase operation fields required')
    action = operation['action']
    if not isinstance(action, str) or action not in FEATURES or not isinstance(operation['payload'], dict):
        raise ApiError(400, 'INVALID_PURCHASE_OPERATION', 'Unsupported purchase operation')
    opid, client = sync._uuid(operation['operation_id']), sync._uuid(operation['client_document_id'])
    sequence = sync._positive(operation['local_sequence'], 'local_sequence')
    actor = sync._positive(operation['actor_user_id'], 'actor_user_id')
    expected = sync._positive(operation['expected_version'], 'expected_version', allow_zero=True)
    doc = operation['document_id']
    if action == 'draft_create':
        if doc is not None or expected != 0:
            raise ApiError(400, 'INVALID_PURCHASE_OPERATION', 'New purchase identity required')
    else:
        doc = sync._positive(doc, 'document_id')
    digest = hashlib.sha256(json.dumps(operation, sort_keys=True, separators=(',', ':')).encode()).digest()
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, _ = require_action(db, session, FEATURES[action])
        if actor != scope['uid']:
            raise ApiError(403, 'ORIGINAL_ACTOR_REQUIRED', 'The original user must submit this purchase change')
        branch = sync._branch(db, scope, lock=True, engine=engine)
        require_action(db, session, FEATURES[action])
        args = {**scope, 'opid': opid, 'local_seq': sequence}
        prior = sync._row(db, sync.OPERATION_SQL, args)
        if prior:
            if prior['device_id'] != scope['did'] or bytes(prior['request_sha256']) != digest or prior['result_code'] != RESULTS[action]:
                raise ApiError(409, 'OPERATION_CONFLICT', 'Purchase operation identity changed')
            return _receipt(db, scope, opid)
        if sync._row(db, sync.SEQUENCE_SQL, args):
            raise ApiError(409, 'SEQUENCE_CONFLICT', 'Device sequence already used')
        row = None if action == 'draft_create' else _draft(db, scope, doc, client, expected, engine)
        events = []
        payload = operation['payload']
        if action in ('draft_create', 'draft_edit'):
            supplier, number, lines, total = _save_fields(db, scope, session, payload)
            duplicate = db.execute(text('SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_number=:number AND document_id<>:doc'),
                                   {**scope, 'number': number, 'doc': doc or 0}).first()
            if duplicate:
                raise ApiError(409, 'DUPLICATE_INVOICE', 'Supplier invoice is already reserved or received')
            if action == 'draft_create':
                if db.execute(text('SELECT document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND request_key=:client'),
                              {**scope, 'client': 'purchase:' + client}).first():
                    raise ApiError(409, 'PURCHASE_IDENTITY_CONFLICT', 'Purchase client identity already exists')
                doc = db.execute(text("""INSERT INTO ops_documents(tenant_id,branch_id,doc_type,doc_number,request_key,
                    doc_status,supplier_id,created_by_user_id,subtotal_amount,grand_total_amount,record_version,document_at)
                    VALUES(:tid,:bid,'purchase',:number,:client,'draft',:supplier,:uid,:total,:total,1,UTC_TIMESTAMP())"""),
                    {**scope, 'number': number, 'client': 'purchase:' + client, 'supplier': supplier, 'total': money(total)}).lastrowid
            else:
                db.execute(text('DELETE FROM ops_document_items WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid'), _scope_args(scope, doc))
                db.execute(text('UPDATE ops_documents SET doc_number=:number,supplier_id=:supplier,subtotal_amount=:total,grand_total_amount=:total,record_version=record_version+1 WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid'),
                           {**_scope_args(scope, doc), 'number': number, 'supplier': supplier, 'total': money(total)})
            _lines(db, _scope_args(scope, doc), lines)
        elif action == 'draft_cancel':
            if payload:
                raise ApiError(400, 'INVALID_PURCHASE_OPERATION', 'Cancellation accepts no replacement fields')
            db.execute(text("UPDATE ops_documents SET doc_status='cancelled',record_version=record_version+1 WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid"), _scope_args(scope, doc))
        else:
            events = _receive(db, scope, row, payload, engine)
            db.execute(text("UPDATE ops_documents SET doc_status='posted',posted_at=:stamp,record_version=record_version+1 WHERE document_id=:doc AND tenant_id=:tid AND branch_id=:bid"),
                       {**_scope_args(scope, doc), 'stamp': datetime.now(timezone.utc).replace(tzinfo=None)})
        events.insert(0, ('purchase_document', str(doc), expected + 1))
        change = int(branch['sync_revision'])
        for kind, entity, version in events:
            change += 1
            db.execute(text("""INSERT INTO ops_sync_changes(tenant_id,branch_id,change_seq,entity_type,entity_key,
                record_version,change_kind,origin_operation_id) VALUES(:tid,:bid,:change,:kind,:entity,:version,'upsert',:opid)"""),
                {**args, 'change': change, 'kind': kind, 'entity': entity, 'version': version})
        db.execute(text('UPDATE org_tenants SET sync_revision=:change WHERE tenant_id=:tid AND branch_id=:bid'), {**scope, 'change': change})
        require_action(db, session, FEATURES[action])
        db.execute(text("""INSERT INTO ops_sync_operations(tenant_id,branch_id,device_id,user_id,operation_id,
            local_sequence,request_sha256,entity_type,entity_key,operation_kind,process_status,result_code,result_entity_key,last_change_seq)
            VALUES(:tid,:bid,:did,:uid,:opid,:local_seq,:digest,'purchase_document',:doc,:kind,'applied',:code,:doc,:change)"""),
            {**args, 'digest': digest, 'doc': str(doc), 'kind': 'create' if action == 'draft_create' else 'post' if action == 'receive_full' else 'update',
             'code': RESULTS[action], 'change': change})
        return _receipt(db, scope, opid, replayed=False)


def _receipt(db, scope, opid, *, replayed=True):
    args = {**scope, 'opid': opid}
    row = db.execute(text("SELECT * FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid AND operation_id=:opid AND entity_type='purchase_document'"), args).mappings().first()
    if row is None:
        raise ApiError(404, 'PURCHASE_RECEIPT_NOT_FOUND', 'No committed purchase receipt exists')
    if row['device_id'] != scope['did'] or row['user_id'] != scope['uid']:
        raise ApiError(403, 'RECEIPT_NOT_ALLOWED', 'Receipt belongs to a different actor or device')
    action = next((a for a, code in RESULTS.items() if code == row['result_code']), None)
    if action is None:
        raise ApiError(409, 'PURCHASE_RECEIPT_INVALID', 'Purchase receipt requires review')
    version = db.execute(text("SELECT record_version FROM ops_sync_changes WHERE tenant_id=:tid AND branch_id=:bid AND origin_operation_id=:opid AND entity_type='purchase_document'"), args).scalar_one()
    return {'operation_id': opid, 'document_id': int(row['result_entity_key']), 'change_seq': int(row['last_change_seq']),
            'record_version': int(version), 'action': action, 'status': 'posted' if action == 'receive_full' else 'cancelled' if action == 'draft_cancel' else 'draft',
            'request_sha256': bytes(row['request_sha256']).hex(), 'replayed': replayed}


def receipt(session, operation_id):
    with write_transaction(sync.get_engine()) as db:
        scope, _ = require_action(db, session, 'purchase.view')
        result = _receipt(db, scope, sync._uuid(operation_id))
        require_action(db, session, FEATURES[result['action']])
        return result
