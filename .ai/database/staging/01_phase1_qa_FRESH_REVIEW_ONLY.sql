-- REVIEW ONLY: isolated Phase 0/1 QA fresh-schema preparation.
-- NEVER run on production or on a populated/existing KALLAH schema.
-- No DROP, reset, records, credentials, entitlements or feature flags.
-- Exact selected CREATE and ADD statements from existing approved SQL drafts.
-- SQL folder phase numbers describe physical dependencies, not feature rollout.
-- fin_expenses is an EMPTY foreign-key dependency of fin_cash_entries;
-- no expense API, supplier settlements, assets or Phase 2/3 feature enabled.
-- Operator approval + isolated database/account + verified backup required.
-- For an existing schema: run read-only preflight and prepare a separate
-- numbered data-preserving migration after inspecting its actual metadata.
-- DDL auto-commits. Rollback is restore/recreate ISOLATED QA schema, never DROP
-- production tables or rotate device keys. See app execution playbook CODEX-009.
SET time_zone = '+00:00';

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_tenants (
  branch_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id       BIGINT UNSIGNED NOT NULL,
  tenant_code     VARCHAR(40) NOT NULL,
  tenant_name     VARCHAR(120) NOT NULL,
  business_type   VARCHAR(40) NOT NULL DEFAULT 'other',
  tenant_status   VARCHAR(16) NOT NULL DEFAULT 'pending',
  branch_code     VARCHAR(40) NOT NULL,
  branch_name     VARCHAR(120) NOT NULL,
  branch_status   VARCHAR(16) NOT NULL DEFAULT 'active',
  timezone_name   VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata',
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (branch_id),
  UNIQUE KEY uq_org_tenant_branch (tenant_id, branch_code),
  UNIQUE KEY uq_org_branch_tenant (branch_id, tenant_id),
  KEY ix_org_tenant_id (tenant_id),
  KEY ix_org_tenant_code (tenant_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_plans (
  plan_id                   SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  plan_code                 VARCHAR(20) NOT NULL,
  plan_name                 VARCHAR(40) NOT NULL,
  device_limit              SMALLINT UNSIGNED NOT NULL,
  db_storage_limit_bytes    BIGINT UNSIGNED NULL,
  media_storage_limit_bytes BIGINT UNSIGNED NULL,
  media_file_limit          INT UNSIGNED NULL,
  status                    VARCHAR(16) NOT NULL DEFAULT 'active',
  created_at                DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at                DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (plan_id),
  UNIQUE KEY uq_org_plan_code (plan_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_features (
  feature_id           SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  feature_code         VARCHAR(64) NOT NULL,
  feature_name         VARCHAR(100) NOT NULL,
  feature_group        VARCHAR(32) NOT NULL,
  is_system_owner_only TINYINT(1) NOT NULL DEFAULT 0,
  status               VARCHAR(16) NOT NULL DEFAULT 'active',
  PRIMARY KEY (feature_id),
  UNIQUE KEY uq_org_feature_code (feature_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_users (
  user_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  email          VARCHAR(191) NOT NULL,
  password_hash  VARCHAR(255) NOT NULL,
  status         VARCHAR(16) NOT NULL DEFAULT 'active',
  failed_logins  SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  locked_until   DATETIME NULL,
  last_login_at  DATETIME NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_org_user_tenant_email (tenant_id, email),
  UNIQUE KEY uq_org_user_scope (user_id, tenant_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_user_branches (
  assignment_id  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id        BIGINT UNSIGNED NOT NULL,
  tenant_id      BIGINT UNSIGNED NOT NULL,
  branch_id      BIGINT UNSIGNED NOT NULL,
  role_code      ENUM('employee','senior_employee','manager','owner') NOT NULL,
  status         VARCHAR(16) NOT NULL DEFAULT 'active',
  access_from    DATETIME NOT NULL,
  access_until   DATETIME NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (assignment_id),
  UNIQUE KEY uq_org_ub_start (user_id, branch_id, access_from),
  KEY ix_org_ub_branch_period (branch_id, status, access_from, access_until),
  CONSTRAINT fk_org_ub_user_scope FOREIGN KEY (user_id, tenant_id)
    REFERENCES org_users (user_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_ub_branch_scope FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_plan_entitlements (
  plan_id       SMALLINT UNSIGNED NOT NULL,
  feature_id    SMALLINT UNSIGNED NOT NULL,
  is_enabled    TINYINT(1) NOT NULL DEFAULT 0,
  PRIMARY KEY (plan_id, feature_id),
  CONSTRAINT fk_org_pe_plan FOREIGN KEY (plan_id)
    REFERENCES org_plans (plan_id) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_pe_feature FOREIGN KEY (feature_id)
    REFERENCES org_features (feature_id) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_tenant_role_permissions (
  tenant_id    BIGINT UNSIGNED NOT NULL,
  branch_id    BIGINT UNSIGNED NOT NULL DEFAULT 0,
  user_id      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  role_code    ENUM('employee','senior_employee','manager') NOT NULL,
  feature_id   SMALLINT UNSIGNED NOT NULL,
  is_allowed   TINYINT(1) NOT NULL DEFAULT 0,
  updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (tenant_id, branch_id, user_id, role_code, feature_id),
  CONSTRAINT fk_org_trp_feature FOREIGN KEY (feature_id)
    REFERENCES org_features (feature_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_licenses (
  license_id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id             BIGINT UNSIGNED NOT NULL,
  branch_id             BIGINT UNSIGNED NOT NULL,
  plan_id               SMALLINT UNSIGNED NOT NULL,
  activation_key_digest BINARY(32) NOT NULL,
  status                VARCHAR(16) NOT NULL DEFAULT 'draft',
  valid_from            DATETIME NULL,
  valid_until           DATETIME NULL,
  created_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (license_id),
  UNIQUE KEY uq_org_license_branch (branch_id),
  UNIQUE KEY uq_org_license_key (activation_key_digest),
  UNIQUE KEY uq_org_license_scope (license_id, branch_id, tenant_id),
  KEY ix_org_license_plan (plan_id),
  CONSTRAINT fk_org_license_branch_scope FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_license_plan FOREIGN KEY (plan_id)
    REFERENCES org_plans (plan_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_devices (
  device_id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  branch_id           BIGINT UNSIGNED NOT NULL,
  license_id          BIGINT UNSIGNED NOT NULL,
  install_key_digest  BINARY(32) NOT NULL,
  platform            VARCHAR(24) NOT NULL,
  device_label        VARCHAR(80) NULL,
  status              VARCHAR(16) NOT NULL DEFAULT 'active',
  activated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_verified_at    DATETIME NULL,
  revoked_at          DATETIME NULL,
  PRIMARY KEY (device_id),
  UNIQUE KEY uq_org_dev_branch_install (branch_id, install_key_digest),
  KEY ix_org_dev_license_status (license_id, status),
  CONSTRAINT fk_org_dev_license_scope FOREIGN KEY (license_id, branch_id, tenant_id)
    REFERENCES org_licenses (license_id, branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_branch_usage (
  branch_id          BIGINT UNSIGNED NOT NULL,
  tenant_id          BIGINT UNSIGNED NOT NULL,
  db_used_bytes      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  media_used_bytes   BIGINT UNSIGNED NOT NULL DEFAULT 0,
  media_file_count   BIGINT UNSIGNED NOT NULL DEFAULT 0,
  measured_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (branch_id),
  CONSTRAINT fk_org_usage_branch_scope FOREIGN KEY (branch_id, tenant_id)
    REFERENCES org_tenants (branch_id, tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: 01_org_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS org_audit_logs (
  audit_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id       BIGINT UNSIGNED NULL,
  branch_id       BIGINT UNSIGNED NULL,
  actor_user_id   BIGINT UNSIGNED NULL,
  device_id       BIGINT UNSIGNED NULL,
  event_code      VARCHAR(40) NOT NULL,
  outcome         VARCHAR(12) NOT NULL,
  reason_code     VARCHAR(32) NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (audit_id),
  KEY ix_org_audit_created (created_at),
  KEY ix_org_audit_branch_time (branch_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_categories (
    category_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    category_code      VARCHAR(40) NOT NULL,
    category_name      VARCHAR(120) NOT NULL,
    parent_category_id BIGINT UNSIGNED NULL,
    sort_order         INT UNSIGNED NOT NULL DEFAULT 0,
    status             VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (category_id),
    UNIQUE KEY uq_mst_category_code (category_code),
    KEY ix_mst_category_parent (parent_category_id),
    CONSTRAINT fk_mst_category_parent
      FOREIGN KEY (parent_category_id) REFERENCES mst_categories (category_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_units (
    unit_id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    unit_code         VARCHAR(20) NOT NULL,
    unit_name         VARCHAR(60) NOT NULL,
    unit_symbol       VARCHAR(16) NOT NULL,
    quantity_decimals TINYINT UNSIGNED NOT NULL DEFAULT 0,
    status            VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (unit_id),
    UNIQUE KEY uq_mst_unit_code (unit_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_products (
    product_id   BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    product_code VARCHAR(50) NOT NULL,
    sku          VARCHAR(64) NULL,
    barcode      VARCHAR(64) NULL,
    product_name VARCHAR(180) NOT NULL,
    description  VARCHAR(500) NULL,
    category_id  BIGINT UNSIGNED NOT NULL,
    unit_id      BIGINT UNSIGNED NOT NULL,
    product_type VARCHAR(16) NOT NULL DEFAULT 'goods',
    track_stock  TINYINT(1) NOT NULL DEFAULT 1,
    hsn_code     VARCHAR(16) NULL,
    status       VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (product_id),
    UNIQUE KEY uq_mst_product_code (product_code),
    UNIQUE KEY uq_mst_product_sku (sku),
    UNIQUE KEY uq_mst_product_barcode (barcode),
    KEY ix_mst_product_category (category_id),
    KEY ix_mst_product_unit (unit_id),
    KEY ix_mst_product_status (status),
    CONSTRAINT fk_mst_product_category
      FOREIGN KEY (category_id) REFERENCES mst_categories (category_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_mst_product_unit
      FOREIGN KEY (unit_id) REFERENCES mst_units (unit_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_branch_products (
    branch_id         BIGINT UNSIGNED NOT NULL,
    tenant_id         BIGINT UNSIGNED NOT NULL,
    product_id        BIGINT UNSIGNED NOT NULL,
    selling_price     DECIMAL(14,2) NULL,
    is_available      TINYINT(1) NOT NULL DEFAULT 0,
    is_visible_online TINYINT(1) NOT NULL DEFAULT 0,
    created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (branch_id, product_id),
    KEY ix_mst_bp_product_scope (product_id, tenant_id),
    KEY ix_mst_bp_branch_tenant (branch_id, tenant_id),
    CONSTRAINT fk_mst_bp_branch_scope
      FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_mst_bp_product_global
      FOREIGN KEY (product_id) REFERENCES mst_products (product_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_customers (
    customer_id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id           BIGINT UNSIGNED NOT NULL,
    branch_id           BIGINT UNSIGNED NOT NULL,
    customer_code       VARCHAR(50) NOT NULL,
    customer_name       VARCHAR(140) NOT NULL,
    contact_name        VARCHAR(120) NULL,
    phone_e164          VARCHAR(20) NULL,
    email               VARCHAR(191) NULL,
    address_line        VARCHAR(255) NULL,
    gstin               VARCHAR(15) NULL,
    marketing_opt_in    TINYINT(1) NOT NULL DEFAULT 0,
    marketing_opt_in_at DATETIME NULL,
    status              VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (customer_id),
    UNIQUE KEY uq_mst_customer_branch_id (branch_id, customer_id),
    UNIQUE KEY uq_mst_customer_branch_code (branch_id, customer_code),
    KEY ix_mst_customer_branch_phone (tenant_id, branch_id, phone_e164),
    CONSTRAINT fk_mst_customer_branch_scope
      FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS mst_suppliers (
    supplier_id   BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id     BIGINT UNSIGNED NOT NULL,
    supplier_code VARCHAR(50) NOT NULL,
    supplier_name VARCHAR(140) NOT NULL,
    contact_name  VARCHAR(120) NULL,
    phone_e164    VARCHAR(20) NULL,
    email         VARCHAR(191) NULL,
    address_line  VARCHAR(255) NULL,
    gstin         VARCHAR(15) NULL,
    status        VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (supplier_id),
    UNIQUE KEY uq_mst_supplier_tenant_code (tenant_id, supplier_code),
    UNIQUE KEY uq_mst_supplier_scope (supplier_id, tenant_id),
    KEY ix_mst_supplier_name (tenant_id, supplier_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_01/01_phase_01_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS ops_discounts (
    discount_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id         BIGINT UNSIGNED NOT NULL,
    branch_id         BIGINT UNSIGNED NULL,
    discount_code     VARCHAR(50) NOT NULL,
    discount_name     VARCHAR(120) NOT NULL,
    discount_type     ENUM('bill_total','product_flat','product_qty') NOT NULL,
    product_id        BIGINT UNSIGNED NULL,
    min_bill_amount   DECIMAL(14,2) NULL,
    min_quantity      DECIMAL(14,3) NULL,
    discount_amount   DECIMAL(14,2) NOT NULL,
    priority          SMALLINT UNSIGNED NOT NULL DEFAULT 100,
    is_stackable      TINYINT(1) NOT NULL DEFAULT 0,
    status            VARCHAR(16) NOT NULL DEFAULT 'draft',
    valid_from        DATETIME NULL,
    valid_until       DATETIME NULL,
    created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (discount_id),
    UNIQUE KEY uq_ops_discount_tenant_code (tenant_id, discount_code),
    KEY ix_ops_discount_lookup (tenant_id, status, branch_id, discount_type, product_id),
    CONSTRAINT fk_ops_discount_branch_scope
      FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_discount_product
      FOREIGN KEY (product_id) REFERENCES mst_products (product_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT chk_ops_discount_amount_positive CHECK (discount_amount > 0),
    CONSTRAINT chk_ops_discount_date_order CHECK (
      valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_02/01_phase_02_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS ops_documents (
    document_id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id              BIGINT UNSIGNED NOT NULL,
    branch_id              BIGINT UNSIGNED NOT NULL,
    destination_branch_id  BIGINT UNSIGNED NULL,
    doc_type               ENUM(
                               'order','sale','purchase','sale_return',
                               'purchase_return','stock_transfer','stock_adjustment'
                           ) NOT NULL,
    doc_number             VARCHAR(50) NOT NULL,
    request_key            VARCHAR(80) NOT NULL,
    doc_status             ENUM('draft','confirmed','posted','cancelled') NOT NULL DEFAULT 'draft',
    order_stage            ENUM('new','accepted','preparing','ready','fulfilled') NULL,
    source_document_id     BIGINT UNSIGNED NULL,
    customer_id            BIGINT UNSIGNED NULL,
    supplier_id            BIGINT UNSIGNED NULL,
    created_by_user_id     BIGINT UNSIGNED NULL,
    document_note          VARCHAR(255) NULL,
    subtotal_amount        DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    item_discount_amount   DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    bill_discount_id       BIGINT UNSIGNED NULL,
    bill_discount_amount   DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    tax_amount             DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    grand_total_amount     DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    document_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    posted_at              DATETIME NULL,
    created_at             DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at             DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (document_id),
    UNIQUE KEY uq_ops_doc_branch_no (branch_id, doc_number),
    UNIQUE KEY uq_ops_doc_branch_request (branch_id, request_key),
    UNIQUE KEY uq_ops_doc_id_scope (document_id, branch_id, tenant_id),
    UNIQUE KEY uq_ops_doc_id_tenant (document_id, tenant_id),
    KEY ix_ops_doc_branch_time (tenant_id, branch_id, document_at),
    KEY ix_ops_doc_type_status (tenant_id, doc_type, doc_status, document_at),
    KEY ix_ops_doc_source (source_document_id, tenant_id),
    KEY ix_ops_doc_customer_scope (branch_id, customer_id),
    KEY ix_ops_doc_supplier_scope (supplier_id, tenant_id),
    KEY ix_ops_doc_creator_scope (created_by_user_id, tenant_id),
    CONSTRAINT fk_ops_doc_branch FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_destination FOREIGN KEY (destination_branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_customer FOREIGN KEY (branch_id, customer_id)
      REFERENCES mst_customers (branch_id, customer_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_supplier FOREIGN KEY (supplier_id, tenant_id)
      REFERENCES mst_suppliers (supplier_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_creator FOREIGN KEY (created_by_user_id, tenant_id)
      REFERENCES org_users (user_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_source FOREIGN KEY (source_document_id, tenant_id)
      REFERENCES ops_documents (document_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_doc_bill_discount FOREIGN KEY (bill_discount_id)
      REFERENCES ops_discounts (discount_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_02/01_phase_02_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS ops_document_items (
    line_id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    document_id           BIGINT UNSIGNED NOT NULL,
    tenant_id             BIGINT UNSIGNED NOT NULL,
    branch_id             BIGINT UNSIGNED NOT NULL,
    line_number           SMALLINT UNSIGNED NOT NULL,
    product_id            BIGINT UNSIGNED NOT NULL,
    source_line_id        BIGINT UNSIGNED NULL,
    return_condition      ENUM('not_applicable','resellable','damaged','discard')
                          NOT NULL DEFAULT 'not_applicable',
    product_name_snapshot VARCHAR(180) NOT NULL,
    unit_symbol_snapshot  VARCHAR(16) NOT NULL,
    quantity              DECIMAL(14,3) NOT NULL,
    unit_price            DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    line_subtotal         DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    discount_id           BIGINT UNSIGNED NULL,
    line_discount_amount  DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    tax_rate_pct          DECIMAL(7,3) NOT NULL DEFAULT 0.000,
    line_tax_amount       DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    line_total            DECIMAL(14,2) NOT NULL DEFAULT 0.00,
    created_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (line_id),
    UNIQUE KEY uq_ops_item_doc_line (document_id, line_number),
    UNIQUE KEY uq_ops_item_id_tenant (line_id, tenant_id),
    UNIQUE KEY uq_ops_item_id_doc_tenant (line_id, document_id, tenant_id),
    KEY ix_ops_item_doc_scope (document_id, branch_id, tenant_id),
    KEY ix_ops_item_branch_product (branch_id, product_id),
    KEY ix_ops_item_source (source_line_id, tenant_id),
    KEY ix_ops_item_discount (discount_id),
    CONSTRAINT fk_ops_item_doc FOREIGN KEY (document_id, branch_id, tenant_id)
      REFERENCES ops_documents (document_id, branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_item_branch_product FOREIGN KEY (branch_id, product_id)
      REFERENCES mst_branch_products (branch_id, product_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_item_source FOREIGN KEY (source_line_id, tenant_id)
      REFERENCES ops_document_items (line_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_ops_item_discount FOREIGN KEY (discount_id)
      REFERENCES ops_discounts (discount_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_02/01_phase_02_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS fin_payments (
    payment_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    document_id         BIGINT UNSIGNED NOT NULL,
    tenant_id           BIGINT UNSIGNED NOT NULL,
    branch_id           BIGINT UNSIGNED NOT NULL,
    payment_request_key VARCHAR(80) NOT NULL,
    direction           ENUM('in','out') NOT NULL,
    payment_method      ENUM('cash','upi','card','bank','other') NOT NULL,
    payment_status      ENUM('pending','confirmed','failed','void') NOT NULL DEFAULT 'pending',
    amount              DECIMAL(14,2) NOT NULL,
    provider_name       VARCHAR(40) NULL,
    payment_reference   VARCHAR(100) NULL,
    payment_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    confirmed_at        DATETIME NULL,
    created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (payment_id),
    UNIQUE KEY uq_fin_pay_scoped_id (payment_id,branch_id,tenant_id),
    UNIQUE KEY uq_fin_pay_branch_request (branch_id, payment_request_key),
    UNIQUE KEY uq_fin_pay_provider_ref (tenant_id, provider_name, payment_reference),
    KEY ix_fin_pay_doc_scope (document_id, branch_id, tenant_id),
    KEY ix_fin_pay_branch_date (tenant_id, branch_id, payment_at),
    CONSTRAINT fk_fin_pay_document FOREIGN KEY (document_id, branch_id, tenant_id)
      REFERENCES ops_documents (document_id, branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_02/01_phase_02_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS inv_stock_movements (
    movement_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    document_id        BIGINT UNSIGNED NOT NULL,
    document_line_id   BIGINT UNSIGNED NOT NULL,
    tenant_id          BIGINT UNSIGNED NOT NULL,
    branch_id          BIGINT UNSIGNED NOT NULL,
    product_id         BIGINT UNSIGNED NOT NULL,
    movement_type      ENUM(
                           'purchase_in','sale_out','sale_return_in',
                           'purchase_return_out','transfer_out','transfer_in',
                           'adjust_in','adjust_out'
                       ) NOT NULL,
    quantity_change    DECIMAL(14,3) NOT NULL,
    created_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (movement_id),
    UNIQUE KEY uq_inv_move_once (document_line_id, branch_id, movement_type),
    KEY ix_inv_move_branch_product_time (branch_id, product_id, created_at),
    KEY ix_inv_move_document (document_id, tenant_id),
    KEY ix_inv_move_line_scope (document_line_id, document_id, tenant_id),
    CONSTRAINT fk_inv_move_line FOREIGN KEY (document_line_id, document_id, tenant_id)
      REFERENCES ops_document_items (line_id, document_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_inv_move_branch FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_inv_move_branch_product FOREIGN KEY (branch_id, product_id)
      REFERENCES mst_branch_products (branch_id, product_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_02/01_phase_02_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS inv_stock_balances (
    branch_id       BIGINT UNSIGNED NOT NULL,
    tenant_id       BIGINT UNSIGNED NOT NULL,
    product_id      BIGINT UNSIGNED NOT NULL,
    on_hand_qty     DECIMAL(14,3) NOT NULL DEFAULT 0.000,
    balance_version INT UNSIGNED NOT NULL DEFAULT 0,
    updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (branch_id, product_id),
    KEY ix_inv_balance_branch_tenant (branch_id, tenant_id),
    CONSTRAINT fk_inv_balance_branch FOREIGN KEY (branch_id, tenant_id)
      REFERENCES org_tenants (branch_id, tenant_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT,
    CONSTRAINT fk_inv_balance_product FOREIGN KEY (branch_id, product_id)
      REFERENCES mst_branch_products (branch_id, product_id)
      ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_03/01_phase_03_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS fin_cash_sessions (
  session_id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id            BIGINT UNSIGNED NOT NULL,
  branch_id            BIGINT UNSIGNED NOT NULL,
  drawer_code          VARCHAR(40) NOT NULL DEFAULT 'MAIN',
  opened_by_user_id    BIGINT UNSIGNED NOT NULL,
  closed_by_user_id    BIGINT UNSIGNED NULL,
  opening_amount       DECIMAL(14,2) NOT NULL DEFAULT 0.00,
  counted_close_amount DECIMAL(14,2) NULL,
  session_status       ENUM('open','closed','void') NOT NULL DEFAULT 'open',
  opened_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  closed_at            DATETIME NULL,
  note                 VARCHAR(255) NULL,
  PRIMARY KEY (session_id),
  UNIQUE KEY uq_fin_cs_session_scope (session_id,branch_id,tenant_id),
  KEY ix_fin_cs_branch_status (tenant_id,branch_id,drawer_code,session_status,opened_at),
  KEY ix_fin_cs_open_user (opened_by_user_id,tenant_id),
  KEY ix_fin_cs_close_user (closed_by_user_id,tenant_id),
  CONSTRAINT fk_fin_cs_branch FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_cs_open_user FOREIGN KEY (opened_by_user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_cs_close_user FOREIGN KEY (closed_by_user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_03/01_phase_03_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS fin_expenses (
  expense_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id         BIGINT UNSIGNED NOT NULL,
  branch_id         BIGINT UNSIGNED NOT NULL,
  expense_code      VARCHAR(50) NOT NULL,
  category_code     VARCHAR(40) NOT NULL,
  expense_name      VARCHAR(120) NOT NULL,
  expense_note      VARCHAR(255) NULL,
  payee_name        VARCHAR(140) NULL,
  amount            DECIMAL(14,2) NOT NULL,
  tax_amount        DECIMAL(14,2) NOT NULL DEFAULT 0.00,
  expense_status    ENUM('draft','approved','paid','void') NOT NULL DEFAULT 'draft',
  paid_method       ENUM('cash','upi','card','bank','other') NULL,
  payment_reference VARCHAR(100) NULL,
  paid_at           DATETIME NULL,
  expense_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_by_user_id BIGINT UNSIGNED NOT NULL,
  created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (expense_id),
  UNIQUE KEY uq_fin_exp_branch_code (branch_id,expense_code),
  UNIQUE KEY uq_fin_exp_scope (expense_id,branch_id,tenant_id),
  KEY ix_fin_exp_branch_time (tenant_id,branch_id,expense_at),
  KEY ix_fin_exp_category (tenant_id,branch_id,category_code,expense_at),
  CONSTRAINT fk_fin_exp_branch FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_exp_created_by FOREIGN KEY (created_by_user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT chk_fin_exp_positive CHECK (amount > 0),
  CONSTRAINT chk_fin_exp_tax_nonnegative CHECK (tax_amount >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: phase_03/01_phase_03_schema_DRAFT.sql
CREATE TABLE IF NOT EXISTS fin_cash_entries (
  cash_entry_id     BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  session_id        BIGINT UNSIGNED NOT NULL,
  tenant_id         BIGINT UNSIGNED NOT NULL,
  branch_id         BIGINT UNSIGNED NOT NULL,
  entry_key         VARCHAR(80) NOT NULL,
  entry_kind        ENUM('payment','expense','manual_in','manual_out') NOT NULL,
  direction         ENUM('in','out') NOT NULL,
  amount            DECIMAL(14,2) NOT NULL,
  source_payment_id BIGINT UNSIGNED NULL,
  source_expense_id BIGINT UNSIGNED NULL,
  entered_by_user_id BIGINT UNSIGNED NOT NULL,
  note              VARCHAR(255) NULL,
  entry_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (cash_entry_id),
  UNIQUE KEY uq_fin_ce_branch_key (branch_id,entry_key),
  UNIQUE KEY uq_fin_ce_source_payment (source_payment_id),
  UNIQUE KEY uq_fin_ce_source_expense (source_expense_id),
  KEY ix_fin_ce_session_time (session_id,entry_at),
  KEY ix_fin_ce_scope (tenant_id,branch_id,entry_at),
  CONSTRAINT fk_fin_ce_session FOREIGN KEY (session_id,branch_id,tenant_id)
    REFERENCES fin_cash_sessions (session_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_ce_payment FOREIGN KEY (source_payment_id,branch_id,tenant_id)
    REFERENCES fin_payments (payment_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_ce_expense FOREIGN KEY (source_expense_id,branch_id,tenant_id)
    REFERENCES fin_expenses (expense_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_fin_ce_user FOREIGN KEY (entered_by_user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT chk_fin_ce_positive CHECK (amount > 0),
  CONSTRAINT chk_fin_ce_exact_source CHECK (
    (entry_kind='payment' AND source_payment_id IS NOT NULL AND source_expense_id IS NULL)
    OR (entry_kind='expense' AND source_expense_id IS NOT NULL AND source_payment_id IS NULL)
    OR (entry_kind IN ('manual_in','manual_out') AND source_payment_id IS NULL AND source_expense_id IS NULL)
  )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE `org_tenants` ADD COLUMN `sync_revision` BIGINT UNSIGNED NOT NULL DEFAULT 0;

ALTER TABLE `mst_customers` ADD COLUMN `client_record_id` CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

ALTER TABLE `mst_customers` ADD COLUMN `record_version` BIGINT UNSIGNED NOT NULL DEFAULT 1;

ALTER TABLE `mst_suppliers` ADD COLUMN `client_record_id` CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

ALTER TABLE `mst_suppliers` ADD COLUMN `record_version` BIGINT UNSIGNED NOT NULL DEFAULT 1;

ALTER TABLE `mst_branch_products` ADD COLUMN `record_version` BIGINT UNSIGNED NOT NULL DEFAULT 1;

ALTER TABLE `ops_documents` ADD COLUMN `record_version` BIGINT UNSIGNED NOT NULL DEFAULT 1;

ALTER TABLE `fin_expenses` ADD COLUMN `client_record_id` CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

ALTER TABLE `fin_expenses` ADD COLUMN `record_version` BIGINT UNSIGNED NOT NULL DEFAULT 1;

ALTER TABLE `org_devices` ADD UNIQUE KEY `uq_org_dev_scope` (device_id,branch_id,tenant_id);

ALTER TABLE `mst_customers` ADD UNIQUE KEY `uq_mst_customer_branch_client` (branch_id,client_record_id);

ALTER TABLE `mst_suppliers` ADD UNIQUE KEY `uq_mst_supplier_tenant_client` (tenant_id,client_record_id);

ALTER TABLE `fin_expenses` ADD UNIQUE KEY `uq_fin_exp_branch_client` (branch_id,client_record_id);

-- Approved source: modification/02_offline_sync_foundation.sql
CREATE TABLE IF NOT EXISTS ops_sync_operations (
  operation_row_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  branch_id        BIGINT UNSIGNED NOT NULL,
  device_id        BIGINT UNSIGNED NOT NULL,
  user_id          BIGINT UNSIGNED NOT NULL,
  operation_id     CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  local_sequence   BIGINT UNSIGNED NOT NULL,
  request_sha256   BINARY(32) NOT NULL,
  entity_type      VARCHAR(40) NOT NULL,
  entity_key       VARCHAR(128) NULL,
  operation_kind   ENUM('create','update','delete','post','reverse') NOT NULL,
  process_status   ENUM('applied','conflict','rejected') NOT NULL,
  result_code      VARCHAR(40) NOT NULL,
  result_entity_key VARCHAR(128) NULL,
  last_change_seq  BIGINT UNSIGNED NULL,
  processed_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (operation_row_id),
  UNIQUE KEY uq_ops_sync_op_branch_id (branch_id,operation_id),
  UNIQUE KEY uq_ops_sync_op_device_seq (device_id,local_sequence),
  KEY ix_ops_sync_op_scope_time (tenant_id,branch_id,processed_at),
  KEY ix_ops_sync_op_device (device_id,branch_id,tenant_id),
  KEY ix_ops_sync_op_actor (user_id,tenant_id),
  CONSTRAINT fk_ops_sync_op_branch
    FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_ops_sync_op_device
    FOREIGN KEY (device_id,branch_id,tenant_id)
    REFERENCES org_devices (device_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_ops_sync_op_user
    FOREIGN KEY (user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Approved source: modification/02_offline_sync_foundation.sql
CREATE TABLE IF NOT EXISTS ops_sync_changes (
  tenant_id          BIGINT UNSIGNED NOT NULL,
  branch_id          BIGINT UNSIGNED NOT NULL,
  change_seq         BIGINT UNSIGNED NOT NULL,
  entity_type        VARCHAR(40) NOT NULL,
  entity_key         VARCHAR(128) NOT NULL,
  record_version     BIGINT UNSIGNED NULL,
  change_kind        ENUM('upsert','tombstone') NOT NULL,
  origin_operation_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
  changed_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (branch_id,change_seq),
  KEY ix_ops_sync_change_scope (tenant_id,branch_id,change_seq),
  KEY ix_ops_sync_change_origin (branch_id,origin_operation_id),
  CONSTRAINT fk_ops_sync_change_branch
    FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE `org_devices` ADD COLUMN `device_public_key_spki` VARBINARY(512) NULL;

ALTER TABLE `org_devices` ADD COLUMN `device_key_algorithm` VARCHAR(24) NULL;

ALTER TABLE `org_devices` ADD COLUMN `device_key_registered_at` DATETIME NULL;

-- Approved source: modification/03_auth_security_foundation.sql
CREATE TABLE IF NOT EXISTS org_auth_sessions (
  session_id          CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  branch_id           BIGINT UNSIGNED NOT NULL,
  user_id             BIGINT UNSIGNED NOT NULL,
  device_id           BIGINT UNSIGNED NOT NULL,
  current_refresh_hash BINARY(32) NOT NULL,
  created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  refresh_expires_at  DATETIME NOT NULL,
  session_expires_at  DATETIME NOT NULL,
  last_rotated_at     DATETIME NULL,
  revoked_at          DATETIME NULL,
  PRIMARY KEY (session_id),
  UNIQUE KEY uq_org_auth_refresh_hash (current_refresh_hash),
  KEY ix_org_auth_device_scope (device_id,branch_id,tenant_id),
  KEY ix_org_auth_user_scope (user_id,tenant_id),
  KEY ix_org_auth_expiry (session_expires_at),
  KEY ix_org_auth_refresh_expiry (refresh_expires_at),
  KEY ix_org_auth_created (created_at),
  CONSTRAINT fk_org_auth_branch FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_auth_device FOREIGN KEY (device_id,branch_id,tenant_id)
    REFERENCES org_devices (device_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_auth_user FOREIGN KEY (user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT chk_org_auth_max30 CHECK (session_expires_at <= created_at + INTERVAL 30 DAY),
  CONSTRAINT chk_org_auth_refresh_bound CHECK (refresh_expires_at <= session_expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE org_devices ADD COLUMN activation_claimed_at DATETIME NULL;

ALTER TABLE org_devices ADD COLUMN installation_instance_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

ALTER TABLE org_devices ADD COLUMN activation_request_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL;

-- Approved source: modification/04_device_activation_and_sqlite_key.sql
CREATE TABLE IF NOT EXISTS org_device_sqlite_keys (
  device_id             BIGINT UNSIGNED NOT NULL,
  tenant_id             BIGINT UNSIGNED NOT NULL,
  branch_id             BIGINT UNSIGNED NOT NULL,
  wrapped_key           VARBINARY(128) NOT NULL,
  key_fingerprint       BINARY(32) NOT NULL,
  wrap_version          SMALLINT UNSIGNED NOT NULL DEFAULT 1,
  created_at            DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (device_id),
  KEY ix_org_dsk_scope (tenant_id,branch_id),
  CONSTRAINT fk_org_dsk_device_scope
    FOREIGN KEY (device_id,branch_id,tenant_id)
    REFERENCES org_devices (device_id,branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
