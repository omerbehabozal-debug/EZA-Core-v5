# -*- coding: utf-8 -*-
"""
JWT Authentication
JWT token creation and validation
"""

from datetime import datetime, timedelta
from typing import Optional, Dict, Any, Literal
from jose import JWTError, jwt
import logging

from backend.config import get_settings, resolve_jwt_secret
from backend.auth.models import UserRole

logger = logging.getLogger(__name__)


def create_jwt(
    user_id: int,
    role: UserRole,
    expires_in_hours: int = 8
) -> str:
    """
    Create a JWT token for a user
    
    Args:
        user_id: User ID
        role: User role (admin, corporate, regulator)
        expires_in_hours: Token expiration in hours (default: 8)
    
    Returns:
        JWT token string
    """
    settings = get_settings()
    jwt_secret = resolve_jwt_secret(settings)
    
    # Calculate expiration
    expire = datetime.utcnow() + timedelta(hours=expires_in_hours)
    
    # Create payload
    payload = {
        "sub": str(user_id),  # Subject (user ID)
        "role": role,
        "exp": expire,
        "iat": datetime.utcnow(),
        "type": "access"
    }
    
    # Encode token
    encoded_jwt = jwt.encode(
        payload,
        jwt_secret,
        algorithm="HS256"
    )
    
    logger.debug(f"JWT token created for user {user_id} with role {role}")
    
    return encoded_jwt


def decode_jwt(token: str) -> Optional[Dict[str, Any]]:
    """
    Decode and verify a JWT token
    
    Args:
        token: JWT token string
    
    Returns:
        Decoded payload dict or None if invalid
    """
    settings = get_settings()
    jwt_secret = resolve_jwt_secret(settings)
    
    try:
        # Audience/realm are enforced in get_user_from_token (platform vs corporate).
        payload = jwt.decode(
            token,
            jwt_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        
        # Log token expiry info for debugging
        if "exp" in payload:
            exp_timestamp = payload["exp"]
            exp_datetime = datetime.fromtimestamp(exp_timestamp)
            now = datetime.utcnow()
            time_until_expiry = exp_datetime - now
            logger.debug(f"JWT token decoded successfully. Expires in: {time_until_expiry.total_seconds()} seconds ({time_until_expiry})")
        
        return payload
    except JWTError as e:
        error_msg = str(e)
        logger.warning(f"JWT decode failed: {error_msg}")
        
        # Try to decode without verification to get expiry info for debugging
        try:
            # Decode without verification - still need to provide key but options will skip verification
            unverified = jwt.decode(
                token, 
                jwt_secret,  # Key is still required
                algorithms=["HS256"],
                options={"verify_signature": False, "verify_exp": False}
            )
            if "exp" in unverified:
                exp_timestamp = unverified["exp"]
                exp_datetime = datetime.fromtimestamp(exp_timestamp)
                now = datetime.utcnow()
                time_since_expiry = now - exp_datetime
                logger.warning(f"Token expiry info: Expired at {exp_datetime} UTC, {time_since_expiry.total_seconds():.0f} seconds ago (current time: {now} UTC)")
            else:
                logger.warning(f"Token has no expiry field (exp)")
        except Exception as decode_err:
            logger.warning(f"Could not decode token even without verification: {decode_err}")
        
        return None


def get_user_from_token(
    token: str,
    *,
    expected_realm: str | None = "platform",
    allow_legacy_platform: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Extract user information from JWT token with realm/audience boundary checks.

    expected_realm:
      - "platform": accept new platform tokens; optionally legacy tokens without realm
      - "corporate": require corporate realm + audience + session id claim
      - None: return raw claims after signature/exp/type checks (tests only)

    Corporate tokens are never accepted as platform credentials.
    Legacy tokens without realm are never accepted as Corporate credentials.
    """
    from backend.auth.identity_realm import (
        ACCESS_TOKEN_TYPE,
        AUD_CORPORATE,
        AUD_PLATFORM,
        REALM_CORPORATE,
        REALM_PLATFORM,
        TOKEN_ISSUER,
        normalize_identity_realm,
        IdentityRealmError,
    )

    payload = decode_jwt(token)
    if payload is None:
        return None

    user_id = payload.get("sub") or payload.get("user_id")
    role = payload.get("role")
    token_type = payload.get("type")
    if not user_id or not role:
        return None
    if token_type is not None and token_type != ACCESS_TOKEN_TYPE:
        return None

    raw_realm = payload.get("realm")
    raw_aud = payload.get("aud")
    raw_iss = payload.get("iss")
    sid = payload.get("sid")

    # Reject client-controlled nonsense early.
    if "realm" in payload and raw_realm is None:
        return None

    try:
        if raw_realm is not None and raw_realm != "":
            realm = normalize_identity_realm(raw_realm)
        else:
            realm = None
    except IdentityRealmError:
        return None

    if expected_realm == REALM_PLATFORM or expected_realm == "platform":
        if realm == REALM_CORPORATE or raw_aud == AUD_CORPORATE:
            return None
        if realm is None:
            if not allow_legacy_platform:
                return None
            realm = REALM_PLATFORM
        elif realm != REALM_PLATFORM:
            return None
        if raw_aud is not None and raw_aud != AUD_PLATFORM:
            return None
        if raw_iss is not None and raw_iss != TOKEN_ISSUER:
            return None
    elif expected_realm == REALM_CORPORATE or expected_realm == "corporate":
        if realm != REALM_CORPORATE:
            return None
        if raw_aud != AUD_CORPORATE:
            return None
        if raw_iss != TOKEN_ISSUER:
            return None
        if not sid:
            return None
    elif expected_realm is None:
        if realm is None:
            realm = REALM_PLATFORM
    else:
        return None

    return {
        "user_id": str(user_id),
        "sub": str(user_id),
        "role": role,
        "email": payload.get("email"),
        "realm": realm,
        "aud": raw_aud,
        "iss": raw_iss,
        "sid": str(sid) if sid else None,
        "type": token_type or ACCESS_TOKEN_TYPE,
    }

