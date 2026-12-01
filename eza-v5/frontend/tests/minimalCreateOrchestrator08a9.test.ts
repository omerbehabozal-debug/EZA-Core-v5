/**
 * 08A.9 — minimal composer orchestration helpers (mocked, no paid AI).
 */
import { describe, expect, it, vi } from 'vitest';
import {
  buildObservationGate,
  buildProposeTopicHint,
  collectBrandAssetIds,
  mediaAttachmentsRequiringObservation,
  progressForPhase,
  waitForRequiredObservations,
  type ComposerAttachment,
  type ObservationView,
} from '@/lib/eza/business/minimalCreateOrchestrator';

describe('minimalCreateOrchestrator 08A.9', () => {
  it('keeps creator prompt separate from observation evidence (topicHint = prompt only)', () => {
    const hint = buildProposeTopicHint('Mimari hikâyeyi anlat');
    expect(hint).toBe('Mimari hikâyeyi anlat');
    expect(hint).not.toContain('MAKİNE GÖZLEMİ');
  });

  it('collects media attachments that require observation wait', () => {
    const attachments: ComposerAttachment[] = [
      { localId: '1', kind: 'image', label: 'a.jpg', uploadedAssetId: 'img-1' },
      { localId: '2', kind: 'pdf', label: 'c.pdf', file: new File(['x'], 'c.pdf') },
      { localId: '3', kind: 'knowledge', label: 'kb', knowledgeVersionId: 'k1' },
      { localId: '4', kind: 'library', label: 'lib', assetId: 'lib-1' },
    ];
    const media = mediaAttachmentsRequiringObservation(attachments);
    expect(media.map((m) => m.localId)).toEqual(['1', '4']);
    expect(collectBrandAssetIds(attachments)).toEqual(['img-1', 'lib-1']);
  });

  it('gates when observation fails/unavailable and never silently ignores', () => {
    const views: ObservationView[] = [
      { assetId: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', status: 'ready', summary: 'ok' },
      {
        assetId: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
        status: 'unavailable',
        reason: 'observations_disabled',
      },
    ];
    const gate = buildObservationGate(views);
    expect(gate).not.toBeNull();
    expect(gate?.missing).toHaveLength(1);
    expect(gate?.message).toMatch(/yeniden dene|devam/i);
  });

  it('waits until ready within bounds and maps timeout honestly', async () => {
    let n = 0;
    const poll = vi.fn(async (assetId: string): Promise<ObservationView> => {
      n += 1;
      return {
        assetId,
        status: n >= 2 ? 'ready' : 'queued',
        summary: n >= 2 ? 'görsel özeti' : null,
        fullVideoUnderstood: false,
      };
    });
    const views = await waitForRequiredObservations(['asset-1'], poll, {
      timeoutMs: 5_000,
      pollMs: 1,
    });
    expect(views[0]?.status).toBe('ready');
    expect(views[0]?.fullVideoUnderstood).toBe(false);

    const timed = await waitForRequiredObservations(
      ['asset-2'],
      async () => ({ assetId: 'asset-2', status: 'running' }),
      { timeoutMs: 5, pollMs: 1 },
    );
    expect(timed[0]?.status).toBe('timeout');
  });

  it('exposes progress labels for prep → analyze → create → review', () => {
    expect(progressForPhase('preparing').label).toMatch(/Hazırlanıyor/);
    expect(progressForPhase('analyzing').label).toMatch(/Anlıyor/);
    expect(progressForPhase('proposing').label).toMatch(/Oluşturuyor/);
    expect(progressForPhase('review').label).toMatch(/İnceleme/);
  });
});
