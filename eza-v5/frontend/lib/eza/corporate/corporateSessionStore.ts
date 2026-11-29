/**
 * Corporate session transport stub (07I.5A.4-B).
 *
 * Prefer HttpOnly Secure cookie (`eza_corporate_session`) set by the API.
 * This module must NOT read or write `eza_token` / authTokenStore.
 *
 * Public Corporate auth remains disabled — helpers are inert until activation.
 */

export const CORPORATE_SESSION_COOKIE = 'eza_corporate_session';

const API_PREFIX = '/api/corporate-onboarding';

export function corporateApiPrefix(): string {
  return API_PREFIX;
}

/** Cookie-backed credentials are sent via `credentials: 'include'`. */
export function corporateFetchDefaults(): RequestInit {
  return {
    credentials: 'include',
    headers: {
      Accept: 'application/json',
      'Content-Type': 'application/json',
    },
  };
}

/**
 * Explicitly forbidden: never bridge Corporate auth into platform token storage.
 */
export function assertNotUsingEzaToken(): void {
  if (typeof window === 'undefined') return;
  // Documentation guard for future implementers — do not copy eza_token here.
}
