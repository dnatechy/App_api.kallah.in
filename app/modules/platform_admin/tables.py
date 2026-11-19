"""Platform admin persistence. Never creates tables at application startup."""
from sqlalchemy import (MetaData, Table, Column as C, String, Text, Integer,
                        BigInteger, LargeBinary, ForeignKey, UniqueConstraint, Index, CheckConstraint)

metadata = MetaData()
admins = Table('org_platform_admins', metadata,
    C('admin_id', Integer, primary_key=True, autoincrement=False), C('status', String(16), nullable=False),
    C('schema_version', Integer, nullable=False), C('created_at', BigInteger, nullable=False))
devices = Table('org_admin_devices', metadata,
    C('installation_id', String(36), primary_key=True),
    C('admin_id', Integer, ForeignKey(admins.c.admin_id), nullable=False),
    C('public_key', LargeBinary(512), nullable=False),
    C('fingerprint', String(64), nullable=False, unique=True),
    C('label', String(80), nullable=False), C('status', String(16), nullable=False),
    C('created_at', BigInteger, nullable=False), C('revoked_at', BigInteger))
sessions = Table('org_admin_sessions', metadata,
    C('session_id', String(36), primary_key=True),
    C('admin_id', Integer, ForeignKey(admins.c.admin_id), nullable=False),
    C('installation_id', String(36), ForeignKey(devices.c.installation_id), nullable=False),
    C('kind', String(10), nullable=False), C('token_hash', String(64), nullable=False, unique=True),
    C('csrf_hash', String(64), nullable=False), C('metadata', String(240), nullable=False),
    C('created_at', BigInteger, nullable=False), C('last_seen', BigInteger, nullable=False),
    C('expires_at', BigInteger, nullable=False), C('revoked_at', BigInteger))
challenges = Table('org_admin_signing_challenges', metadata,
    C('challenge_id', String(36), primary_key=True),
    C('installation_id', String(36), ForeignKey(devices.c.installation_id), nullable=False),
    C('session_id', String(36)), C('action', String(40), nullable=False),
    C('target_id', String(36), nullable=False), C('payload', Text, nullable=False),
    C('expires_at', BigInteger, nullable=False), C('consumed_at', BigInteger))
logins = Table('org_admin_browser_challenges', metadata,
    C('login_id', String(36), primary_key=True), C('binding_hash', String(64), nullable=False),
    C('csrf_hash', String(64), nullable=False), C('metadata', String(240), nullable=False),
    C('status', String(16), nullable=False), C('code_hash', String(64)),
    C('phone_id', String(36), ForeignKey(devices.c.installation_id)),
    C('attempts', Integer, nullable=False), C('next_attempt', BigInteger, nullable=False),
    C('expires_at', BigInteger, nullable=False), C('created_at', BigInteger, nullable=False))
approvals = Table('org_admin_approvals', metadata,
    C('approval_id', String(36), primary_key=True),
    C('session_id', String(36), ForeignKey(sessions.c.session_id), nullable=False),
    C('idempotency_key', String(36), nullable=False), C('request_hash', String(64), nullable=False),
    C('payload', Text, nullable=False), C('digest', String(64), nullable=False),
    C('status', String(16), nullable=False), C('code_hash', String(64)),
    C('phone_id', String(36), ForeignKey(devices.c.installation_id)),
    C('attempts', Integer, nullable=False), C('next_attempt', BigInteger, nullable=False),
    C('expires_at', BigInteger, nullable=False), C('created_at', BigInteger, nullable=False),
    C('result', Text), UniqueConstraint('session_id', 'idempotency_key', name='uq_admin_idempotency'))
audit = Table('org_admin_audit_logs', metadata,
    C('audit_id', String(36), primary_key=True), C('session_id', String(36)),
    C('installation_id', String(36)), C('event', String(60), nullable=False),
    C('target_id', String(80)), C('outcome', String(16), nullable=False),
    C('request_id', String(24)), C('created_at', BigInteger, nullable=False))
rates = Table('org_admin_rate_limits', metadata,
    C('bucket', String(64), primary_key=True), C('window_start', BigInteger, nullable=False),
    C('count', Integer, nullable=False))
versions = Table('org_admin_record_versions', metadata,
    C('resource_key', String(160), primary_key=True), C('revision', BigInteger, nullable=False))
pos_secret_access = Table('org_admin_pos_secret_requests', metadata,
    C('request_id', String(36), primary_key=True),
    C('session_id', String(36), nullable=False),
    C('device_id', BigInteger, nullable=False),
    C('tenant_id', BigInteger, nullable=False),
    C('branch_id', BigInteger, nullable=False),
    C('user_id', BigInteger, nullable=False),
    C('role_code', String(32), nullable=False),
    C('status', String(16), nullable=False),
    C('code_hash', String(64)),
    C('phone_id', String(36), ForeignKey(devices.c.installation_id)),
    C('attempts', Integer, nullable=False),
    C('next_attempt', BigInteger, nullable=False),
    C('expires_at', BigInteger, nullable=False),
    C('created_at', BigInteger, nullable=False),
    C('confirmed_at', BigInteger),
    C('consumed_at', BigInteger))

# Retention/polling indexes only; no background cleanup is installed.
Index('ix_admin_sessions_expiry', sessions.c.expires_at)
Index('ix_admin_sessions_phone', sessions.c.installation_id, sessions.c.revoked_at)
Index('ix_admin_challenges_expiry', challenges.c.expires_at)
Index('ix_admin_logins_pending', logins.c.status, logins.c.expires_at)
Index('ix_admin_approvals_pending', approvals.c.status, approvals.c.expires_at)
Index('ix_admin_audit_time', audit.c.created_at)
Index('ix_admin_rates_window', rates.c.window_start)
Index('ix_admin_pos_secret_pending', pos_secret_access.c.status, pos_secret_access.c.expires_at)
Index('ix_admin_pos_secret_session', pos_secret_access.c.session_id, pos_secret_access.c.status)
admins.append_constraint(CheckConstraint('admin_id = 1', name='ck_single_platform_admin'))
for _table in metadata.tables.values():
    _table.dialect_options['mysql']['engine'] = 'InnoDB'
    _table.dialect_options['mysql']['charset'] = 'utf8mb4'
    _table.dialect_options['mysql']['collate'] = 'utf8mb4_bin'
