-- ADDITIVE ONLY. Hosting operator review/backup and explicit execution required.
-- Apply BEFORE enabling device replacement. Existing device reads/activation
-- support the pre-migration schema through the API compatibility projection.
-- No data, grants, keys, sessions or existing device bindings are changed.
-- First verify SHOW COLUMNS FROM org_devices LIKE 'replaces_device_id';
-- If present, verify BIGINT UNSIGNED NULL and the index; do not apply twice.
ALTER TABLE org_devices
  ADD COLUMN replaces_device_id BIGINT UNSIGNED NULL DEFAULT NULL,
  ADD INDEX ix_org_devices_replacement (replaces_device_id, status);
