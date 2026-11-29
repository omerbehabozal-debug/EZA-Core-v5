/**
 * 08A / 08A.1 — biligN Business final UX activation isolation.
 * Defaults False — production Business manager stays unchanged until flipped.
 *
 * `?finalUx=1` may unlock UI chrome only in authorized local environments
 * (development or NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE). It never enables backend
 * operations by itself — those require BILIGN_LOCAL_FIXTURE_OVERRIDE on the API
 * and NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE for the client allowFixture body.
 */

export const BILIGN_BUSINESS_FINAL_UX_ENABLED = false;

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
 * Resolve final UX from product flag + optional local query fixture.
 * Production builds ignore `?finalUx=1` unless the public local-fixture env is set.
 */
export function resolveBusinessFinalUx(searchFinalUx: string | null | undefined): boolean {
  if (BILIGN_BUSINESS_FINAL_UX_ENABLED) return true;
  if (searchFinalUx === '1' && localFinalUxQueryAllowed()) return true;
  return false;
}

/** Map legacy manager tabs → simplified final nav when active. */
export function resolveBusinessFinalTab(
  requested: string,
  allowFixture = false
): string {
  if (!businessFinalUxActive(allowFixture)) return requested;
  if (requested === 'Genel Bakış' || requested === 'Yansılarım') return 'Yansılarım';
  if (requested === 'Bilgi Havuzu' || requested === 'İçerik Kütüphanesi') {
    // Knowledge/media remain optional from create — not primary nav.
    return 'Yansı Oluştur';
  }
  if (requested === 'Marka Profilim' || requested === 'Ayarlar') return requested;
  if ((BUSINESS_FINAL_NAV as readonly string[]).includes(requested)) return requested;
  return 'Yansılarım';
}
