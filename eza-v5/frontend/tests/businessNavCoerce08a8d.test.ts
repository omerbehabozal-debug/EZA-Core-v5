/**
 * 08A.8D — Business nav tab stays valid across async readiness / eligibility flips.
 */
import { describe, expect, it } from 'vitest';
import {
  BUSINESS_FINAL_NAV,
  coerceBusinessNavTab,
  resolveBusinessFinalTab,
} from '@/lib/eza/business/finalUx';

describe('08A.8D coerceBusinessNavTab', () => {
  it('maps legacy Genel Bakış to Yansılarım when final UX becomes active', () => {
    expect(coerceBusinessNavTab('Genel Bakış', true)).toBe('Yansılarım');
  });

  it('keeps final UX tabs stable', () => {
    for (const tab of BUSINESS_FINAL_NAV) {
      expect(coerceBusinessNavTab(tab, true)).toBe(tab);
    }
  });

  it('maps knowledge/media legacy tabs into create when final UX is on', () => {
    expect(coerceBusinessNavTab('Bilgi Havuzu', true)).toBe('Yansı Oluştur');
    expect(coerceBusinessNavTab('İçerik Kütüphanesi', true)).toBe('Yansı Oluştur');
  });

  it('maps Marka Profilim back to Ayarlar when leaving final UX', () => {
    expect(coerceBusinessNavTab('Marka Profilim', false)).toBe('Ayarlar');
  });

  it('preserves legacy tabs when final UX is off', () => {
    expect(coerceBusinessNavTab('Genel Bakış', false)).toBe('Genel Bakış');
    expect(coerceBusinessNavTab('Yansı Oluştur', false)).toBe('Yansı Oluştur');
  });

  it('resolveBusinessFinalTab still matches coerce for fixture-active path', () => {
    expect(resolveBusinessFinalTab('Genel Bakış', true)).toBe(
      coerceBusinessNavTab('Genel Bakış', true)
    );
  });
});
