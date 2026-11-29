"""Identity realm constants and validation (07I.5A.4-A).

platform = biligN Individual + Business (shared account)
corporate = biligN Corporate (independent product identity)

Client never chooses realm/audience. role=\"corporate\" is NOT a realm.
"""
from __future__ import annotations

from typing import Any

# Public Corporate registration/login remain off until later phases.
CORPORATE_PUBLIC_AUTH_ENABLED = False

REALM_PLATFORM = "platform"
REALM_CORPORATE = "corporate"
KNOWN_IDENTITY_REALMS = frozenset({REALM_PLATFORM, REALM_CORPORATE})

AUD_PLATFORM = "eza.platform"
AUD_CORPORATE = "eza.corporate"
TOKEN_ISSUER = "ezacore.ai"
ACCESS_TOKEN_TYPE = "access"


class IdentityRealmError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def normalize_identity_realm(raw: Any) -> str:
    if raw is None or raw == "":
        raise IdentityRealmError("identity_realm_required")
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise IdentityRealmError("identity_realm_invalid")
    value = raw.strip().lower()
    if value not in KNOWN_IDENTITY_REALMS:
        raise IdentityRealmError("identity_realm_unknown")
    return value


def audience_for_realm(realm: str) -> str:
    realm = normalize_identity_realm(realm)
    if realm == REALM_CORPORATE:
        return AUD_CORPORATE
    return AUD_PLATFORM
