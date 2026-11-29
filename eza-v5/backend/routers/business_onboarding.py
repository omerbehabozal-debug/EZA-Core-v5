"""Business brand onboarding routes (07I.5A.4-B-R Shared Brand Admission).

POST /brands submits the shared BusinessBrandApplication lifecycle — it does
not immediately provision or self-approve a brand. Public activation remains off.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user
from backend.core.utils.dependencies import get_db
from backend.services import business_onboarding as onboarding

router = APIRouter(
    prefix="/api/business-onboarding",
    tags=["Business Onboarding"],
)


class CreateBrandBody(BaseModel):
    """Adapter body — maps onto shared application fields.

    ``idempotencyKey`` retained for wire compatibility; open-application
    uniqueness is the admission guard (no self-approved provision).
    """

    brandName: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    logoUrl: str | None = Field(default=None, max_length=2000)
    contactName: str | None = Field(default=None, max_length=120)
    corporateEmail: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=500)
    companyInfo: str = Field(default="", max_length=2000)
    idempotencyKey: str = Field(default="", max_length=128)


@router.get("/status")
async def business_onboarding_status() -> dict[str, Any]:
    return {
        "enabled": onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED,
        "productKind": "business",
        "requiresPlatformAuth": True,
        "admissionMode": onboarding.BUSINESS_ADMISSION_MODE,
        "lifecycle": "shared_BusinessBrandApplication",
        "immediateProvision": False,
        "verificationSeparateFromAdmission": True,
    }


@router.post("/brands")
async def create_brand(
    body: CreateBrandBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    # Activation gate inside service — submit application, never self-provision.
    return await onboarding.create_business_brand(
        db,
        claims,
        brand_name=body.brandName,
        description=body.description,
        logo_url=body.logoUrl,
        contact_name=body.contactName,
        corporate_email=body.corporateEmail,
        website=body.website,
        company_info=body.companyInfo,
        idempotency_key=body.idempotencyKey,
        allow_fixture=False,
        commit=True,
    )


@router.get("/applications")
async def list_applications(
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return {"items": await onboarding.list_business_applications(db, claims)}


@router.get("/workspaces")
async def list_workspaces(
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return {"items": await onboarding.list_business_workspaces(db, claims)}
