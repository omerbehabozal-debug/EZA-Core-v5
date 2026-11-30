/**
 * 08A.8B.2 B3 — authenticated frontend retry isolation across accounts.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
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

const SLUG = 'v2-account-iso';
const PV = 2;

function scopedKey(userId: string, conversationId: string, slug = SLUG, pv = PV) {
  return `yansi-v2-pending-op:u:${userId}:c:${conversationId}:s:${slug}:pv${pv}:ch:_`;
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

describe('08A.8B.2 B3 account retry isolation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    authState.isAuthenticated = true;
    authState.isAuthReady = true;
    authState.userId = 'account-a';
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'conv-a',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      disabled: false,
    });
  });

  it('clears Account A pending UI when Account B signs in', async () => {
    let resolveA: (value: unknown) => void = () => {};
    const delayedA = new Promise((resolve) => {
      resolveA = resolve;
    });
    answerPersonalContinuation.mockImplementationOnce(() => delayedA);

    const { rerender } = renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Account A secret pending?' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    expect(screen.getByText('Account A secret pending?')).toBeInTheDocument();
    const aKey = scopedKey('account-a', 'conv-a');
    await waitFor(() => expect(sessionStorage.getItem(aKey)).toBeTruthy());
    const aStored = JSON.parse(sessionStorage.getItem(aKey)!);
    expect(aStored.question).toBe('Account A secret pending?');
    expect(aStored.userId).toBe('account-a');
    expect(aStored.clientOperationId).toBeTruthy();

    // Logout.
    authState.userId = null;
    authState.isAuthenticated = false;
    authState.isAuthReady = true;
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
    await waitFor(() => {
      expect(screen.queryByText('Account A secret pending?')).not.toBeInTheDocument();
    });

    // Account B signs in.
    authState.userId = 'account-b';
    authState.isAuthenticated = true;
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'conv-b',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      disabled: false,
    });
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
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    expect(screen.queryByText('Account A secret pending?')).not.toBeInTheDocument();
    expect(sessionStorage.getItem(scopedKey('account-b', 'conv-b'))).toBeNull();

    // Delayed Account A resume must not leak into Account B UI or outbound ids.
    await act(async () => {
      resolveA({
        ok: true,
        assistantAnswer: 'Leaked A answer',
        publicationVersion: PV,
        appendToLiveHistory: true,
        includeInProviderHistory: true,
      });
    });
    expect(screen.queryByText('Leaked A answer')).not.toBeInTheDocument();
    expect(screen.queryByText('Account A secret pending?')).not.toBeInTheDocument();
  });

  it('does not restore unscoped legacy cache entries', async () => {
    sessionStorage.setItem(
      `yansi-v2-pending-op:${SLUG}:pv${PV}`,
      JSON.stringify({
        question: 'Legacy leak?',
        clientUserMessageId: 'u-legacy',
        clientAssistantMessageId: 'a-legacy',
        clientOperationId: 'op-legacy',
      })
    );
    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    expect(screen.queryByText('Legacy leak?')).not.toBeInTheDocument();
  });

  it('does not restore personal retry while authentication is unresolved', async () => {
    authState.isAuthReady = false;
    authState.isAuthenticated = false;
    authState.userId = null;
    sessionStorage.setItem(
      scopedKey('account-a', 'conv-a'),
      JSON.stringify({
        question: 'Should wait for auth',
        clientUserMessageId: 'u1',
        clientAssistantMessageId: 'a1',
        clientOperationId: 'op1',
        userId: 'account-a',
        conversationId: 'conv-a',
      })
    );

    const { rerender } = renderExperience();
    expect(screen.queryByText('Should wait for auth')).not.toBeInTheDocument();
    expect(resumePersonalContinuation).not.toHaveBeenCalled();

    authState.isAuthReady = true;
    authState.isAuthenticated = true;
    authState.userId = 'account-a';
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
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText('Should wait for auth')).toBeInTheDocument());
  });

  it('retires local retry when server history already completed the operation', async () => {
    const opId = 'op-completed-lost-http';
    sessionStorage.setItem(
      scopedKey('account-a', 'conv-a'),
      JSON.stringify({
        question: 'Lost HTTP question',
        clientUserMessageId: 'u-lost',
        clientAssistantMessageId: 'a-lost',
        clientOperationId: opId,
        userId: 'account-a',
        conversationId: 'conv-a',
      })
    );
    resumePersonalContinuation.mockResolvedValueOnce({
      ok: true,
      conversationId: 'conv-a',
      publicationVersion: PV,
      pairs: [
        {
          id: 'p1',
          question: 'Lost HTTP question',
          answer: 'Server already answered',
          includeInProviderHistory: true,
          clientOperationId: opId,
        },
      ],
      unresolvedPending: null,
      disabled: false,
    });

    renderExperience();
    await waitFor(() => expect(screen.getByText('Server already answered')).toBeInTheDocument());
    expect(screen.queryByTestId('yansi-v2-continue-retry')).not.toBeInTheDocument();
    expect(sessionStorage.getItem(scopedKey('account-a', 'conv-a'))).toBeNull();
  });

  it('preserves server pending identifiers on resume', async () => {
    resumePersonalContinuation.mockResolvedValueOnce({
      ok: true,
      conversationId: 'conv-a',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: {
        question: 'Server pending Q',
        clientUserMessageId: 'u-srv',
        clientAssistantMessageId: 'a-srv',
        clientOperationId: 'op-srv',
        executionState: 'pending',
      },
      disabled: false,
    });
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: false,
      pending: true,
      executionState: 'pending',
      code: 'execution_pending',
      message: 'Yanıt hazırlanıyor…',
    });

    renderExperience();
    await waitFor(() => expect(screen.getByText('Server pending Q')).toBeInTheDocument());
    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const payload = answerPersonalContinuation.mock.calls[0][0];
    expect(payload.clientUserMessageId).toBe('u-srv');
    expect(payload.clientAssistantMessageId).toBe('a-srv');
    expect(payload.clientOperationId).toBe('op-srv');
    expect(payload.question).toBe('Server pending Q');
  });

  it('isolates publication and conversation scopes', async () => {
    sessionStorage.setItem(
      scopedKey('account-a', 'conv-other', SLUG, PV),
      JSON.stringify({
        question: 'Other conversation',
        clientUserMessageId: 'u-o',
        clientAssistantMessageId: 'a-o',
        clientOperationId: 'op-o',
        userId: 'account-a',
        conversationId: 'conv-other',
      })
    );
    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    expect(screen.queryByText('Other conversation')).not.toBeInTheDocument();
  });

  it('preserves local identifiers when server confirms operation never arrived', async () => {
    sessionStorage.setItem(
      scopedKey('account-a', 'conv-a'),
      JSON.stringify({
        question: 'Never arrived?',
        clientUserMessageId: 'u-local',
        clientAssistantMessageId: 'a-local',
        clientOperationId: 'op-local',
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
      disabled: false,
    });
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Retry worked',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(screen.getByText('Never arrived?')).toBeInTheDocument());
    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const payload = answerPersonalContinuation.mock.calls[0][0];
    expect(payload.clientUserMessageId).toBe('u-local');
    expect(payload.clientAssistantMessageId).toBe('a-local');
    expect(payload.clientOperationId).toBe('op-local');
  });
});
