/**
 * 08A.8B.5 B3.2 — auth readiness + authorization denial must not use public fallback.
 * Uses the real personalContinuationApi with mocked fetch.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import YansiDesktopExperience from '@/components/mirror-landing/YansiDesktopExperience';

const answerYansiV2Public = vi.fn();
const getToken = vi.fn(() => 'tok-a');

const authState = vi.hoisted(() => ({
  isAuthenticated: true,
  isAuthReady: true,
  userId: 'account-a' as string | null,
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}));

vi.mock('@/components/mirror-landing/YansiExperienceSession', () => ({
  useYansiExperienceSession: () => null,
}));

vi.mock('@/context/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: authState.isAuthenticated,
    isAuthReady: authState.isAuthReady,
    logout: vi.fn(),
    user: authState.userId
      ? { user_id: authState.userId, email: `${authState.userId}@example.test` }
      : null,
  }),
}));

vi.mock('@/lib/eza/authTokenStore', () => ({
  getAuthToken: () => getToken(),
}));

vi.mock('@/lib/apiUrl', () => ({
  buildApiUrl: (path: string) => `http://api.test${path}`,
}));

vi.mock('@/lib/eza/mirror/journey/answerYansiV2Public', () => ({
  answerYansiV2Public: (...args: unknown[]) => answerYansiV2Public(...args),
}));

vi.mock('@/lib/eza/mirror-network/createSohbetSession', () => ({
  createMirrorSohbetSession: vi.fn(async () => ({ ok: false, code: 'x' })),
  personalChatStartError: () => 'err',
}));

vi.mock('@/lib/eza/mirror-network/mirrorGuestConversation', () => ({
  startMirrorGuestChat: vi.fn(),
  MIRROR_GUEST_CHAT_REPLY_PARAM: 'mirrorReply',
}));

vi.mock('@/lib/eza/mirror-network/mirrorSohbetAnalytics', () => ({
  trackSeedStart: vi.fn(),
  trackGuestConversationStarted: vi.fn(),
}));

vi.mock('@/hooks/useSainaMinWidth', () => ({
  useSainaCompactShell: () => true,
}));

vi.mock('@/lib/eza/mirror/yansiSpeech', () => ({
  cancelYansiSpeech: vi.fn(),
}));

const SLUG = 'v2-auth-ready';
const PV = 2;
const DISABLED = 'personal_continuation_persistence_disabled';
const AUTH_DENIAL = 'corporate_principal_denied_personal_continuation';

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function renderExperience() {
  return render(
    <YansiDesktopExperience
      slug={SLUG}
      identity={{
        title: 'Demo',
        displayName: 'Demo',
        authorUserId: 'author',
        avatarUrl: null,
        honorific: null,
        timeLabel: null,
      }}
      messages={<div />}
      replayAction={<div />}
      scrollRef={createRef<HTMLDivElement>()}
      replaySelection={{ journeyVersion: 1, completedStepCount: 1 }}
      allowPersonalContinue
      v2Continuation={{
        publicationVersion: PV,
        seedHistory: [
          { role: 'user', content: 'Merak?' },
          { role: 'assistant', content: 'Frozen.' },
        ],
      }}
    />
  );
}

describe('08A.8B.5 B3.2 authentication readiness', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
    authState.isAuthenticated = true;
    authState.isAuthReady = true;
    authState.userId = 'account-a';
    getToken.mockReturnValue('tok-a');
    answerYansiV2Public.mockReset();
    answerYansiV2Public.mockResolvedValue({
      ok: true,
      assistantAnswer: 'Public',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });
  });

  it('authorization denial blocks send and keeps draft (no public/personal answer)', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(403, { detail: { code: AUTH_DENIAL } }))
      )
    );
    renderExperience();
    await waitFor(() =>
      expect(screen.getByTestId('yansi-conversation-init-retry')).toBeInTheDocument()
    );
    const input = screen.getByRole('textbox') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'Denied draft' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.click(screen.getByTestId('saina-send-btn'));
    await new Promise((r) => setTimeout(r, 50));
    expect(answerYansiV2Public).not.toHaveBeenCalled();
    expect(input.value).toBe('Denied draft');
    expect(screen.getByTestId('yansi-personal-chat-error')).toBeInTheDocument();
  });

  it('unresolved authentication blocks Enter and send; draft intact; then resolves', async () => {
    authState.isAuthReady = false;
    authState.isAuthenticated = false;
    authState.userId = null;
    getToken.mockReturnValue(null);
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    const { rerender } = renderExperience();
    const input = screen.getByRole('textbox') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'Waiting auth' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    fireEvent.click(screen.getByTestId('saina-send-btn'));
    await new Promise((r) => setTimeout(r, 50));
    expect(answerYansiV2Public).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(input.value).toBe('Waiting auth');

    // Resolve as confirmed anonymous → public path.
    authState.isAuthReady = true;
    authState.isAuthenticated = false;
    authState.userId = null;
    rerender(
      <YansiDesktopExperience
        slug={SLUG}
        identity={{
          title: 'Demo',
          displayName: 'Demo',
          authorUserId: 'author',
          avatarUrl: null,
          honorific: null,
          timeLabel: null,
        }}
        messages={<div />}
        replayAction={<div />}
        scrollRef={createRef<HTMLDivElement>()}
        replaySelection={{ journeyVersion: 1, completedStepCount: 1 }}
        allowPersonalContinue
        v2Continuation={{
          publicationVersion: PV,
          seedHistory: [
            { role: 'user', content: 'Merak?' },
            { role: 'assistant', content: 'Frozen.' },
          ],
        }}
      />
    );
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Anon now' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
  });

  it('explicit flag-off still permits authenticated ephemeral questions', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(() =>
        Promise.resolve(jsonResponse(403, { detail: { code: DISABLED } }))
      )
    );
    renderExperience();
    await waitFor(() =>
      expect(screen.queryByTestId('yansi-conversation-init-loading')).not.toBeInTheDocument()
    );
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Flag off Q' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
  });

  it('confirmed anonymous can submit publicly', async () => {
    authState.isAuthenticated = false;
    authState.isAuthReady = true;
    authState.userId = null;
    getToken.mockReturnValue(null);
    vi.stubGlobal('fetch', vi.fn());
    renderExperience();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Anon Q' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
  });

  it('persistent-ready uses personal answer endpoint', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse(200, {
          thread: { id: 'conv-p' },
          binding: { contractHash: 'ch' },
        })
      )
      .mockResolvedValueOnce(
        jsonResponse(200, { messages: [] })
      )
      .mockResolvedValueOnce(
        jsonResponse(200, {
          executionState: 'completed',
          answer: {
            status: 'answered',
            assistantAnswer: 'Persisted',
            appendToLiveHistory: true,
            includeInProviderHistory: true,
            publicationVersion: PV,
          },
        })
      );
    vi.stubGlobal('fetch', fetchMock);
    renderExperience();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Persist me' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() =>
      expect(fetchMock.mock.calls.some((c) => String(c[0]).includes('/answer'))).toBe(true)
    );
    expect(answerYansiV2Public).not.toHaveBeenCalled();
  });

  it('network failures do not trigger public fallback', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')));
    renderExperience();
    await waitFor(() =>
      expect(screen.getByTestId('yansi-conversation-init-retry')).toBeInTheDocument()
    );
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Net fail' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await new Promise((r) => setTimeout(r, 50));
    expect(answerYansiV2Public).not.toHaveBeenCalled();
    expect((screen.getByRole('textbox') as HTMLInputElement).value).toBe('Net fail');
  });
});
