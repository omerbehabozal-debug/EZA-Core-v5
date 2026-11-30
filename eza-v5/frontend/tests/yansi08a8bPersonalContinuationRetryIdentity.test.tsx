/**
 * 08A.8B Finding 6 — frontend retry must preserve user/assistant/operation ids.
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

function artifact() {
  const pub = parseYansiV2PublicPublication({
    status: 'ok',
    slug: 'v2-retry',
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
      slug: 'v2-retry',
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

describe('08A.8B frontend retry identity preservation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resumePersonalContinuation.mockResolvedValue({
      ok: true,
      conversationId: 'c1',
      publicationVersion: 2,
      pairs: [],
      unresolvedPending: null,
      disabled: false,
    });
  });

  it('reuses the same client message and operation ids on retry after a lost response', async () => {
    answerPersonalContinuation
      .mockResolvedValueOnce({
        ok: false,
        code: 'network_error',
        status: 0,
        message: 'Bağlantı kurulamadı. Yeniden deneyebilirsin.',
      })
      .mockResolvedValueOnce({
        ok: true,
        assistantAnswer: 'Günlük taze.',
        publicationVersion: 2,
        appendToLiveHistory: true,
        includeInProviderHistory: true,
      });

    const art = artifact();
    render(
      <YansiDesktopExperience
        slug="v2-retry"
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
          seedHistory: [{ role: 'user', content: 'Merak?' }, { role: 'assistant', content: 'Frozen.' }],
        }}
      />
    );

    await waitFor(() => expect(resumePersonalContinuation).toHaveBeenCalled());

    const input = screen.getByRole('textbox');
    fireEvent.change(input, { target: { value: 'Kruvasan taze mi?' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(1));
    const first = answerPersonalContinuation.mock.calls[0][0];
    expect(first.clientUserMessageId).toMatch(/^u-/);
    expect(first.clientAssistantMessageId).toMatch(/^a-/);
    expect(first.clientOperationId).toMatch(/^op-/);

    const retry = await screen.findByTestId('yansi-v2-continue-retry');
    fireEvent.click(retry);

    await waitFor(() => expect(answerPersonalContinuation).toHaveBeenCalledTimes(2));
    const second = answerPersonalContinuation.mock.calls[1][0];
    expect(second.clientUserMessageId).toBe(first.clientUserMessageId);
    expect(second.clientAssistantMessageId).toBe(first.clientAssistantMessageId);
    expect(second.clientOperationId).toBe(first.clientOperationId);
    expect(second.question).toBe(first.question);
    expect(answerYansiV2Public).not.toHaveBeenCalled();
  });
});
