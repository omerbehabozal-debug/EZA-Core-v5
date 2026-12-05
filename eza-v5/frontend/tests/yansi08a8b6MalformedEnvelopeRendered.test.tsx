/**
 * 08A.8B.6 — malformed envelopes must not activate public ephemeral fallback.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import YansiDesktopExperience from '@/components/mirror-landing/YansiDesktopExperience';

const answerYansiV2Public = vi.fn();
const getToken = vi.fn(() => 'tok-a');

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
    user: { user_id: 'account-a', email: 'a@example.test' },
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

const SLUG = 'v2-envelope';
const PV = 2;
const DISABLED = 'personal_continuation_persistence_disabled';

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

describe('08A.8B.6 malformed envelope rendered', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    sessionStorage.clear();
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

  it.each([
    ['top-level code only', { code: DISABLED }],
    ['string detail', { detail: DISABLED }],
    ['whitespace-padded detail.code', { detail: { code: ` ${DISABLED} ` } }],
  ])(
    'malformed %s does not invoke public answer; draft preserved',
    async (_label, body) => {
      vi.stubGlobal(
        'fetch',
        vi.fn().mockImplementation(() =>
          Promise.resolve(jsonResponse(403, body))
        )
      );
      renderExperience();
      await waitFor(() =>
        expect(screen.getByTestId('yansi-conversation-init-retry')).toBeInTheDocument()
      );
      const input = screen.getByRole('textbox') as HTMLInputElement;
      fireEvent.change(input, { target: { value: 'Keep me' } });
      fireEvent.keyDown(input, { key: 'Enter' });
      await new Promise((r) => setTimeout(r, 50));
      expect(answerYansiV2Public).not.toHaveBeenCalled();
      expect(input.value).toBe('Keep me');
    }
  );

  it('canonical flag-off still permits ephemeral public fallback', async () => {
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
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Flag off' } });
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Enter' });
    await waitFor(() => expect(answerYansiV2Public).toHaveBeenCalledTimes(1));
  });
});
