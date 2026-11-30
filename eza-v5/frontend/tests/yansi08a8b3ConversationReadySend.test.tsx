/**
 * 08A.8B.3 B3 — resolve conversation before authenticated persistent send.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import YansiDesktopExperience from '@/components/mirror-landing/YansiDesktopExperience';

const answerPersonalContinuation = vi.fn();
const answerYansiV2Public = vi.fn();
const resumePersonalContinuation = vi.fn();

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

vi.mock('@/lib/eza/mirror/journey/personalContinuationApi', () => ({
  answerPersonalContinuation: (...args: unknown[]) => answerPersonalContinuation(...args),
  resumePersonalContinuation: (...args: unknown[]) => resumePersonalContinuation(...args),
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

const SLUG = 'v2-ready-send';
const PV = 2;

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

describe('08A.8B.3 B3 conversation-ready send', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    authState.isAuthenticated = true;
    authState.isAuthReady = true;
    authState.userId = 'account-a';
  });

  it('blocks persistent send while resume is pending and keeps the typed draft', async () => {
    let resolveResume: (value: unknown) => void = () => {};
    resumePersonalContinuation.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveResume = resolve;
        })
    );

    renderExperience();
    await waitFor(() =>
      expect(screen.getByTestId('yansi-conversation-init-loading')).toBeInTheDocument()
    );

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Draft while booting' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(answerPersonalContinuation).not.toHaveBeenCalled();
    expect(answerYansiV2Public).not.toHaveBeenCalled();
    expect((input as HTMLInputElement).value).toBe('Draft while booting');

    resolveResume({
      ok: true,
      conversationId: 'conv-ready',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [],
      disabled: false,
    });

    await waitFor(() =>
      expect(screen.queryByTestId('yansi-conversation-init-loading')).not.toBeInTheDocument()
    );
    expect((input as HTMLInputElement).value).toBe('Draft while booting');

    answerPersonalContinuation.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Hazır cevap',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    expect(answerPersonalContinuation.mock.calls[0][0].question).toBe('Draft while booting');
  });

  it('keeps draft and offers init retry when resume fails', async () => {
    resumePersonalContinuation.mockResolvedValueOnce({
      ok: false,
      disabled: false,
      code: 'network_error',
      message: 'Bağlantı kurulamadı.',
    });

    renderExperience();
    await waitFor(() =>
      expect(screen.getByTestId('yansi-conversation-init-retry')).toBeInTheDocument()
    );
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Survives failure' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
    expect((input as HTMLInputElement).value).toBe('Survives failure');

    resumePersonalContinuation.mockResolvedValueOnce({
      ok: true,
      conversationId: 'conv-after-retry',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [],
      disabled: false,
    });
    fireEvent.click(screen.getByTestId('yansi-conversation-init-retry'));
    await waitFor(() =>
      expect(screen.queryByTestId('yansi-conversation-init-retry')).not.toBeInTheDocument()
    );
    expect((input as HTMLInputElement).value).toBe('Survives failure');
  });

  it('retires local retry when server reports failed terminal operation id', async () => {
    const opId = 'op-failed-terminal';
    const key = `yansi-v2-pending-op:u:account-a:c:conv-a:s:${SLUG}:pv${PV}:ch:_`;
    sessionStorage.setItem(
      key,
      JSON.stringify({
        question: 'Failed op question',
        clientUserMessageId: 'u-f',
        clientAssistantMessageId: 'a-f',
        clientOperationId: opId,
        userId: 'account-a',
        conversationId: 'conv-a',
      })
    );
    resumePersonalContinuation.mockResolvedValueOnce({
      ok: true,
      conversationId: 'conv-a',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [opId],
      disabled: false,
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    expect(screen.queryByText('Failed op question')).not.toBeInTheDocument();
    expect(sessionStorage.getItem(key)).toBeNull();
  });

  it('anonymous path does not require conversation init', async () => {
    authState.isAuthenticated = false;
    authState.userId = null;
    answerYansiV2Public.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Ephemeral',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    expect(screen.queryByTestId('yansi-conversation-init-loading')).not.toBeInTheDocument();
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Anon ask' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
  });
});
