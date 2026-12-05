/**
 * 08A.9 — FINAL_UX minimal composer orchestration (client-side).
 * Sequences prepare → upload/link → observation wait → propose → apply.
 * Does not invent video understanding; keeps creator prompt separate from media observations.
 */

export type ComposerAttachmentKind = 'image' | 'video' | 'pdf' | 'library' | 'knowledge';

export type ComposerAttachment = {
  localId: string;
  kind: ComposerAttachmentKind;
  label: string;
  /** Fresh upload file (image/video/pdf). */
  file?: File | null;
  /** Existing library asset. */
  assetId?: string | null;
  assetRevision?: number | null;
  /** Knowledge pool version id. */
  knowledgeVersionId?: string | null;
  previewUrl?: string | null;
  /** Filled after successful upload (retry-safe). */
  uploadedAssetId?: string | null;
  uploadedRevision?: number | null;
  observationStatus?: MediaObservationStatus | null;
};

export type MediaObservationStatus =
  | 'pending'
  | 'queued'
  | 'running'
  | 'ready'
  | 'failed'
  | 'unavailable'
  | 'timeout'
  | 'skipped';

export type OrchestratorPhase =
  | 'idle'
  | 'uploading'
  | 'preparing'
  | 'analyzing'
  | 'linking'
  | 'proposing'
  | 'applying'
  | 'review'
  | 'observation_gate'
  | 'error';

export type OrchestratorProgress = {
  phase: OrchestratorPhase;
  label: string;
  detail?: string | null;
};

export type ObservationView = {
  assetId: string;
  status: MediaObservationStatus;
  observationsEnabled?: boolean;
  analyzerReady?: boolean;
  summary?: string | null;
  tags?: string[];
  visibleText?: string | null;
  assetType?: string | null;
  frameCount?: number | null;
  fullVideoUnderstood?: boolean;
  errorCode?: string | null;
  reason?: string | null;
};

export type ObservationGate = {
  missing: ObservationView[];
  message: string;
};

export const DEFAULT_OBSERVATION_WAIT_MS = 45_000;
export const DEFAULT_OBSERVATION_POLL_MS = 2_000;

export function newComposerLocalId(prefix = 'att'): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function progressForPhase(phase: OrchestratorPhase, detail?: string | null): OrchestratorProgress {
  const labels: Record<OrchestratorPhase, string> = {
    idle: 'Hazır',
    uploading: 'Yükleniyor…',
    preparing: 'Hazırlanıyor…',
    analyzing: 'Anlıyor…',
    linking: 'Medya bağlanıyor…',
    proposing: 'Oluşturuyor…',
    applying: 'Taslağa yazılıyor…',
    review: 'İnceleme',
    observation_gate: 'Medya analizi bekleniyor',
    error: 'Durakladı',
  };
  return { phase, label: labels[phase], detail: detail ?? null };
}

export function mediaAttachmentsRequiringObservation(
  attachments: ComposerAttachment[],
): ComposerAttachment[] {
  return attachments.filter((a) => {
    if (a.kind === 'image' || a.kind === 'video') return true;
    if (a.kind === 'library' && a.assetId) return true;
    return false;
  });
}

export function resolveMediaAssetId(attachment: ComposerAttachment): string | null {
  return (attachment.uploadedAssetId || attachment.assetId || '').trim() || null;
}

export function observationNeedsCreatorDecision(view: ObservationView): boolean {
  return view.status === 'failed' || view.status === 'unavailable' || view.status === 'timeout';
}

export function buildObservationGate(
  views: ObservationView[],
  opts: { continueWithoutAllowed?: boolean } = {},
): ObservationGate | null {
  const continueWithoutAllowed = opts.continueWithoutAllowed !== false;
  const missing = views.filter(observationNeedsCreatorDecision);
  if (!missing.length) return null;
  const parts = missing.map((v) => {
    if (v.status === 'unavailable') {
      return v.reason === 'observations_disabled'
        ? 'Görsel/video özeti kapalı veya yapılandırılmamış.'
        : 'Görsel özeti şu an kullanılamıyor.';
    }
    if (v.status === 'timeout') return 'Analiz süresi doldu.';
    if (v.status === 'failed') {
      // Never surface raw analyzer/error codes to creators.
      return 'Analiz başarısız.';
    }
    return 'Analiz tamamlanamadı.';
  });
  const unique = Array.from(new Set(parts));
  return {
    missing,
    message: continueWithoutAllowed
      ? `${unique.join(' ')} Ekler yok sayılmaz. Yeniden dene veya analizi atlayarak devam et.`
      : unique.join(' '),
  };
}

export function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(resolve, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

export type PollObservationFn = (assetId: string) => Promise<ObservationView>;

/**
 * Wait for required media observations within a bounded window.
 * Never invents ready summaries. Timeout → status timeout (caller decides retry/continue).
 */
export async function waitForRequiredObservations(
  assetIds: string[],
  poll: PollObservationFn,
  opts: {
    timeoutMs?: number;
    pollMs?: number;
    signal?: AbortSignal;
    onUpdate?: (views: ObservationView[]) => void;
  } = {},
): Promise<ObservationView[]> {
  const timeoutMs = opts.timeoutMs ?? DEFAULT_OBSERVATION_WAIT_MS;
  const pollMs = opts.pollMs ?? DEFAULT_OBSERVATION_POLL_MS;
  const started = Date.now();
  const byId = new Map<string, ObservationView>();

  for (const id of assetIds) {
    byId.set(id, {
      assetId: id,
      status: 'pending',
    });
  }

  while (true) {
    if (opts.signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    const views: ObservationView[] = [];
    for (const id of assetIds) {
      const view = await poll(id);
      byId.set(id, view);
      views.push(view);
    }
    opts.onUpdate?.(views);

    const pending = views.filter(
      (v) => v.status === 'pending' || v.status === 'queued' || v.status === 'running',
    );
    if (!pending.length) return views;

    if (Date.now() - started >= timeoutMs) {
      return views.map((v) =>
        v.status === 'pending' || v.status === 'queued' || v.status === 'running'
          ? { ...v, status: 'timeout' as const, reason: 'observation_wait_timeout' }
          : v,
      );
    }
    await sleep(pollMs, opts.signal);
  }
}

/** Creator prompt stays separate from observation evidence — never merge into one blob. */
export function buildProposeTopicHint(creatorPrompt: string): string {
  return creatorPrompt.trim().slice(0, 500);
}

/**
 * Knowledge Pool picks only (published + public_allowed).
 * Never include auto-prepared private simple sources — those fail prepare's
 * existingKnowledgeVersionIds gate with knowledge_source_not_ready.
 */
export function collectPrepareKnowledgeIds(
  attachments: ComposerAttachment[],
  extraPoolIds: string[] = [],
): string[] {
  const fromAtt = attachments
    .filter((a) => a.kind === 'knowledge' && a.knowledgeVersionId)
    .map((a) => String(a.knowledgeVersionId));
  return Array.from(new Set([...fromAtt, ...extraPoolIds].filter(Boolean)));
}

/** Fingerprint for text/PDF-less prepare idempotency (prompt + pool + brand assets). */
export function buildPrepareTextFingerprint(input: {
  creatorText: string;
  title?: string | null;
  poolKnowledgeIds?: string[];
  brandAssetIds?: string[];
}): string {
  return [
    (input.creatorText || '').trim(),
    (input.title || '').trim(),
    (input.poolKnowledgeIds || []).map((id) => id.toLowerCase()).sort().join(','),
    (input.brandAssetIds || []).map((id) => id.toLowerCase()).sort().join(','),
  ].join('|');
}

export function collectBrandAssetIds(attachments: ComposerAttachment[]): string[] {
  return Array.from(
    new Set(
      attachments
        .map((a) => resolveMediaAssetId(a))
        .filter((id): id is string => Boolean(id)),
    ),
  );
}

export function pdfAttachments(attachments: ComposerAttachment[]): ComposerAttachment[] {
  return attachments.filter((a) => a.kind === 'pdf' && a.file);
}

export function pendingUploadAttachments(attachments: ComposerAttachment[]): ComposerAttachment[] {
  return attachments.filter(
    (a) =>
      (a.kind === 'image' || a.kind === 'video') &&
      a.file &&
      !a.uploadedAssetId,
  );
}
