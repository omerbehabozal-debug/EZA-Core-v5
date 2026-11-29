/**
 * Dual Mode policy DTOs + client-side shape helpers (07I.5A.1).
 *
 * Server resolver is authoritative. Client mode/policy must never be trusted
 * for publish or live answers. Flexible live execution stays closed.
 */

export const BUSINESS_ANSWER_POLICY_V1 = 'business-answer-policy-v1' as const;
export const BUSINESS_EFFECTIVE_POLICY_V1 = 'business-effective-policy-v1' as const;

export type AnswerPolicyMode = 'flexible_grounded' | 'strict_grounded';
export type WorkflowMode = 'business' | 'corporate';
export type PublicationWorkflow = 'direct' | 'reviewed' | 'legacy_compatible';

export type BusinessAnswerPolicyV1 = {
  schemaVersion: typeof BUSINESS_ANSWER_POLICY_V1;
  mode: AnswerPolicyMode;
};

export type BusinessEffectivePolicyV1 = {
  schemaVersion: typeof BUSINESS_EFFECTIVE_POLICY_V1;
  workflowMode: WorkflowMode | null;
  workflowRevision: number | null;
  publicationWorkflow: PublicationWorkflow;
  answerPolicy: BusinessAnswerPolicyV1 | null;
};

/** Mirrors backend FLEXIBLE_LIVE_ANSWERS_ENABLED — off in 07I.5A.1. */
export const FLEXIBLE_LIVE_ANSWERS_ENABLED = false;

export function isAnswerPolicyV1(raw: unknown): raw is BusinessAnswerPolicyV1 {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  const row = raw as Record<string, unknown>;
  return (
    row.schemaVersion === BUSINESS_ANSWER_POLICY_V1 &&
    (row.mode === 'flexible_grounded' || row.mode === 'strict_grounded') &&
    Object.keys(row).every((key) => key === 'schemaVersion' || key === 'mode')
  );
}

/**
 * Display-only helper. Does not authorize publish or live answers.
 * Unknown workflow fails closed (null).
 */
export function describeWorkflowMode(workflowMode: string | null | undefined): {
  publicationWorkflow: PublicationWorkflow;
  answerMode: AnswerPolicyMode | null;
  legacy: boolean;
} | null {
  if (workflowMode == null || workflowMode === '') {
    return {
      publicationWorkflow: 'legacy_compatible',
      answerMode: null,
      legacy: true,
    };
  }
  if (workflowMode === 'business') {
    return {
      publicationWorkflow: 'direct',
      answerMode: 'flexible_grounded',
      legacy: false,
    };
  }
  if (workflowMode === 'corporate') {
    return {
      publicationWorkflow: 'reviewed',
      answerMode: 'strict_grounded',
      legacy: false,
    };
  }
  return null;
}
