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
