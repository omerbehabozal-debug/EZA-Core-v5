'use client';

/**
 * 08A — restrained attribution for Business flexible_grounded live answers.
 */

import {
  FLEXIBLE_ANSWER_ATTRIBUTION,
  type FlexibleAnswerSegmentKind,
} from '@/lib/eza/business/flexibleAnswerLabels';

const KIND_TO_LABEL: Record<FlexibleAnswerSegmentKind, string> = {
  brand: FLEXIBLE_ANSWER_ATTRIBUTION.brand,
  general_ai: FLEXIBLE_ANSWER_ATTRIBUTION.generalAi,
  missing_brand: FLEXIBLE_ANSWER_ATTRIBUTION.missingBrand,
};

export default function FlexibleAnswerAttribution({
  kind,
}: {
  kind: FlexibleAnswerSegmentKind | string | null | undefined;
}) {
  if (!kind || !(kind in KIND_TO_LABEL)) return null;
  const label = KIND_TO_LABEL[kind as FlexibleAnswerSegmentKind];
  return (
    <p
      className="yansi-flexible-attribution"
      data-testid="yansi-flexible-attribution"
      data-attribution-kind={kind}
    >
      {label}
    </p>
  );
}
