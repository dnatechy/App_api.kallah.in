"""Current branch registrations only; no installation identity, keys or commands."""
from sqlalchemy import text
from app.core.business_access import require_business_read
from app.modules.purchases.service import _timestamp
from app.modules.suppliers.access import write_transaction
from app.modules.sync import service as sync


def read(session, *, after_device_id='0', limit='30'):
    after=sync._positive(after_device_id,'after_device_id',allow_zero=True)
    size=sync._positive(limit,'limit',maximum=100)
    with write_transaction(sync.get_engine()) as db:
        scope,authorization=require_business_read(db,session,'branches.branch_device_list')
        rows=db.execute(text('''SELECT device_id,platform,device_label,status,last_verified_at,revoked_at
            FROM org_devices WHERE tenant_id=:tid AND branch_id=:bid AND device_id>:after
            ORDER BY device_id LIMIT :size'''),{**scope,'after':after,'size':size+1}).mappings().all()
        records=[{'tenant_id':scope['tid'],'branch_id':scope['bid'],'device_id':int(row['device_id']),
            'platform':row['platform'],'label':row['device_label'],'registration_status':row['status'],
            'last_verified_at':_timestamp(row['last_verified_at']),'revoked_at':_timestamp(row['revoked_at']),
            'current_device':row['device_id']==scope['did']} for row in rows[:size]]
        require_business_read(db,session,'branches.branch_device_list')
        return {'authorization':authorization,'tenant_id':scope['tid'],'branch_id':scope['bid'],
            'devices':records,'next_after_device_id':records[-1]['device_id'] if len(rows)>size else None}
