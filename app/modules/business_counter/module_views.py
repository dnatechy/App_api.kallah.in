"""Read-only current-branch source data for undeployed advanced modules.

These bounded projections are not a substitute for posting/approval APIs.
All SQL identifiers are constants. No client tenant, branch or user scope input.
"""
from sqlalchemy import text

from app.core.business_access import require_business_read as require_action
from app.core.errors import ApiError
from app.modules.phase1.service import paise
from app.modules.sync import service as sync


STATEMENTS = {
    'assets': """SELECT asset_id,asset_code,asset_name,category_code,asset_status
                  FROM ops_assets
                  WHERE tenant_id=:tid AND branch_id=:bid
                  ORDER BY asset_id DESC LIMIT :limit""",
    'expenses': """SELECT expense_id,expense_code,expense_name,expense_status,amount,expense_at
                    FROM fin_expenses
                    WHERE tenant_id=:tid AND branch_id=:bid
                    ORDER BY expense_id DESC LIMIT :limit""",
    'orders': """SELECT document_id,doc_number,doc_status,grand_total_amount,document_at
                  FROM ops_documents
                  WHERE tenant_id=:tid AND branch_id=:bid AND doc_type='order'
                  ORDER BY document_id DESC LIMIT :limit""",
    'returns': """SELECT document_id,doc_number,doc_status,doc_type,grand_total_amount,document_at
                   FROM ops_documents
                   WHERE tenant_id=:tid AND branch_id=:bid
                     AND doc_type IN ('sale_return','purchase_return')
                   ORDER BY document_id DESC LIMIT :limit""",
}

FEATURES = {'assets': 'assets.view', 'expenses': 'expense.view',
            'orders': 'orders.view', 'returns': 'returns.view',
            }


def _date(value):
    return None if value is None else value.isoformat() if hasattr(value, 'isoformat') else str(value)


def _record(module, row):
    if module == 'assets':
        return {'id': int(row['asset_id']), 'title': row['asset_name'],
                'code': row['asset_code'], 'status': row['asset_status'],
                'details': row['category_code'], 'date': None, 'amount_paise': None}
    if module == 'expenses':
        return {'id': int(row['expense_id']), 'title': row['expense_name'],
                'code': row['expense_code'], 'status': row['expense_status'],
                'details': 'Expense amount', 'date': _date(row['expense_at']),
                'amount_paise': paise(row['amount'])}
    if module in ('orders', 'returns'):
        return {'id': int(row['document_id']), 'title': row['doc_number'],
                'code': row['doc_number'], 'status': row['doc_status'],
                'details': 'Order record' if module == 'orders' else row['doc_type'],
                'date': _date(row['document_at']),
                'amount_paise': paise(row['grand_total_amount'])}


def read(session, module, *, limit='30'):
    if module == 'reports':
        # The historical mixed cache bypasses independent source grants and has
        # no trustworthy refresh contract. Never expose it to older clients.
        with sync.get_engine().begin() as db:
            require_action(db, session, 'reports.view')
        raise ApiError(410, 'REPORT_ROUTE_REPLACED', 'Use source-specific reports with current action and source permissions')
    if module not in STATEMENTS:
        raise ApiError(404, 'MODULE_UNAVAILABLE', 'Unsupported business directory')
    size = sync._positive(limit, 'limit', maximum=50)
    with sync.get_engine().begin() as db:
        scope, authorization = require_action(db, session, FEATURES[module])
        rows = db.execute(text(STATEMENTS[module]), {
            **scope, 'limit': size,
        }).mappings().all()
        return {
            'authorization': authorization,
            'module': module,
            'records': [_record(module, row) for row in rows],
            'limit': size,
            'complete': len(rows) < size,
        }
