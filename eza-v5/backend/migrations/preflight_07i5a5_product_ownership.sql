-- 07I.5A.5 — READ-ONLY preflight for product ownership foundation.
-- DO NOT run against production from agent automation.
-- DO NOT auto-classify, delete, merge, or rewrite tenants.

-- 1) Existing tenants (all remain unclassified after additive column add)
SELECT COUNT(*) AS total_profiles,
       COUNT(*) FILTER (WHERE product_kind IS NULL) AS unclassified,
       COUNT(*) FILTER (WHERE product_kind = 'business') AS business_kind,
       COUNT(*) FILTER (WHERE product_kind = 'corporate') AS corporate_kind
FROM business_profiles;

-- 2) Dual Mode workflow present without product classification (expected legacy)
SELECT id, slug, workflow_mode, workflow_revision, product_kind, product_revision
FROM business_profiles
WHERE workflow_mode IS NOT NULL AND product_kind IS NULL
LIMIT 100;

-- 3) Owner identity realm distribution (informational; no auto-link)
SELECT u.identity_realm, COUNT(*) AS owners
FROM business_profiles b
JOIN production_users u ON u.id = b.owner_id
GROUP BY u.identity_realm;

-- 4) Invalid product pairs that would violate new CHECKs after backfill attempts
-- (should be empty before/after additive NULL columns)
SELECT id, product_kind, product_revision
FROM business_profiles
WHERE (product_kind IS NULL) <> (product_revision IS NULL)
   OR (product_kind IS NOT NULL AND product_kind NOT IN ('business', 'corporate'))
   OR (product_revision IS NOT NULL AND product_revision < 1);
