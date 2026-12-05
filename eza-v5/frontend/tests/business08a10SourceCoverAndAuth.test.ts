/**
 * 08A.10 — source vs cover separation + BiligN token for personal continuation.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('08A.10 Business source/cover + public auth wiring', () => {
  it('does not auto-promote composer attachments into coverAssetId during propose', () => {
    const src = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/BusinessYansiConversationCreate.tsx'),
      'utf8',
    );
    expect(src).not.toMatch(/if \(!coverAssetId\) coverAssetId = saved\.id/);
    expect(src).not.toMatch(/firstImage\) coverAssetId = resolveMediaAssetId/);
    expect(src).toContain('attachments remain generation sources only');
  });

  it('personal continuation reads BiligN authTokenStore, not legacy cookie getToken', () => {
    const src = readFileSync(
      resolve(process.cwd(), 'lib/eza/mirror/journey/personalContinuationApi.ts'),
      'utf8',
    );
    expect(src).toContain("from '@/lib/eza/authTokenStore'");
    expect(src).toContain('getAuthToken()');
    expect(src).not.toMatch(/from '@\/lib\/auth'/);
    expect(src).not.toMatch(/^\s*import\s*\{[^}]*\bgetToken\b/m);
  });
});
