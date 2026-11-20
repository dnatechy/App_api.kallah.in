"""Admin-OTP recovery identity; never grants or refreshes a POS login session."""
from uuid import UUID, NAMESPACE_URL, uuid5

from itsdangerous import BadData
from sqlalchemy import text

from app.core.errors import ApiError
from app.modules.auth import service as auth

# Session expiry/revocation and license dates deliberately do not gate recovery.
# The registered device, tenant, branch, user and current assignment must remain
# active. A signed historical token is identity evidence, NOT console authority:
# fresh signed Admin approval and the existing one-time OTP are still mandatory.
RECOVERY_IDENTITY_SQL = """
SELECT s.session_id,s.device_id,s.tenant_id,s.branch_id,s.user_id,ub.role_code
FROM org_auth_sessions s
JOIN org_users u ON u.user_id=s.user_id AND u.tenant_id=s.tenant_id
JOIN org_devices d ON d.device_id=s.device_id AND d.branch_id=s.branch_id
                  AND d.tenant_id=s.tenant_id
JOIN org_licenses l ON l.license_id=d.license_id AND l.branch_id=s.branch_id
                   AND l.tenant_id=s.tenant_id
JOIN org_tenants t ON t.branch_id=s.branch_id AND t.tenant_id=s.tenant_id
JOIN org_user_branches ub ON ub.user_id=s.user_id AND ub.tenant_id=s.tenant_id
                          AND ub.branch_id=s.branch_id
WHERE s.session_id=:sid AND d.installation_instance_id=:instance
  AND d.activation_claimed_at IS NOT NULL
  AND d.status='active' AND d.revoked_at IS NULL AND u.status='active'
  AND l.status='active' AND t.tenant_status='active' AND t.branch_status='active'
  AND ub.status='active' AND ub.access_from<=UTC_TIMESTAMP()
  AND (ub.access_until IS NULL OR ub.access_until>UTC_TIMESTAMP())
ORDER BY ub.access_from DESC LIMIT 1
"""


def authenticate_recovery(db, token, instance_id):
    auth.require_test_mode()
    try:
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise ValueError()
        instance = str(UUID(str(instance_id)))
        # Validate the issuer signature but permit an expired access timestamp.
        # This function is used ONLY by the two recovery OTP endpoints.
        payload = auth._serializer().loads(token)
        sid = str(UUID(payload['sid']))
    except (BadData, KeyError, ValueError, TypeError):
        raise ApiError(401, 'RECOVERY_IDENTITY_REQUIRED',
                       'A saved signed POS identity and original installation are required')
    sql = RECOVERY_IDENTITY_SQL
    if db.dialect.name == 'mysql':
        sql += ' FOR UPDATE'
    row = db.execute(text(sql), {'sid': sid, 'instance': instance}).mappings().first()
    if row is None or row['role_code'] not in (
            'owner', 'manager', 'senior_employee', 'employee'):
        raise ApiError(401, 'RECOVERY_IDENTITY_REQUIRED',
                       'The original POS device and user assignment must remain active')
    actor = dict(row)
    # Separate request/OTP binding from normal POS sessions without a migration.
    actor['session_id'] = str(uuid5(NAMESPACE_URL,
        'kallah-pos-secret-recovery-v1:' + sid + ':' + instance))
    return actor
