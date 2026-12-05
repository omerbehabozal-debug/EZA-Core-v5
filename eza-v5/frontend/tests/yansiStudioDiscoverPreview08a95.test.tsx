/**
 * 08A.95 — Keşfet review preview: full-bleed cover atmosphere + framed Discover card.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import YansiStudioDraftPreview from '@/components/saina/business-studio/YansiStudioDraftPreview';
import type { YansiV2ConversationPreview } from '@/lib/eza/yansiV2ConversationCreate';

vi.mock('@/lib/eza/businessYansi', async () => {
  const actual = await vi.importActual<typeof import('@/lib/eza/businessYansi')>(
    '@/lib/eza/businessYansi',
  );
  return {
    ...actual,
    fetchBrandAssetPreview: vi.fn().mockResolvedValue('blob:preview-cover'),
  };
});

const preview: YansiV2ConversationPreview = {
  title: 'Merakın Yolculuğu',
  summary: 'Özet',
  curiosityQuestion: 'Merak başkası ile başlar mı?',
  turnCount: 1,
  turns: [
    {
      stepIndex: 1,
      question: 'Merak başkası ile başlar mı?',
      answer: 'Evet — paylaşılan merak büyür.',
      mediaTitle: null,
    },
  ],
  coverTitle: 'Kapak',
  linkedKnowledge: [],
  knowledgeNotes: [],
  mediaOptional: true,
};

describe('08A.95 Keşfet studio discover preview framing', () => {
  it('mounts StudioExperienceScene under the Discover card when cover is available', async () => {
    render(
      <YansiStudioDraftPreview
        mode="discover"
        businessId="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        brandName="BiligN"
        preview={preview}
        coverAssetId="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
      />,
    );

    expect(await screen.findByTestId('biz-conv-preview-scene-bleed')).toBeInTheDocument();
    expect(screen.getByTestId('biz-conv-preview-scene-plate')).toBeInTheDocument();
    expect(screen.getByTestId('biz-conv-preview-discover')).toHaveAttribute(
      'data-scene-state',
      'cover',
    );
    expect(screen.getByTestId('biz-conv-discover-card')).toBeInTheDocument();
  });

  it('wires FINAL_UX fullscreen for both Keşfet and Deneyimle in create source', () => {
    const createSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/BusinessYansiConversationCreate.tsx'),
      'utf8',
    );
    const previewSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/YansiStudioDraftPreview.tsx'),
      'utf8',
    );
    const cssSrc = readFileSync(resolve(process.cwd(), 'styles/saina-business.css'), 'utf8');

    expect(createSrc).toContain('fullscreen={Boolean(finalUx)}');
    expect(createSrc).toContain("finalUx ? ' biz-conv-preview--fullscreen' : ''");
    expect(previewSrc).toContain('yansi-studio-discover-preview');
    expect(previewSrc).toContain('StudioExperienceScene');
    expect(cssSrc).toContain('.yansi-studio-discover-preview');
    expect(cssSrc).toContain('.biz-conv-preview-device--over-scene');
  });
});
