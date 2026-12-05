/**
 * 08A.9 — Minimal multimodal composer FINAL_UX smoke (mocked providers).
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BusinessYansiConversationCreate from '@/components/saina/business-studio/BusinessYansiConversationCreate';
import type { BrandAsset, Knowledge } from '@/lib/eza/businessYansi';

const BIZ = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';
const ASSET = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const KV = 'cccccccc-cccc-cccc-cccc-cccccccccccc';
const DRAFT = 'dddddddd-dddd-dddd-dddd-dddddddddddd';

const apiMocks = vi.hoisted(() => ({
  createYansiV2ConversationDraft: vi.fn(),
  reviseYansiV2ConversationDraft: vi.fn(),
  transitionYansiV2ConversationDraft: vi.fn(),
  publishYansiV2ConversationDraft: vi.fn(),
  publishYansiV2Image: vi.fn(),
  getYansiV2ConversationDraft: vi.fn(),
  requestYansiV2ConversationProposal: vi.fn(),
  pollYansiV2ConversationProposal: vi.fn(),
  applyYansiV2ConversationProposal: vi.fn(),
  uploadBrandImage: vi.fn(),
  uploadBrandVideo: vi.fn(),
  fetchBrandAssetPreview: vi.fn().mockResolvedValue('blob:preview'),
  fetchBrandMediaObservation: vi.fn(),
  setBrandAssetLinks: vi.fn(),
  createBusinessSimpleDraft: vi.fn(),
  applyBusinessDirectAiProposal: vi.fn(),
  publishBusinessDirectConversation: vi.fn(),
  publishBusinessDirectImage: vi.fn(),
  prepareBusinessSources: vi.fn(),
  prepareBusinessSourcesPdfUpload: vi.fn(),
  bindBusinessMediaObservations: vi.fn(),
  isBusinessApiError: (error: unknown) =>
    !!error && typeof error === 'object' && (error as { name?: string }).name === 'BusinessApiError',
}));

vi.mock('@/lib/eza/businessYansi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/eza/businessYansi')>(
    '@/lib/eza/businessYansi',
  );
  return {
    ...actual,
    createYansiV2ConversationDraft: apiMocks.createYansiV2ConversationDraft,
    reviseYansiV2ConversationDraft: apiMocks.reviseYansiV2ConversationDraft,
    transitionYansiV2ConversationDraft: apiMocks.transitionYansiV2ConversationDraft,
    publishYansiV2ConversationDraft: apiMocks.publishYansiV2ConversationDraft,
    publishYansiV2Image: apiMocks.publishYansiV2Image,
    getYansiV2ConversationDraft: apiMocks.getYansiV2ConversationDraft,
    requestYansiV2ConversationProposal: apiMocks.requestYansiV2ConversationProposal,
    pollYansiV2ConversationProposal: apiMocks.pollYansiV2ConversationProposal,
    applyYansiV2ConversationProposal: apiMocks.applyYansiV2ConversationProposal,
    uploadBrandImage: apiMocks.uploadBrandImage,
    uploadBrandVideo: apiMocks.uploadBrandVideo,
    fetchBrandAssetPreview: apiMocks.fetchBrandAssetPreview,
    fetchBrandMediaObservation: apiMocks.fetchBrandMediaObservation,
    setBrandAssetLinks: apiMocks.setBrandAssetLinks,
    isBusinessApiError: apiMocks.isBusinessApiError,
  };
});

vi.mock('@/lib/eza/businessDirectApi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/eza/businessDirectApi')>(
    '@/lib/eza/businessDirectApi',
  );
  return {
    ...actual,
    createBusinessSimpleDraft: apiMocks.createBusinessSimpleDraft,
    applyBusinessDirectAiProposal: apiMocks.applyBusinessDirectAiProposal,
    publishBusinessDirectConversation: apiMocks.publishBusinessDirectConversation,
    publishBusinessDirectImage: apiMocks.publishBusinessDirectImage,
    prepareBusinessSources: apiMocks.prepareBusinessSources,
    prepareBusinessSourcesPdfUpload: apiMocks.prepareBusinessSourcesPdfUpload,
    bindBusinessMediaObservations: apiMocks.bindBusinessMediaObservations,
  };
});

function image(): BrandAsset {
  return {
    id: ASSET,
    business_id: BIZ,
    asset_type: 'image',
    title: 'Proje',
    caption: '',
    locator_kind: 'storage',
    locator: `brand-assets/${BIZ}/x.png`,
    latitude: null,
    longitude: null,
    public_allowed: true,
    status: 'published',
    revision: 3,
    links: [],
  };
}

function knowledge(): Knowledge {
  return {
    id: KV,
    item_id: 'item-1',
    title: 'Kaynak',
    category: 'ürün',
    content: 'İçerik',
    source: 'manual',
    public_allowed: true,
    status: 'published',
    version: 1,
    revision: 2,
  };
}

function draftDto() {
  return {
    id: DRAFT,
    businessId: BIZ,
    title: 'Mimari Yansı',
    summary: '',
    turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Cevap' }],
    turnCount: 1,
    curiosityQuestion: 'Merak?',
    knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
    knowledgeNotes: [],
    coverAssetId: ASSET,
    coverAssetRevision: 3,
    contentDigest: 'a'.repeat(64),
    status: 'draft',
    revision: 1,
    approvedBy: null,
    approvedAt: null,
    approvedRevision: null,
    approvedContentDigest: null,
    approvalNote: null,
    publishedNodeId: null,
    publishedVersion: null,
    createdBy: 'owner',
  };
}

describe('08A.9 Minimal multimodal composer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    apiMocks.fetchBrandAssetPreview.mockResolvedValue('blob:preview');
    apiMocks.prepareBusinessSources.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
    });
    apiMocks.requestYansiV2ConversationProposal.mockResolvedValue({
      generationId: 'gggggggg-gggg-gggg-gggg-gggggggggggg',
      status: 'completed',
      proposal: {
        result: {
          title: 'Mimari Yansı',
          summary: '',
          curiosityQuestion: 'Merak?',
          turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Cevap', mediaSuggestions: [] }],
          coverSuggestion: { assetId: ASSET },
        },
        warnings: [],
      },
    });
    apiMocks.applyBusinessDirectAiProposal.mockResolvedValue({
      draft: draftDto(),
      creationPath: 'business_simple_ai_apply',
      published: false,
    });
  });

  it('renders dark minimal composer chrome and plus menu actions', () => {
    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
      />,
    );
    expect(screen.getByTestId('biz-minimal-composer')).toBeInTheDocument();
    expect(screen.getByText('Bugün ne anlatmak istersin?')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-create')).toHaveTextContent('Yansı oluştur');
    expect(screen.queryByTestId('biz-conv-prepare-sources')).not.toBeInTheDocument();
    expect(screen.queryByTestId('biz-conv-live-preview')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('biz-composer-plus'));
    expect(screen.getByTestId('biz-composer-plus-menu')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-plus-photo')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-plus-video')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-plus-file')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-plus-library')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-plus-knowledge')).toBeInTheDocument();
  });

  it('prompt-only create prepares → proposes → applies into review', async () => {
    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
      />,
    );
    fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
      target: { value: 'Bu projenin mimari özelliklerini anlat.' },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await waitFor(() => expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1));
    expect(apiMocks.prepareBusinessSources.mock.calls[0][1].creatorText).toContain('mimari');
    await waitFor(() => expect(apiMocks.requestYansiV2ConversationProposal).toHaveBeenCalledTimes(1));
    const proposeBody = apiMocks.requestYansiV2ConversationProposal.mock.calls[0][1];
    expect(proposeBody.topicHint).toContain('mimari');
    expect(proposeBody.topicHint).not.toContain('MAKİNE GÖZLEMİ');
    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalledTimes(1));
    await screen.findByTestId('biz-conv-section-chat');
    expect(screen.getByTestId('biz-conv-flow-rail')).toBeInTheDocument();
  });

  it('waits for media observation and offers retry/continue when unavailable', async () => {
    apiMocks.uploadBrandImage.mockResolvedValue({
      ...image(),
      id: ASSET,
      revision: 3,
    });
    apiMocks.fetchBrandMediaObservation.mockResolvedValue({
      assetId: ASSET,
      status: 'unavailable',
      reason: 'observations_disabled',
      observationsEnabled: false,
      fullVideoUnderstood: false,
    });

    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
      />,
    );

    expect(screen.queryByText(/İçerik stüdyosu/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
      target: { value: 'Görseli meraka çevir.' },
    });
    const file = new File(['img'], 'Proje.jpg', { type: 'image/jpeg' });
    fireEvent.change(screen.getByTestId('biz-composer-photo-input'), {
      target: { files: [file] },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));

    await waitFor(() => expect(apiMocks.uploadBrandImage).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByTestId('biz-composer-obs-gate')).toBeInTheDocument());
    expect(apiMocks.requestYansiV2ConversationProposal).not.toHaveBeenCalled();
    expect(screen.getByTestId('biz-composer-obs-retry')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-obs-continue')).toBeInTheDocument();
    expect(screen.getByTestId('biz-composer-obs-gate').textContent || '').not.toMatch(/aaaaaaaa/i);

    fireEvent.click(screen.getByTestId('biz-composer-obs-continue'));
    await waitFor(() => expect(apiMocks.requestYansiV2ConversationProposal).toHaveBeenCalledTimes(1));
    expect(apiMocks.bindBusinessMediaObservations).not.toHaveBeenCalled();
    // 08A.9.1 — continue-without-analysis must not re-prepare (idempotent reuse).
    expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1);
    expect(apiMocks.uploadBrandImage).toHaveBeenCalledTimes(1);
    const prepareBody = apiMocks.prepareBusinessSources.mock.calls[0][1];
    expect(prepareBody.existingKnowledgeVersionIds || []).toEqual([]);
    expect(prepareBody.idempotencyKey).toBeTruthy();
    expect(prepareBody.creatorText).toContain('meraka');
  });

  it('08A.9.1 prompt-only prepare uses idempotency and never requires pool publication', async () => {
    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
      />,
    );
    fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
      target: { value: 'merak başkası ile başlar' },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await waitFor(() => expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1));
    const body = apiMocks.prepareBusinessSources.mock.calls[0][1];
    expect(body.existingKnowledgeVersionIds || []).toEqual([]);
    expect(body.idempotencyKey).toMatch(/prep/i);
    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalledTimes(1));
  });

  it('08A.9.1 analyzed media binds observations then proposes without knowledge_source_not_ready', async () => {
    const privatePin = 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee';
    apiMocks.uploadBrandImage.mockResolvedValue({
      ...image(),
      id: ASSET,
      revision: 3,
    });
    apiMocks.fetchBrandMediaObservation.mockResolvedValue({
      assetId: ASSET,
      status: 'ready',
      summary: 'Gün batımı manzara',
      tags: ['doğa'],
      observationsEnabled: true,
      analyzerReady: true,
      fullVideoUnderstood: false,
    });
    apiMocks.prepareBusinessSources.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
    });
    apiMocks.bindBusinessMediaObservations.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: privatePin, expectedRevision: 1 }],
    });

    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
      />,
    );
    fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
      target: { value: 'Doğa ve dengeyi anlat.' },
    });
    fireEvent.change(screen.getByTestId('biz-composer-photo-input'), {
      target: { files: [new File(['img'], 'Doga.jpg', { type: 'image/jpeg' })] },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));

    await waitFor(() => expect(apiMocks.bindBusinessMediaObservations).toHaveBeenCalledTimes(1));
    expect(apiMocks.bindBusinessMediaObservations.mock.calls[0][1].assetIds).toEqual([ASSET]);
    await waitFor(() => expect(apiMocks.requestYansiV2ConversationProposal).toHaveBeenCalledTimes(1));
    const sourceIds = apiMocks.requestYansiV2ConversationProposal.mock.calls[0][1].sourceVersionIds;
    expect(sourceIds).toEqual(expect.arrayContaining([KV, privatePin]));
    expect(apiMocks.prepareBusinessSources.mock.calls[0][1].existingKnowledgeVersionIds || []).toEqual([]);
  });
});
