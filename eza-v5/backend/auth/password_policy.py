"""Shared backend password validation for new credentials and password changes.

Hashing algorithm: bcrypt (via the ``bcrypt`` package).
bcrypt silently truncates inputs longer than 72 bytes — reject those upfront.
Does not normalize or trim passwords. Login verification is unaffected.
"""
from __future__ import annotations

from fastapi import HTTPException

# bcrypt hashpw/checkpw operate on UTF-8 bytes and truncate beyond 72 bytes.
BCRYPT_MAX_PASSWORD_BYTES = 72
MIN_PASSWORD_CHARS = 8
# Practical upper bound for passphrases (still enforced by byte limit first).
MAX_PASSWORD_CHARS = 1024


def validate_new_password(password: str | None) -> str:
    """Validate a password destined for hashing / storage.

    Raises HTTPException 422 with a stable code. Does not hash.
    ``password=None`` is rejected here — social-only creation must skip this
    helper entirely rather than pass None.
    """
    if password is None:
        raise HTTPException(422, detail={"code": "password_required"})
    if not isinstance(password, str):
        raise HTTPException(422, detail={"code": "password_invalid_type"})
    if password == "":
        raise HTTPException(422, detail={"code": "password_empty"})
    # No strip / NFC / case fold — whitespace is significant.
    if len(password) < MIN_PASSWORD_CHARS:
        raise HTTPException(422, detail={"code": "password_too_short"})
    if len(password) > MAX_PASSWORD_CHARS:
        raise HTTPException(422, detail={"code": "password_too_long"})
    try:
        encoded = password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(422, detail={"code": "password_invalid_encoding"}) from exc
    if len(encoded) > BCRYPT_MAX_PASSWORD_BYTES:
        raise HTTPException(
            422,
            detail={"code": "password_exceeds_hasher_limit"},
        )
    return password
