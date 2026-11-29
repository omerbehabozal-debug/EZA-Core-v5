/**
 * 08A.3 — map Studio draft preview → PublicFrozenJourneyArtifact so fullscreen
 * Deneyimle reuses MirrorFrozenReplay (same stack as published), without live /answer.
 */

import type { YansiV2ConversationPreview } from '@/lib/eza/yansiV2ConversationCreate';
import type {
  PublicFrozenJourneyArtifact,
  PublicFrozenJourneyStep,
} from '@/lib/eza/mirror/journey/publicFrozenTypes';

export function mapStudioDraftPreviewToFrozenArtifact(input: {
  preview: YansiV2ConversationPreview;
  businessId: string;
  brandName?: string | null;
  /** Resolved studio cover URL (blob or fixture) — preferred over sealed contentPath. */
  sceneImageUrl?: string | null;
  slug?: string | null;
}): PublicFrozenJourneyArtifact | null {
  const steps: PublicFrozenJourneyStep[] = input.preview.turns
    .filter((turn) => turn.question.trim() && turn.answer.trim())
    .map((turn) => ({
      stepIndex: turn.stepIndex,
      publicQuestion: turn.question.trim(),
      publicAnswer: turn.answer.trim(),
    }));
  if (steps.length < 1 || steps.length > 8) return null;

  const businessId = input.businessId.trim();
  if (!businessId) return null;

  const slug = (input.slug || 'studio-draft-preview').trim().toLowerCase() || 'studio-draft-preview';
  const displayName = (input.brandName || '').trim() || 'Business';
  const publicTitle =
    input.preview.title.trim() ||
    input.preview.coverTitle?.trim() ||
    input.preview.curiosityQuestion.trim() ||
    slug;
  const publicSummary =
    input.preview.summary.trim() || input.preview.curiosityQuestion.trim() || null;
  const sceneImageUrl =
    typeof input.sceneImageUrl === 'string' && input.sceneImageUrl.trim()
      ? input.sceneImageUrl.trim()
      : null;

  return {
    slug,
    journeyId: slug,
    journeyVersion: 1,
    publicTitle,
    publicSummary,
    sceneImageUrl,
    authorUserId: businessId,
    selectedCount: steps.length,
    steps,
    replayReady: true,
    sourceKind: 'v2_publication',
    contentKind: 'conversation',
    // Preview must not hit public /answer or open live continuation.
    liveContinuationAvailable: false,
    businessPublisher: {
      businessId,
      slug: 'studio-preview',
      displayName,
      logoUrl: null,
      verified: false,
      official: false,
    },
  };
}
