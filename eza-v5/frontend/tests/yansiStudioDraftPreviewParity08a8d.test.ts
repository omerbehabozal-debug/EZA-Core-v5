/**
 * 08A.8D — draft fullscreen preview maps into frozen replay without live continuation.
 */
import { describe, expect, it } from 'vitest';
import { mapStudioDraftPreviewToFrozenArtifact } from '@/lib/eza/mirror/journey/mapStudioDraftPreviewToFrozenArtifact';
import type { YansiV2ConversationPreview } from '@/lib/eza/yansiV2ConversationCreate';

const preview: YansiV2ConversationPreview = {
  title: 'Sabah ekmeği',
  summary: 'Fırın notu',
  curiosityQuestion: 'Ekmek nasıl pişer?',
  turnCount: 1,
  coverTitle: 'Kapak',
  linkedKnowledge: [],
  knowledgeNotes: [],
  mediaOptional: true,
  turns: [
    {
      stepIndex: 1,
      question: 'Nasıl pişiyor?',
      answer: 'Taş fırında uzun süre.',
      mediaTitle: 'Fırın',
    },
  ],
};

describe('08A.8D studio draft → frozen artifact parity', () => {
  it('disables live continuation on preview artifacts', () => {
    const artifact = mapStudioDraftPreviewToFrozenArtifact({
      preview,
      businessId: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
      brandName: 'Yeşil Bakery',
      sceneImageUrl: 'blob:cover',
    });
    expect(artifact).not.toBeNull();
    expect(artifact!.liveContinuationAvailable).toBe(false);
    expect(artifact!.sourceKind).toBe('v2_publication');
    expect(artifact!.sceneImageUrl).toBe('blob:cover');
    expect(artifact!.steps).toHaveLength(1);
  });

  it('embeds turn media for MirrorFrozenReplay BusinessMediaBlocks', () => {
    const artifact = mapStudioDraftPreviewToFrozenArtifact({
      preview,
      businessId: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
      brandName: 'Yeşil Bakery',
      sceneImageUrl: 'blob:cover',
      turnMediaSrcs: ['blob:turn-1'],
      turnMediaAssetIds: ['aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'],
    });
    expect(artifact!.businessMedia?.steps[0]?.[0]).toMatchObject({
      type: 'image',
      contentPath: 'blob:turn-1',
    });
    expect(artifact!.contentKind).toBe('mixed');
  });
});
