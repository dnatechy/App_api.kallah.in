"""Bounded, branch-scoped sale change transport; no bill history cache.

The canonical sale and existing ops_sync_changes rows remain the sole server
sources. Clients durably apply the cursor and per-sale activity to SQLCipher.
"""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.business_access import load_business_policy, policy_snapshot
from app.core.errors import ApiError
from app.modules.business_counter import service as counter
from app.modules.business_counter.preferences import receipt_footer
from app.modules.suppliers.access import write_transaction
from . import service as sync


def _record(document_id, record):
    value = {'entity_id': document_id, 'record': record}
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return {**value, 'sha256': hashlib.sha256(raw).hexdigest()}


def read(session, *, cursor='0', limit='100', policy_revision=None):
    position = sync._positive(cursor, 'cursor', allow_zero=True)
    size = sync._positive(limit, 'limit', maximum=100)
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        def authorize():
            scope, plan, decisions = load_business_policy(db, session)
            for feature in ('sales.view', 'sales.history'):
                decision = decisions.get(feature)
                if decision is None or not decision.allowed:
                    raise ApiError(403, 'BUSINESS_READ_NOT_ALLOWED',
                                   'Current Sales read permission is required',
                                   details={'feature_code': feature})
            identity, _, revision = policy_snapshot(scope, plan, decisions)
            if policy_revision != revision:
                raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Renew current Sales authorization')
            can_receipt = bool(decisions.get('sales.receipt_view') and decisions['sales.receipt_view'].allowed)
            return scope, identity, revision, can_receipt

        scope, identity, revision, can_receipt = authorize()
        branch = sync._branch(db, scope, lock=True, engine=engine)
        watermark = int(branch['sync_revision'])
        if position > watermark:
            raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale cursor is ahead of the server')
        rows = db.execute(text("""
            SELECT c.change_seq,c.entity_type,c.entity_key,c.record_version,
                   c.change_kind,c.origin_operation_id,c.changed_at,
                   o.user_id AS actor_user_id,o.device_id AS actor_device_id,
                   o.operation_kind
            FROM ops_sync_changes c
            LEFT JOIN ops_sync_operations o
              ON o.tenant_id=c.tenant_id AND o.branch_id=c.branch_id
             AND o.operation_id=c.origin_operation_id
            WHERE c.tenant_id=:tid AND c.branch_id=:bid
              AND c.change_seq>:cursor AND c.change_seq<=:watermark
            ORDER BY c.change_seq LIMIT :size
        """), {**scope, 'cursor': position, 'watermark': watermark,
               'size': size}).mappings().all()
        if position < watermark and not rows:
            raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale change log has been pruned')
        next_cursor = position
        changes = []
        for event in rows:
            sequence = int(event['change_seq'])
            if sequence != next_cursor + 1:
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale change sequence gap')
            next_cursor = sequence
            if event['entity_type'] != 'sale_document':
                continue
            if event['change_kind'] != 'upsert':
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale deletion requires reconciliation')
            document_id = sync._positive(event['entity_key'], 'document_id')
            document = db.execute(text("""
                SELECT * FROM ops_documents WHERE tenant_id=:tid AND branch_id=:bid
                  AND document_id=:doc AND doc_type='sale'
            """), {**scope, 'doc': document_id}).mappings().first()
            if document is None or int(document['record_version']) < int(event['record_version'] or 0):
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale change lacks canonical state')
            summary = counter._sale_document(db, scope, document)
            receipt = None
            if can_receipt:
                receipt = counter._sale_document(db, scope, document, detail=True)
                receipt['current_receipt_footer'] = receipt_footer(db, scope)
            changed_at = event['changed_at']
            if isinstance(changed_at, datetime):
                changed_at = changed_at.replace(tzinfo=timezone.utc).isoformat()
            else:
                raise ApiError(409, 'SYNC_REBOOTSTRAP_REQUIRED', 'Sale event timestamp unavailable')
            changes.append({
                'change_seq': sequence, 'document_id': document_id,
                'record_version': int(event['record_version']),
                'change_kind': 'upsert',
                'operation_id': event['origin_operation_id'],
                'actor_user_id': event['actor_user_id'],
                'actor_device_id': event['actor_device_id'],
                'operation_kind': event['operation_kind'],
                'changed_at': changed_at,
                'summary': _record(document_id, summary),
                'receipt': _record(document_id, receipt) if can_receipt else None,
            })
        if authorize()[3] != can_receipt:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Sales receipt access changed during sync')
        return dict(contract=1, scope=identity, policy_revision=revision,
                    receipt_access=can_receipt,
                    from_cursor=position, next_cursor=next_cursor,
                    server_cursor=watermark, has_more=next_cursor < watermark,
                    changes=changes, observed_at=datetime.now(timezone.utc).isoformat())
