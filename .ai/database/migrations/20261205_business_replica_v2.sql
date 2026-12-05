-- KALLAH DEV ONLY — Business Sync v2 transport and Inventory prerequisites.
-- Review the selected database and take a verified backup before execution.
-- Expected DEV database name from Admin DEV configuration: dnatechy_kallah.
-- NEVER run this file against Test, PRD, Publish, or a shared/unknown database.
-- Additive only: no DROP, TRUNCATE, data reset, key rotation, or entitlement edits.
-- Existing rows are preserved. CREATE TABLE statements are idempotent.
-- Existing partial tables are NOT silently rebuilt; verify the final metadata
-- queries and resolve any column/index mismatch before enabling business sync.
--
-- This migration is a source artifact. GitHub deployment does NOT execute it.
-- Execute only against the isolated DEV database after checking DATABASE().

SET time_zone = '+00:00';

SELECT DATABASE() AS selected_database;

-- Add the branch-scoped replica cursor to the existing tenant/branch row.
SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'org_tenants'
     AND COLUMN_NAME = 'replica_epoch') = 0,
  'ALTER TABLE org_tenants ADD COLUMN replica_epoch CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'org_tenants'
     AND COLUMN_NAME = 'replica_floor_seq') = 0,
  'ALTER TABLE org_tenants ADD COLUMN replica_floor_seq BIGINT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'org_tenants'
     AND COLUMN_NAME = 'replica_head_seq') = 0,
  'ALTER TABLE org_tenants ADD COLUMN replica_head_seq BIGINT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

-- Server-side canonical identity for stable local UID <-> hosting row mapping.
CREATE TABLE IF NOT EXISTS syn_replica_identity (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  entity_kind VARCHAR(64) NOT NULL,
  entity_uid VARCHAR(128) NOT NULL,
  host_key VARCHAR(128) NULL,
  server_revision BIGINT UNSIGNED NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_syn_replica_identity_entity (branch_id, entity_kind, entity_uid),
  UNIQUE KEY uq_syn_replica_identity_host (branch_id, entity_kind, host_key),
  KEY ix_syn_replica_identity_scope (tenant_id, branch_id, entity_kind),
  CONSTRAINT fk_syn_replica_identity_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Per-installation, per-stream acknowledged cursor.
CREATE TABLE IF NOT EXISTS syn_replica_checkpoints (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  installation_uid VARCHAR(128) NOT NULL,
  stream_key VARCHAR(64) NOT NULL,
  filter_version SMALLINT UNSIGNED NOT NULL,
  epoch CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  applied_seq BIGINT UNSIGNED NOT NULL DEFAULT 0,
  snapshot_uid VARCHAR(128) NULL,
  confirmed_ms BIGINT UNSIGNED NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_syn_replica_checkpoint_stream
    (branch_id, installation_uid, stream_key, filter_version),
  KEY ix_syn_replica_checkpoint_cursor (branch_id, stream_key, applied_seq),
  CONSTRAINT fk_syn_replica_checkpoint_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Immutable idempotency receipts and ordered business change stream.
CREATE TABLE IF NOT EXISTS ops_replica_log (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  installation_uid VARCHAR(128) NOT NULL,
  local_seq BIGINT UNSIGNED NOT NULL,
  aggregate_kind VARCHAR(64) NOT NULL,
  aggregate_uid VARCHAR(128) NOT NULL,
  actor_uid VARCHAR(128) NOT NULL,
  policy_revision VARCHAR(128) NOT NULL,
  base_revision BIGINT UNSIGNED NOT NULL DEFAULT 0,
  result_revision BIGINT UNSIGNED NULL,
  result_code VARCHAR(16) NOT NULL,
  request_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  change_seq BIGINT UNSIGNED NULL,
  event_body LONGTEXT NULL,
  processed_ms BIGINT UNSIGNED NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_ops_replica_local_sequence
    (branch_id, installation_uid, local_seq),
  KEY ix_ops_replica_change_cursor (branch_id, change_seq),
  KEY ix_ops_replica_aggregate (branch_id, aggregate_kind, aggregate_uid),
  KEY ix_ops_replica_install_state (branch_id, installation_uid, result_code),
  CONSTRAINT fk_ops_replica_log_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Immutable audit of accepted canonical business revisions.
CREATE TABLE IF NOT EXISTS ops_revision_audit (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  aggregate_kind VARCHAR(64) NOT NULL,
  aggregate_uid VARCHAR(128) NOT NULL,
  rev_no BIGINT UNSIGNED NOT NULL,
  actor_uid VARCHAR(128) NOT NULL,
  device_ref VARCHAR(128) NOT NULL,
  operation_uid VARCHAR(128) NOT NULL,
  event_ms BIGINT UNSIGNED NOT NULL,
  before_patch LONGTEXT NULL,
  after_patch LONGTEXT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_ops_revision_audit_revision
    (branch_id, aggregate_kind, aggregate_uid, rev_no),
  KEY ix_ops_revision_audit_actor (branch_id, actor_uid, event_ms),
  CONSTRAINT fk_ops_revision_audit_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Owner/manager-approved, branch-scoped settings projection.
CREATE TABLE IF NOT EXISTS ops_branch_settings (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  setting_code VARCHAR(96) NOT NULL,
  owner_scope VARCHAR(16) NOT NULL,
  config_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  value_json LONGTEXT NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_ops_branch_setting_code (branch_id, owner_scope, setting_code),
  KEY ix_ops_branch_settings_scope (tenant_id, branch_id, setting_code),
  CONSTRAINT fk_ops_branch_settings_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Cross-device review/work queue. This is not a financial posting ledger.
CREATE TABLE IF NOT EXISTS ops_work_items (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  source_kind VARCHAR(64) NOT NULL,
  source_uid VARCHAR(128) NOT NULL,
  action_code VARCHAR(64) NOT NULL,
  state VARCHAR(64) NOT NULL,
  requested_by VARCHAR(128) NOT NULL,
  assignee_uid VARCHAR(128) NULL,
  peer_branch_ref VARCHAR(128) NULL,
  previous_uid VARCHAR(128) NULL,
  reason VARCHAR(250) NULL,
  due_at_ms BIGINT UNSIGNED NULL,
  decided_by VARCHAR(128) NULL,
  decided_at_ms BIGINT UNSIGNED NULL,
  amount_paise BIGINT UNSIGNED NULL,
  request_key VARCHAR(128) NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  UNIQUE KEY uq_ops_work_item_request (branch_id, request_key),
  KEY ix_ops_work_items_state (tenant_id, branch_id, state),
  KEY ix_ops_work_items_source (branch_id, source_kind, source_uid),
  CONSTRAINT fk_ops_work_items_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Inventory helper projections required by the eight negotiated inv_* domains.
CREATE TABLE IF NOT EXISTS mst_unit_conversions (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  item_uid VARCHAR(128) NOT NULL,
  from_unit_uid VARCHAR(128) NOT NULL,
  to_unit_uid VARCHAR(128) NOT NULL,
  numerator BIGINT UNSIGNED NOT NULL,
  denominator BIGINT UNSIGNED NOT NULL,
  effective_ms BIGINT UNSIGNED NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  KEY ix_mst_unit_conversions_item (tenant_id, branch_id, item_uid, effective_ms),
  CONSTRAINT fk_mst_unit_conversions_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS inv_stock_reservations (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  item_uid VARCHAR(128) NOT NULL,
  source_line_uid VARCHAR(128) NOT NULL,
  bucket VARCHAR(64) NOT NULL,
  qty_milli BIGINT NOT NULL,
  state VARCHAR(64) NOT NULL,
  expires_ms BIGINT UNSIGNED NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  KEY ix_inv_stock_reservations_item (tenant_id, branch_id, item_uid, state),
  KEY ix_inv_stock_reservations_source (branch_id, source_line_uid),
  CONSTRAINT fk_inv_stock_reservations_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS inv_stock_cost_entries (
  tenant_id BIGINT UNSIGNED NOT NULL,
  branch_id BIGINT UNSIGNED NOT NULL,
  record_uid VARCHAR(128) NOT NULL,
  movement_uid VARCHAR(128) NOT NULL,
  layer_ref VARCHAR(128) NOT NULL,
  item_uid VARCHAR(128) NOT NULL,
  qty_delta_milli BIGINT NOT NULL,
  value_delta_paise BIGINT NOT NULL,
  event_ms BIGINT UNSIGNED NOT NULL,
  record_version BIGINT UNSIGNED NOT NULL DEFAULT 1,
  modified_at_ms BIGINT UNSIGNED NOT NULL,
  deleted_at_ms BIGINT UNSIGNED NULL,
  PRIMARY KEY (branch_id, record_uid),
  KEY ix_inv_stock_cost_movement (branch_id, movement_uid),
  KEY ix_inv_stock_cost_item (tenant_id, branch_id, item_uid, event_ms),
  CONSTRAINT fk_inv_stock_cost_branch
    FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- The current Phase-1 mst_branch_products draft predates the v2 cost/reorder
-- projection. Add only the missing columns; never rebuild or replace the table.
SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products'
     AND COLUMN_NAME = 'cost_price_paise') = 0,
  'ALTER TABLE mst_branch_products ADD COLUMN cost_price_paise BIGINT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products'
     AND COLUMN_NAME = 'reorder_level_milli') = 0,
  'ALTER TABLE mst_branch_products ADD COLUMN reorder_level_milli BIGINT UNSIGNED NOT NULL DEFAULT 0',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_branch_products'
     AND COLUMN_NAME = 'record_version') = 0,
  'ALTER TABLE mst_branch_products ADD COLUMN record_version BIGINT UNSIGNED NOT NULL DEFAULT 1',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

-- Customer v2 uses a stable client UID and optimistic record version.
-- Preserve existing customer rows; old rows remain valid with NULL client UID.
SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'client_record_id') = 0,
  'ALTER TABLE mst_customers ADD COLUMN client_record_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'record_version') = 0,
  'ALTER TABLE mst_customers ADD COLUMN record_version BIGINT UNSIGNED NOT NULL DEFAULT 1',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'deleted_at_ms') = 0,
  'ALTER TABLE mst_customers ADD COLUMN deleted_at_ms BIGINT UNSIGNED NULL',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.STATISTICS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND INDEX_NAME = 'uq_mst_customer_client_record') = 0,
  'ALTER TABLE mst_customers ADD UNIQUE KEY uq_mst_customer_client_record (branch_id, client_record_id)',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

-- Customer v2 needs stable client identity, optimistic version and tombstones.
-- Existing customer records are preserved; client_record_id remains NULL for
-- legacy rows until they are edited/reconciled by the owning tenant.
SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'client_record_id') = 0,
  'ALTER TABLE mst_customers ADD COLUMN client_record_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'record_version') = 0,
  'ALTER TABLE mst_customers ADD COLUMN record_version BIGINT UNSIGNED NOT NULL DEFAULT 1',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'deleted_at_ms') = 0,
  'ALTER TABLE mst_customers ADD COLUMN deleted_at_ms BIGINT UNSIGNED NULL',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

SET @kallah_ddl = IF(
  (SELECT COUNT(*) FROM information_schema.TABLES
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers') = 1
  AND
  (SELECT COUNT(*) FROM information_schema.STATISTICS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND INDEX_NAME = 'uq_mst_customer_client_record') = 0
  AND
  (SELECT COUNT(*) FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'mst_customers'
     AND COLUMN_NAME = 'client_record_id') = 1,
  'ALTER TABLE mst_customers ADD UNIQUE KEY uq_mst_customer_client_record (branch_id, client_record_id)',
  'SELECT 1'
);
PREPARE kallah_stmt FROM @kallah_ddl; EXECUTE kallah_stmt; DEALLOCATE PREPARE kallah_stmt;

-- Read-only verification: every expected row should report PRESENT.
SELECT expected.table_name,
       CASE WHEN actual.table_name IS NULL THEN 'MISSING' ELSE 'PRESENT' END AS status
FROM (
  SELECT 'org_tenants' AS table_name UNION ALL
  SELECT 'syn_replica_identity' UNION ALL
  SELECT 'syn_replica_checkpoints' UNION ALL
  SELECT 'ops_replica_log' UNION ALL
  SELECT 'mst_customers' UNION ALL
  SELECT 'ops_revision_audit' UNION ALL
  SELECT 'ops_branch_settings' UNION ALL
  SELECT 'ops_work_items' UNION ALL
  SELECT 'mst_units' UNION ALL
  SELECT 'mst_categories' UNION ALL
  SELECT 'mst_products' UNION ALL
  SELECT 'mst_branch_products' UNION ALL
  SELECT 'ops_documents' UNION ALL
  SELECT 'ops_document_items' UNION ALL
  SELECT 'inv_stock_movements' UNION ALL
  SELECT 'inv_stock_balances' UNION ALL
  SELECT 'mst_unit_conversions' UNION ALL
  SELECT 'inv_stock_reservations' UNION ALL
  SELECT 'inv_stock_cost_entries'
) AS expected
LEFT JOIN information_schema.TABLES AS actual
  ON actual.TABLE_SCHEMA = DATABASE()
 AND actual.TABLE_NAME = expected.table_name
ORDER BY expected.table_name;

SELECT TABLE_NAME, COLUMN_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND (
    (TABLE_NAME = 'org_tenants' AND COLUMN_NAME IN
      ('replica_epoch', 'replica_floor_seq', 'replica_head_seq'))
    OR
    (TABLE_NAME = 'mst_branch_products' AND COLUMN_NAME IN
      ('cost_price_paise', 'reorder_level_milli', 'record_version'))
    OR
    (TABLE_NAME = 'mst_customers' AND COLUMN_NAME IN
      ('client_record_id', 'record_version', 'deleted_at_ms'))
  )
ORDER BY TABLE_NAME, ORDINAL_POSITION;
