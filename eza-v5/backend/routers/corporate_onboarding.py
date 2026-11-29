"""Independent Corporate onboarding routes (07I.5A.4-B3).

Public registration/login disabled by default. Prefer dedicated Corporate
cookie transport at activation — never eza_token.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.corporate_session_transport import (
    attach_corporate_session_cookie,
    clear_corporate_session_cookie,
    transport_contract,
)
from backend.auth.deps import require_corporate_principal
from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED
from backend.core.utils.dependencies import get_db
from backend.services import corporate_onboarding as onboarding

router = APIRouter(
    prefix="/api/corporate-onboarding",
    tags=["Corporate Onboarding"],
)


def _application_dto(row) -> dict[str, Any]:
    result = {column.name: getattr(row, column.name) for column in row.__table__.columns}
    return {
        key: str(v) if isinstance(v, (uuid.UUID, datetime)) else v
        for key, v in result.items()
    }


class RegisterBody(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=1024)


class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=1024)


class ApplicationBody(BaseModel):
    brandName: str
    contactName: str
    corporateEmail: str
    website: str | None = None
    companyInfo: str = ""


@router.get("/status")
async def corporate_onboarding_status() -> dict[str, Any]:
    return {
        "enabled": CORPORATE_PUBLIC_AUTH_ENABLED,
        "admission": onboarding.future_self_service_admission_hook(),
        "sessionTransport": transport_contract(),
    }


@router.post("/register")
async def register(
    body: RegisterBody,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await onboarding.register_corporate_principal(
        db, email=body.email, password=body.password, allow_fixture=False
    )
    if CORPORATE_PUBLIC_AUTH_ENABLED:
        attach_corporate_session_cookie(response, result["accessToken"])
    return result


@router.post("/login")
async def login(
    body: LoginBody,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await onboarding.login_corporate_principal(
        db, email=body.email, password=body.password, allow_fixture=False
    )
    if CORPORATE_PUBLIC_AUTH_ENABLED:
        attach_corporate_session_cookie(response, result["accessToken"])
    return result


@router.post("/logout")
async def logout(
    response: Response,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    result = await onboarding.logout_corporate_principal(
        db, user_id=claims["user_id"], session_id=claims.get("sid")
    )
    clear_corporate_session_cookie(response)
    return result


@router.get("/me")
async def me(
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return await onboarding.current_corporate_principal(db, claims)


@router.post("/applications")
async def submit_application(
    body: ApplicationBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    row = await onboarding.submit_corporate_application(
        db, claims, body.model_dump()
    )
    return _application_dto(row)


@router.get("/applications")
async def my_applications(
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    rows = await onboarding.list_corporate_applications(db, claims)
    return {"applications": [_application_dto(row) for row in rows]}


@router.get("/workspaces")
async def workspaces(
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return {"workspaces": await onboarding.list_corporate_workspaces(db, claims)}
