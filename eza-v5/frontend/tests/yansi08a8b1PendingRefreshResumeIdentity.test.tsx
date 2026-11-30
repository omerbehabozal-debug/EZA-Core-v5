/**
 * 08A.8B.1 Finding 6 / B3 — pending, remount, refresh, resume, lost response, terminal.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import YansiDesktopExperience from '@/components/mirror-landing/YansiDesktopExperience';
import { parseYansiV2PublicPublication } from '@/lib/eza/mirror/journey/fetchYansiV2Public';
import { mapV2PublicToFrozenArtifact } from '@/lib/eza/mirror/journey/mapV2PublicToFrozenArtifact';

const answerPersonalContinuation = vi.fn();
const answerYansiV2Public = vi.fn();
const resumePersonalContinuation = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
}));

vi.mock('@/components/mirror-landing/YansiExperienceSession', () => ({
  useYansiExperienceSession: () => null,
}));

vi.mock('@/context/AuthContext', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    isAuthReady: true,
    logout: vi.fn(),
    user: { user_id: 'self', email: 'self@example.test' },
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

const BIZ = '11111111-1111-1111-1111-111111111111';
const ASSET = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const SLUG = 'v2-pending-b3';
const USER_ID = 'self';
const CONV_ID = 'c1';
const STORAGE_KEY = `yansi-v2-pending-op:u:${USER_ID}:c:${CONV_ID}:s:${SLUG}:pv2:ch:_`;

function artifact() {
  const pub = parseYansiV2PublicPublication({
    status: 'ok',
    slug: SLUG,
    publicationVersion: 2,
    isCurrent: true,
    contentKind: 'conversation',
    businessPublisher: {
      businessId: BIZ,
      slug: 'demo',
      displayName: 'Demo',
      logoUrl: null,
      verified: true,
      official: true,
    },
    public: {
      slug: SLUG,
      conversation: {
        turnCount: 1,
        curiosityQuestion: 'Merak?',
        turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Frozen.', media: [] }],
      },
      cover: {
        assetId: ASSET,
        title: 'Kapak',
        contentPath: `/api/business-yansi/public-media/${BIZ}/${ASSET}`,
      },
    },
  })!;
  return mapV2PublicToFrozenArtifact(pub)!;
}

function renderExperience() {
  const art = artifact();
  return render(
    <YansiDesktopExperience
      slug={SLUG}
      identity={{
        title: art.title,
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
        publicationVersion: 2,
        seedHistory: [
          { role: 'user', content: 'Merak?' },
          { role: 'assistant', content: 'Frozen.' },
        ],
      }}
    />
  );
}

describe('08A.8B.1 B3 pending / refresh / resume identity', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'c1',
      publicationVersion: 2,
      pairs: [],
      unresolvedPending: null,
      disabled: false,
    });
  });

  it('keeps identity after HTTP pending response', async () => {
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: false,
      pending: true,
      executionState: 'pending',
      code: 'execution_pending',
      message: 'Yanıt hazırlanıyor…',
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Kruvasan taze mi?' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const first = answerPersonalContinuation.mock.calls[0][0];
    const stored = JSON.parse(sessionStorage.getItem(STORAGE_KEY)!);
    expect(stored.clientOperationId).toBe(first.clientOperationId);
    expect(stored.question).toBe('Kruvasan taze mi?');

    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(2));
    const second = answerPersonalContinuation.mock.calls[1][0];
    expect(second.clientUserMessageId).toBe(first.clientUserMessageId);
    expect(second.clientAssistantMessageId).toBe(first.clientAssistantMessageId);
    expect(second.clientOperationId).toBe(first.clientOperationId);
  });

  it('restores identity from sessionStorage after remount (refresh)', async () => {
    sessionStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        question: 'Kruvasan taze mi?',
        clientUserMessageId: 'u-stored',
        clientAssistantMessageId: 'a-stored',
        clientOperationId: 'op-stored',
        userId: USER_ID,
        conversationId: CONV_ID,
      })
    );
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Evet taze.',
      publicationVersion: 2,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByText('Kruvasan taze mi?')).toBeInTheDocument());

    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const call = answerPersonalContinuation.mock.calls[0][0];
    expect(call.clientUserMessageId).toBe('u-stored');
    expect(call.clientAssistantMessageId).toBe('a-stored');
    expect(call.clientOperationId).toBe('op-stored');
  });

  it('restores pending identity from authenticated resume contract', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'c1',
      publicationVersion: 2,
      pairs: [],
      unresolvedPending: {
        question: 'Sunucudan pending?',
        clientUserMessageId: 'u-resume',
        clientAssistantMessageId: 'a-resume',
        clientOperationId: 'op-resume',
        executionState: 'pending',
        dispatchBoundary: false,
      },
      disabled: false,
    });
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Hazır.',
      publicationVersion: 2,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(screen.getByText('Sunucudan pending?')).toBeInTheDocument());
    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const call = answerPersonalContinuation.mock.calls[0][0];
    expect(call.clientUserMessageId).toBe('u-resume');
    expect(call.clientOperationId).toBe('op-resume');
  });

  it('does not auto-redispatch uncertain resume state', async () => {
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'c1',
      publicationVersion: 2,
      pairs: [
        {
          id: 'p1',
          question: 'Belirsiz soru?',
          answer: 'Yanıt belirsiz kaldı.',
          includeInProviderHistory: false,
        },
      ],
      unresolvedPending: {
        question: 'Belirsiz soru?',
        clientUserMessageId: 'u-unc',
        clientAssistantMessageId: 'a-unc',
        clientOperationId: 'op-unc',
        executionState: 'uncertain',
        dispatchBoundary: true,
      },
      disabled: false,
    });

    renderExperience();
    await waitFor(() => expect(screen.getByText('Belirsiz soru?')).toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByTestId('yansi-personal-chat-error')).toHaveTextContent(
        'Yanıt belirsiz kaldı.'
      )
    );
    expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(screen.queryByTestId('yansi-v2-continue-retry')).toBeNull();
    expect(answerPersonalContinuation).not.toHaveBeenCalled();
  });

  it('clears retry identity after terminal completion', async () => {
    answerPersonalContinuation.mockResolvedValueOnce({
      ok: true,
      assistantAnswer: 'Tamam.',
      publicationVersion: 2,
      appendToLiveHistory: true,
      includeInProviderHistory: true,
    });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Yeni soru?' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull());
  });

  it('does not dedupe a new intentional question solely by matching text after terminal clear', async () => {
    answerPersonalContinuation
      .mockResolvedValueOnce({
        ok: true,
        assistantAnswer: 'Bir.',
        publicationVersion: 2,
        appendToLiveHistory: true,
        includeInProviderHistory: true,
      })
      .mockResolvedValueOnce({
        ok: true,
        assistantAnswer: 'İki.',
        publicationVersion: 2,
        appendToLiveHistory: true,
        includeInProviderHistory: true,
      });

    renderExperience();
    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());
    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Aynı metin?' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull());

    fireEvent.change(input, { target: { value: 'Aynı metin?' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(2));
    const first = answerPersonalContinuation.mock.calls[0][0];
    const second = answerPersonalContinuation.mock.calls[1][0];
    expect(second.clientOperationId).not.toBe(first.clientOperationId);
    expect(second.clientUserMessageId).not.toBe(first.clientUserMessageId);
  });
});
