/**
 * 08A.1 — Business simple creation + direct publication client.
 * Calls `/api/business-direct/*` — never simulates Corporate review/approve.
 *
 * Local fixture body `allowFixture` is only sent when
 * `NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE=true`. URL query params alone never enable it.
 */

import { getApiUrl } from '@/lib/apiUrl';
import { getAuthToken } from '@/lib/eza/authTokenStore';
import { BusinessApiError } from '@/lib/eza/businessYansi';
import type {
  YansiV2ConversationDraftDto,
  YansiV2ConversationPublishResult,
  YansiV2ImagePublishResult,
} from '@/lib/eza/businessYansi';

/** Server-gated local fixture — never derived from `?finalUx=` alone. */
export function localBusinessFixtureAllowed(): boolean {
  return (
    process.env.NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE === 'true' ||
    process.env.NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE === '1'
  );
}

function fixtureBody(extra: Record<string, unknown> = {}): Record<string, unknown> {
  if (!localBusinessFixtureAllowed()) return { ...extra };
  return { ...extra, allowFixture: true };
}

async function businessDirectRequest<T>(
  path: string,
  method = 'GET',
  body?: unknown
): Promise<T> {
  const token = getAuthToken();
  if (!token) throw new Error('Business yönetimi için giriş yapmalısın.');
  let response: Response;
  try {
    response = await fetch(getApiUrl().replace(/\/$/, '') + '/api/business-direct' + path, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      cache: 'no-store',
    });
  } catch {
    throw new BusinessApiError(0, 'network_error');
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new BusinessApiError(response.status, data?.detail ?? null);
  }
  return response.json();
}

export type BusinessDirectStatus = {
  simpleCreation: Record<string, unknown>;
  directPublicationEnabled: boolean;
  businessPublicOnboardingEnabled?: boolean;
  flexibleLiveAnswersEnabled?: boolean;
  v21WriterActivationEnabled?: boolean;
  finalUxBackendReady?: boolean;
  activationConfigurationError?: string | null;
  confirmationKind: string;
  localFixtureOverrideAuthorized?: boolean;
};

/** Public readiness probe — no auth (status is fail-closed diagnostics). */
export async function fetchBusinessDirectStatus(): Promise<BusinessDirectStatus> {
  let response: Response;
  try {
    response = await fetch(getApiUrl().replace(/\/$/, '') + '/api/business-direct/status', {
      method: 'GET',
      cache: 'no-store',
    });
  } catch {
    throw new BusinessApiError(0, 'network_error');
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new BusinessApiError(response.status, data?.detail ?? null);
  }
  return response.json();
}

export type PrepareSourcesResult = {
  knowledgeSourcePins?: Array<{ knowledgeVersionId: string; expectedRevision: number }>;
  preparedSources?: unknown[];
  knowledgePoolMandatory?: boolean;
  [key: string]: unknown;
};

/** POST /api/business-direct/{id}/sources/prepare */
export async function prepareBusinessSources(
  businessId: string,
  input: {
    creatorText?: string | null;
    documentText?: string | null;
    title?: string | null;
    existingKnowledgeVersionIds?: string[];
    brandAssetIds?: string[];
    /** Same convention as prepare-upload / bind-observations — retries reuse the key. */
    idempotencyKey?: string | null;
  }
): Promise<PrepareSourcesResult> {
  return businessDirectRequest(
    `/${businessId}/sources/prepare`,
    'POST',
    fixtureBody({
      creatorText: input.creatorText || undefined,
      documentText: input.documentText || undefined,
      title: input.title || undefined,
      existingKnowledgeVersionIds: input.existingKnowledgeVersionIds || [],
      brandAssetIds: input.brandAssetIds || [],
      idempotencyKey: (input.idempotencyKey ?? '').trim() || undefined,
    })
  );
}

/** POST /api/business-direct/{id}/sources/prepare-upload (PDF multipart) */
export async function prepareBusinessSourcesPdfUpload(
  businessId: string,
  input: {
    pdf: File;
    creatorText?: string;
    title?: string;
    /** Optional logical operation id — same convention as direct-publish idempotencyKey. */
    idempotencyKey?: string | null;
  }
): Promise<PrepareSourcesResult> {
  const token = getAuthToken();
  if (!token) throw new Error('Business yönetimi için giriş yapmalısın.');
  const body = new FormData();
  body.append('pdf', input.pdf);
  if (input.creatorText) body.append('creatorText', input.creatorText);
  if (input.title) body.append('title', input.title);
  const op = (input.idempotencyKey ?? '').trim();
  if (op) body.append('idempotencyKey', op);
  if (localBusinessFixtureAllowed()) body.append('allowFixture', 'true');
  let response: Response;
  try {
    response = await fetch(
      getApiUrl().replace(/\/$/, '') + `/api/business-direct/${businessId}/sources/prepare-upload`,
      {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        body,
        cache: 'no-store',
      }
    );
  } catch {
    throw new BusinessApiError(0, 'network_error');
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new BusinessApiError(response.status, data?.detail ?? null);
  }
  return response.json();
}

/** POST /api/business-direct/{id}/drafts — simple creation draft (not Corporate studio rename). */
export async function createBusinessSimpleDraft(
  businessId: string,
  input: {
    title: string;
    summary?: string | null;
    turns: unknown[];
    knowledgeSources?: unknown[] | null;
    knowledgeNotes?: string[] | null;
    coverAssetId?: string | null;
    coverAssetRevision?: number | null;
  }
): Promise<YansiV2ConversationDraftDto & { creationPath?: string }> {
  return businessDirectRequest(`/${businessId}/drafts`, 'POST', fixtureBody({
    title: input.title,
    summary: input.summary || undefined,
    turns: input.turns,
    knowledgeSources: input.knowledgeSources || undefined,
    knowledgeNotes: input.knowledgeNotes || undefined,
    coverAssetId: input.coverAssetId || undefined,
    coverAssetRevision: input.coverAssetRevision ?? undefined,
  }));
}

/** POST /api/business-direct/{id}/ai/proposals/apply */
export async function applyBusinessDirectAiProposal(
  businessId: string,
  input: {
    generationId: string;
    draftId?: string | null;
    expectedRevision?: number | null;
  }
): Promise<{ draft: YansiV2ConversationDraftDto; creationPath?: string; published?: boolean }> {
  return businessDirectRequest(`/${businessId}/ai/proposals/apply`, 'POST', fixtureBody({
    generationId: input.generationId,
    draftId: input.draftId || undefined,
    expectedRevision: input.expectedRevision ?? undefined,
  }));
}

/** POST /api/business-direct/{id}/drafts/{draftId}/publish — creator direct, no Corporate review. */
export async function publishBusinessDirectConversation(
  businessId: string,
  draftId: string,
  input: {
    expectedDraftRevision?: number | null;
    slug?: string | null;
    nodeId?: string | null;
    expectedCurrentVersion?: number | null;
    idempotencyKey?: string | null;
  }
): Promise<YansiV2ConversationPublishResult & { publicationPath?: string; receiptId?: string }> {
  const body = fixtureBody({
    expectedDraftRevision: input.expectedDraftRevision ?? undefined,
    slug: (input.slug ?? '').trim() || undefined,
    nodeId: input.nodeId || undefined,
    expectedCurrentVersion: input.expectedCurrentVersion ?? undefined,
    idempotencyKey: (input.idempotencyKey ?? '').trim() || undefined,
  });
  return businessDirectRequest(`/${businessId}/drafts/${draftId}/publish`, 'POST', body);
}

/** POST /api/business-direct/{id}/image-publications */
export async function publishBusinessDirectImage(
  businessId: string,
  input: {
    assetId: string;
    expectedAssetRevision: number;
    title: string;
    description?: string | null;
    knowledgeNotes?: string[] | null;
    knowledgeSources?: unknown[] | null;
    slug?: string | null;
    nodeId?: string | null;
    expectedCurrentVersion?: number | null;
    idempotencyKey?: string | null;
  }
): Promise<YansiV2ImagePublishResult & { publicationPath?: string; receiptId?: string }> {
  const body = fixtureBody({
    assetId: input.assetId,
    expectedAssetRevision: input.expectedAssetRevision,
    title: input.title,
    description: input.description || undefined,
    knowledgeNotes: input.knowledgeNotes || undefined,
    knowledgeSources: input.knowledgeSources || undefined,
    slug: (input.slug ?? '').trim() || undefined,
    nodeId: input.nodeId || undefined,
    expectedCurrentVersion: input.expectedCurrentVersion ?? undefined,
    idempotencyKey: (input.idempotencyKey ?? '').trim() || undefined,
  });
  return businessDirectRequest(`/${businessId}/image-publications`, 'POST', body);
}

/** POST /api/business-direct/{id}/sources/bind-observations — ready observation → private pins. */
export async function bindBusinessMediaObservations(
  businessId: string,
  input: {
    assetIds: string[];
    title?: string | null;
    skipMissing?: boolean;
    idempotencyKey?: string | null;
  },
): Promise<PrepareSourcesResult & { skipped?: unknown[]; aiObservationsAreVerifiedFacts?: boolean }> {
  return businessDirectRequest(`/${businessId}/sources/bind-observations`, 'POST', fixtureBody({
    assetIds: input.assetIds || [],
    title: input.title || undefined,
    skipMissing: input.skipMissing !== false,
    idempotencyKey: (input.idempotencyKey ?? '').trim() || undefined,
  }));
}

/** Inventory of endpoints the final Business UX must use. */
export const BUSINESS_FINAL_UX_API_INVENTORY = {
  prepareSources: 'POST /api/business-direct/{businessId}/sources/prepare',
  preparePdfUpload: 'POST /api/business-direct/{businessId}/sources/prepare-upload',
  bindObservations: 'POST /api/business-direct/{businessId}/sources/bind-observations',
  createSimpleDraft: 'POST /api/business-direct/{businessId}/drafts',
  applyAiProposal: 'POST /api/business-direct/{businessId}/ai/proposals/apply',
  directPublishConversation: 'POST /api/business-direct/{businessId}/drafts/{draftId}/publish',
  directPublishImage: 'POST /api/business-direct/{businessId}/image-publications',
  /** Still used for V2 AI propose/poll (existing studio proposal service). */
  v2ConversationProposal: 'POST /api/business-yansi/{businessId}/v2/conversation-proposals',
  /** Image upload to brand library (existing asset API). */
  brandImageUpload: 'POST /api/business-yansi/{businessId}/assets (multipart)',
  mediaObservationStatus: 'GET /api/business-yansi/{businessId}/assets/{assetId}/observation',
  forbiddenSilentReview: 'POST .../v2/conversation-drafts/{id}/transition target=review',
  forbiddenSilentApprove: 'POST .../v2/conversation-drafts/{id}/transition target=approved',
  forbiddenLegacyV2Publish: 'POST .../v2/conversation-drafts/{id}/publish',
} as const;
