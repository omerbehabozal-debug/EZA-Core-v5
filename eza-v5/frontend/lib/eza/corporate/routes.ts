/**
 * 07I.5A.4-B — Frontend route architecture for independent products.
 *
 * Do not expose these as public navigable routes while activation flags are off.
 * Corporate credentials must never use `eza_token` / authTokenStore.
 */

export const BUSINESS_ONBOARDING_ROUTES = {
  createBrand: '/standalone/business/create',
  brandSelect: '/standalone/business/brands',
  workspace: '/standalone/business/workspace',
} as const;

export const CORPORATE_ROUTES = {
  register: '/corporate/register',
  login: '/corporate/login',
  application: '/corporate/application',
  workspace: '/corporate/workspace',
} as const;

export const ONBOARDING_ACTIVATION = {
  businessPublicOnboarding: false,
  corporatePublicAuth: false,
} as const;

/** Reusable UI inventory pointers (not imports — avoid activating UI). */
export const REUSABLE_UI_SOURCES = {
  authContext: 'context/AuthContext.tsx',
  authTokenStore: 'lib/eza/authTokenStore.ts', // platform only — never Corporate
  businessManager: 'components/saina/SainaBusinessManager.tsx',
  businessGate: 'components/saina/SainaBusinessGate.tsx',
  businessApi: 'lib/eza/businessYansi.ts',
  applicationForms: 'SainaBusinessManager / Business application surfaces',
} as const;
