/**
 * 07I.5C — attribution labels for Business flexible_grounded live answers.
 * Backend is authoritative; these strings mirror the server contract for future
 * Business / Deneyimle UI. Do not redesign conversation layout in this phase.
 */

export const BUSINESS_ANSWER_CONTRACT_V1 = 'business-answer-v1' as const;

export const FLEXIBLE_ANSWER_ATTRIBUTION = {
  brand: 'Marka tarafından sağlanan bilgi',
  generalAi: 'Genel yapay zekâ bilgisi',
  missingBrand: 'Markaya ait bilgi bulunamadı',
} as const;

export type FlexibleAnswerSegmentKind = 'brand' | 'general_ai' | 'missing_brand';
