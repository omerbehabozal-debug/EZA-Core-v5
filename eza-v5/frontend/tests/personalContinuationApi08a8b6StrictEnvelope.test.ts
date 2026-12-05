/**
 * 08A.8B.6 — strict persistence-disabled envelope across resume / history / answer.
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
  PERSONAL_CONTINUATION_PERSISTENCE_DISABLED as DISABLED,
  resumePersonalContinuation,
} from '@/lib/eza/mirror/journey/personalContinuationApi';

const AUTH_DENIAL = 'corporate_principal_denied_personal_continuation';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

async function assertDisabledOnAllPaths(body: unknown, status = 403) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(status, body)))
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

  const fetchMock = vi
    .fn()
    .mockImplementationOnce(() =>
      Promise.resolve(
        jsonResponse(200, {
          thread: { id: 'conv-1' },
          binding: { contractHash: 'abc' },
        })
      )
    )
    .mockImplementationOnce(() => Promise.resolve(jsonResponse(status, body)));
  vi.stubGlobal('fetch', fetchMock);
  const hist = await resumePersonalContinuation({
    slug: 'demo',
    publicationVersion: 1,
  });
  expect(hist).toEqual({ ok: false, disabled: true, code: DISABLED });
}

async function assertNotDisabledOnAllPaths(body: unknown, status = 403) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(status, body)))
  );
  const resumed = await resumePersonalContinuation({
    slug: 'demo',
    publicationVersion: 1,
  });
  expect(resumed.ok).toBe(false);
  expect(resumed.disabled).toBe(false);

  const answered = await answerPersonalContinuation({
    slug: 'demo',
    publicationVersion: 1,
    question: 'q',
    clientUserMessageId: 'u1',
    clientAssistantMessageId: 'a1',
  });
  expect(answered).toMatchObject({ ok: false });
  expect('disabled' in answered && answered.disabled).toBeFalsy();

  const fetchMock = vi
    .fn()
    .mockImplementationOnce(() =>
      Promise.resolve(
        jsonResponse(200, {
          thread: { id: 'conv-1' },
          binding: { contractHash: 'abc' },
        })
      )
    )
    .mockImplementationOnce(() => Promise.resolve(jsonResponse(status, body)));
  vi.stubGlobal('fetch', fetchMock);
  const hist = await resumePersonalContinuation({
    slug: 'demo',
    publicationVersion: 1,
  });
  expect(hist.ok).toBe(false);
  expect(hist.disabled).toBe(false);
}

describe('08A.8B.6 strict persistence-disabled envelope', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    getToken.mockReturnValue('test-token');
  });

  it('accepts exact canonical nested detail.code on resume/history/answer', async () => {
    await assertDisabledOnAllPaths({ detail: { code: DISABLED } });
  });

  // --- three independently reported malformed envelopes ---

  it('rejects top-level code only', async () => {
    await assertNotDisabledOnAllPaths({ code: DISABLED });
  });

  it('rejects string detail containing the disabled code', async () => {
    await assertNotDisabledOnAllPaths({ detail: DISABLED });
  });

  it('rejects whitespace-padded detail.code', async () => {
    await assertNotDisabledOnAllPaths({ detail: { code: ` ${DISABLED} ` } });
  });

  // --- remaining reject matrix ---

  it('rejects case-changed detail.code', async () => {
    await assertNotDisabledOnAllPaths({
      detail: { code: DISABLED.toUpperCase() },
    });
  });

  it('rejects null detail', async () => {
    await assertNotDisabledOnAllPaths({ detail: null });
  });

  it('rejects array detail', async () => {
    await assertNotDisabledOnAllPaths({ detail: [{ code: DISABLED }] });
  });

  it('rejects missing detail.code', async () => {
    await assertNotDisabledOnAllPaths({ detail: { message: 'off' } });
  });

  it('rejects non-string detail.code', async () => {
    await assertNotDisabledOnAllPaths({ detail: { code: 1 } });
  });

  it('rejects ordinary authorization denial', async () => {
    await assertNotDisabledOnAllPaths({ detail: { code: AUTH_DENIAL } });
  });

  it('rejects unknown error code', async () => {
    await assertNotDisabledOnAllPaths({
      detail: { code: 'some_unknown_forbidden' },
    });
  });

  it('rejects canonical disabled code with non-403 status', async () => {
    await assertNotDisabledOnAllPaths({ detail: { code: DISABLED } }, 409);
  });

  it('rejects invalid JSON body', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(
          new Response('not-json{', {
            status: 403,
            headers: { 'Content-Type': 'text/plain' },
          })
        )
      )
    );
    const resumed = await resumePersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
    });
    expect(resumed.disabled).toBe(false);
    const answered = await answerPersonalContinuation({
      slug: 'demo',
      publicationVersion: 1,
      question: 'q',
      clientUserMessageId: 'u1',
      clientAssistantMessageId: 'a1',
    });
    expect('disabled' in answered && answered.disabled).toBeFalsy();
  });

  it('rejects network failure', async () => {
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

  it('rejects JSON array body', async () => {
    await assertNotDisabledOnAllPaths([{ detail: { code: DISABLED } }]);
  });
});
