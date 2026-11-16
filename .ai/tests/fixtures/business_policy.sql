-- TEST ONLY: additive current-policy columns for a newly owned empty fixture.
-- min_plan_level comes from Dev_v01 catalog 03; branch DDL matches migration 07.
-- Never execute through application startup, against a tenant dump or hosting.
ALTER TABLE org_features ADD COLUMN min_plan_level TINYINT UNSIGNED NOT NULL DEFAULT 1;
CREATE TABLE org_branch_feature_overrides (
    tenant_id BIGINT UNSIGNED NOT NULL,
    branch_id BIGINT UNSIGNED NOT NULL,
    feature_id SMALLINT UNSIGNED NOT NULL,
    is_enabled TINYINT(1) NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (branch_id, feature_id),
    CONSTRAINT fk_bfo_branch FOREIGN KEY (branch_id, tenant_id)
        REFERENCES org_tenants (branch_id, tenant_id),
    CONSTRAINT fk_bfo_feature FOREIGN KEY (feature_id) REFERENCES org_features (feature_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Migration 10 equivalent on disposable CI schema only.
CREATE TABLE org_branch_module_overrides (
    tenant_id BIGINT UNSIGNED NOT NULL,
    branch_id BIGINT UNSIGNED NOT NULL,
    module_code VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    is_enabled TINYINT(1) NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (branch_id, module_code),
    KEY idx_bmo_tenant_branch (tenant_id, branch_id),
    CONSTRAINT fk_bmo_branch FOREIGN KEY (branch_id, tenant_id)
        REFERENCES org_tenants (branch_id, tenant_id),
    CONSTRAINT chk_bmo_module_code CHECK (module_code IN
      ('dashboard', 'sales', 'purchase', 'supplier', 'customer',
       'inventory', 'cash', 'assets', 'admin', 'expense', 'returns',
       'employee', 'orders', 'branches', 'reports')),
    CONSTRAINT chk_bmo_is_enabled CHECK (is_enabled IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
