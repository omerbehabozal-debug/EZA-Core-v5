/**
 * 08A.1 — Business direct publication + simple creation + activation isolation.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BusinessYansiConversationCreate from '@/components/saina/business-studio/BusinessYansiConversationCreate';
import type { BrandAsset, Knowledge } from '@/lib/eza/businessYansi';
import {
  BILIGN_BUSINESS_FINAL_UX_ENABLED,
  localFinalUxQueryAllowed,
  resolveBusinessFinalUx,
} from '@/lib/eza/business/finalUx';
import { BUSINESS_FINAL_UX_API_INVENTORY } from '@/lib/eza/businessDirectApi';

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
  fetchBrandAssetPreview: vi.fn().mockResolvedValue('blob:conv-preview'),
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

function image(partial: Partial<BrandAsset> = {}): BrandAsset {
  return {
    id: ASSET,
    business_id: BIZ,
    asset_type: 'image',
    title: 'Kiln',
    caption: '',
    locator_kind: 'storage',
    locator: `brand-assets/${BIZ}/x.png`,
    latitude: null,
    longitude: null,
    public_allowed: true,
    status: 'published',
    revision: 3,
    links: [],
    ...partial,
  };
}

function knowledge(partial: Partial<Knowledge> = {}): Knowledge {
  return {
    id: KV,
    item_id: 'item-1',
    title: 'Fırın',
    category: 'ürün',
    content: 'Ekmek tarifi',
    source: 'manual',
    public_allowed: true,
    status: 'published',
    version: 1,
    revision: 2,
    ...partial,
  };
}

function draftDto(partial: Record<string, unknown> = {}) {
  return {
    id: DRAFT,
    businessId: BIZ,
    title: 'Sohbet',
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
    ...partial,
  };
}

describe('08A.1 Business final UX direct publication', () => {
  beforeEach(() => {
    Object.values(apiMocks).forEach((fn) => {
      if (typeof fn === 'function' && 'mockReset' in fn) (fn as { mockReset: () => void }).mockReset();
    });
    window.localStorage.clear();
    apiMocks.fetchBrandAssetPreview.mockResolvedValue('blob:conv-preview');
  });

  it('keeps production final UX flag false and inventories business-direct endpoints', () => {
    expect(BILIGN_BUSINESS_FINAL_UX_ENABLED).toBe(false);
    expect(BUSINESS_FINAL_UX_API_INVENTORY.directPublishConversation).toContain(
      '/api/business-direct/',
    );
    expect(BUSINESS_FINAL_UX_API_INVENTORY.forbiddenSilentReview).toContain('target=review');
    expect(BUSINESS_FINAL_UX_API_INVENTORY.preparePdfUpload).toContain('prepare-upload');
  });

  it('does not treat ?finalUx=1 as an always-on production bypass', () => {
    // Without local fixture env, production-like resolve depends on NODE_ENV.
    // Flag itself stays false; query alone must go through localFinalUxQueryAllowed.
    expect(typeof localFinalUxQueryAllowed()).toBe('boolean');
    expect(resolveBusinessFinalUx(null)).toBe(false);
    if (!localFinalUxQueryAllowed()) {
      expect(resolveBusinessFinalUx('1')).toBe(false);
    }
  });

  it('wires create → business-direct draft + publish without silent review transitions', async () => {
    apiMocks.createBusinessSimpleDraft.mockResolvedValue(draftDto());
    apiMocks.publishBusinessDirectConversation.mockResolvedValue({
      status: 'published',
      idempotent: false,
      nodeId: 'nnnnnnnn-nnnn-nnnn-nnnn-nnnnnnnnnnnn',
      slug: 'sohbet-1',
      draftId: DRAFT,
      publicationVersion: 1,
      contractHash: 'b'.repeat(64),
      manifestHash: 'c'.repeat(64),
      bundleVersionId: 'ffffffff-ffff-ffff-ffff-ffffffffffff',
      bundleHash: 'd'.repeat(64),
      curiosityQuestion: 'Merak?',
      turnCount: 1,
      publicationPath: 'business_direct',
      public: {
        slug: 'sohbet-1',
        contract: {},
        bundle: {},
        conversation: {
          turnCount: 1,
          curiosityQuestion: 'Merak?',
          turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Cevap' }],
        },
        cover: {
          assetId: ASSET,
          title: 'Kiln',
          contentPath: `/api/business-yansi/public-media/${BIZ}/${ASSET}`,
        },
      },
    });
    apiMocks.getYansiV2ConversationDraft.mockResolvedValue(
      draftDto({
        status: 'published',
        revision: 2,
        publishedNodeId: 'nnnnnnnn-nnnn-nnnn-nnnn-nnnnnnnnnnnn',
        publishedVersion: 1,
      }),
    );

    render(
      <BusinessYansiConversationCreate
        businessId={BIZ}
        assets={[image()]}
        knowledge={[knowledge()]}
        role="owner"
        canEdit
        startOpen
        finalUx
        brandName="Yeşil Bakery"
      />,
    );

    expect(screen.getByTestId('biz-minimal-composer')).toBeInTheDocument();
    expect(screen.queryByTestId('biz-conv-prepare-sources')).not.toBeInTheDocument();
    expect(screen.queryByTestId('biz-conv-flow-rail')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('biz-conv-goto-manual'));
    await screen.findByTestId('biz-conv-section-chat');
    fireEvent.change(screen.getByTestId('biz-conv-title'), { target: { value: 'Sohbet' } });
    fireEvent.change(screen.getByTestId('biz-conv-question-1'), { target: { value: 'Merak?' } });
    fireEvent.change(screen.getByTestId('biz-conv-answer-1'), { target: { value: 'Cevap' } });

    fireEvent.click(screen.getByTestId('biz-conv-save-preview'));
    await waitFor(() => expect(apiMocks.createBusinessSimpleDraft).toHaveBeenCalledTimes(1));
    expect(apiMocks.createYansiV2ConversationDraft).not.toHaveBeenCalled();

    await screen.findByTestId('biz-conv-preview');
    expect(screen.queryByTestId('biz-conv-submit-review')).not.toBeInTheDocument();
    expect(screen.queryByTestId('biz-conv-approve')).not.toBeInTheDocument();
    expect(screen.getByTestId('biz-conv-back-compose')).toHaveTextContent('Düzenlemeye dön');

    fireEvent.click(screen.getByTestId('biz-conv-publish'));
    await waitFor(() =>
      expect(apiMocks.publishBusinessDirectConversation).toHaveBeenCalledTimes(1),
    );
    expect(apiMocks.transitionYansiV2ConversationDraft).not.toHaveBeenCalled();
    expect(apiMocks.publishYansiV2ConversationDraft).not.toHaveBeenCalled();
    await screen.findByTestId('biz-conv-done');
  });

  it('keeps business-direct image publish wiring for review/cover path', () => {
    const createSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/BusinessYansiConversationCreate.tsx'),
      'utf8',
    );
    expect(createSrc).toContain('publishBusinessDirectImage');
    expect(createSrc).toContain("publishKind === 'image'");
    expect(BUSINESS_FINAL_UX_API_INVENTORY.directPublishImage).toContain('image-publications');
  });

  it('auto-prepares creator prompt via Yansı oluştur CTA (no manual Metni hazırla)', async () => {
    apiMocks.prepareBusinessSources.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
      knowledgePoolMandatory: false,
    });
    apiMocks.requestYansiV2ConversationProposal.mockResolvedValue({
      generationId: 'gggggggg-gggg-gggg-gggg-gggggggggggg',
      status: 'completed',
      proposal: {
        result: {
          title: 'Sohbet',
          summary: '',
          curiosityQuestion: 'Merak?',
          turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Cevap', mediaSuggestions: [] }],
          coverSuggestion: null,
        },
        warnings: [],
      },
    });
    apiMocks.applyBusinessDirectAiProposal.mockResolvedValue({
      draft: draftDto(),
      creationPath: 'business_simple_ai_apply',
      published: false,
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
      target: { value: 'Yeşil Bakery ekmek notları' },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await waitFor(() => expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1));
    const [, body] = apiMocks.prepareBusinessSources.mock.calls[0];
    expect(body.creatorText).toContain('Yeşil Bakery');
    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalledTimes(1));
    await screen.findByTestId('biz-conv-section-chat');
  });

  it('keeps fullscreen preview + return-to-edit wiring in source', () => {
    const createSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/BusinessYansiConversationCreate.tsx'),
      'utf8',
    );
    const previewSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/YansiStudioDraftPreview.tsx'),
      'utf8',
    );
    const directSrc = readFileSync(resolve(process.cwd(), 'lib/eza/businessDirectApi.ts'), 'utf8');
    const routerSrc = readFileSync(
      resolve(process.cwd(), '../backend/routers/business_direct.py'),
      'utf8',
    );
    expect(createSrc).toContain('publishBusinessDirectConversation');
    expect(createSrc).not.toMatch(
      /finalUxDirectPublish[\s\S]*transitionYansiV2ConversationDraft/,
    );
    expect(createSrc).toContain('prepareBusinessSourcesPdfUpload');
    expect(createSrc).toContain('Düzenlemeye dön');
    expect(previewSrc).toContain('MirrorFrozenReplay');
    expect(previewSrc).toContain('mapStudioDraftPreviewToFrozenArtifact');
    expect(previewSrc).toContain('SainaDesktopChatLayout');
    const mapperSrc = readFileSync(
      resolve(process.cwd(), 'lib/eza/mirror/journey/mapStudioDraftPreviewToFrozenArtifact.ts'),
      'utf8',
    );
    expect(mapperSrc).toContain('liveContinuationAvailable: false');
    expect(directSrc).toContain('allowFixture');
    expect(directSrc).toContain('NEXT_PUBLIC_BILIGN_LOCAL_FIXTURE');
    expect(routerSrc).toContain('BILIGN_LOCAL_FIXTURE_OVERRIDE');
    expect(routerSrc).toContain('resolve_allow_fixture');
  });
});
