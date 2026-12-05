'use client';

/**
 * 08A.9 — Minimal multimodal Business Yansı composer (FINAL_UX initial screen).
 * Dark composer + gold CTA; attachments via plus menu; no technical prep chrome.
 */

import { useEffect, useId, useRef, useState } from 'react';
import ComposerPlusMenu, { type ComposerPlusAction } from './ComposerPlusMenu';
import {
  newComposerLocalId,
  type ComposerAttachment,
  type OrchestratorProgress,
  type ObservationGate,
} from '@/lib/eza/business/minimalCreateOrchestrator';
import { fetchBrandAssetPreview } from '@/lib/eza/businessYansi';

type Props = {
  prompt: string;
  onPromptChange: (value: string) => void;
  attachments: ComposerAttachment[];
  onAttachmentsChange: (next: ComposerAttachment[]) => void;
  onCreate: () => void;
  onPlusAction: (action: ComposerPlusAction) => void;
  busy?: boolean;
  disabled?: boolean;
  progress?: OrchestratorProgress | null;
  observationGate?: ObservationGate | null;
  onRetryObservations?: () => void;
  onContinueWithoutObservations?: () => void;
  onCancel?: () => void;
  error?: string | null;
  /** Escape hatch for manual draft without AI (review still required). */
  onManualEdit?: () => void;
  businessId?: string;
};

function revokeObjectUrl(url: string | null | undefined) {
  if (!url) return;
  try {
    if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
      URL.revokeObjectURL(url);
    }
  } catch {
    /* jsdom */
  }
}

function AttachmentChip({
  businessId,
  attachment,
  disabled,
  onRemove,
}: {
  businessId?: string;
  attachment: ComposerAttachment;
  disabled?: boolean;
  onRemove: () => void;
}) {
  const [src, setSrc] = useState<string | null>(attachment.previewUrl || null);

  useEffect(() => {
    if (attachment.previewUrl) {
      setSrc(attachment.previewUrl);
      return;
    }
    const assetId = attachment.uploadedAssetId || attachment.assetId;
    if (!businessId || !assetId || attachment.kind === 'pdf' || attachment.kind === 'knowledge') {
      setSrc(null);
      return;
    }
    let revoked: string | null = null;
    let cancelled = false;
    void fetchBrandAssetPreview(businessId, assetId, 'thumb')
      .then((url) => {
        if (cancelled) {
          revokeObjectUrl(url);
          return;
        }
        revoked = url;
        setSrc(url);
      })
      .catch(() => {
        if (!cancelled) setSrc(null);
      });
    return () => {
      cancelled = true;
      revokeObjectUrl(revoked);
    };
  }, [attachment, businessId]);

  const kindLabel =
    attachment.kind === 'video'
      ? 'Video'
      : attachment.kind === 'pdf'
        ? 'Dosya'
        : attachment.kind === 'knowledge'
          ? 'Bilgi'
          : 'Görsel';

  return (
    <div
      className={`biz-composer-chip biz-composer-chip--${attachment.kind}`}
      data-testid={`biz-composer-chip-${attachment.localId}`}
      data-kind={attachment.kind}
    >
      <div className="biz-composer-chip-media" aria-hidden>
        {src ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={src} alt="" />
        ) : attachment.kind === 'pdf' ? (
          <span className="biz-composer-chip-doc">PDF</span>
        ) : attachment.kind === 'knowledge' ? (
          <span className="biz-composer-chip-doc">KB</span>
        ) : attachment.kind === 'video' ? (
          <span className="biz-composer-chip-doc">▶</span>
        ) : (
          <span className="biz-composer-chip-doc">…</span>
        )}
        {attachment.kind === 'video' ? <span className="biz-composer-chip-video-badge">▶</span> : null}
      </div>
      <div className="biz-composer-chip-meta">
        <span className="biz-composer-chip-label" title={attachment.label}>
          {attachment.label}
        </span>
        <span className="biz-composer-chip-kind">{kindLabel}</span>
      </div>
      <button
        type="button"
        className="biz-composer-chip-remove"
        data-testid={`biz-composer-chip-remove-${attachment.localId}`}
        aria-label={`${attachment.label} ekini kaldır`}
        disabled={disabled}
        onClick={onRemove}
      >
        ×
      </button>
    </div>
  );
}

export default function MinimalYansiComposer({
  prompt,
  onPromptChange,
  attachments,
  onAttachmentsChange,
  onCreate,
  onPlusAction,
  busy = false,
  disabled = false,
  progress = null,
  observationGate = null,
  onRetryObservations,
  onContinueWithoutObservations,
  onCancel,
  error = null,
  onManualEdit,
  businessId,
}: Props) {
  const [plusOpen, setPlusOpen] = useState(false);
  const promptId = useId();
  const plusWrapRef = useRef<HTMLDivElement | null>(null);
  const locked = busy || disabled;
  const canCreate = prompt.trim().length > 0 && !locked;

  useEffect(() => {
    if (!plusOpen) return;
    const onPointer = (event: MouseEvent) => {
      if (!plusWrapRef.current?.contains(event.target as Node)) {
        setPlusOpen(false);
      }
    };
    window.addEventListener('mousedown', onPointer);
    return () => window.removeEventListener('mousedown', onPointer);
  }, [plusOpen]);

  function removeAttachment(localId: string) {
    const doomed = attachments.find((a) => a.localId === localId);
    if (doomed?.previewUrl?.startsWith('blob:')) revokeObjectUrl(doomed.previewUrl);
    onAttachmentsChange(attachments.filter((a) => a.localId !== localId));
  }

  function handlePlus(action: ComposerPlusAction) {
    onPlusAction(action);
  }

  return (
    <section className="biz-minimal-composer" data-testid="biz-minimal-composer">
      <header className="biz-minimal-composer-head">
        <h3 className="biz-minimal-composer-title">Bugün ne anlatmak istersin?</h3>
        <p className="biz-minimal-composer-subtitle">
          İçeriğini ekle, gerisini birlikte oluşturalım.
        </p>
      </header>

      <div className="biz-composer-shell" data-testid="biz-composer-shell">
        {attachments.length ? (
          <div className="biz-composer-attachments" data-testid="biz-composer-attachments">
            {attachments.map((att) => (
              <AttachmentChip
                key={att.localId}
                businessId={businessId}
                attachment={att}
                disabled={locked}
                onRemove={() => removeAttachment(att.localId)}
              />
            ))}
          </div>
        ) : null}

        <label className="biz-composer-prompt-label" htmlFor={promptId}>
          <span className="sr-only">Yansı istemi</span>
          <textarea
            id={promptId}
            className="biz-composer-prompt"
            data-testid="biz-composer-prompt"
            rows={4}
            maxLength={50000}
            value={prompt}
            disabled={locked}
            placeholder="Bu projenin mimari özelliklerini ve tasarım hikâyesini merak uyandıran bir Yansı olarak anlat."
            onChange={(e) => onPromptChange(e.target.value)}
          />
        </label>

        <div className="biz-composer-footer">
          <div className="biz-composer-plus-wrap" ref={plusWrapRef}>
            <button
              type="button"
              className="biz-composer-plus"
              data-testid="biz-composer-plus"
              aria-label="İçerik ekle"
              aria-expanded={plusOpen}
              disabled={locked}
              onClick={() => setPlusOpen((v) => !v)}
            >
              +
            </button>
            <ComposerPlusMenu
              open={plusOpen}
              disabled={locked}
              onClose={() => setPlusOpen(false)}
              onAction={handlePlus}
            />
          </div>
          <button
            type="button"
            className="biz-composer-create"
            data-testid="biz-composer-create"
            disabled={!canCreate}
            onClick={onCreate}
          >
            {busy ? 'Oluşturuluyor…' : 'Yansı oluştur ↑'}
          </button>
        </div>
      </div>

      {/* Progress status — skip when a dedicated error/gate surface owns the message. */}
      {progress &&
      progress.phase !== 'idle' &&
      progress.phase !== 'review' &&
      progress.phase !== 'error' &&
      !(progress.phase === 'observation_gate' && observationGate) ? (
        <div className="biz-composer-progress" role="status" data-testid="biz-composer-progress">
          <p className="biz-composer-progress-label">{progress.label}</p>
          {progress.detail ? <p className="biz-card-meta">{progress.detail}</p> : null}
          {onCancel && busy ? (
            <button
              type="button"
              className="biz-btn-ghost"
              data-testid="biz-composer-cancel"
              onClick={onCancel}
            >
              İptal
            </button>
          ) : null}
        </div>
      ) : null}

      {observationGate ? (
        <div
          className="biz-composer-obs-gate"
          role="alert"
          data-testid="biz-composer-obs-gate"
        >
          <p>{observationGate.message}</p>
          <p className="biz-card-meta">
            Video ekleri için yalnızca örneklenmiş kareler kullanılır; tam video anlayışı iddia
            edilmez. Ekler yok sayılmaz.
          </p>
          <div className="biz-actions">
            {onRetryObservations ? (
              <button
                type="button"
                className="biz-btn-primary"
                data-testid="biz-composer-obs-retry"
                disabled={busy}
                onClick={onRetryObservations}
              >
                Analizi yeniden dene
              </button>
            ) : null}
            {onContinueWithoutObservations ? (
              <button
                type="button"
                className="biz-btn-ghost"
                data-testid="biz-composer-obs-continue"
                disabled={busy}
                onClick={onContinueWithoutObservations}
              >
                Analiz olmadan devam et
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {error && !observationGate ? (
        <p className="biz-error" role="alert" data-testid="biz-conv-error">
          {error}
        </p>
      ) : null}

      {onManualEdit && !busy ? (
        <div className="biz-composer-secondary">
          <button
            type="button"
            className="biz-btn-ghost biz-conv-secondary-action"
            data-testid="biz-conv-goto-manual"
            onClick={onManualEdit}
          >
            Elle yaz
          </button>
        </div>
      ) : null}
    </section>
  );
}

export { newComposerLocalId };
