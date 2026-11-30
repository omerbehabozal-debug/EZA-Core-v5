/**
 * 08A.8B.4 B3 — authenticated persistence-disabled uses public ephemeral path.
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

const SLUG = 'v2-flag-off';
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

describe('08A.8B.4 B3 authenticated ephemeral flag-off', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    authState.isAuthenticated = true;
    authState.isAuthReady = true;
    authState.userId = 'account-a';
  });

  it('Enter uses public answer exactly once when resume reports persistence disabled', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: false,
      disabled: true,
      code: 'personal_continuation_persistence_disabled',
    });
    answerYansiV2Public.mockResolvedValue({
      ok: true,
      assistantAnswer: 'Public ephemeral',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.queryByTestId('yansi-conversation-init-loading')).not.toBeInTheDocument()
    );

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Flag-off question' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
    expect(answerYansiV2Public.mock.calls[0][0].question).toBe('Flag-off question');
    await waitFor(() => expect(screen.getByText('Public ephemeral')).toBeInTheDocument());
  });

  it('send button also uses public when persistence is disabled', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: false,
      disabled: true,
      code: 'personal_continuation_persistence_disabled',
    });
    answerYansiV2Public.mockResolvedValue({
      ok: true,
      assistantAnswer: 'Via button',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Button ask' } });
    fireEvent.click(screen.getByTestId('saina-send-btn'));
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
  });

  it('pending initialization remains blocked (no endpoints)', async () => {
    let resolveResume: (v: unknown) => void = () => {};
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
    fireEvent.change(input, { target: { value: 'Too early' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
    expect(answerYansiV2Public).not.toHaveBeenCalled();
    resolveResume({
      ok: true,
      conversationId: 'c1',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [],
      disabled: false,
    });
  });

  it('failed initialization remains blocked', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: false,
      disabled: false,
      code: 'network_error',
      message: 'Bağlantı kurulamadı.',
    });
    renderExperience();
    await waitFor(() =>
      expect(screen.getByTestId('yansi-conversation-init-retry')).toBeInTheDocument()
    );
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Blocked' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
    expect(answerYansiV2Public).not.toHaveBeenCalled();
  });

  it('persistent readiness uses personal continuation endpoint', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'conv-p',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [],
      disabled: false,
    });
    answerPersonalContinuation.mockResolvedValue({
      ok: true,
      assistantAnswer: 'Persisted',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });
    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Persist me' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    expect(answerYansiV2Public).not.toHaveBeenCalled();
  });

  it('anonymous remains public without resume gate', async () => {
    authState.isAuthenticated = false;
    authState.userId = null;
    answerYansiV2Public.mockResolvedValue({
      ok: true,
      assistantAnswer: 'Anon',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });
    renderExperience();
    expect(resumePersonalContinuation).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Anon Q' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
  });

  it('account switching remains isolated across readiness states', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: false,
      disabled: true,
      code: 'personal_continuation_persistence_disabled',
    });
    answerYansiV2Public.mockResolvedValue({
      ok: true,
      assistantAnswer: 'A ephemeral',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });
    const { rerender } = renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Keep draft' } });
    expect((screen.getByRole('textbox') as HTMLTextAreaElement | HTMLInputElement).value).toBe(
      'Keep draft'
    );

    authState.userId = 'account-b';
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'conv-b',
      publicationVersion: PV,
      pairs: [],
      unresolvedPending: null,
      terminalOperationIds: [],
      disabled: false,
    });
    answerPersonalContinuation.mockResolvedValue({
      ok: true,
      assistantAnswer: 'B persisted',
      publicationVersion: PV,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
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
    await waitFor(() =>
      expect(resumePersonalContinuation.mock.calls.length).toBeGreaterThanOrEqual(2)
    );
    // Draft preserved across readiness transition; personal path for account-b.
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'B ask' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalled());
    expect(answerYansiV2Public).not.toHaveBeenCalled();
  });
});
