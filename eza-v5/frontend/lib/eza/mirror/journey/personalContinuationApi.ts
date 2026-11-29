/**
 * 07J — authenticated personal Yansı V2 continuation persistence client.
 * Falls back gracefully when persistence activation is off (403).
 */

import { buildApiUrl } from '@/lib/apiUrl';
import { getToken } from '@/lib/auth';
import {
  parseYansiV2AnswerResponse,
  type YansiV2AnswerResult,
} from '@/lib/eza/mirror/journey/answerYansiV2Public';

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

function errorCode(data: unknown, fallback: string): string {
  if (!isRecord(data)) return fallback;
  const detail = data.detail;
  if (isRecord(detail) && typeof detail.code === 'string') return detail.code;
  if (typeof detail === 'string') return detail;
  if (typeof data.code === 'string') return data.code;
  return fallback;
}

function authHeaders(): HeadersInit {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    'Content-Type': 'application/json',
  };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

export type PersonalContinuationLivePair = {
  id: string;
  question: string;
  answer: string;
  includeInProviderHistory: boolean;
};

export type PersonalContinuationResumeOk = {
  ok: true;
  conversationId: string;
  publicationVersion: number;
  pairs: PersonalContinuationLivePair[];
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
  if (!getToken()) {
    return { ok: false, disabled: true, code: 'unauthenticated' };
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
    if (resumeRes.status === 403) {
      const code = errorCode(resumeData, 'personal_continuation_persistence_disabled');
      return { ok: false, disabled: true, code };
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
    if (histRes.status === 403) {
      return {
        ok: false,
        disabled: true,
        code: errorCode(histData, 'personal_continuation_persistence_disabled'),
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
      if (
        !q ||
        !a ||
        execState === 'failed' ||
        execState === 'pending' ||
        execState === 'uncertain'
      ) {
        i += 2;
        continue;
      }
      const answerStatus =
        typeof asst.answerStatus === 'string' ? asst.answerStatus : 'answered';
      pairs.push({
        id: `v2-persisted:${conversationId}:${typeof asst.clientMessageId === 'string' ? asst.clientMessageId : i}`,
        question: q,
        answer: a,
        includeInProviderHistory: answerStatus === 'answered',
      });
      i += 2;
    }

    return {
      ok: true,
      conversationId,
      publicationVersion,
      pairs,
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

/** Persist + answer when auth + activation allow; otherwise signal disabled. */
export async function answerPersonalContinuation(input: {
  slug: string;
  publicationVersion: number;
  question: string;
  clientUserMessageId: string;
  clientAssistantMessageId: string;
}): Promise<YansiV2AnswerResult | { ok: false; disabled: true; code: string }> {
  const slug = (input.slug || '').trim().toLowerCase();
  const question = (input.question || '').trim();
  if (!slug || !question || !getToken()) {
    return { ok: false, disabled: true, code: 'unauthenticated' };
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
      }),
    });
    let data: unknown = null;
    try {
      data = await response.json();
    } catch {
      data = null;
    }
    if (response.status === 403) {
      return {
        ok: false,
        disabled: true,
        code: errorCode(data, 'personal_continuation_persistence_disabled'),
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
