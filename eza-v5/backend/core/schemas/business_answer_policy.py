"""Dual Mode answer / effective policy DTOs (07I.5A.1).

Schemas only. Writers and live flexible execution stay closed in this stage.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ANSWER_POLICY_SCHEMA_VERSION = "business-answer-policy-v1"
EFFECTIVE_POLICY_SCHEMA_VERSION = "business-effective-policy-v1"

AnswerPolicyMode = Literal["flexible_grounded", "strict_grounded"]
WorkflowMode = Literal["business", "corporate"]
PublicationWorkflow = Literal["direct", "reviewed", "legacy_compatible"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BusinessAnswerPolicyV1(Strict):
    schemaVersion: Literal["business-answer-policy-v1"] = ANSWER_POLICY_SCHEMA_VERSION
    mode: AnswerPolicyMode


class BusinessEffectivePolicyV1(Strict):
    schemaVersion: Literal["business-effective-policy-v1"] = EFFECTIVE_POLICY_SCHEMA_VERSION
    workflowMode: WorkflowMode | None
    workflowRevision: int | None = Field(default=None, ge=1)
    publicationWorkflow: PublicationWorkflow
    answerPolicy: BusinessAnswerPolicyV1 | None

    @model_validator(mode="after")
    def revision_matches_mode(self):
        if self.workflowMode is None:
            if self.workflowRevision is not None:
                raise ValueError("legacy_workflow_revision_forbidden")
            if self.publicationWorkflow != "legacy_compatible":
                raise ValueError("legacy_publication_workflow_required")
            if self.answerPolicy is not None:
                raise ValueError("legacy_answer_policy_forbidden")
            return self
        if self.workflowRevision is None:
            raise ValueError("workflow_revision_required")
        if self.publicationWorkflow == "legacy_compatible":
            raise ValueError("legacy_publication_workflow_forbidden")
        if self.answerPolicy is None:
            raise ValueError("answer_policy_required")
        if self.workflowMode == "business":
            if self.publicationWorkflow != "direct":
                raise ValueError("business_requires_direct")
            if self.answerPolicy.mode != "flexible_grounded":
                raise ValueError("business_requires_flexible")
        if self.workflowMode == "corporate":
            if self.publicationWorkflow != "reviewed":
                raise ValueError("corporate_requires_reviewed")
            if self.answerPolicy.mode != "strict_grounded":
                raise ValueError("corporate_requires_strict")
        return self
