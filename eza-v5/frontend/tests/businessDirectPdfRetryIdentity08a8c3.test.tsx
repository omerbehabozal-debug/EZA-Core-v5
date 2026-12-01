/**
 * 08A.8C.3 — PDF prepare idempotency key lifecycle via minimal composer CTA.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BusinessYansiConversationCreate from '@/components/saina/business-studio/BusinessYansiConversationCreate';
import type { BrandAsset, Knowledge } from '@/lib/eza/businessYansi';

const BIZ = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';
const ASSET = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa';
const KV = 'cccccccc-cccc-cccc-cccc-cccccccccccc';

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

function image(): BrandAsset {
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
  };
}

function knowledge(): Knowledge {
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
  };
}

function pdfFile(name = 'brief.pdf'): File {
  return new File(['%PDF-1.4 sample text for upload'], name, {
    type: 'application/pdf',
    lastModified: 1_700_000_000_000,
  });
}

function renderUploader() {
  return render(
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
}

async function attachPdfAndCreate(file: File) {
  fireEvent.change(screen.getByTestId('biz-composer-prompt'), {
    target: { value: 'PDF ile bir Yansı anlat' },
  });
  fireEvent.change(await screen.findByTestId('biz-composer-pdf-input'), {
    target: { files: [file] },
  });
  fireEvent.click(screen.getByTestId('biz-composer-create'));
}

describe('08A.8C.3 PDF prepare retry identity (rendered uploader)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    apiMocks.prepareBusinessSourcesPdfUpload.mockReset();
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
      draft: {
        id: 'dddddddd-dddd-dddd-dddd-dddddddddddd',
        businessId: BIZ,
        title: 'Sohbet',
        summary: '',
        turns: [{ stepIndex: 1, question: 'Merak?', answer: 'Cevap' }],
        turnCount: 1,
        curiosityQuestion: 'Merak?',
        knowledgeSourcePins: [],
        knowledgeNotes: [],
        coverAssetId: null,
        coverAssetRevision: null,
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
      },
      creationPath: 'business_simple_ai_apply',
      published: false,
    });
  });

  it('preserves the operation key after a lost/failed response and reuses it on retry', async () => {
    apiMocks.prepareBusinessSourcesPdfUpload
      .mockRejectedValueOnce(new Error('network_lost'))
      .mockResolvedValueOnce({
        knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
        knowledgePoolMandatory: false,
      });

    renderUploader();
    const file = pdfFile();
    await attachPdfAndCreate(file);

    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(1));
    const key1 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[0][1].idempotencyKey;
    expect(typeof key1).toBe('string');
    expect(key1.length).toBeGreaterThan(8);

    fireEvent.click(screen.getByTestId('biz-composer-create'));
    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(2));
    const key2 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[1][1].idempotencyKey;
    expect(key2).toBe(key1);
  });

  it('retires the key after success so an intentional identical-file pick gets a new key', async () => {
    apiMocks.prepareBusinessSourcesPdfUpload.mockResolvedValue({
      knowledgeSourcePins: [{ knowledgeVersionId: KV, expectedRevision: 2 }],
      knowledgePoolMandatory: false,
    });

    renderUploader();
    const file = pdfFile('same.pdf');
    await attachPdfAndCreate(file);
    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(1));
    const key1 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[0][1].idempotencyKey;

    await waitFor(() => expect(apiMocks.applyBusinessDirectAiProposal).toHaveBeenCalled());
    // Fresh session after landing on review — return and re-create with same file bytes.
    fireEvent.click(screen.getByTestId('biz-conv-flow-1'));
    await screen.findByTestId('biz-minimal-composer');
    // Clear prior attachments by removing chip if present, then re-attach.
    const remove = screen.queryByTestId(/biz-composer-chip-remove-/);
    if (remove) fireEvent.click(remove);
    await attachPdfAndCreate(file);
    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(2));
    const key2 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[1][1].idempotencyKey;
    expect(key2).not.toBe(key1);
    expect(typeof key2).toBe('string');
  });
});
