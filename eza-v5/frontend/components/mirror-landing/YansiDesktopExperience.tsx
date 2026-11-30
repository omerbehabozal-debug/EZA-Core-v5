'use client';

import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import { useYansiExperienceSession } from './YansiExperienceSession';
import { DEFAULT_YANSI_READING } from '@/lib/eza/mirror/yansiReadingPreferences';
import { useRouter } from 'next/navigation';
import SainaDesktopChatLayout from '@/components/saina/SainaDesktopChatLayout';
import SainaCinematicScene from '@/components/saina/SainaCinematicScene';
import SainaHeroScene from '@/components/saina/SainaHeroScene';
import SainaComposer from '@/components/saina/SainaComposer';
import MessageList, { type MessageListMessage } from '@/components/standalone/MessageList';
import SainaMessageBody from '@/components/standalone/SainaMessageBody';
import { resolvePublicHonorificId } from '@/lib/eza/mirror/publicHonorific';
import { createMirrorSohbetSession, personalChatStartError } from '@/lib/eza/mirror-network/createSohbetSession';
import { startMirrorGuestChat, MIRROR_GUEST_CHAT_REPLY_PARAM } from '@/lib/eza/mirror-network/mirrorGuestConversation';
import { trackSeedStart, trackGuestConversationStarted } from '@/lib/eza/mirror-network/mirrorSohbetAnalytics';
import { cancelYansiSpeech } from '@/lib/eza/mirror/yansiSpeech';
import type { PublicReplaySelection } from '@/lib/eza/mirror-network/publicReplayContinuation';
import {
  answerYansiV2Public,
  type YansiV2AnswerHistoryTurn,
} from '@/lib/eza/mirror/journey/answerYansiV2Public';
import {
  answerPersonalContinuation,
  resumePersonalContinuation,
} from '@/lib/eza/mirror/journey/personalContinuationApi';
import { useAuth } from '@/context/AuthContext';
import FlexibleAnswerAttribution from '@/components/saina/FlexibleAnswerAttribution';

export type DesktopYansiReplayIdentity = {
  businessLabel?: string;
  title: string;
  displayName: string;
  authorUserId: string;
  avatarUrl: string | null;
  avatarRevision?: number | null;
  honorific: string | null;
  timeLabel: string | null;
};

/** Stage 04D — in-place V2 continuation (not V1 /sohbet guest trial). */
export type YansiV2DesktopContinuation = {
  publicationVersion: number;
  /** Revealed frozen turns only — never rewritten by live Q/A. */
  seedHistory: YansiV2AnswerHistoryTurn[];
  /** Optional sealed contract identity for retry-storage isolation. */
  contractHash?: string | null;
};

type LivePair = {
  id: string;
  question: string;
  answer: string;
  /** When false, pair stays visible but is omitted from next /answer history. */
  includeInProviderHistory: boolean;
  /** Persisted V2.1 answer policy mode for public continuation/debug visibility. */
  answerPolicyMode?: string | null;
  /** Business flexible segment kind for restrained attribution. */
  attributionKind?: string | null;
};

type PendingOpIdentity = {
  question: string;
  clientUserMessageId: string;
  clientAssistantMessageId: string;
  clientOperationId: string;
};

type PendingOpStorageScope = {
  userId: string;
  conversationId: string;
  slug: string;
  publicationVersion: number;
  contractHash?: string | null;
};

function pendingOpStorageKey(scope: PendingOpStorageScope): string {
  const slug = scope.slug.trim().toLowerCase();
  const contract = (scope.contractHash || '').trim().toLowerCase();
  return [
    'yansi-v2-pending-op',
    `u:${scope.userId}`,
    `c:${scope.conversationId}`,
    `s:${slug}`,
    `pv${scope.publicationVersion}`,
    contract ? `ch:${contract.slice(0, 32)}` : 'ch:_',
  ].join(':');
}

function readPendingOpStorage(scope: PendingOpStorageScope): PendingOpIdentity | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.sessionStorage.getItem(pendingOpStorageKey(scope));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PendingOpIdentity> & {
      userId?: string;
      conversationId?: string;
    };
    if (parsed.userId && parsed.userId !== scope.userId) return null;
    if (parsed.conversationId && parsed.conversationId !== scope.conversationId) return null;
    if (
      typeof parsed.question === 'string' &&
      parsed.question.trim() &&
      typeof parsed.clientUserMessageId === 'string' &&
      parsed.clientUserMessageId &&
      typeof parsed.clientAssistantMessageId === 'string' &&
      parsed.clientAssistantMessageId &&
      typeof parsed.clientOperationId === 'string' &&
      parsed.clientOperationId
    ) {
      return {
        question: parsed.question.trim(),
        clientUserMessageId: parsed.clientUserMessageId,
        clientAssistantMessageId: parsed.clientAssistantMessageId,
        clientOperationId: parsed.clientOperationId,
      };
    }
  } catch {
    /* ignore corrupt storage */
  }
  return null;
}

function writePendingOpStorage(
  scope: PendingOpStorageScope,
  ids: PendingOpIdentity | null
): void {
  if (typeof window === 'undefined') return;
  const key = pendingOpStorageKey(scope);
  try {
    if (!ids) {
      window.sessionStorage.removeItem(key);
      return;
    }
    window.sessionStorage.setItem(
      key,
      JSON.stringify({
        ...ids,
        userId: scope.userId,
        conversationId: scope.conversationId,
      })
    );
  } catch {
    /* quota / private mode */
  }
}

/** Presentation and personal-chat handoff only. Frozen replay remains parent-owned. */
export default function YansiDesktopExperience({ slug, identity, messages, replayAction, scrollRef, replaySelection, sceneImageUrl, preserveBrandFrame = false, mobile = false, allowPersonalContinue = true, v2Continuation = null }: {
  slug: string;
  mobile?: boolean;
  preserveBrandFrame?: boolean;
  /**
   * When true, show the composer.
   * V1 → /sohbet guest handoff; V2 → in-place public /answer when `v2Continuation` is set.
   */
  allowPersonalContinue?: boolean;
  /** Stage 04D: pin publication version + seed frozen history for V2 /answer. */
  v2Continuation?: YansiV2DesktopContinuation | null;
  identity: DesktopYansiReplayIdentity;
  messages: ReactNode;
  replayAction: ReactNode;
  scrollRef: RefObject<HTMLDivElement>;
  sceneImageUrl?: string | null;
  replaySelection: PublicReplaySelection;
}) {
  const router = useRouter();
  const { isAuthenticated, isAuthReady, user } = useAuth();
  const authUserId = user?.user_id ? String(user.user_id) : null;
  const reading = useYansiExperienceSession()?.reading ?? DEFAULT_YANSI_READING;
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [livePairs, setLivePairs] = useState<LivePair[]>([]);
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [persistenceEnabled, setPersistenceEnabled] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(null);
  /**
   * Server explicitly confirmed persistence is disabled (403 flag-off).
   * Authenticated ephemeral readiness — public answer endpoint, no personal retry store.
   * Distinct from network/auth/init failures.
   */
  const [persistenceEphemeral, setPersistenceEphemeral] = useState(false);
  /** Authenticated resume in flight — submission locked; typing still allowed. */
  const [conversationInitPending, setConversationInitPending] = useState(false);
  const [conversationInitFailed, setConversationInitFailed] = useState(false);
  const [conversationInitNonce, setConversationInitNonce] = useState(0);
  const startingRef = useRef(false);
  const mountedRef = useRef(true);
  const livePairsRef = useRef<LivePair[]>([]);
  livePairsRef.current = livePairs;
  const authUserIdRef = useRef<string | null>(authUserId);
  authUserIdRef.current = authUserId;
  const conversationIdRef = useRef<string | null>(conversationId);
  conversationIdRef.current = conversationId;
  /** Preserve message + operation ids across lost-response retries for one logical ask. */
  const pendingOpRef = useRef<PendingOpIdentity | null>(null);
  const isV2 = v2Continuation != null;
  const sourceKey = isV2
    ? `v2:${slug}:pv${v2Continuation.publicationVersion}`
    : `${slug}:${replaySelection.journeyVersion}`;
  const sourceRef = useRef(sourceKey);
  sourceRef.current = sourceKey;
  const requestGenerationRef = useRef(0);

  const storageScope = useCallback((): PendingOpStorageScope | null => {
    if (!v2Continuation || !authUserId || !conversationId) return null;
    return {
      userId: authUserId,
      conversationId,
      slug,
      publicationVersion: v2Continuation.publicationVersion,
      contractHash: v2Continuation.contractHash ?? null,
    };
  }, [authUserId, conversationId, slug, v2Continuation]);

  const clearPendingOp = useCallback(() => {
    pendingOpRef.current = null;
    const scope = storageScope();
    if (scope) writePendingOpStorage(scope, null);
  }, [storageScope]);

  const rememberPendingOp = useCallback(
    (ids: PendingOpIdentity) => {
      pendingOpRef.current = ids;
      const scope = storageScope();
      if (scope) writePendingOpStorage(scope, ids);
    },
    [storageScope]
  );

  const wipePersonalRetryState = useCallback(() => {
    pendingOpRef.current = null;
    setPendingQuestion(null);
    setError(null);
    setLivePairs([]);
    setConversationId(null);
    setPersistenceEnabled(false);
    setPersistenceEphemeral(false);
    setConversationInitPending(false);
    setConversationInitFailed(false);
    requestGenerationRef.current += 1;
  }, []);

  const retryConversationInit = useCallback(() => {
    setConversationInitFailed(false);
    setConversationId(null);
    setPersistenceEnabled(false);
    setConversationInitNonce((n) => n + 1);
  }, []);

  // Account switch / logout: never leak prior account pending UI or async results.
  useEffect(() => {
    wipePersonalRetryState();
  }, [authUserId, wipePersonalRetryState]);

  useEffect(() => {
    mountedRef.current = true;
    startingRef.current = false;
    setStarting(false);
    setError(null);
    setLivePairs([]);
    setPersistenceEnabled(false);
    setPersistenceEphemeral(false);
    setConversationId(null);
    setConversationInitPending(false);
    setConversationInitFailed(false);
    pendingOpRef.current = null;
    setPendingQuestion(null);
    // Do not restore personal retry state until auth + ownership are resolved.
    return () => {
      mountedRef.current = false;
      requestGenerationRef.current++;
    };
  }, [sourceKey, isV2, v2Continuation, slug]);

  // 07J — hydrate server-owned personal history when authenticated + persistence on.
  // History load must not trigger AI generation or consume answer allowance.
  useEffect(() => {
    if (!isV2 || !v2Continuation || !isAuthReady || !isAuthenticated || !authUserId) {
      setConversationInitPending(false);
      return;
    }
    const generation = requestGenerationRef.current;
    const scopedUserId = authUserId;
    let cancelled = false;
    setConversationInitPending(true);
    setConversationInitFailed(false);
    (async () => {
      const resumed = await resumePersonalContinuation({
        slug,
        publicationVersion: v2Continuation.publicationVersion,
      });
      if (
        cancelled ||
        !mountedRef.current ||
        requestGenerationRef.current !== generation ||
        authUserIdRef.current !== scopedUserId
      ) {
        return;
      }
      if (resumed.ok) {
        setPersistenceEnabled(true);
        setPersistenceEphemeral(false);
        setConversationId(resumed.conversationId);
        setConversationInitPending(false);
        setConversationInitFailed(false);
        setLivePairs(
          resumed.pairs.map((p) => ({
            id: p.id,
            question: p.question,
            answer: p.answer,
            includeInProviderHistory: p.includeInProviderHistory,
          }))
        );
        const scope: PendingOpStorageScope = {
          userId: scopedUserId,
          conversationId: resumed.conversationId,
          slug,
          publicationVersion: v2Continuation.publicationVersion,
          contractHash: v2Continuation.contractHash ?? null,
        };
        const localStored = readPendingOpStorage(scope);
        const pending = resumed.unresolvedPending;
        const terminalIds = new Set(resumed.terminalOperationIds || []);
        if (pending && pending.executionState === 'pending') {
          const ids: PendingOpIdentity = {
            question: pending.question,
            clientUserMessageId: pending.clientUserMessageId,
            clientAssistantMessageId: pending.clientAssistantMessageId,
            clientOperationId: pending.clientOperationId,
          };
          pendingOpRef.current = ids;
          writePendingOpStorage(scope, ids);
          setPendingQuestion(pending.question);
          setError('Yanıt hazırlanıyor… Yeniden deneyebilirsin.');
        } else if (pending && pending.executionState === 'uncertain') {
          pendingOpRef.current = null;
          writePendingOpStorage(scope, null);
          setPendingQuestion(null);
          setError('Yanıt belirsiz kaldı.');
        } else if (localStored) {
          const completed = resumed.pairs.find(
            (p) => p.clientOperationId === localStored.clientOperationId
          );
          const terminalMatch = terminalIds.has(localStored.clientOperationId);
          if (completed || terminalMatch) {
            // Server completed or failed the operation; retire matching local retry only.
            pendingOpRef.current = null;
            writePendingOpStorage(scope, null);
            setPendingQuestion(null);
            setError(null);
          } else if (!pending) {
            // Server reports no pending and no terminal match — preserve local
            // identifiers only when the initial request may never have arrived.
            pendingOpRef.current = localStored;
            setPendingQuestion(localStored.question);
            setError('Yanıt alınamadı. Yeniden deneyebilirsin.');
          }
        }
      } else if (resumed.disabled) {
        // Explicit server flag-off — authenticated ephemeral (public endpoint).
        setPersistenceEnabled(false);
        setPersistenceEphemeral(true);
        setConversationId(null);
        setConversationInitPending(false);
        setConversationInitFailed(false);
        pendingOpRef.current = null;
        setPendingQuestion(null);
        setError(null);
      } else {
        // Network / unresolved init — NOT ephemeral; keep draft; controlled retry.
        setPersistenceEphemeral(false);
        setConversationInitPending(false);
        setConversationInitFailed(true);
        setError(resumed.message || 'Sohbet hazırlanamadı. Yeniden deneyebilirsin.');
      }
      // Network / indeterminate: conversationInitFailed covers soft failures above.
    })();
    return () => {
      cancelled = true;
    };
  }, [
    isV2,
    v2Continuation,
    isAuthReady,
    isAuthenticated,
    authUserId,
    slug,
    sourceKey,
    conversationInitNonce,
  ]);

  const continuePersonally = async (message: string) => {
    if (startingRef.current) return;
    startingRef.current = true;
    setStarting(true);
    setError(null);
    const generation = requestGenerationRef.current;
    const isCurrent = () => mountedRef.current && sourceRef.current === sourceKey && requestGenerationRef.current === generation;
    let handedOff = false;
    try {
      const result = await createMirrorSohbetSession(slug, { replaySelection });
      if (!isCurrent()) return;
      if (!result.ok) {
        setError(personalChatStartError(result));
        return;
      }
      const created = startMirrorGuestChat({ session: result.session, firstUserMessage: message });
      if (!created) { setError('Kişisel sohbet başlatılamadı. Sorun korundu; yeniden deneyebilirsin.'); return; }
      cancelYansiSpeech();
      trackSeedStart(slug);
      trackGuestConversationStarted(result.session.mirrorSlug, result.session.guestToken);
      router.push(`/standalone?chat=${encodeURIComponent(created.chatId)}&${MIRROR_GUEST_CHAT_REPLY_PARAM}=1`);
      handedOff = true;
    } catch {
      if (isCurrent()) setError('Kişisel sohbet başlatılamadı. Sorun korundu; yeniden deneyebilirsin.');
    } finally {
      if (isCurrent() && !handedOff) { startingRef.current = false; setStarting(false); }
    }
  };

  const continueV2 = useCallback(async (message: string) => {
    if (!v2Continuation || startingRef.current) return;
    const trimmed = message.trim();
    if (!trimmed) return;
    const generation = requestGenerationRef.current;
    const scopedUserId = authUserIdRef.current;
    const isCurrent = () =>
      mountedRef.current &&
      sourceRef.current === sourceKey &&
      requestGenerationRef.current === generation &&
      authUserIdRef.current === scopedUserId;

    // Auth unresolved (not yet ready) — never treat as confirmed anonymous.
    if (!isAuthReady) {
      setError('Oturum doğrulanıyor…');
      return;
    }
    // Token present but principal identity not yet resolved — block; keep draft.
    if (isAuthenticated && !scopedUserId) {
      setError('Oturum doğrulanıyor…');
      return;
    }
    // Authenticated persistent send requires a resolved conversation identity.
    // Explicit persistence-disabled (ephemeral) skips this gate and uses public.
    const needsPersistentConversation =
      isAuthenticated && Boolean(scopedUserId) && !persistenceEphemeral;
    if (needsPersistentConversation) {
      if (conversationInitPending || conversationInitFailed || !conversationId) {
        // Preserve typed question in the composer; do not dispatch.
        setError(
          conversationInitFailed
            ? 'Sohbet hazırlanamadı. Yeniden deneyebilirsin.'
            : 'Sohbet hazırlanıyor…'
        );
        return;
      }
    }

    startingRef.current = true;
    setStarting(true);
    setError(null);
    setPendingQuestion(trimmed);
    try {
      let result:
        | Awaited<ReturnType<typeof answerYansiV2Public>>
        | null = null;

      // Authenticated + persistence path: server-owned history (no client assistant trust).
      // Ephemeral flag-off uses the public endpoint below — never personal retry store.
      if (
        isAuthenticated &&
        persistenceEnabled &&
        !persistenceEphemeral &&
        conversationIdRef.current
      ) {
        if (!isAuthReady || !scopedUserId) {
          setError('Oturum doğrulanıyor…');
          return;
        }
        const prior = pendingOpRef.current;
        const reuse =
          prior &&
          prior.question === trimmed &&
          Boolean(prior.clientUserMessageId) &&
          Boolean(prior.clientAssistantMessageId) &&
          Boolean(prior.clientOperationId);
        const nonce = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
        const ids: PendingOpIdentity = reuse
          ? prior
          : {
              question: trimmed,
              clientUserMessageId: `u-${nonce}`,
              clientAssistantMessageId: `a-${nonce}`,
              clientOperationId: `op-${nonce}`,
            };
        rememberPendingOp(ids);
        const persisted = await answerPersonalContinuation({
          slug,
          publicationVersion: v2Continuation.publicationVersion,
          question: trimmed,
          clientUserMessageId: ids.clientUserMessageId,
          clientAssistantMessageId: ids.clientAssistantMessageId,
          clientOperationId: ids.clientOperationId,
        });
        if (!isCurrent()) return;
        if ('disabled' in persisted && persisted.disabled) {
          setPersistenceEnabled(false);
          setPersistenceEphemeral(true);
          clearPendingOp();
          // Fall through to public ephemeral answer.
        } else if ('pending' in persisted && persisted.pending) {
          // Successful HTTP reporting pending — keep retry identity; do not redispatch.
          setPersistenceEnabled(true);
          setError(persisted.message);
          return;
        } else if ('uncertain' in persisted && persisted.uncertain) {
          // Terminal uncertain — retire retry identity; do not auto-redispatch.
          setPersistenceEnabled(true);
          clearPendingOp();
          setPendingQuestion(null);
          setError(persisted.message);
          return;
        } else if (
          persisted.ok === false &&
          !('disabled' in persisted && persisted.disabled) &&
          'message' in persisted
        ) {
          // Network / soft errors: preserve unresolved identity for retry.
          setError(persisted.message);
          return;
        } else if (persisted.ok) {
          setPersistenceEnabled(true);
          clearPendingOp();
          result = persisted;
        }
      }

      if (!result) {
        // Anonymous / flag-off: existing ephemeral public answer (no permanent anon store).
        const history: YansiV2AnswerHistoryTurn[] = [
          ...v2Continuation.seedHistory,
          ...livePairsRef.current
            .filter((pair) => pair.includeInProviderHistory)
            .flatMap((pair) => [
              { role: 'user' as const, content: pair.question },
              { role: 'assistant' as const, content: pair.answer },
            ]),
        ];
        result = await answerYansiV2Public({
          slug,
          publicationVersion: v2Continuation.publicationVersion,
          question: trimmed,
          history,
        });
      }

      if (!isCurrent()) return;
      if (!result.ok) {
        setError(result.message);
        return;
      }
      // Soft gates (quota/budget/flag_off) show copy but must not enter history.
      if (!result.appendToLiveHistory) {
        clearPendingOp();
        setError(result.assistantAnswer);
        setPendingQuestion(null);
        return;
      }
      cancelYansiSpeech();
      trackSeedStart(slug);
      const id = `v2-live:${slug}:pv${result.publicationVersion}:${livePairsRef.current.length + 1}`;
      const attributionKind =
        'segments' in result && Array.isArray((result as { segments?: unknown }).segments)
          ? (() => {
              const segs = (result as { segments?: Array<{ kind?: string }> }).segments || [];
              const first = segs.find((s) => s && typeof s.kind === 'string');
              return first?.kind || null;
            })()
          : null;
      setLivePairs((prev) => [
        ...prev,
        {
          id,
          question: trimmed,
          answer: result.assistantAnswer,
          includeInProviderHistory: result.includeInProviderHistory,
          answerPolicyMode: 'answerPolicyMode' in result ? result.answerPolicyMode ?? null : null,
          attributionKind,
        },
      ]);
      clearPendingOp();
      setPendingQuestion(null);
    } catch {
      if (isCurrent()) {
        // Preserve unresolved identity for equivalent retry after lost response.
        setError('Yanıt alınamadı. Yeniden deneyebilirsin.');
      }
    } finally {
      if (isCurrent()) {
        startingRef.current = false;
        setStarting(false);
      }
    }
  }, [
    slug,
    sourceKey,
    v2Continuation,
    isAuthenticated,
    isAuthReady,
    persistenceEnabled,
    persistenceEphemeral,
    conversationId,
    conversationInitPending,
    conversationInitFailed,
    rememberPendingOp,
    clearPendingOp,
  ]);

  // Submission readiness (V2):
  // auth unresolved → blocked;
  // confirmed anonymous → enabled (public);
  // authenticated + unresolved/pending/failed/authz denial → blocked;
  // authenticated + persistence explicitly disabled → enabled (public);
  // authenticated + persistent ready → enabled (personal).
  const confirmedAnonymous = isAuthReady && !isAuthenticated;
  const confirmedAuthenticated = isAuthReady && isAuthenticated && Boolean(authUserId);
  const authConversationReady =
    !isV2 ||
    confirmedAnonymous ||
    (confirmedAuthenticated &&
      (persistenceEphemeral ||
        (Boolean(conversationId) &&
          persistenceEnabled &&
          !conversationInitPending &&
          !conversationInitFailed)));

  const handleSend = (message: string) => {
    if (isV2) {
      void continueV2(message);
      return;
    }
    void continuePersonally(message);
  };

  const handleRetry = () => {
    const q = pendingQuestion;
    if (!q || startingRef.current) return;
    void continueV2(q);
  };

  // Live thread is separate from frozen MessageList — never mutates published turns.
  const liveMessages: MessageListMessage[] = [
    ...livePairs.flatMap((pair) => [
      { id: `${pair.id}:user`, text: pair.question, isUser: true as const },
      { id: `${pair.id}:assistant`, text: pair.answer, isUser: false as const },
    ]),
    // Keep the in-flight / failed question visible until it lands in livePairs.
    ...(pendingQuestion
      ? [{ id: `v2-pending:${slug}:user`, text: pendingQuestion, isUser: true as const }]
      : []),
  ];

  return <div
    className={`yansi-desktop-experience saina-main${mobile ? ' yansi-mobile-experience' : ''}`}
    data-testid="yansi-desktop-experience"
    data-reading-mode={reading.mode}
    data-yansi-continuation={isV2 ? 'v2_public_answer' : 'v1_sohbet'}
    data-yansi-publication-version={isV2 ? v2Continuation.publicationVersion : undefined}
  >
    {!mobile ? <SainaCinematicScene sceneImageUrl={sceneImageUrl} preserveFrame={preserveBrandFrame} /> : null}
    <div className="saina-main-body saina-desktop-chat-layout">
      <SainaDesktopChatLayout replay scrollRef={scrollRef}
        header={<>
          <div data-testid="yansi-desktop-identity" data-yansi-author-id={identity.authorUserId} data-yansi-avatar-authority="canonical-profile">
            {mobile ? <h2 className="yansi-mobile-experience-title">{identity.title}</h2> : <SainaHeroScene title={identity.title} displayName={identity.displayName} userId={identity.authorUserId}
              avatarUrl={identity.avatarUrl} avatarCacheBust={identity.avatarRevision ?? undefined}
              honorificId={identity.honorific ? resolvePublicHonorificId(identity.honorific) : null} honorificLabel={identity.honorific}
              metaTimeLabel={identity.timeLabel} metaTypeLabel={identity.businessLabel || "Yansı"} />}
          </div>
        </>}
        messages={<div className="yansi-public-reading" data-testid="yansi-public-reading"
          data-reading-mode={reading.mode} data-reading-spacing={reading.spacing}
          style={{ '--yansi-reading-size': `${reading.fontSize}px` } as CSSProperties}>
          {messages}
          {isV2 && liveMessages.length > 0 ? (
            <div data-testid="yansi-v2-live-thread" data-yansi-live-count={livePairs.length}>
              <MessageList
                messages={liveMessages}
                variant="saina"
                autoScroll={false}
                isLoading={starting && !!pendingQuestion}
                ezaVisibilityEnabled={false}
                renderMessageBody={(message) => {
                  const pair = !message.isUser
                    ? livePairs.find((p) => message.id.startsWith(`${p.id}:`))
                    : undefined;
                  return (
                    <div
                      data-yansi-answer-policy-mode={pair?.answerPolicyMode || undefined}
                      data-yansi-attribution-kind={pair?.attributionKind || undefined}
                    >
                      <SainaMessageBody
                        message={message.text}
                        role={message.isUser ? 'user' : 'ai'}
                      />
                      {!message.isUser && pair?.attributionKind ? (
                        <FlexibleAnswerAttribution kind={pair.attributionKind} />
                      ) : null}
                    </div>
                  );
                }}
              />
            </div>
          ) : null}
        </div>}
        action={<>
          {replayAction}
          {conversationInitPending && isV2 && isAuthenticated ? (
            <p
              className="text-center text-sm text-[#e8dfd0]/80"
              data-testid="yansi-conversation-init-loading"
            >
              Sohbet hazırlanıyor…
            </p>
          ) : null}
          {error ? (
            <div className="flex flex-col items-center gap-2" data-testid="yansi-personal-chat-error-wrap">
              <p role="alert" data-testid="yansi-personal-chat-error">{error}</p>
              {isV2 && conversationInitFailed ? (
                <button
                  type="button"
                  className="rounded-full border border-white/20 px-4 py-2 text-sm text-[#e8dfd0]"
                  data-testid="yansi-conversation-init-retry"
                  onClick={retryConversationInit}
                >
                  Yeniden dene
                </button>
              ) : null}
              {isV2 && pendingQuestion && !conversationInitFailed ? (
                <button
                  type="button"
                  className="rounded-full border border-white/20 px-4 py-2 text-sm text-[#e8dfd0]"
                  data-testid="yansi-v2-continue-retry"
                  onClick={handleRetry}
                  disabled={starting || !authConversationReady}
                >
                  Yeniden dene
                </button>
              ) : null}
            </div>
          ) : null}
        </>}
        composer={allowPersonalContinue ? (
          <SainaComposer
            key={sourceKey}
            onSend={handleSend}
            isLoading={starting}
            lockSubmit={isV2 && !authConversationReady}
            preserveDraftOnSend={isV2 ? false : true}
            placeholderText={mobile ? 'Kendi merakınla devam et...' : undefined}
          />
        ) : null}
      />
    </div>
  </div>;
}
