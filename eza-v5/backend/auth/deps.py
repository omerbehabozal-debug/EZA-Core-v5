# -*- coding: utf-8 -*-
"""
Authentication Dependencies
FastAPI dependencies for JWT authentication and role-based access control
"""

from typing import Literal, Optional, Dict, Any
from fastapi import Depends, HTTPException, status, Header
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
import logging

from backend.core.utils.dependencies import get_db
from backend.auth.jwt import decode_jwt, get_user_from_token
from backend.auth.models import UserRole

logger = logging.getLogger(__name__)

# HTTP Bearer token security
security = HTTPBearer(auto_error=False)  # auto_error=False allows optional auth


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db)
) -> Dict[str, Any]:
    """
    Platform authentication dependency.

    Accepts new platform-stamped tokens and legacy platform tokens without realm.
    Rejects Corporate tokens. Token role claims do not replace DB authorization
    for privileged actions; this returns JWT claims for route wiring.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required"
        )
    
    token = credentials.credentials
    user_info = get_user_from_token(token, expected_realm="platform", allow_legacy_platform=True)
    
    if user_info is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token"
        )

    # Authoritative DB principal/realm check — failures must not silently authorize.
    try:
        from backend.services.production_auth import get_user_by_id
        from backend.auth.identity_realm import REALM_PLATFORM, REALM_CORPORATE

        row = await get_user_by_id(db, user_info["user_id"])
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "principal_not_found"},
            )
        if not getattr(row, "is_active", True):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "inactive_account"},
            )
        db_realm = getattr(row, "identity_realm", REALM_PLATFORM) or REALM_PLATFORM
        if db_realm == REALM_CORPORATE:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "realm_mismatch"},
            )
        if db_realm != REALM_PLATFORM:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "identity_realm_unknown"},
            )
        user_info["realm"] = REALM_PLATFORM
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("platform_auth_db_validation_failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "auth_service_unavailable"},
        ) from None

    return user_info


async def require_corporate_principal(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Corporate-only authentication with server session binding.

    Public Corporate login remains disabled; this dependency is for controlled
    fixture / future Corporate routes only.
    """
    from backend.auth.identity_realm import (
        CORPORATE_PUBLIC_AUTH_ENABLED,
        REALM_CORPORATE,
    )
    from backend.services import auth_sessions as sessions
    from backend.services.production_auth import get_user_by_id

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    user_info = get_user_from_token(
        credentials.credentials,
        expected_realm=REALM_CORPORATE,
        allow_legacy_platform=False,
    )
    if user_info is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "invalid_corporate_token"},
        )
    try:
        row = await get_user_by_id(db, user_info["user_id"])
        if row is None or not getattr(row, "is_active", True):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "inactive_account"},
            )
        db_realm = getattr(row, "identity_realm", None)
        if db_realm != REALM_CORPORATE:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "realm_mismatch"},
            )
        await sessions.assert_session_active(
            db,
            session_id=user_info.get("sid"),
            user_id=user_info["user_id"],
            identity_realm=REALM_CORPORATE,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("corporate_auth_db_validation_failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "auth_service_unavailable"},
        ) from None
    # Activation gate: public Corporate auth remains off; fixture tokens still
    # validate through this dependency for controlled tests.
    user_info["realm"] = REALM_CORPORATE
    user_info["corporate_public_auth_enabled"] = CORPORATE_PUBLIC_AUTH_ENABLED
    return user_info


def require_role(allowed_roles: list[UserRole]) -> callable:
    """
    Dependency factory for role-based access control
    
    Args:
        allowed_roles: List of allowed roles
    
    Returns:
        FastAPI dependency function
    """
    async def role_checker(
        current_user: dict = Depends(get_current_user)
    ) -> dict:
        user_role = current_user.get("role")
        
        if user_role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied. Required roles: {allowed_roles}"
            )
        
        return current_user
    
    return role_checker


# Convenience functions for common role requirements
def require_admin():
    """Require admin role"""
    return require_role(["admin"])


def require_corporate_or_admin():
    """Require corporate or admin role"""
    return require_role(["corporate", "admin"])


def require_regulator_or_admin():
    """Require regulator or admin role"""
    return require_role(["regulator", "admin"])

