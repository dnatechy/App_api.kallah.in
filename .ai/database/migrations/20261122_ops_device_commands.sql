-- KALLAH POS: Hosting-to-device read-only command inbox.
--
-- ADDITIVE / MANUAL MIGRATION ONLY.
-- Do not execute automatically from Flask, Python, Passenger, or app startup.
-- Back up the Hosting MariaDB database and inspect the target schema first.
-- Confirm that ops_device_commands does not already exist. If it exists,
-- stop and compare its columns, keys, indexes, and constraints; do not rerun.
--
-- Purpose:
-- Store owner-authorized, branch-scoped requests for a registered POS device
-- to execute an allowlisted, read-only local diagnostic query and return its
-- result. This is infrastructure/control-plane data, not business replication.
--
-- API contract consumers:
-- app/modules/devices/service.py
--   create_device_data_request()
--   get_device_data_request()
--   claim_device_commands()
--   submit_device_command_result()
--
-- Required columns intentionally match the API INSERT/SELECT/UPDATE statements.
-- No existing business table is altered. No POS SQLite table is created here.
--
-- After an operator-approved manual application, verify:
--   SHOW CREATE TABLE ops_device_commands;
--   SHOW INDEX FROM ops_device_commands;
-- Then verify the API capability reports device_commands=true.
--
-- Never store raw secrets or private signing keys in this table.

CREATE TABLE ops_device_commands (
    tenant_id BIGINT UNSIGNED NOT NULL,
    branch_id BIGINT UNSIGNED NOT NULL,
    device_id BIGINT UNSIGNED NOT NULL,
    installation_uid VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,

    request_uid VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    command_uid VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    requester_user_id BIGINT UNSIGNED NOT NULL,

    query_id VARCHAR(100) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    query_version BIGINT UNSIGNED NOT NULL,
    purpose VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    permission VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    policy_revision VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
    parameters_json LONGTEXT NOT NULL,
    signed_envelope LONGTEXT NOT NULL,

    status VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'PENDING',
    reason VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
    result_json LONGTEXT NULL,

    created_ms BIGINT UNSIGNED NOT NULL,
    expires_ms BIGINT UNSIGNED NOT NULL,
    claimed_ms BIGINT UNSIGNED NULL,
    completed_ms BIGINT UNSIGNED NULL,
    modified_at_ms BIGINT UNSIGNED NOT NULL,

    PRIMARY KEY (branch_id, command_uid),
    UNIQUE KEY uq_ops_device_commands_request (branch_id, request_uid),
    KEY ix_ops_device_commands_claim (
        tenant_id, branch_id, device_id, installation_uid, status, created_ms, expires_ms
    ),
    KEY ix_ops_device_commands_expiry (status, expires_ms),

    CONSTRAINT fk_ops_device_commands_tenant_branch
        FOREIGN KEY (branch_id, tenant_id)
        REFERENCES org_tenants (branch_id, tenant_id),

    CONSTRAINT chk_ops_device_commands_status
        CHECK (status IN ('PENDING', 'CLAIMED', 'COMPLETED', 'REJECTED')),
    CONSTRAINT chk_ops_device_commands_query_version
        CHECK (query_version > 0),
    CONSTRAINT chk_ops_device_commands_expiry
        CHECK (expires_ms > created_ms),
    CONSTRAINT chk_ops_device_commands_claimed
        CHECK (claimed_ms IS NULL OR claimed_ms >= created_ms),
    CONSTRAINT chk_ops_device_commands_completed
        CHECK (completed_ms IS NULL OR completed_ms >= created_ms),
    CONSTRAINT chk_ops_device_commands_parameters_json
        CHECK (JSON_VALID(parameters_json)),
    CONSTRAINT chk_ops_device_commands_result_json
        CHECK (result_json IS NULL OR JSON_VALID(result_json))
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_unicode_ci
  COMMENT='Branch-scoped Hosting-to-device read-only command inbox';
