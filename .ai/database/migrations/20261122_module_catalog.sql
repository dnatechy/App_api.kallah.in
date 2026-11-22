-- KALLAH POS module catalogue and tenant display-name System Sync contract.
-- Apply only after a verified database backup and before deploying the matching API.
-- This file is a reviewed migration artifact; application startup never executes it.

CREATE TABLE org_modules (
    module_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
    module_code VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    module_key VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    module_title VARCHAR(120) NOT NULL,
    feature_group VARCHAR(120) NOT NULL,
    group_key VARCHAR(48) NOT NULL,
    icon_key VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    display_order SMALLINT UNSIGNED NOT NULL DEFAULT 999,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (module_id),
    UNIQUE KEY uq_org_modules_code (module_code),
    UNIQUE KEY uq_org_modules_key (module_key),
    UNIQUE KEY uq_org_modules_group (feature_group),
    KEY idx_org_modules_menu (status, display_order, module_key),
    CONSTRAINT chk_org_modules_status CHECK (status IN ('active','disabled'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE org_features
    ADD COLUMN module_id INT UNSIGNED NULL AFTER feature_group,
    ADD KEY idx_org_features_module (module_id, feature_id),
    ADD CONSTRAINT fk_org_features_module
        FOREIGN KEY (module_id) REFERENCES org_modules (module_id);

-- Stable mappings from the existing POS module JSON identities and current API
-- feature groups. These are master metadata rows, not branch entitlements.
INSERT INTO org_modules
    (module_code,module_key,module_title,feature_group,group_key,icon_key,display_order,status)
VALUES
    ('admin','administration','Administration','Admin','BUSINESS MANAGEMENT','admin_panel_settings',14,'active'),
    ('assets','assets','Assets & Maintenance','Asset & Maintenance','BUSINESS MANAGEMENT','handyman',13,'active'),
    ('branches','branches','Branches','Branch Management','BUSINESS MANAGEMENT','storefront',12,'active'),
    ('cash','cash','Cash Handling','Cash Handling','DAILY OPERATIONS','account_balance_wallet',7,'active'),
    ('customer','customers','Customers','Customer','PEOPLE & PARTNERS','groups',9,'active'),
    ('dashboard','dashboard','Dashboard','Dashboard','YOUR SHOP','space_dashboard',1,'active'),
    ('employee','employees','Employees','Employee Management','PEOPLE & PARTNERS','badge',11,'active'),
    ('expense','expenses','Expenses','Expense','DAILY OPERATIONS','receipt_long',8,'active'),
    ('inventory','inventory','Inventory & Stock','Inventory & Stock','YOUR SHOP','inventory',2,'active'),
    ('orders','orders','Orders & Tables','Orders Management','YOUR SHOP','restaurant',4,'active'),
    ('purchase','purchase','Purchase','Purchase','DAILY OPERATIONS','shopping_bag',5,'active'),
    ('reports','reports','Reports & Analytics','Reports & Analytics','BUSINESS MANAGEMENT','bar_chart',15,'active'),
    ('returns','returns','Returns & Refunds','Returns & Refunds','DAILY OPERATIONS','assignment_return',6,'active'),
    ('supplier','suppliers','Suppliers','Supplier','PEOPLE & PARTNERS','local_shipping',10,'active'),
    ('sales','sales','Sales & Billing','Sales & Billing','YOUR SHOP','point_of_sale',3,'active');

-- Preserve every additional feature group (including Credit) without silently
-- dropping it. Simple new identifiers stay readable; compound names receive
-- a deterministic SHA-256 suffix, matching feature_policy.module_from_group.
INSERT IGNORE INTO org_modules
    (module_code,module_key,module_title,feature_group,group_key,icon_key,display_order,status)
SELECT
    CASE
      WHEN g.feature_group REGEXP '^[A-Za-z][A-Za-z0-9_]*$'
       AND LOWER(g.feature_group) NOT IN
          ('dashboard','sales','purchase','supplier','customer','inventory','cash',
           'assets','admin','expense','returns','employee','orders','branches','reports',
           'administration','suppliers','customers','expenses','employees')
      THEN LOWER(g.feature_group)
      ELSE CONCAT(
          LEFT(COALESCE(NULLIF(TRIM(BOTH '_' FROM REGEXP_REPLACE(
              LOWER(g.feature_group), '[^a-z0-9]+', '_')), ''), 'group'), 53),
          '_', LEFT(SHA2(g.feature_group, 256), 10))
    END AS module_code,
    CASE
      WHEN g.feature_group REGEXP '^[A-Za-z][A-Za-z0-9_]*$'
       AND LOWER(g.feature_group) NOT IN
          ('dashboard','sales','purchase','supplier','customer','inventory','cash',
           'assets','admin','expense','returns','employee','orders','branches','reports',
           'administration','suppliers','customers','expenses','employees')
      THEN LOWER(g.feature_group)
      ELSE CONCAT(
          LEFT(COALESCE(NULLIF(TRIM(BOTH '_' FROM REGEXP_REPLACE(
              LOWER(g.feature_group), '[^a-z0-9]+', '_')), ''), 'group'), 53),
          '_', LEFT(SHA2(g.feature_group, 256), 10))
    END AS module_key,
    CASE WHEN g.feature_group='Credit' THEN 'Credit & Dues'
         ELSE g.feature_group END,
    g.feature_group,
    'BUSINESS MANAGEMENT',
    CASE WHEN g.feature_group='Credit' THEN 'account_balance_wallet'
         ELSE 'widgets' END,
    999,
    'active'
FROM (
    SELECT DISTINCT COALESCE(NULLIF(TRIM(feature_group),''),'Uncategorized') AS feature_group
    FROM org_features
) AS g
LEFT JOIN org_modules existing ON existing.feature_group=g.feature_group
WHERE existing.module_id IS NULL;

-- Backfill every existing feature to exactly one Hosting-owned module.
UPDATE org_features f
JOIN org_modules m
  ON m.feature_group=COALESCE(NULLIF(TRIM(f.feature_group),''),'Uncategorized')
SET f.module_id=m.module_id;

-- Module codes are now data-driven; allow stable future module identifiers.
ALTER TABLE org_branch_module_overrides
    DROP CONSTRAINT chk_bmo_module_code,
    MODIFY COLUMN module_code VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;

-- Existing org_tenants.tenant_name is already the authoritative tenant name.
-- System Sync reads it by authenticated tenant_id + branch_id; no extra tenant
-- columns or credentials are copied to POS.
