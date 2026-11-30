/**
 * 08A / 08A.4B — biligN Business final UX activation isolation.
 *
 * ``NEXT_PUBLIC_BILIGN_BUSINESS_FINAL_UX_ENABLED`` enables the simplified
 * Business interface on Standalone when the backend reports readiness.
 * Defaults False — production ignores unset / invalid values (fail closed).
 *
 * ``?finalUx=1`` may unlock UI chrome only in authorized local environments
 * (development or NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE). It never enables backend
 * operations by itself — those require BILIGN_LOCAL_FIXTURE_OVERRIDE on the API
 * and NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE for the client allowFixture body.
 */

/** Exact Vercel / Next public env name for final Business UX. */
export const BILIGN_BUSINESS_FINAL_UX_ENV = 'NEXT_PUBLIC_BILIGN_BUSINESS_FINAL_UX_ENABLED';

function parsePublicActivationBool(raw: string | undefined | null): boolean {
  if (raw == null) return false;
  const normalized = raw.trim().toLowerCase();
  if (normalized === '' || normalized === 'false' || normalized === '0') return false;
  if (normalized === 'true' || normalized === '1') return true;
  // Invalid configuration fails closed (never treat as enabled).
  return false;
}

export const BILIGN_BUSINESS_FINAL_UX_ENABLED = parsePublicActivationBool(
  process.env.NEXT_PUBLIC_BILIGN_BUSINESS_FINAL_UX_ENABLED
);

/** Primary navigation for the simplified Business workspace. */
export const BUSINESS_FINAL_NAV = [
  'Yansılarım',
  'Yansı Oluştur',
  'Marka Profilim',
  'Ayarlar',
] as const;

export type BusinessFinalNavTab = (typeof BUSINESS_FINAL_NAV)[number];

/** True only in authorized local / fixture environments — never production. */
export function localFinalUxQueryAllowed(): boolean {
  if (process.env.NODE_ENV === 'development') return true;
  const fixture = process.env.NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE;
  return fixture === 'true' || fixture === '1';
}

export function businessFinalUxActive(allowFixture = false): boolean {
  return BILIGN_BUSINESS_FINAL_UX_ENABLED || allowFixture;
}

/**
 * Resolve final UX from backend readiness + authoritative tenant eligibility.
 *
 * ``NEXT_PUBLIC_BILIGN_BUSINESS_FINAL_UX_ENABLED`` alone must not open the UI —
 * the server-owned `businessFinalUxEligible` / tenant allowlist is required.
 * Production builds ignore `?finalUx=1` unless the public local-fixture env is set.
 */
export function resolveBusinessFinalUx(
  searchFinalUx: string | null | undefined,
  backendReady = true,
  tenantEligible = false
): boolean {
  if (backendReady === false) return false;
  // Server enrollment is authoritative for both controlled and public-flag paths.
  if (tenantEligible) return true;
  // Global public env flag alone must not grant access without tenant eligibility.
  void BILIGN_BUSINESS_FINAL_UX_ENABLED;
  if (searchFinalUx === '1' && localFinalUxQueryAllowed()) return true;
  return false;
}

/** Map legacy manager tabs → simplified final nav when active. */
export function resolveBusinessFinalTab(
  requested: string,
  allowFixture = false
): string {
  if (!businessFinalUxActive(allowFixture)) return requested;
  return coerceBusinessNavTab(requested, true);
}

const LEGACY_BUSINESS_NAV = [
  'Genel Bakış',
  'Bilgi Havuzu',
  'İçerik Kütüphanesi',
  'Yansı Oluştur',
  'Yansılarım',
  'Ayarlar',
] as const;

/**
 * Keep the selected workspace tab valid when final UX / eligibility flips asynchronously.
 * Reuses the same nav sets as SainaBusinessManager — does not invent new destinations.
 */
export function coerceBusinessNavTab(requested: string, finalUxActive: boolean): string {
  if (finalUxActive) {
    if ((BUSINESS_FINAL_NAV as readonly string[]).includes(requested)) return requested;
    if (requested === 'Genel Bakış' || requested === 'Yansılarım') return 'Yansılarım';
    if (requested === 'Bilgi Havuzu' || requested === 'İçerik Kütüphanesi') return 'Yansı Oluştur';
    if (requested === 'Ayarlar' || requested === 'Marka Profilim') return requested === 'Marka Profilim' ? 'Marka Profilim' : 'Ayarlar';
    return 'Yansılarım';
  }
  if ((LEGACY_BUSINESS_NAV as readonly string[]).includes(requested)) return requested;
  if (requested === 'Marka Profilim') return 'Ayarlar';
  return 'Genel Bakış';
}
