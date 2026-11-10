"""Committed normal POS operation metadata, never signed platform-admin logs."""
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.modules.purchases.service import _timestamp
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync


def read(session, *, before_record_id='0', limit='40'):
    before = sync._positive(before_record_id, 'before_record_id', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    with write_transaction(sync.get_engine()) as db:
        scope, authorization = require_business_read(db, session, 'admin.activity_log')
        rows = db.execute(text("""SELECT operation_row_id,operation_id,user_id,device_id,
            result_code,entity_type,entity_key,last_change_seq,processed_at
            FROM ops_sync_operations WHERE tenant_id=:tid AND branch_id=:bid
              AND process_status='applied' AND result_code LIKE 'BUSINESS!_%' ESCAPE '!'
              AND (:before=0 OR operation_row_id<:before)
            ORDER BY operation_row_id DESC LIMIT :size"""),
            {**scope, 'before': before, 'size': size + 1}).mappings().all()
        records = [{'tenant_id': scope['tid'], 'branch_id': scope['bid'],
                    'record_id': int(r['operation_row_id']), 'operation_id': r['operation_id'],
                    'actor_user_id': int(r['user_id']), 'device_id': int(r['device_id']),
                    'action': r['result_code'][9:].lower(), 'entity_type': r['entity_type'],
                    'entity_key': r['entity_key'], 'change_seq': r['last_change_seq'],
                    'recorded_at': _timestamp(r['processed_at'])} for r in rows[:size]]
        require_business_read(db, session, 'admin.activity_log')
        return {'authorization': authorization, 'tenant_id': scope['tid'], 'branch_id': scope['bid'],
                'coverage': 'committed_business_operations', 'records': records,
                'next_before_record_id': records[-1]['record_id'] if len(rows) > size else None}
