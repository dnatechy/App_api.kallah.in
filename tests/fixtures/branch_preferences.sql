-- TEST ONLY: copy of Dev_v01 migration09; new owned empty schema only.
CREATE TABLE IF NOT EXISTS org_branch_preferences (
    branch_id BIGINT UNSIGNED NOT NULL,
    tenant_id BIGINT UNSIGNED NOT NULL,
    contact_phone VARCHAR(20) NULL,
    contact_email VARCHAR(254) NULL,
    address_line VARCHAR(255) NULL,
    opening_hours VARCHAR(500) NULL,
    receipt_footer VARCHAR(255) NULL,
    record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
    updated_by_user_id BIGINT UNSIGNED NOT NULL,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (branch_id),
    CONSTRAINT fk_branch_preferences_scope FOREIGN KEY (branch_id,tenant_id)
        REFERENCES org_tenants (branch_id,tenant_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_branch_preferences_actor FOREIGN KEY (updated_by_user_id,tenant_id)
        REFERENCES org_users (user_id,tenant_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT chk_branch_preferences_version CHECK (record_version > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
