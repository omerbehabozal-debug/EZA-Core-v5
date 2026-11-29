"""Corporate private workspace adapters (07I.5D).

Thin product-bound wrappers over existing Business services / DTOs.
No parallel Knowledge Pool, Studio, or draft engines.
Corporate authentication remains separate from platform authentication.
Final Corporate dashboard UI is out of scope for this phase.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED, REALM_CORPORATE
from backend.services.business_yansi.product_authorization import (
    PRODUCT_CORPORATE,
    authorize_product_access,
)
from backend.services.business_yansi.service import actor, fail, uid
from backend.services.business_yansi.tenant_capabilities import (
    CAP_YANSI_APPROVE,
    CAP_YANSI_PREPARE,
    CAP_YANSI_PUBLISH,
    CAP_YANSI_REVIEW,
    load_effective_capabilities,
    require_tenant_capability,
)
from backend.services.corporate_onboarding import corporate_workspace_dto
from backend.services.corporate_reviewed_publication import (
    CORPORATE_REVIEWED_PUBLICATION_ENABLED,
    activation_isolation_snapshot,
    assert_corporate_reviewed_publication_enabled,
)
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.models.business_yansi import BusinessProfile


# Adapter surface inventory — maps Corporate private API needs → reused services.
CORPORATE_ADAPTER_INVENTORY: dict[str, dict[str, Any]] = {
    "workspaceSettings": {
        "service": "corporate_onboarding.corporate_workspace_dto + product_authorization",
        "auth": "require_corporate_principal + authorize_product_access",
    },
    "knowledgePool": {
        "service": "business_yansi knowledge / conversation_draft_v2 knowledge pins",
        "note": "Same BusinessKnowledgeVersion store; Corporate realm gate on access",
    },
    "assetLibrary": {
        "service": "business brand assets / publish_image_v2 pin checks",
        "note": "No automatic public exposure of Corporate originals",
    },
    "memberManagement": {
        "service": "business_yansi BusinessMember + tenant_capabilities",
        "note": "OrganizationUser alone never grants publication authority",
    },
    "tenantCapabilities": {
        "service": "tenant_capabilities (business.yansi.prepare|review|approve|publish)",
        "note": "No duplicate Corporate capability namespace",
    },
    "studio": {
        "service": "business_studio / yansi_v2 draft services",
        "note": "Adapter only — no separate Corporate studio engine",
    },
    "aiProposals": {
        "service": "existing AI conversation proposal paths (Business)",
        "note": "Untrusted content; policy not client-controlled",
    },
    "coverPreparation": {
        "service": "Cover AI + brand asset pins on ConversationDraftV2",
    },
    "draftManagement": {
        "service": "conversation_draft_v2",
        "capability": CAP_YANSI_PREPARE,
    },
    "review": {
        "service": "corporate_reviewed_publication.transition_corporate_draft → review",
        "capability": CAP_YANSI_REVIEW,
    },
    "approval": {
        "service": "corporate_reviewed_publication.transition_corporate_draft → approved",
        "capability": CAP_YANSI_APPROVE,
    },
    "publication": {
        "service": "corporate_reviewed_publication.publish_corporate_reviewed_conversation",
        "capability": CAP_YANSI_PUBLISH,
    },
}


def adapter_inventory() -> dict[str, Any]:
    """Inventory plus readiness: which operations have callable authenticated routes.

    Inventory metadata alone does **not** mean dashboard integration is complete.
    """
    implemented_routes = {
        "GET /api/corporate-workspace/adapters": "inventory",
        "GET /api/corporate-workspace/activation": "activation",
        "GET /api/corporate-workspace/{business_id}": "workspaceSettings",
        "GET /api/corporate-workspace/{business_id}/drafts": "draftManagement.list",
        "POST /api/corporate-workspace/{business_id}/drafts/{draft_id}/transition": "review+approval",
        "POST /api/corporate-workspace/{business_id}/drafts/{draft_id}/publish": "publication",
    }
    missing_for_dashboard = [
        "knowledgePool.list/create/revise",
        "assetLibrary.list/upload/approve",
        "memberManagement.list/invite/grants",
        "tenantCapabilities.get/patch (dedicated)",
        "studio.session/canvas",
        "aiProposals.create/accept",
        "coverPreparation.generate/pin",
        "draftManagement.create/revise (Corporate-prefixed)",
    ]
    return {
        "schemaVersion": "corporate-workspace-adapters-v1",
        "adapters": CORPORATE_ADAPTER_INVENTORY,
        "activation": activation_isolation_snapshot(),
        "dashboardImplemented": False,
        "implementedAuthenticatedRoutes": implemented_routes,
        "missingAdaptersForDashboard": missing_for_dashboard,
        "inventoryOnlyMappings": [
            key for key in CORPORATE_ADAPTER_INVENTORY
            if key not in {
                "workspaceSettings",
                "draftManagement",
                "review",
                "approval",
                "publication",
            }
        ],
        "authSeparation": {
            "corporatePrincipal": "require_corporate_principal / REALM_CORPORATE",
            "platformPrincipal": "get_current_user / REALM_PLATFORM",
            "sharedCookieForbidden": True,
        },
    }


async def authorize_corporate_workspace(
    db: AsyncSession,
    claims: dict[str, Any],
    business_id,
    *,
    minimum: str = "viewer",
) -> dict[str, Any]:
    user = await actor(db, claims)
    ctx = await authorize_product_access(db, business_id, user.id, minimum)
    if ctx.product_kind != PRODUCT_CORPORATE:
        fail("corporate_workspace_requires_corporate_product", 403)
    if ctx.actor_realm != REALM_CORPORATE:
        fail("corporate_product_requires_corporate_realm", 403)
    brand = await db.get(BusinessProfile, uid(business_id))
    if brand is None:
        fail("business_not_found", 404)
    caps = await load_effective_capabilities(db, business_id, user.id)
    return {
        "principal": {
            "userId": str(user.id).lower(),
            "identityRealm": ctx.actor_realm,
            "role": ctx.actor_role,
        },
        "workspace": corporate_workspace_dto(brand),
        "productAccess": {
            "productKind": ctx.product_kind,
            "productRevision": ctx.product_revision,
            "verified": ctx.verified,
            "official": ctx.official,
            "orgStatus": ctx.org_status,
            "businessStatus": ctx.business_status,
        },
        "effectivePolicy": ctx.effective_policy,
        "capabilities": list(caps.get("effectiveCapabilities") or []),
        "activation": {
            **activation_isolation_snapshot(),
            "CORPORATE_PUBLIC_AUTH_ENABLED": CORPORATE_PUBLIC_AUTH_ENABLED,
            "CORPORATE_REVIEWED_PUBLICATION_ENABLED": CORPORATE_REVIEWED_PUBLICATION_ENABLED,
        },
    }


async def list_corporate_drafts(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    assert_corporate_reviewed_publication_enabled(allow_fixture=allow_fixture)
    await authorize_corporate_workspace(db, claims, business_id, minimum="viewer")
    user = await actor(db, claims)
    await require_tenant_capability(
        db, business_id, user.id, CAP_YANSI_PREPARE, action="list_drafts"
    )
    listed = await drafts.list_conversation_drafts_v2(
        db, business_id=str(uid(business_id)), actor_user_id=str(user.id)
    )
    return {
        **listed,
        "publicationWorkflow": "reviewed",
        "answerPolicyMode": "strict_grounded",
    }
