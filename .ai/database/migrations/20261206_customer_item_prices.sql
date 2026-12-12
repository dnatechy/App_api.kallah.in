-- PRD only. UID references resolve through syn_replica_identity in the API.
-- No FK to SQLite mst_parties/mst_items/pos_sales exists on Hosting.
-- Soft deletion preserves the unique customer/product agreement identity.
CREATE TABLE IF NOT EXISTS dnatechy_kallah_prd.mst_customer_item_prices (
 tenant_id BIGINT NOT NULL, branch_id BIGINT NOT NULL,
 record_uid VARCHAR(128) NOT NULL, party_uid VARCHAR(128) NOT NULL,
 item_uid VARCHAR(128) NOT NULL, unit_price_paise BIGINT NOT NULL,
 source_sale_uid VARCHAR(128) NOT NULL, actor_uid VARCHAR(128) NOT NULL,
 record_version BIGINT NOT NULL DEFAULT 1, modified_at_ms BIGINT NOT NULL,
 deleted_at_ms BIGINT DEFAULT NULL,
 PRIMARY KEY (tenant_id,branch_id,record_uid),
 UNIQUE KEY uq_customer_item_price(tenant_id,branch_id,party_uid,item_uid),
 CHECK (CHAR_LENGTH(record_uid)>0), CHECK (unit_price_paise>0), CHECK (record_version>0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- A draft edit retains removed lines as canonical tombstones. Posted lines
-- remain immutable in the writer. This nullable column preserves existing rows.
SET @kallah_prd_line_sql = (
 SELECT IF(COUNT(*)=0,
  'ALTER TABLE dnatechy_kallah_prd.ops_document_items ADD COLUMN deleted_at_ms BIGINT NULL',
  'SELECT 1')
 FROM information_schema.columns
 WHERE table_schema='dnatechy_kallah_prd' AND table_name='ops_document_items'
   AND column_name='deleted_at_ms'
);
PREPARE kallah_prd_line_stmt FROM @kallah_prd_line_sql;
EXECUTE kallah_prd_line_stmt;
DEALLOCATE PREPARE kallah_prd_line_stmt;

-- Existing POS standalone customer collections. No physical SQLite FK is used;
-- the writer resolves party, obligation and actor UIDs in the authenticated scope.
CREATE TABLE IF NOT EXISTS dnatechy_kallah_prd.fin_standalone_settlements (
 tenant_id BIGINT NOT NULL, branch_id BIGINT NOT NULL,
 record_uid VARCHAR(128) NOT NULL,
 source_kind VARCHAR(64) NOT NULL, source_uid VARCHAR(128) NOT NULL,
 leg_no BIGINT NOT NULL, party_uid VARCHAR(128) NULL, user_uid VARCHAR(128) NULL,
 method VARCHAR(64) NOT NULL, direction VARCHAR(64) NOT NULL,
 amount_paise BIGINT NOT NULL, state VARCHAR(64) NOT NULL,
 reference_code VARCHAR(255) NULL, confirmed_ms BIGINT NULL,
 record_version BIGINT NOT NULL DEFAULT 1, modified_at_ms BIGINT NOT NULL,
 deleted_at_ms BIGINT NULL,
 PRIMARY KEY (tenant_id,branch_id,record_uid),
 UNIQUE KEY uq_standalone_source (tenant_id,branch_id,source_kind,source_uid,leg_no),
 CHECK (CHAR_LENGTH(record_uid)>0), CHECK (leg_no>0), CHECK (amount_paise>0),
 CHECK (record_version>0), CHECK (direction IN ('IN','OUT')),
 CHECK (state IN ('PENDING','CONFIRMED','FAILED','VOID'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
