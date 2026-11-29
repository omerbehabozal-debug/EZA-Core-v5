"""Server-side auth session foundation (07I.5A.4-A).

Corporate access tokens bind to a revocable AuthSession row. Platform tokens
remain JWT-stateless for compatibility; Corporate logout revokes only its sid.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_CORPORATE, REALM_PLATFORM, normalize_identity_realm
from backend.models.production import AuthSession, User


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def create_auth_session(
    db: AsyncSession,
    *,
    user_id,
    identity_realm: str,
    ttl_hours: int = 8,
    commit: bool = True,
) -> AuthSession:
    realm = normalize_identity_realm(identity_realm)
    now = _utcnow()
    row = AuthSession(
        id=uuid.uuid4(),
        user_id=uuid.UUID(str(user_id)),
        identity_realm=realm,
        created_at=now,
        expires_at=now + timedelta(hours=ttl_hours),
        revoked_at=None,
    )
    db.add(row)
    if commit:
        await db.commit()
        await db.refresh(row)
    else:
        await db.flush()
    return row


async def load_auth_session(db: AsyncSession, session_id) -> AuthSession | None:
    """Load session from authoritative DB state (not stale identity-map cache).

    ``db.get()`` may return an already-loaded ORM instance whose ``revoked_at`` /
    ``expires_at`` are outdated after a concurrent revoke/expiry update. Always
    re-select with ``populate_existing=True``.
    """
    try:
        sid = uuid.UUID(str(session_id))
    except (TypeError, ValueError):
        return None
    result = await db.execute(
        select(AuthSession)
        .where(AuthSession.id == sid)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def assert_session_active(
    db: AsyncSession,
    *,
    session_id,
    user_id,
    identity_realm: str,
) -> AuthSession:
    from fastapi import HTTPException

    row = await load_auth_session(db, session_id)
    if row is None:
        raise HTTPException(401, detail={"code": "session_invalid"})
    if str(row.user_id) != str(user_id):
        raise HTTPException(401, detail={"code": "session_principal_mismatch"})
    if row.identity_realm != normalize_identity_realm(identity_realm):
        raise HTTPException(401, detail={"code": "session_realm_mismatch"})
    if row.revoked_at is not None:
        raise HTTPException(401, detail={"code": "session_revoked"})
    exp = row.expires_at
    if exp.tzinfo is not None:
        exp = exp.replace(tzinfo=None)
    if exp <= _utcnow():
        raise HTTPException(401, detail={"code": "session_expired"})
    return row


async def revoke_auth_session(db: AsyncSession, session_id, *, user_id=None) -> bool:
    row = await load_auth_session(db, session_id)
    if row is None:
        return False
    if user_id is not None and str(row.user_id) != str(user_id):
        return False
    if row.revoked_at is None:
        row.revoked_at = _utcnow()
        await db.commit()
    return True


async def create_corporate_fixture_principal(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    role: str = "user",
) -> tuple[User, AuthSession, str]:
    """Disposable-test helper. Does not enable public Corporate registration."""
    from backend.services.production_auth import (
        create_access_token_for_realm,
        create_user,
    )

    user = await create_user(
        db,
        email=email,
        password=password,
        role=role,
        identity_realm=REALM_CORPORATE,
        commit=True,
    )
    # Explicitly clear personal entitlement surface for corporate fixtures.
    user.mirror_plan = "free"
    user.public_display_name = None
    await db.commit()
    await db.refresh(user)
    session = await create_auth_session(
        db, user_id=user.id, identity_realm=REALM_CORPORATE, commit=True
    )
    token = create_access_token_for_realm(
        user, realm=REALM_CORPORATE, session_id=str(session.id)
    )
    return user, session, token
