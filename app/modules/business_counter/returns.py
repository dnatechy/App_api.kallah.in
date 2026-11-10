"""Inspect canonical return/source lines; no refund/restock authorization."""
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.core.errors import ApiError
from app.modules.phase1.service import paise
from app.modules.inventory.stock import quantity, decimal_text
from app.modules.purchases.service import _timestamp
from app.modules.sync import service as sync
from app.modules.suppliers.access import write_transaction


def read(session, return_id=None, *, before_document_id='0', limit='30'):
    before = sync._positive(before_document_id, 'before_document_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, 'returns.view')
        sql = "SELECT document_id,doc_number,doc_type,doc_status,document_at,grand_total_amount,source_document_id FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND doc_type IN ('sale_return','purchase_return')"
        def project(row):
            return {'tenant_id': scope['tid'], 'branch_id': scope['bid'], 'document_id': int(row['document_id']),
                'number': row['doc_number'], 'type': row['doc_type'], 'status': row['doc_status'], 'recorded_at': _timestamp(row['document_at']),
                'total_paise': paise(row['grand_total_amount']), 'source_document_id': row['source_document_id']}
        if return_id is None:
            rows = db.execute(text(sql + ' AND (:before=0 OR document_id<:before) ORDER BY document_id DESC LIMIT :size'), {**scope, 'before': before, 'size': size + 1}).mappings().all()
            require_business_read(db, session, 'returns.view')
            return {'authorization': authorization, 'returns': [project(r) for r in rows[:size]],
                    'next_before_document_id': int(rows[size - 1]['document_id']) if len(rows) > size else None}
        row = db.execute(text(sql + ' AND document_id=:id'), {**scope, 'id': sync._positive(return_id, 'return_id')}).mappings().first()
        if row is None:
            raise ApiError(404, 'RETURN_UNAVAILABLE', 'Return is outside this branch')
        require_business_read(db, session, 'returns.original_receipt')
        require_business_read(db, session, 'sales.receipt_view' if row['doc_type'] == 'sale_return' else 'purchase.view')
        original = db.execute(text('SELECT document_id,doc_number,doc_type,doc_status FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid AND document_id=:id'), {**scope, 'id': row['source_document_id']}).mappings().first()
        valid_origin = original is not None and original['doc_type'] == ('sale' if row['doc_type'] == 'sale_return' else 'purchase') and original['doc_status'] == 'posted'
        lines = db.execute(text('''SELECT i.line_id,i.product_id,i.product_name_snapshot,i.unit_symbol_snapshot,i.quantity,i.line_total,i.return_condition,
                s.line_id AS original_line_id,s.quantity AS original_quantity,s.product_id AS original_product_id,s.unit_symbol_snapshot AS original_unit
            FROM ops_document_items i LEFT JOIN ops_document_items s ON s.line_id=i.source_line_id AND s.tenant_id=i.tenant_id
                AND s.branch_id=i.branch_id AND s.document_id=:original
            WHERE i.tenant_id=:tid AND i.branch_id=:bid AND i.document_id=:id ORDER BY i.line_id LIMIT 101'''),
            {**scope, 'id': return_id, 'original': row['source_document_id'] if valid_origin else None}).mappings().all()
        if len(lines) > 100:
            raise ApiError(409, 'RETURN_REVIEW_REQUIRED', 'Return exceeds supported inspection size')
        result = []
        for item in lines:
            qty = quantity(str(item['quantity']))
            original_qty = None if item['original_quantity'] is None else quantity(str(item['original_quantity']))
            if qty <= 0 or not item['product_name_snapshot'] or not item['unit_symbol_snapshot'] or paise(item['line_total']) < 0:
                raise ApiError(409, 'RETURN_REVIEW_REQUIRED', 'Stored return line requires accounting review')
            result.append({'line_id': int(item['line_id']), 'name': item['product_name_snapshot'], 'unit': item['unit_symbol_snapshot'],
                'quantity': decimal_text(qty), 'line_total_paise': paise(item['line_total']), 'condition': item['return_condition'],
                'original_line_id': item['original_line_id'], 'original_quantity': None if original_qty is None else decimal_text(original_qty),
                'source_link_valid': bool(valid_origin and original_qty is not None and 0 < qty <= original_qty and
                    item['product_id'] == item['original_product_id'] and item['unit_symbol_snapshot'] == item['original_unit'])})
        # Per-line linkage is evidence only. No claim about refundable balances,
        # aggregate outstanding quantities, payment confirmation or restock.
        for feature in ('returns.view', 'returns.original_receipt', 'sales.receipt_view' if row['doc_type'] == 'sale_return' else 'purchase.view'):
            require_business_read(db, session, feature)
        return {'authorization': authorization, 'return': project(row), 'lines': result,
                'original': {'document_id': int(original['document_id']), 'number': original['doc_number']} if valid_origin else None,
                'posting_available': False}
