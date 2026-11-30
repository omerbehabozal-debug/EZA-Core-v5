/**
 * 08A.8C.2 — PDF prepare upload caller wires idempotencyKey.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

describe('08A.8C.2 PDF prepare idempotencyKey wiring', () => {
  it('ConversationCreate reuses preparePdfOpKeyRef and passes idempotencyKey', () => {
    const path = join(
      process.cwd(),
      'components/saina/business-studio/BusinessYansiConversationCreate.tsx'
    );
    const src = readFileSync(path, 'utf8');
    expect(src).toContain('preparePdfOpKeyRef');
    expect(src).toContain('preparePdfFileKeyRef');
    expect(src).toContain("newIdempotencyKey('prep')");
    expect(src).toContain('idempotencyKey: prepareKey');
    expect(src).toContain('prepareBusinessSourcesPdfUpload(businessId, {');
  });

  it('businessDirectApi appends idempotencyKey to FormData', () => {
    const path = join(process.cwd(), 'lib/eza/businessDirectApi.ts');
    const src = readFileSync(path, 'utf8');
    expect(src).toContain("body.append('idempotencyKey', op)");
    expect(src).toContain('idempotencyKey?: string | null');
  });
});
