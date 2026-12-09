-- PRD ONLY: existing hosted PRD database dnatechy_kallah_prd.
-- Additive migration; retains existing records and pending commands.
-- Polymorphic entity references are resolved through syn_replica_identity by the API.
-- Do not import this migration into DEV, TST or the legacy Publish database.
USE `dnatechy_kallah_prd`;

CREATE TABLE IF NOT EXISTS `mst_regional_names` (
  `tenant_id` BIGINT NOT NULL,
  `branch_id` BIGINT NOT NULL,
  `record_uid` VARCHAR(128) NOT NULL,
  `entity_type` VARCHAR(32) NOT NULL,
  `entity_uid` VARCHAR(128) NOT NULL,
  `entity_host_key` VARCHAR(128) NOT NULL,
  `name_field` VARCHAR(32) NOT NULL DEFAULT 'name',
  `name` VARCHAR(180) NOT NULL,
  `regional_name` VARCHAR(180) NOT NULL,
  `regional_language` VARCHAR(35) NOT NULL,
  `source_name_hash` CHAR(64) NOT NULL,
  `translation_origin` VARCHAR(16) NOT NULL DEFAULT 'MANUAL',
  `actor_uid` VARCHAR(128) NOT NULL,
  `record_version` BIGINT NOT NULL DEFAULT 1,
  `modified_at_ms` BIGINT NOT NULL,
  `deleted_at_ms` BIGINT DEFAULT NULL,
  PRIMARY KEY (`tenant_id`,`branch_id`,`record_uid`),
  UNIQUE KEY `uq_regional_entity_uid`
    (`tenant_id`,`branch_id`,`entity_type`,`entity_uid`,`name_field`,`regional_language`),
  UNIQUE KEY `uq_regional_entity_host`
    (`tenant_id`,`branch_id`,`entity_type`,`entity_host_key`,`name_field`,`regional_language`),
  KEY `idx_regional_changes` (`tenant_id`,`branch_id`,`modified_at_ms`),
  CHECK (CHAR_LENGTH(`record_uid`) BETWEEN 1 AND 128),
  CHECK (CHAR_LENGTH(`name`) BETWEEN 1 AND 180),
  CHECK (CHAR_LENGTH(`regional_name`) BETWEEN 1 AND 180),
  CHECK (`record_version` > 0),
  CHECK (`translation_origin` IN ('MANUAL','AUTO'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;
