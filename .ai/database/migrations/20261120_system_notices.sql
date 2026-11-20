-- KALLAH POS hourly SYSTEM SYNC only. No promotions, announcements,
-- order notifications or business data. One optional app-update registry.
--
-- ADDITIVE / MANUAL MIGRATION. DO NOT auto-execute from Python or Passenger.
-- Back up the MariaDB database first, inspect for pre-existing table conflicts,
-- apply once, and validate table structure before allowing update notices.
-- A missing table is reported by API as app_updates_configured=false.
--
-- Version comparisons occur in the authenticated API, not through SQL strings.
-- Example after deployment (operator reviewed):
-- INSERT INTO org_system_notices
-- (notice_key,notice_type,title,message,platform,target_version,dismiss_policy)
-- VALUES
-- ('pos-1.0.2','APP_UPDATE','KALLAH POS update','Version 1.0.2 is available.',
--  'all','1.0.2','repeat');
-- Never insert advertising or order workflow data here.

CREATE TABLE org_system_notices (
    notice_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    notice_key VARCHAR(100) NOT NULL,
    notice_type VARCHAR(24) NOT NULL DEFAULT 'APP_UPDATE',
    title VARCHAR(120) NOT NULL,
    message VARCHAR(400) NOT NULL,
    platform VARCHAR(12) NOT NULL DEFAULT 'all',
    target_version VARCHAR(32) NOT NULL,
    dismiss_policy VARCHAR(12) NOT NULL DEFAULT 'repeat',
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    starts_at DATETIME NULL,
    ends_at DATETIME NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (notice_id),
    UNIQUE KEY uq_system_notice_key (notice_key),
    KEY idx_system_notice_active (is_active,platform,notice_type),
    CONSTRAINT chk_system_notice_type CHECK (notice_type='APP_UPDATE'),
    CONSTRAINT chk_system_notice_platform CHECK (platform IN ('all','android','windows')),
    CONSTRAINT chk_system_notice_policy CHECK (dismiss_policy IN ('once','repeat')),
    CONSTRAINT chk_system_notice_active CHECK (is_active IN (0,1))
) ENGINE=InnoDB
  DEFAULT CHARSET=utf8mb4
  COLLATE=utf8mb4_bin;
