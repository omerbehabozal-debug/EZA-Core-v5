/**
 * 08A.8C.3 — PDF prepare idempotency key lifecycle via rendered uploader.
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
  createBusinessSimpleDraft: vi.fn(),
  applyBusinessDirectAiProposal: vi.fn(),
  publishBusinessDirectConversation: vi.fn(),
  publishBusinessDirectImage: vi.fn(),
  prepareBusinessSources: vi.fn(),
  prepareBusinessSourcesPdfUpload: vi.fn(),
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
    business_id: BIZ,
    title: 'Fırın',
    category: 'ürün',
    content: 'Ekmek tarifi',
    source: 'manual',
    public_allowed: true,
    status: 'published',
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

async function uploadPdf(file: File) {
  const input = await screen.findByTestId('biz-conv-pdf-upload');
  fireEvent.change(input, { target: { files: [file] } });
}

describe('08A.8C.3 PDF prepare retry identity (rendered uploader)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMocks.prepareBusinessSourcesPdfUpload.mockReset();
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
    await uploadPdf(file);

    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(1));
    const key1 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[0][1].idempotencyKey;
    expect(typeof key1).toBe('string');
    expect(key1.length).toBeGreaterThan(8);

    await uploadPdf(file);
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
    await uploadPdf(file);
    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(1));
    const key1 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[0][1].idempotencyKey;

    await uploadPdf(file);
    await waitFor(() => expect(apiMocks.prepareBusinessSourcesPdfUpload).toHaveBeenCalledTimes(2));
    const key2 = apiMocks.prepareBusinessSourcesPdfUpload.mock.calls[1][1].idempotencyKey;
    expect(key2).not.toBe(key1);
    expect(typeof key2).toBe('string');
  });
});
