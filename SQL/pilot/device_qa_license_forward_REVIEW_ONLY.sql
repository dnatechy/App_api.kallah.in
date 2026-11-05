-- REVIEW ONLY. Do not execute before separate operator/SQL approval and backup.
-- Exact approved dummy scope; only plan_id changes. No keys/dates/data updates.
-- Keep pilot disabled. Expect affected rows=1, otherwise ROLLBACK/STOP.
SET time_zone = '+00:00';
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
START TRANSACTION;
SELECT license_id,tenant_id,branch_id,plan_id,status,valid_from,valid_until
FROM org_licenses WHERE license_id=2008 AND tenant_id=930105 AND branch_id=2013 FOR UPDATE;
-- BEGIN GUARDED UPDATE
UPDATE org_licenses AS l SET plan_id=4
WHERE l.license_id=2008 AND l.tenant_id=930105 AND l.branch_id=2013
  AND l.plan_id=3 AND l.status='active'
  AND l.valid_until='2027-11-05 17:48:29' AND l.valid_until>UTC_TIMESTAMP()
  AND (l.valid_from IS NULL OR l.valid_from<=UTC_TIMESTAMP())
  AND (SELECT COUNT(*) FROM org_devices x WHERE x.license_id=l.license_id)=1
  AND EXISTS (
    SELECT 1 FROM org_devices d
    JOIN org_tenants t ON t.tenant_id=d.tenant_id AND t.branch_id=d.branch_id
    JOIN org_plans old_plan ON old_plan.plan_id=l.plan_id
    JOIN org_plans new_plan ON new_plan.plan_id=4
    WHERE d.device_id=2005 AND d.license_id=l.license_id
      AND d.tenant_id=l.tenant_id AND d.branch_id=l.branch_id
      AND d.platform='android' AND d.status='active' AND d.revoked_at IS NULL
      AND d.activation_claimed_at IS NOT NULL
      AND d.installation_instance_id='aeb003b9-a553-4c97-8dce-ecdc7a82dfa4'
      AND t.branch_code='WR' AND t.tenant_status='active' AND t.branch_status='active'
      AND old_plan.plan_code='gold' AND old_plan.status='active'
      AND new_plan.plan_code='diamond' AND new_plan.status='active'
      AND EXISTS (
        SELECT 1 FROM org_auth_sessions a
        JOIN org_users u ON u.user_id=a.user_id AND u.tenant_id=a.tenant_id
        JOIN org_user_branches ub ON ub.user_id=a.user_id
          AND ub.tenant_id=a.tenant_id AND ub.branch_id=a.branch_id
        WHERE a.device_id=d.device_id AND a.tenant_id=d.tenant_id AND a.branch_id=d.branch_id
          AND a.user_id=2037 AND a.revoked_at IS NULL
          AND a.session_expires_at>UTC_TIMESTAMP() AND a.refresh_expires_at>UTC_TIMESTAMP()
          AND u.status='active' AND ub.role_code='owner' AND ub.status='active'
          AND ub.access_from<=UTC_TIMESTAMP()
          AND (ub.access_until IS NULL OR ub.access_until>UTC_TIMESTAMP())
      )
  );
-- END GUARDED UPDATE
SELECT ROW_COUNT() AS changed_license_rows_must_equal_1;
SELECT license_id,tenant_id,branch_id,plan_id,status,valid_from,valid_until
FROM org_licenses WHERE license_id=2008 AND tenant_id=930105 AND branch_id=2013;
ROLLBACK; -- Review default. COMMIT only after separate approval and exact row=1.
