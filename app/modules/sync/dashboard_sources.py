"""Canonical operational rows for local Dashboard computation, never KPI caches."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from app.core.business_access import load_business_policy, policy_snapshot, require_business_read
from app.core.errors import ApiError
from app.modules.business_counter import reports
from app.modules.business_counter import service as counter
from app.modules.phase1 import service as finance
from app.modules.purchases.service import _timestamp
from sqlalchemy import text
from app.modules.suppliers.access import write_transaction
from . import service as sync

FEATURES = {
    'sales': ('dashboard.today_sales', 'sales.history', 'sales.view'),
    'payments': ('dashboard.today_collections', 'sales.history', 'sales.view'),
    'expenses': ('dashboard.today_expenses', 'expense.view'),
    'purchases': ('purchase.history', 'purchase.view'),
    'cash': ('cash.view',),
}


def read(session, kind, *, policy_revision=None):
    if kind not in FEATURES:
        raise ApiError(404, 'SYNC_DOMAIN_UNSUPPORTED', 'Unsupported source projection')
    engine = sync.get_engine()
    with write_transaction(engine) as db:
        scope, plan, decisions = load_business_policy(db, session)
        identity, _, revision = policy_snapshot(scope, plan, decisions)
        if policy_revision != revision:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Refresh effective policy before source synchronization')
        require_business_read(db, session, 'dashboard.view')
        for feature in FEATURES[kind]:
            require_business_read(db, session, feature)
        sync._branch(db, scope, lock=True, engine=engine)
        last = datetime.now(timezone.utc).date()
        history = decisions.get('dashboard.week_month_trends')
        first = last - timedelta(days=29 if history and history.allowed else 0)
        if kind == 'cash':
            first = last
            active = finance.active_cash(db, scope, required=False)
            rows = []
            if active is not None:
                # Reuse existing payment/source reconciliation, then transmit
                # opening + individual ledger entries, not its derived balance.
                summary = counter._cash_summary(db, scope, active)
                entries = db.execute(text('SELECT cash_entry_id,entry_kind,direction,amount,entry_at '
                    'FROM fin_cash_entries WHERE tenant_id=:tid AND branch_id=:bid AND session_id=:sid '
                    'ORDER BY cash_entry_id LIMIT :size'),
                    {**scope, 'sid': active['session_id'], 'size': reports.MAX_RECORDS + 1}).mappings().all()
                if len(entries) > reports.MAX_RECORDS - 1:
                    raise ApiError(413, 'SYNC_WINDOW_TOO_LARGE', 'Current cash ledger exceeds complete projection bound')
                rows = [dict(id=0, session_id=int(active['session_id']), entry_kind='opening', status='open',
                             direction='in', amount_paise=str(summary['opening_paise']),
                             recorded_at=last.isoformat() + 'T00:00:00')]
                rows += [dict(id=int(e['cash_entry_id']), session_id=int(active['session_id']), entry_kind=e['entry_kind'],
                              status='open', direction=e['direction'], amount_paise=str(finance.paise(e['amount'])),
                              recorded_at=_timestamp(e['entry_at'])) for e in entries]
        else:
            rows, _, _ = reports._sources(db, scope, kind, reports._date(first.isoformat()),
                                          reports._date(last.isoformat()) + timedelta(days=1))
        # This is a complete bounded generation of source entities. No totals,
        # chart buckets or /dashboard/analytics response objects are persisted.
        payload = dict(contract=1, scope=identity, policy_revision=revision, kind=kind,
                       date_from=first.isoformat(), date_to=last.isoformat(),
                       time_basis=reports.TIME_BASIS, source_count=len(rows), records=rows)
        current_scope, current_plan, current_decisions = load_business_policy(db, session)
        if policy_snapshot(current_scope, current_plan, current_decisions)[2] != revision:
            raise ApiError(409, 'SYNC_POLICY_CHANGED', 'Policy changed during source synchronization')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                           separators=(',', ':')).encode()).hexdigest()
        return {**payload, 'snapshot': digest, 'complete': True,
                'observed_at': datetime.now(timezone.utc).isoformat()}
