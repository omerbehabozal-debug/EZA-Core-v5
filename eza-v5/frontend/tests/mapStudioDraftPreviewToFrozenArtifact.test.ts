import { describe, expect, it } from 'vitest';
import { mapStudioDraftPreviewToFrozenArtifact } from '@/lib/eza/mirror/journey/mapStudioDraftPreviewToFrozenArtifact';
import type { YansiV2ConversationPreview } from '@/lib/eza/yansiV2ConversationCreate';

const preview: YansiV2ConversationPreview = {
  title: 'Yeşil Bakery sabah ritmi',
  summary: 'Sabah fırın ritmi',
  curiosityQuestion: 'Ekmekler ne zaman pişiyor?',
  turnCount: 1,
  turns: [
    {
      stepIndex: 1,
      question: 'Ekmekler ne zaman pişiyor?',
      answer: 'Şafakta, hamur dinlendikten sonra.',
      mediaTitle: null,
    },
  ],
  coverTitle: 'Yeşil Bakery kapak',
  linkedKnowledge: [],
  knowledgeNotes: [],
  mediaOptional: true,
};

describe('mapStudioDraftPreviewToFrozenArtifact', () => {
  it('maps draft preview for MirrorFrozenReplay with continuation off', () => {
    const artifact = mapStudioDraftPreviewToFrozenArtifact({
      preview,
      businessId: 'f9884bbf-d26d-408c-bea0-12aeb75a8173',
      brandName: 'Yeşil Bakery',
      sceneImageUrl: 'blob:http://127.0.0.1:3000/cover',
    });
    expect(artifact).not.toBeNull();
    expect(artifact!.sourceKind).toBe('v2_publication');
    expect(artifact!.liveContinuationAvailable).toBe(false);
    expect(artifact!.replayReady).toBe(true);
    expect(artifact!.sceneImageUrl).toContain('blob:');
    expect(artifact!.steps).toHaveLength(1);
    expect(artifact!.businessPublisher?.displayName).toBe('Yeşil Bakery');
  });

  it('rejects empty turns', () => {
    expect(
      mapStudioDraftPreviewToFrozenArtifact({
        preview: { ...preview, turns: [] },
        businessId: 'f9884bbf-d26d-408c-bea0-12aeb75a8173',
      }),
    ).toBeNull();
  });
});
