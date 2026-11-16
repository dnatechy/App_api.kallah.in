-- TEST ONLY: canonical Dev_v01 4850dbf Phase3 staff tables. Newly owned empty schema only.
CREATE TABLE IF NOT EXISTS org_staff_profiles (
  user_id          BIGINT UNSIGNED NOT NULL,
  tenant_id        BIGINT UNSIGNED NOT NULL,
  display_name     VARCHAR(140) NOT NULL,
  phone_e164       VARCHAR(20) NULL,
  joined_on        DATE NULL,
  employment_type  ENUM('full_time','part_time','contract','temporary') NOT NULL DEFAULT 'full_time',
  employment_status ENUM('active','on_leave','inactive') NOT NULL DEFAULT 'active',
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_org_staff_profile_scope (user_id,tenant_id),
  KEY ix_org_staff_tenant_status (tenant_id,employment_status),
  CONSTRAINT fk_org_staff_user FOREIGN KEY (user_id,tenant_id)
    REFERENCES org_users (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 06. Employee time-clock and attendance by BRANCH + USER.
-- Clock in/out may cross midnight; no shift overlap allowed (API lock).
-- Membership access window in org_user_branches must be checked for the
-- actual clock-in event; attendance is kept as history after transfer.
CREATE TABLE IF NOT EXISTS org_staff_attendance (
  attendance_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  tenant_id           BIGINT UNSIGNED NOT NULL,
  branch_id           BIGINT UNSIGNED NOT NULL,
  user_id             BIGINT UNSIGNED NOT NULL,
  shift_date          DATE NOT NULL,
  clock_in_at         DATETIME NOT NULL,
  clock_out_at        DATETIME NULL,
  attendance_status   ENUM('open','closed','void') NOT NULL DEFAULT 'open',
  attendance_note     VARCHAR(255) NULL,
  created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (attendance_id),
  KEY ix_org_att_staff_date (tenant_id,user_id,shift_date),
  KEY ix_org_att_branch_date (tenant_id,branch_id,shift_date),
  CONSTRAINT fk_org_att_branch FOREIGN KEY (branch_id,tenant_id)
    REFERENCES org_tenants (branch_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT fk_org_att_staff FOREIGN KEY (user_id,tenant_id)
    REFERENCES org_staff_profiles (user_id,tenant_id)
    ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT chk_org_att_time CHECK (clock_out_at IS NULL OR clock_out_at > clock_in_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
