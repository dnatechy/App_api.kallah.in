-- TEST ONLY: canonical Dev_v01 4850dbf Phase3 assets and foundation02 columns. Newly owned empty schemas only.
CREATE TABLE IF NOT EXISTS ops_assets (
  asset_id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  branch_id           BIGINT UNSIGNED NOT NULL,
  asset_code          VARCHAR(50) NOT NULL,
  asset_name          VARCHAR(140) NOT NULL,
  category_code       VARCHAR(40) NOT NULL,
  serial_number       VARCHAR(100) NULL,
  supplier_id         BIGINT UNSIGNED NULL,
  purchased_on        DATE NULL,
  purchase_cost       DECIMAL(14,2) NULL,
  warranty_until      DATE NULL,
  asset_status        ENUM('active','under_maintenance','retired','disposed') NOT NULL DEFAULT 'active',
  created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (asset_id),
  UNIQUE KEY uq_ops_asset_branch_code (branch_id,asset_code),
  UNIQUE KEY uq_ops_asset_scope (asset_id,branch_id,tenant_id),
  KEY ix_ops_asset_branch_status (tenant_id,branch_id,asset_status),
  CONSTRAINT fk_ops_asset_branch FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_ops_asset_supplier FOREIGN KEY (supplier_id,tenant_id)
    REFERENCES mst_suppliers (supplier_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT chk_ops_asset_cost CHECK (purchase_cost IS NULL OR purchase_cost >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 08. Repair, service and inspection history per fixed asset.
-- Optional expense linked in SAME branch: do not duplicate payments/costs.
CREATE TABLE IF NOT EXISTS ops_asset_maintenance (
  maintenance_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id            BIGINT UNSIGNED NOT NULL,
  branch_id            BIGINT UNSIGNED NOT NULL,
  asset_id             BIGINT UNSIGNED NOT NULL,
  maintenance_type     ENUM('service','repair','inspection') NOT NULL,
  maintenance_status   ENUM('scheduled','in_progress','completed','cancelled') NOT NULL DEFAULT 'scheduled',
  scheduled_at         DATETIME NULL,
  completed_at         DATETIME NULL,
  expense_id           BIGINT UNSIGNED NULL,
  maintenance_note     VARCHAR(255) NULL,
  created_at           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (maintenance_id),
  KEY ix_ops_maint_asset (asset_id,branch_id,tenant_id),
  KEY ix_ops_maint_schedule (tenant_id,branch_id,scheduled_at),
  CONSTRAINT fk_ops_maint_asset FOREIGN KEY (asset_id,branch_id,tenant_id)
    REFERENCES ops_assets (asset_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_ops_maint_expense FOREIGN KEY (expense_id,branch_id,tenant_id)
    REFERENCES fin_expenses (expense_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
ALTER TABLE ops_assets ADD COLUMN client_record_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL, ADD COLUMN record_version BIGINT UNSIGNED NOT NULL DEFAULT 1, ADD UNIQUE KEY uq_ops_asset_branch_client(branch_id,client_record_id);
