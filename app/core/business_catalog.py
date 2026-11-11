"""Current branch products; no commercial tier-name shortcut or master edits."""
from sqlalchemy import text

from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.inventory import stock
from app.modules.phase1.service import paise
from app.modules.sync import service as sync

PRODUCT_SQL = """SELECT bp.tenant_id,bp.branch_id,p.product_id,p.product_code,p.product_name,p.barcode,
    p.track_stock,u.unit_id,u.unit_symbol,u.quantity_decimals,c.category_id,c.category_name,bp.selling_price,
    bp.is_available,bp.record_version
    FROM mst_branch_products bp JOIN mst_products p ON p.product_id=bp.product_id
    JOIN mst_units u ON u.unit_id=p.unit_id
    JOIN mst_categories c ON c.category_id=p.category_id
    WHERE bp.tenant_id=:tid AND bp.branch_id=:bid
      AND p.status='active' AND u.status='active' AND c.status='active'"""


def product(db, scope, product_id):
    row = db.execute(text(PRODUCT_SQL + ' AND p.product_id=:pid'),
                     {**scope, 'pid': product_id}).mappings().first()
    if row is None:
        raise ApiError(404, 'PRODUCT_UNAVAILABLE', 'Active branch product required')
    if type(row['quantity_decimals']) is not int or not 0 <= row['quantity_decimals'] <= 3:
        raise ApiError(409, 'UNIT_UNSUPPORTED', 'Unit precision requires review')
    return row


def projection(db, scope, row, engine):
    """Canonical public product fields shared by HTTP reads and normal sync."""
    item = dict(row)
    item['selling_price_paise'] = None if row['selling_price'] is None else paise(row['selling_price'])
    item.pop('selling_price')
    item['track_stock'] = bool(row['track_stock'])
    item['is_available'] = bool(row['is_available'])
    if row['track_stock']:
        try:
            quantity, version = stock._balance(db, scope, row['product_id'], engine)
            item.update(on_hand_quantity=stock.decimal_text(quantity), balance_version=version, stock_reconciled=True)
        except ApiError as error:
            if error.code not in ('STOCK_BASELINE_REQUIRED', 'STOCK_RECONCILIATION_REQUIRED'):
                raise
            item.update(on_hand_quantity=None, balance_version=None, stock_reconciled=False)
    else:
        item.update(on_hand_quantity=None, balance_version=0, stock_reconciled=True)
    return item


def catalog(session, *, search='', barcode='', after_product_id='0', limit='40', product_id=None,
            _features=('inventory.view',)):
    if (not isinstance(search, str) or len(search) > 80 or
            not isinstance(barcode, str) or len(barcode) > 80 or
            any(ord(c) < 32 for c in search + barcode)):
        raise ApiError(400, 'INVALID_CATALOG_QUERY', 'Invalid product search')
    from app.modules.purchases.service import _integer
    after = _integer(after_product_id, 0, 9007199254740991)
    count = _integer(limit, 40, 100, 1)
    selected = _integer(product_id, 0, 9007199254740991, 1) if product_id is not None else 0
    literal = search.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_')
    from app.modules.suppliers.access import write_transaction
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, _features[0])
        for feature in _features[1:]:
            require_business_read(db, session, feature)
        rows = db.execute(text(PRODUCT_SQL + """ AND p.product_id>:after
            AND (:pid=0 OR p.product_id=:pid)
            AND (:barcode='' OR p.barcode=:barcode)
            AND (p.product_name LIKE :search ESCAPE '!' OR p.product_code LIKE :search ESCAPE '!')
            ORDER BY p.product_id LIMIT :count"""),
            {**scope, 'pid': selected, 'after': after, 'barcode': barcode, 'search': '%' + literal + '%', 'count': count + 1}).mappings().all()
        items = []
        for row in rows[:count]:
            items.append(projection(db, scope, row, sync.get_engine()))
        for feature in _features:
            require_business_read(db, session, feature)
        return {'authorization': authorization, 'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'products': items,
                'next_after_product_id': items[-1]['product_id'] if len(rows) > count else None}


def movements(session, product_id, *, before_movement_id='0', limit='50', expected_revision=None):
    pid = sync._positive(product_id, 'product_id')
    before = sync._positive(before_movement_id, 'before_movement_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    revision = None if expected_revision is None else sync._positive(expected_revision, 'expected_revision', allow_zero=True)
    if before and revision is None:
        raise ApiError(409, 'STOCK_SNAPSHOT_REQUIRED', 'Restart stock history from the first page')
    from app.modules.suppliers.access import write_transaction
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, authorization = require_business_read(db, session, 'inventory.stock_history')
        branch = sync._branch(db, scope, lock=True, engine=engine)
        current = product(db, scope, pid)
        if not current['track_stock']:
            raise ApiError(409, 'STOCK_NOT_TRACKED', 'This product has no stock ledger')
        if revision is not None and revision != branch['sync_revision']:
            raise ApiError(409, 'STOCK_SNAPSHOT_CHANGED', 'Stock changed; restart history')
        quantity, version = stock._balance(db, scope, pid, engine)
        rows = db.execute(text("""SELECT m.movement_id,m.movement_type,m.quantity_change,m.document_id,
            d.doc_type,d.doc_number,d.doc_status,i.unit_symbol_snapshot FROM inv_stock_movements m
            LEFT JOIN ops_documents d ON d.document_id=m.document_id AND d.tenant_id=m.tenant_id AND d.branch_id=m.branch_id
            LEFT JOIN ops_document_items i ON i.line_id=m.document_line_id AND i.document_id=m.document_id AND i.tenant_id=m.tenant_id AND i.branch_id=m.branch_id
            WHERE m.tenant_id=:tid AND m.branch_id=:bid AND m.product_id=:pid AND (:before=0 OR m.movement_id<:before)
            ORDER BY m.movement_id DESC LIMIT :size"""), {**scope, 'pid': pid, 'before': before, 'size': size + 1}).mappings().all()
        if any(r['doc_status'] != 'posted' or r['unit_symbol_snapshot'] is None for r in rows):
            raise ApiError(409, 'STOCK_RECONCILIATION_REQUIRED', 'Stock movement source requires review')
        items = [{'movement_id': int(r['movement_id']), 'kind': r['movement_type'], 'quantity_change': stock.decimal_text(stock.quantity(str(r['quantity_change']))),
                  'document_id': int(r['document_id']), 'document_kind': r['doc_type'], 'document_number': r['doc_number'], 'unit': r['unit_symbol_snapshot']} for r in rows[:size]]
        return {'authorization': authorization, 'product_id': pid, 'on_hand_quantity': stock.decimal_text(quantity),
                'balance_version': version, 'revision': int(branch['sync_revision']), 'movements': items,
                'next_before_movement_id': items[-1]['movement_id'] if len(rows) > size else None}
