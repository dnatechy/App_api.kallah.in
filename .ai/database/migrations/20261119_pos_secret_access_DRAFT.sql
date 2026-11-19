-- DRAFT ONLY — operator backup, review and explicit manual execution required.
-- Adds the request ledger for POS -> trusted Admin phone -> POS one-time OTP.
-- No POS business tables, tenant rows, device identities, licenses or keys change.
-- Requires the existing Platform Admin schema and schema_version=5.
-- Apply once, then run 20261119_pos_secret_access_VERIFY_READ_ONLY.sql.
-- Do not use CREATE TABLE IF NOT EXISTS to conceal an unexpected existing shape.

CREATE TABLE org_admin_pos_secret_requests (
    request_id CHAR(36) NOT NULL,
    session_id CHAR(36) NOT NULL,
    device_id BIGINT UNSIGNED NOT NULL,
    tenant_id BIGINT UNSIGNED NOT NULL,
    branch_id BIGINT UNSIGNED NOT NULL,
    user_id BIGINT UNSIGNED NOT NULL,
    role_code VARCHAR(32) NOT NULL,
    status VARCHAR(16) NOT NULL,
    code_hash CHAR(64) NULL,
    phone_id CHAR(36) NULL,
    attempts INT UNSIGNED NOT NULL DEFAULT 0,
    next_attempt BIGINT UNSIGNED NOT NULL DEFAULT 0,
    expires_at BIGINT UNSIGNED NOT NULL,
    created_at BIGINT UNSIGNED NOT NULL,
    confirmed_at BIGINT UNSIGNED NULL,
    consumed_at BIGINT UNSIGNED NULL,
    PRIMARY KEY (request_id),
    KEY ix_admin_pos_secret_pending (status, expires_at),
    KEY ix_admin_pos_secret_session (session_id, status),
    CONSTRAINT fk_admin_pos_secret_phone
        FOREIGN KEY (phone_id)
        REFERENCES org_admin_devices (installation_id)
        ON UPDATE RESTRICT ON DELETE RESTRICT
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_bin;
