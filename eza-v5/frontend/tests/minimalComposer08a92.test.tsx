/**
 * 08A.9.2 — Production failure regression (mocked providers, full composer path).
 * Covers studio_source_unavailable humanization, layout CSS parent-grid fix,
 * and idempotent retry after proposal admission failure.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BusinessYansiConversationCreate from '@/components/saina/business-studio/BusinessYansiConversationCreate';
import type { BrandAsset, Knowledge } from '@/lib/eza/businessYansi';
import { conversationErrorMessage } from '@/lib/eza/yansiV2ConversationCreate';
import { BusinessApiError } from '@/lib/eza/businessYansi';

const BIZ = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';
const ASSET = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const KV = 'cccccccc-cccc-cccc-cccc-cccccccccccc';
const DRAFT = 'dddddddd-dddd-dddd-dddd-dddddddddddd';
const OBS_PIN = 'eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee';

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
    BusinessApiError: actual.BusinessApiError,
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
    business_id: BIZ,
    item_id: 'ffffffff-ffff-ffff-ffff-ffffffffffff',
    version: 1,
    title: 'Kaynak',
    category: 'business_simple_source',
    content: 'Merak başkasının merakıyla devam eder. '.repeat(4),
    source: 'business_simple:creator_text',
    public_allowed: false,
    status: 'published',
    revision: 2,
    approved_by: 'owner',
  };
}

function appliedDraft() {
  return {
    id: DRAFT,
    businessId: BIZ,
    title: 'Merak Yansısı',
    summary: 'Özet',
    curiosityQuestion: 'Merak nasıl devam eder?',
    status: 'draft',
    revision: 1,
    turns: [
      {
        stepIndex: 1,
        question: 'Merak nasıl devam eder?',
        answer: 'Başkasının merakını kendi merakımızla sürdürerek.',
        media: [],
      },
    ],
    knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
    coverAssetId: ASSET,
    coverAssetRevision: 3,
    slug: null,
    publishedAt: null,
  };
}

describe('08A.9.2 minimal composer production failure regressions', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    apiMocks.prepareBusinessSources.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
    });
    apiMocks.bindBusinessMediaObservations.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: OBS_PIN, expectedRevision: 1 }],
    });
    apiMocks.setBrandAssetLinks.mockResolvedValue(image());
    apiMocks.uploadBrandImage.mockResolvedValue({ ...image(), revision: 3 });
    apiMocks.fetchBrandMediaObservation.mockResolvedValue({
      assetId: ASSET,
      status: 'ready',
      summary: 'Gün batımı',
      tags: ['doğa'],
      observationsEnabled: true,
      analyzerReady: true,
      fullVideoUnderstood: false,
    });
    apiMocks.requestYansiV2ConversationProposal.mockResolvedValue({
      generationId: 'gggggggg-gggg-gggg-gggg-gggggggggggg',
      status: 'completed',
      proposal: {
        insufficientSources: false,
        result: {
          title: 'Merak Yansısı',
          summary: 'Özet',
          curiosityQuestion: 'Merak nasıl devam eder?',
          turns: [
            {
              stepIndex: 1,
              question: 'Merak nasıl devam eder?',
              answer: 'Başkasının merakını kendi merakımızla sürdürerek.',
              mediaSuggestions: [],
            },
          ],
        },
      },
    });
    apiMocks.applyBusinessDirectAiProposal.mockResolvedValue({
      status: 'applied',
      generationId: 'gggggggg-gggg-gggg-gggg-gggggggggggg',
      draft: appliedDraft(),
    });
  });

  it('maps studio_source_unavailable to Turkish — never raw code', () => {
    const msg = conversationErrorMessage({ code: 'studio_source_unavailable' });
    expect(msg).toMatch(/erişilemiyor|yeniden deneyin/i);
    expect(msg).not.toContain('studio_source_unavailable');
    const fromApi = conversationErrorMessage(
      new BusinessApiError(422, { code: 'studio_source_unavailable' }),
    );
    expect(fromApi).not.toContain('studio_source_unavailable');
    expect(fromApi).toMatch(/erişilemiyor|yeniden deneyin|tamamlanamadı/i);
  });

  it('desktop CSS overrides parent 2-column grid for minimal composer (~780px)', () => {
    const css = readFileSync(
      path.join(process.cwd(), 'styles/saina-business.css'),
      'utf8',
    );
    expect(css).toMatch(
      /\.biz-conv-create-layout--minimal\s*\{[^}]*max-width:\s*780px/s,
    );
    expect(css).toMatch(
      /\.biz-conv-create-layout--minimal\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/s,
    );
    expect(css).toContain(
      '@media (min-width: 960px) {\n  .biz-conv-create-layout--minimal {\n    grid-template-columns: minmax(0, 1fr);',
    );
    // Parent two-column rule still exists for classic (non-minimal) layout.
    expect(css).toContain('minmax(0, 1.15fr) minmax(280px, 360px)');
  });

  it('image+analysis path: prepare → bind → link → propose → apply (no raw error)', async () => {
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
      target: {
        value:
          "Yüklediğim görseli incele. biligN'in başkasının merakını kendi merakımızla devam ettirme fikrini anlat.",
      },
    });
    fireEvent.change(screen.getByTestId('biz-composer-photo-input'), {
      target: { files: [new File(['img'], 'Doga.jpg', { type: 'image/jpeg' })] },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));

    await waitFor(() => expect(apiMocks.uploadBrandImage).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(apiMocks.bindBusinessMediaObservations).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(apiMocks.setBrandAssetLinks).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(apiMocks.requestYansiV2ConversationProposal).toHaveBeenCalledTimes(1));
    const ids = apiMocks.requestYansiV2ConversationProposal.mock.calls[0][1].sourceVersionIds;
    expect(ids).toEqual(expect.arrayContaining([KV, OBS_PIN]));
    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalledTimes(1));
    await screen.findByTestId('biz-conv-section-chat');
    expect(screen.queryByText('studio_source_unavailable')).not.toBeInTheDocument();
    expect(screen.queryByText('Durakladı')).not.toBeInTheDocument();
  });

  it('proposal admission failure shows human Turkish once — not Durakladı+raw code', async () => {
    apiMocks.requestYansiV2ConversationProposal.mockRejectedValue(
      new BusinessApiError(422, { code: 'studio_source_unavailable' }),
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
      />,
    );
    fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
      target: { value: 'Merak fikrini anlat.' },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));
    const alert = await screen.findByTestId('biz-conv-error');
    expect(alert.textContent || '').not.toContain('studio_source_unavailable');
    expect(alert.textContent || '').toMatch(/erişilemiyor|yeniden deneyin|tamamlanamadı/i);
    expect(screen.queryByText('Durakladı')).not.toBeInTheDocument();
    // Idempotent prepare key retained for retry (no duplicate until success).
    expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1);
  });

  it('prompt-only and skip-analysis remain idempotent on retry after error', async () => {
    apiMocks.requestYansiV2ConversationProposal
      .mockRejectedValueOnce(new BusinessApiError(422, { code: 'studio_source_unavailable' }))
      .mockResolvedValueOnce({
        generationId: 'gggggggg-gggg-gggg-gggg-gggggggggggg',
        status: 'completed',
        proposal: {
          insufficientSources: false,
          result: {
            title: 'Merak Yansısı',
            summary: 'Özet',
            curiosityQuestion: 'Merak nasıl devam eder?',
            turns: [
              {
                stepIndex: 1,
                question: 'Merak nasıl devam eder?',
                answer: 'Başkasının merakını kendi merakımızla sürdürerek.',
                mediaSuggestions: [],
              },
            ],
          },
        },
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
      target: { value: 'Yalnız metin ile oluştur.' },
    });
    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await screen.findByTestId('biz-conv-error');
    expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalledTimes(1));
    // Same fingerprint → prepare not duplicated.
    expect(apiMocks.prepareBusinessSources).toHaveBeenCalledTimes(1);
    expect(apiMocks.requestYansiV2ConversationProposal).toHaveBeenCalledTimes(2);
  });
});
