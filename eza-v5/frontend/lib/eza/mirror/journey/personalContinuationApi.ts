/**
 * 07J — authenticated personal Yansı V2 continuation persistence client.
 * Ephemeral fallback only when the server affirmatively reports the canonical
 * persistence-disabled code — never from bare HTTP 403 / auth / network noise.
 */

import { buildApiUrl } from '@/lib/apiUrl';
import { getAuthToken } from '@/lib/eza/authTokenStore';
import {
  parseYansiV2AnswerResponse,
  type YansiV2AnswerResult,
} from '@/lib/eza/mirror/journey/answerYansiV2Public';

/** Canonical backend activation-off code (see personal_continuation.require_persistence). */
export const PERSONAL_CONTINUATION_PERSISTENCE_DISABLED =
  'personal_continuation_persistence_disabled';

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/**
 * Permissive extractor for controlled error *messages* only.
 * Must never authorize persistence-disabled ephemeral fallback.
 */
function extractErrorCode(data: unknown): string | null {
  if (!isRecord(data)) return null;
  const detail = data.detail;
  if (isRecord(detail) && typeof detail.code === 'string' && detail.code.trim()) {
    return detail.code.trim();
  }
  if (typeof detail === 'string' && detail.trim()) return detail.trim();
  if (typeof data.code === 'string' && data.code.trim()) return data.code.trim();
  return null;
}

function errorCode(data: unknown, fallback: string): string {
  return extractErrorCode(data) || fallback;
}

/**
 * Strict persistence-disabled authorization (backend `_map_personal_errors`):
 * HTTP 403 + non-array JSON object body + nested object detail.code exact match.
 * No trim / case / coerce; top-level code and string detail never authorize fallback.
 */
function isPersistenceDisabledResponse(status: number, data: unknown): boolean {
  if (status !== 403) return false;
  if (!isRecord(data)) return false;
  const detail = data.detail;
  if (!isRecord(detail)) return false;
  return detail.code === PERSONAL_CONTINUATION_PERSISTENCE_DISABLED;
}

function authHeaders(): HeadersInit {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    'Content-Type': 'application/json',
  };
  // BiligN / Standalone session lives in authTokenStore (localStorage eza_token),
  // not the legacy Cookies access_token used by @/lib/auth.getToken.
  const token = getAuthToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

export type PersonalContinuationLivePair = {
  id: string;
  question: string;
  answer: string;
  includeInProviderHistory: boolean;
  clientUserMessageId?: string;
  clientAssistantMessageId?: string;
  clientOperationId?: string;
};

/** Unresolved server-owned operation identity for retry / refresh restore. */
export type PersonalContinuationUnresolvedPending = {
  question: string;
  clientUserMessageId: string;
  clientAssistantMessageId: string;
  clientOperationId: string;
  executionState: 'pending' | 'uncertain';
  dispatchBoundary: boolean;
};

export type PersonalContinuationResumeOk = {
  ok: true;
  conversationId: string;
  publicationVersion: number;
  pairs: PersonalContinuationLivePair[];
  unresolvedPending: PersonalContinuationUnresolvedPending | null;
  /**
   * Terminal operation ids (completed / failed / uncertain) for retiring
   * matching local retry identities without dropping unrelated drafts.
   */
  terminalOperationIds: string[];
  disabled: false;
};

export type PersonalContinuationResumeDisabled = {
  ok: false;
  disabled: true;
  code: string;
};

export type PersonalContinuationResumeErr = {
  ok: false;
  disabled: false;
  code: string;
  message: string;
};

export type PersonalContinuationResumeResult =
  | PersonalContinuationResumeOk
  | PersonalContinuationResumeDisabled
  | PersonalContinuationResumeErr;

/** Resume owned thread + hydrate public-safe Q/A pairs (no AI). */
export async function resumePersonalContinuation(input: {
  slug: string;
  publicationVersion: number;
}): Promise<PersonalContinuationResumeResult> {
  const slug = (input.slug || '').trim().toLowerCase();
  const publicationVersion = input.publicationVersion;
  if (!slug || !Number.isInteger(publicationVersion) || publicationVersion < 1) {
    return { ok: false, disabled: false, code: 'invalid_request', message: 'Geçersiz istek.' };
  }
  if (!getAuthToken()) {
    return {
      ok: false,
      disabled: false,
      code: 'unauthenticated',
      message: 'Oturum gerekli.',
    };
  }

  const resumeUrl = buildApiUrl(
    `/api/business-yansi/v2/public/${encodeURIComponent(slug)}/personal-continuation/resume`
  );
  try {
    const resumeRes = await fetch(resumeUrl, {
      method: 'POST',
      headers: authHeaders(),
      cache: 'no-store',
      body: JSON.stringify({ publicationVersion }),
    });
    let resumeData: unknown = null;
    try {
      resumeData = await resumeRes.json();
    } catch {
      resumeData = null;
    }
    if (isPersistenceDisabledResponse(resumeRes.status, resumeData)) {
      return {
        ok: false,
        disabled: true,
        code: PERSONAL_CONTINUATION_PERSISTENCE_DISABLED,
      };
    }
    if (!resumeRes.ok || !isRecord(resumeData)) {
      return {
        ok: false,
        disabled: false,
        code: errorCode(resumeData, `http_${resumeRes.status}`),
        message: 'Sohbet yüklenemedi.',
      };
    }
    const thread = isRecord(resumeData.thread) ? resumeData.thread : null;
    const conversationId = thread && typeof thread.id === 'string' ? thread.id : '';
    if (!conversationId) {
      return {
        ok: false,
        disabled: false,
        code: 'invalid_response',
        message: 'Sohbet yüklenemedi.',
      };
    }

    const histUrl = buildApiUrl(
      `/api/business-yansi/v2/personal-continuation/${encodeURIComponent(conversationId)}`
    );
    const histRes = await fetch(histUrl, {
      method: 'GET',
      headers: authHeaders(),
      cache: 'no-store',
    });
    let histData: unknown = null;
    try {
      histData = await histRes.json();
    } catch {
      histData = null;
    }
    if (isPersistenceDisabledResponse(histRes.status, histData)) {
      return {
        ok: false,
        disabled: true,
        code: PERSONAL_CONTINUATION_PERSISTENCE_DISABLED,
      };
    }
    if (!histRes.ok || !isRecord(histData)) {
      return {
        ok: false,
        disabled: false,
        code: errorCode(histData, `http_${histRes.status}`),
        message: 'Geçmiş yüklenemedi.',
      };
    }

    const messages = Array.isArray(histData.messages) ? histData.messages : [];
    const pairs: PersonalContinuationLivePair[] = [];
    const terminalOperationIds: string[] = [];
    let unresolvedPending: PersonalContinuationUnresolvedPending | null = null;
    for (let i = 0; i < messages.length - 1; ) {
      const user = messages[i];
      const asst = messages[i + 1];
      if (!isRecord(user) || !isRecord(asst) || user.role !== 'user' || asst.role !== 'assistant') {
        i += 1;
        continue;
      }
      const q = typeof user.content === 'string' ? user.content.trim() : '';
      const a = typeof asst.content === 'string' ? asst.content.trim() : '';
      const execState = typeof asst.executionState === 'string' ? asst.executionState : '';
      const userMid =
        typeof user.clientMessageId === 'string' ? user.clientMessageId : '';
      const asstMid =
        typeof asst.clientMessageId === 'string' ? asst.clientMessageId : '';
      const opId =
        typeof asst.operationId === 'string'
          ? asst.operationId
          : isRecord(asst.identity) && typeof asst.identity.operationId === 'string'
            ? asst.identity.operationId
            : '';
      if (execState === 'pending' || execState === 'uncertain') {
        if (q && userMid && asstMid && opId) {
          unresolvedPending = {
            question: q,
            clientUserMessageId: userMid,
            clientAssistantMessageId: asstMid,
            clientOperationId: opId,
            executionState: execState,
            dispatchBoundary: Boolean(asst.dispatchBoundary),
          };
        }
        // Uncertain is terminal for display: surface the server text without retry ids.
        if (execState === 'uncertain') {
          if (opId) terminalOperationIds.push(opId);
          if (q && a) {
            pairs.push({
              id: `v2-persisted:${conversationId}:${asstMid || i}`,
              question: q,
              answer: a,
              includeInProviderHistory: false,
              clientOperationId: opId || undefined,
            });
          }
        }
        i += 2;
        continue;
      }
      if (execState === 'failed') {
        if (opId) terminalOperationIds.push(opId);
        i += 2;
        continue;
      }
      if (!q || !a) {
        i += 2;
        continue;
      }
      const answerStatus =
        typeof asst.answerStatus === 'string' ? asst.answerStatus : 'answered';
      const completedOp =
        typeof asst.operationId === 'string'
          ? asst.operationId
          : isRecord(asst.identity) && typeof asst.identity.operationId === 'string'
            ? asst.identity.operationId
            : '';
      if (completedOp) terminalOperationIds.push(completedOp);
      pairs.push({
        id: `v2-persisted:${conversationId}:${typeof asst.clientMessageId === 'string' ? asst.clientMessageId : i}`,
        question: q,
        answer: a,
        includeInProviderHistory: answerStatus === 'answered',
        clientUserMessageId: userMid || undefined,
        clientAssistantMessageId: asstMid || undefined,
        clientOperationId: completedOp || undefined,
      });
      i += 2;
    }

    return {
      ok: true,
      conversationId,
      publicationVersion,
      pairs,
      unresolvedPending,
      terminalOperationIds,
      disabled: false,
    };
  } catch {
    return {
      ok: false,
      disabled: false,
      code: 'network_error',
      message: 'Bağlantı kurulamadı.',
    };
  }
}

export type PersonalContinuationAnswerPending = {
  ok: false;
  pending: true;
  executionState: 'pending';
  code: 'execution_pending';
  message: string;
};

export type PersonalContinuationAnswerUncertain = {
  ok: false;
  uncertain: true;
  executionState: 'uncertain';
  code: 'provider_uncertain';
  message: string;
};

/** Persist + answer when auth + activation allow; otherwise signal disabled. */
export async function answerPersonalContinuation(input: {
  slug: string;
  publicationVersion: number;
  question: string;
  clientUserMessageId: string;
  clientAssistantMessageId: string;
  clientOperationId?: string;
}): Promise<
  | YansiV2AnswerResult
  | { ok: false; disabled: true; code: string }
  | PersonalContinuationAnswerPending
  | PersonalContinuationAnswerUncertain
> {
  const slug = (input.slug || '').trim().toLowerCase();
  const question = (input.question || '').trim();
  if (!slug || !question) {
    return {
      ok: false,
      code: 'invalid_request',
      status: 400,
      message: 'Geçersiz istek.',
    };
  }
  if (!getAuthToken()) {
    return {
      ok: false,
      code: 'unauthenticated',
      status: 401,
      message: 'Oturum gerekli.',
    };
  }

  const url = buildApiUrl(
    `/api/business-yansi/v2/public/${encodeURIComponent(slug)}/personal-continuation/answer`
  );
  try {
    const response = await fetch(url, {
      method: 'POST',
      headers: authHeaders(),
      cache: 'no-store',
      body: JSON.stringify({
        publicationVersion: input.publicationVersion,
        question,
        clientUserMessageId: input.clientUserMessageId,
        clientAssistantMessageId: input.clientAssistantMessageId,
        ...(input.clientOperationId
          ? { clientOperationId: input.clientOperationId }
          : {}),
      }),
    });
    let data: unknown = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (isPersistenceDisabledResponse(response.status, data)) {
      return {
        ok: false,
        disabled: true,
        code: PERSONAL_CONTINUATION_PERSISTENCE_DISABLED,
      };
    }
    if (!response.ok) {
      return {
        ok: false,
        code: errorCode(data, `http_${response.status}`),
        status: response.status,
        message: 'Yanıt alınamadı. Yeniden deneyebilirsin.',
      };
    }
    const execState =
      isRecord(data) && typeof data.executionState === 'string'
        ? data.executionState
        : '';
    if (execState === 'pending') {
      const answer = isRecord(data) && isRecord(data.answer) ? data.answer : null;
      const msg =
        (answer &&
          (typeof answer.assistantAnswer === 'string'
            ? answer.assistantAnswer
            : typeof answer.assistant_answer === 'string'
              ? answer.assistant_answer
              : '')) ||
        'Yanıt hazırlanıyor…';
      return {
        ok: false,
        pending: true,
        executionState: 'pending',
        code: 'execution_pending',
        message: msg,
      };
    }
    if (execState === 'uncertain') {
      const answer = isRecord(data) && isRecord(data.answer) ? data.answer : null;
      const msg =
        (answer &&
          (typeof answer.assistantAnswer === 'string'
            ? answer.assistantAnswer
            : typeof answer.assistant_answer === 'string'
              ? answer.assistant_answer
              : '')) ||
        'Yanıt belirsiz kaldı.';
      return {
        ok: false,
        uncertain: true,
        executionState: 'uncertain',
        code: 'provider_uncertain',
        message: msg,
      };
    }
    // Normalize nested answer envelope to public parse shape.
    const answer = isRecord(data) && isRecord(data.answer) ? data.answer : data;
    return parseYansiV2AnswerResponse(answer, input.publicationVersion);
  } catch {
    return {
      ok: false,
      code: 'network_error',
      status: 0,
      message: 'Bağlantı kurulamadı. Yeniden deneyebilirsin.',
    };
  }
}
