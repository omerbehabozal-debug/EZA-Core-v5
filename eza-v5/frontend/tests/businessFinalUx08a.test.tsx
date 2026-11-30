import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  BILIGN_BUSINESS_FINAL_UX_ENABLED,
  BUSINESS_FINAL_NAV,
  businessFinalUxActive,
  resolveBusinessFinalTab,
  resolveBusinessFinalUx,
} from '@/lib/eza/business/finalUx';
import { FLEXIBLE_ANSWER_ATTRIBUTION } from '@/lib/eza/business/flexibleAnswerLabels';

describe('08A Business final UX activation', () => {
  it('defaults final UX flag to false', () => {
    expect(BILIGN_BUSINESS_FINAL_UX_ENABLED).toBe(false);
    expect(businessFinalUxActive(false)).toBe(false);
    expect(businessFinalUxActive(true)).toBe(true);
  });

  it('exposes simplified four-tab navigation', () => {
    expect([...BUSINESS_FINAL_NAV]).toEqual([
      'Yansılarım',
      'Yansı Oluştur',
      'Marka Profilim',
      'Ayarlar',
    ]);
  });

  it('maps legacy tabs into simplified nav when fixture-active', () => {
    expect(resolveBusinessFinalTab('Genel Bakış', true)).toBe('Yansılarım');
    expect(resolveBusinessFinalTab('Bilgi Havuzu', true)).toBe('Yansı Oluştur');
    expect(resolveBusinessFinalTab('Yansı Oluştur', true)).toBe('Yansı Oluştur');
    expect(resolveBusinessFinalTab('Genel Bakış', false)).toBe('Genel Bakış');
  });

  it('keeps flexible attribution copy contract', () => {
    expect(FLEXIBLE_ANSWER_ATTRIBUTION.brand).toBe('Marka tarafından sağlanan bilgi');
    expect(FLEXIBLE_ANSWER_ATTRIBUTION.generalAi).toBe('Genel yapay zekâ bilgisi');
    expect(FLEXIBLE_ANSWER_ATTRIBUTION.missingBrand).toBe('Markaya ait bilgi bulunamadı');
  });

  it('wires finalUx into conversation create and manager', () => {
    const createSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/BusinessYansiConversationCreate.tsx'),
      'utf8'
    );
    const managerSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/SainaBusinessManager.tsx'),
      'utf8'
    );
    const previewSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/business-studio/YansiStudioDraftPreview.tsx'),
      'utf8'
    );
    const gateSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/SainaBusinessGate.tsx'),
      'utf8'
    );
    expect(createSrc).toContain('finalUx');
    expect(createSrc).toContain('İçeriğini ekle');
    expect(createSrc).toContain('finalUxDirectPublish');
    expect(createSrc).toContain('!finalUx');
    expect(createSrc).toContain('İncelemeye gönder');
    expect(managerSrc).toContain('BUSINESS_FINAL_NAV');
    expect(managerSrc).toContain('finalUx={finalUx}');
    expect(managerSrc).toContain('resolveBusinessFinalUx');
    expect(managerSrc).toContain('businessFinalUxEligible');
    expect(previewSrc).toContain('fullscreen');
    expect(previewSrc).toContain('yansi-studio-experience-preview--fullscreen');
    expect(gateSrc).toContain('Marka Oluştur');
    expect(resolveBusinessFinalUx(null)).toBe(false);
    expect(resolveBusinessFinalUx(null, false, false)).toBe(false);
    expect(resolveBusinessFinalUx(null, true, false)).toBe(false);
    expect(resolveBusinessFinalUx(null, true, true)).toBe(true);
    // Global public env alone must not open final UX without tenant eligibility.
    expect(resolveBusinessFinalUx(null, true, false)).toBe(false);
  });

  it('keeps personal continuation attribution component available', () => {
    const attrSrc = readFileSync(
      resolve(process.cwd(), 'components/saina/FlexibleAnswerAttribution.tsx'),
      'utf8'
    );
    const deskSrc = readFileSync(
      resolve(process.cwd(), 'components/mirror-landing/YansiDesktopExperience.tsx'),
      'utf8'
    );
    expect(attrSrc).toContain('FLEXIBLE_ANSWER_ATTRIBUTION');
    expect(deskSrc).toContain('FlexibleAnswerAttribution');
    expect(deskSrc).toContain('attributionKind');
  });
});
