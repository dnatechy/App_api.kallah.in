"""Current branch assignment/role metadata; no grants or platform authority."""
from datetime import datetime, timezone
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.modules.purchases.service import _timestamp
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync


def read(session, *, after_assignment_id='0', limit='30'):
    after=sync._positive(after_assignment_id,'after_assignment_id',allow_zero=True)
    size=sync._positive(limit,'limit',maximum=100)
    stamp=datetime.now(timezone.utc)
    with write_transaction(sync.get_engine()) as db:
        scope,authorization=require_business_read(db,session,'branches.branch_users')
        rows=db.execute(text('''SELECT b.assignment_id,b.user_id,b.role_code,b.access_from,b.access_until,
            u.status AS user_status FROM org_user_branches b
            JOIN org_users u ON u.tenant_id=b.tenant_id AND u.user_id=b.user_id
            WHERE b.tenant_id=:tid AND b.branch_id=:bid AND b.assignment_id>:after
              AND b.status='active' AND u.status IN ('active','disabled')
              AND b.access_from<=:now AND (b.access_until IS NULL OR b.access_until>:now)
            ORDER BY b.assignment_id LIMIT :size'''),
            {**scope,'after':after,'size':size+1,'now':stamp.replace(tzinfo=None)}).mappings().all()
        records=[{'tenant_id':scope['tid'],'branch_id':scope['bid'],
            'assignment_id':int(row['assignment_id']),'user_id':int(row['user_id']),
            'role_code':row['role_code'],'user_status':row['user_status'],
            'access_from':_timestamp(row['access_from']),'access_until':_timestamp(row['access_until']),
            'current_user':row['user_id']==scope['uid']} for row in rows[:size]]
        require_business_read(db,session,'branches.branch_users')
        return {'authorization':authorization,'tenant_id':scope['tid'],'branch_id':scope['bid'],
            'observed_at_utc':stamp.isoformat(),'assignments':records,
            'next_after_assignment_id':records[-1]['assignment_id'] if len(rows)>size else None}
