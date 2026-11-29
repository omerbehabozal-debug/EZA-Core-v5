-- 07I.5A.4-D — READ-ONLY preflight for registration / identity integrity.
-- DO NOT run against production from agent automation.
-- DO NOT DELETE / MERGE / DEDUPLICATE automatically.
-- Review rows manually before applying additive uniqueness migrations.

-- 1) Duplicate OrganizationUser pairs (blocks uq_production_org_user_pair)
SELECT org_id, user_id, COUNT(*) AS row_count
FROM production_organization_users
GROUP BY org_id, user_id
HAVING COUNT(*) > 1
ORDER BY row_count DESC;

-- 2) Duplicate open brand applications (blocks uq_business_brand_app_open)
SELECT applicant_user_id, brand_name_normalized, COUNT(*) AS row_count
FROM business_brand_applications
WHERE status IN ('received', 'under_review')
GROUP BY applicant_user_id, brand_name_normalized
HAVING COUNT(*) > 1
ORDER BY row_count DESC;

-- 3) Duplicate emails (existing global uniqueness expectation)
SELECT lower(email) AS email_norm, COUNT(*) AS row_count
FROM production_users
GROUP BY lower(email)
HAVING COUNT(*) > 1
ORDER BY row_count DESC;

-- 4) Invalid identity_realm values
SELECT id, email, identity_realm
FROM production_users
WHERE identity_realm IS NULL
   OR identity_realm NOT IN ('platform', 'corporate');

-- 5) Auth sessions with missing / inactive principals or bad realm
SELECT s.id AS session_id, s.user_id, s.identity_realm, s.expires_at, s.revoked_at,
       u.is_active, u.identity_realm AS user_realm
FROM auth_sessions s
LEFT JOIN production_users u ON u.id = s.user_id
WHERE u.id IS NULL
   OR s.identity_realm NOT IN ('platform', 'corporate')
   OR (u.identity_realm IS DISTINCT FROM s.identity_realm);

-- 6) Orphan OrganizationUser rows
SELECT ou.id, ou.org_id, ou.user_id
FROM production_organization_users ou
LEFT JOIN production_organizations o ON o.id = ou.org_id
LEFT JOIN production_users u ON u.id = ou.user_id
WHERE o.id IS NULL OR u.id IS NULL;
