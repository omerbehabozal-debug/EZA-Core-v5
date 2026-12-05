/**
 * 08A.8B.5 B3.1 — persistence-disabled classification on the real API client.
 * Only the canonical machine-readable code may set disabled:true.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getToken = vi.fn(() => 'test-token');

vi.mock('@/lib/eza/authTokenStore', () => ({
  getAuthToken: () => getToken(),
}));

vi.mock('@/lib/apiUrl', () => ({
  buildApiUrl: (path: string) => `http://api.test${path}`,
}));

import {
  answerPersonalContinuation,
  resumePersonalContinuation,
} from '@/lib/eza/mirror/journey/personalContinuationApi';

const DISABLED = 'personal_continuation_persistence_disabled';
const AUTH_DENIAL = 'corporate_principal_denied_personal_continuation';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('08A.8B.5 B3.1 persistence-disabled classification', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    getToken.mockReturnValue('test-token');
  });

  it('explicit persistence-disabled response activates disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(403, { detail: { code: DISABLED } }))
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed).toEqual({ ok: false, disabled: true, code: DISABLED });

    const answered = await answerPersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
      question: 'q',
      clientUserMessageId: 'u1',
      clientAssistantMessageId: 'a1',
    });
    expect(answered).toEqual({ ok: false, disabled: true, code: DISABLED });
  });

  it('HTTP 403 authorization denial is not persistence-disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(403, { detail: { code: AUTH_DENIAL } }))
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed.ok).toBe(false);
    expect(resumed.disabled).toBe(false);
    if (!resumed.ok && !resumed.disabled) {
      expect(resumed.code).toBe(AUTH_DENIAL);
    }

    const answered = await answerPersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
      question: 'q',
      clientUserMessageId: 'u1',
      clientAssistantMessageId: 'a1',
    });
    expect(answered).toMatchObject({ ok: false });
    expect('disabled' in answered && answered.disabled).toBeFalsy();
  });

  it('HTTP 403 unknown error code is not persistence-disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(
          jsonResponse(403, { detail: { code: 'some_unknown_forbidden' } })
        )
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed.disabled).toBe(false);
    expect(resumed.ok).toBe(false);
  });

  it('HTTP 401 authentication failure is not persistence-disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(401, { detail: { code: 'inactive_account' } }))
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed).toMatchObject({
      ok: false,
      disabled: false,
      code: 'inactive_account',
    });
  });

  it('network failure is not persistence-disabled', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed).toMatchObject({
      ok: false,
      disabled: false,
      code: 'network_error',
    });
  });

  it('malformed 403 body is not persistence-disabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response('not-json', {
          status: 403,
          headers: { 'Content-Type': 'text/plain' },
        })
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed.ok).toBe(false);
    expect(resumed.disabled).toBe(false);
  });

  it('history GET 403 authorization denial is not persistence-disabled', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse(200, {
          thread: { id: 'conv-1' },
          binding: { contractHash: 'abc' },
        })
      )
      .mockResolvedValueOnce(
        jsonResponse(403, { detail: { code: AUTH_DENIAL } })
      );
    vi.stubGlobal('fetch', fetchMock);
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed.ok).toBe(false);
    expect(resumed.disabled).toBe(false);
    if (!resumed.ok && !resumed.disabled) {
      expect(resumed.code).toBe(AUTH_DENIAL);
    }
  });
});
