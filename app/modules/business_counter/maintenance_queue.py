"""Open scheduled work, without inferred overdue times or notification actions."""
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.modules.purchases.service import _timestamp
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync


def read(session, *, before_maintenance_id='0', limit='30'):
    before=sync._positive(before_maintenance_id,'before_maintenance_id',allow_zero=True)
    size=sync._positive(limit,'limit',maximum=100)
    with write_transaction(sync.get_engine()) as db:
        scope,authorization=require_business_read(db,session,'assets.service_reminders')
        require_business_read(db,session,'assets.maintenance_log')
        rows=db.execute(text('''SELECT m.maintenance_id,m.asset_id,m.maintenance_type,m.maintenance_status,m.scheduled_at,
            a.asset_code,a.asset_name,a.asset_status FROM ops_asset_maintenance m
            JOIN ops_assets a ON a.asset_id=m.asset_id AND a.tenant_id=m.tenant_id AND a.branch_id=m.branch_id
            WHERE m.tenant_id=:tid AND m.branch_id=:bid AND m.maintenance_status IN ('scheduled','in_progress')
              AND (:before=0 OR m.maintenance_id<:before) ORDER BY m.maintenance_id DESC LIMIT :size'''),
            {**scope,'before':before,'size':size+1}).mappings().all()
        jobs=[{'tenant_id':scope['tid'],'branch_id':scope['bid'],
            **{key:row[key] for key in ('maintenance_id','asset_id','maintenance_type','maintenance_status','asset_code','asset_name','asset_status')},
            'scheduled_at':_timestamp(row['scheduled_at'])} for row in rows[:size]]
        for code in ('assets.service_reminders','assets.maintenance_log'):require_business_read(db,session,code)
        return {'authorization':authorization,'tenant_id':scope['tid'],'branch_id':scope['bid'],'jobs':jobs,
            'next_before_maintenance_id':int(jobs[-1]['maintenance_id']) if len(rows)>size else None}
