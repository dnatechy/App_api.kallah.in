-- REVIEW ONLY. Disable scoped pilot FIRST. Separate operator/SQL approval needed.
-- Restore this license's original plan only; retain audit, records, dates/keys.
-- Recheck captured pre/post change evidence; STOP if someone renewed/edited it.
SET time_zone = '+00:00';
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
START TRANSACTION;
SELECT license_id,tenant_id,branch_id,plan_id,status,valid_from,valid_until
FROM org_licenses WHERE license_id=2008 AND tenant_id=930105 AND branch_id=2013 FOR UPDATE;
-- BEGIN GUARDED UPDATE
UPDATE org_licenses AS l SET plan_id=3
WHERE l.license_id=2008 AND l.tenant_id=930105 AND l.branch_id=2013
  AND l.plan_id=4 AND l.valid_until='2027-11-05 17:48:29'
  AND (SELECT COUNT(*) FROM org_devices x WHERE x.license_id=l.license_id)=1
  AND EXISTS (
    SELECT 1 FROM org_devices d
    JOIN org_tenants t ON t.tenant_id=d.tenant_id AND t.branch_id=d.branch_id
    JOIN org_plans original_plan ON original_plan.plan_id=3
    JOIN org_plans pilot_plan ON pilot_plan.plan_id=l.plan_id
    WHERE d.device_id=2005 AND d.license_id=l.license_id
      AND d.tenant_id=l.tenant_id AND d.branch_id=l.branch_id
      AND d.installation_instance_id='aeb003b9-a553-4c97-8dce-ecdc7a82dfa4'
      AND t.branch_code='WR' AND original_plan.plan_code='gold'
      AND original_plan.status='active' AND pilot_plan.plan_code='diamond'
  );
-- END GUARDED UPDATE
SELECT ROW_COUNT() AS restored_license_rows_must_equal_1;
SELECT license_id,tenant_id,branch_id,plan_id,status,valid_from,valid_until
FROM org_licenses WHERE license_id=2008 AND tenant_id=930105 AND branch_id=2013;
ROLLBACK; -- Review default. COMMIT only with approval + reviewed change evidence.
