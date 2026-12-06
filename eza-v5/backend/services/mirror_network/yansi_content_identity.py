# -*- coding: utf-8 -*-
"""Optional public labels for a personal Yansı.

These fields are not part of publicLandingHash, source_hash, or media_seal.
They do not change safety, sanitization, or moderation decisions.

Business Studio proposals reuse the same enums so creative / fiction work stays
inside one identity contract (no parallel content system).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

EXPERIENCE_TYPES = frozenset({"knowledge", "fun", "story", "discussion", "life"})
CONTENT_NATURES = frozenset({"real", "fiction", "mixed"})

# Hard PII / secret flags that always fail closed — even for fiction geography.
HARD_PUBLIC_FLAGS = frozenset(
    {
        "email",
        "phone",
        "secret_token",
        "opaque_secret",
        "tc_kimlik",
        "private_marker",
    }
)

_EXPERIENCE_ALIASES = {
    "knowledge": "knowledge",
    "bilgi": "knowledge",
    "fun": "fun",
    "eglence": "fun",
    "eğlence": "fun",
    "story": "story",
    "hikaye": "story",
    "hikâye": "story",
    "discussion": "discussion",
    "tartisma": "discussion",
    "tartışma": "discussion",
    "life": "life",
    "gunluk yasam": "life",
    "günlük yaşam": "life",
    "gunluk": "life",
}

_NATURE_ALIASES = {
    "real": "real",
    "gercek": "real",
    "gerçek": "real",
    "gercek anlatim": "real",
    "gerçek anlatım": "real",
    "fiction": "fiction",
    "kurgu": "fiction",
    "kurmaca": "fiction",
    "mixed": "mixed",
    "karma": "mixed",
}

_FICTION_CUES = (
    "hayal urunu",
    "hayal ürünü",
    "hayali",
    "kurgusal",
    "kurmaca",
    "fiction",
    "imaginary",
    "absurt",
    "absürt",
    "fantastik",
    "fictional",
)


def read_content_identity(frozen: Mapping[str, Any] | None) -> dict[str, str]:
    """Return only stored values that still match the server enum."""
    if not isinstance(frozen, Mapping):
        return {}
    found: dict[str, str] = {}
    experience = frozen.get("experienceType")
    nature = frozen.get("contentNature")
    if experience in EXPERIENCE_TYPES:
        found["experienceType"] = str(experience)
    if nature in CONTENT_NATURES:
        found["contentNature"] = str(nature)
    return found


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").casefold().strip()


def _alias_lookup(table: Mapping[str, str], raw: str) -> str | None:
    folded = _fold(raw)
    if not folded:
        return None
    if folded in table:
        return table[folded]
    # Drop punctuation for "Kurgu." / "Eğlence,"
    cleaned = re.sub(r"[^\wçğıöşüâîû\s]+", " ", folded, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned in table:
        return table[cleaned]
    return None


def infer_content_identity_from_text(*texts: str) -> dict[str, str]:
    """Infer experienceType / contentNature from creator copy (TR/EN labels + cues)."""
    blob = "\n".join(t for t in texts if isinstance(t, str) and t.strip())
    if not blob:
        return {}
    found: dict[str, str] = {}

    type_match = re.search(
        r"(?:i[çc]erik\s*t[uü]r[uü]|experience\s*type|content\s*type)\s*[:：]\s*([^\n\r.;]+)",
        blob,
        re.IGNORECASE,
    )
    nature_match = re.search(
        r"(?:i[çc]erik\s*niteli[gğ]i|content\s*nature)\s*[:：]\s*([^\n\r.;]+)",
        blob,
        re.IGNORECASE,
    )
    if type_match:
        mapped = _alias_lookup(_EXPERIENCE_ALIASES, type_match.group(1))
        if mapped:
            found["experienceType"] = mapped
    if nature_match:
        mapped = _alias_lookup(_NATURE_ALIASES, nature_match.group(1))
        if mapped:
            found["contentNature"] = mapped

    folded = _fold(blob)
    if "contentNature" not in found:
        for cue in _FICTION_CUES:
            if _fold(cue) in folded:
                found["contentNature"] = "fiction"
                break
    if "experienceType" not in found and found.get("contentNature") == "fiction":
        # Creative fiction defaults to fun unless a sharper label was supplied.
        found["experienceType"] = "fun"
    return read_content_identity(found)


def merge_content_identity(*parts: Mapping[str, Any] | None) -> dict[str, str]:
    """Left-to-right merge; later explicit values win when valid."""
    out: dict[str, str] = {}
    for part in parts:
        out.update(read_content_identity(part))
    return out


def allows_creative_fiction(identity: Mapping[str, Any] | None) -> bool:
    """True when the creator framed an imagined / entertainment world."""
    nature = read_content_identity(identity).get("contentNature")
    experience = read_content_identity(identity).get("experienceType")
    if nature in {"fiction", "mixed"}:
        return True
    return experience in {"fun", "story"} and nature != "real"


def stamp_new_freeze(
    freeze: Mapping[str, Any],
    experience_type: str | None,
    content_nature: str | None,
) -> dict[str, Any]:
    """Copy a new freeze and attach requested labels. Does not edit landing or hashes."""
    stamped = dict(freeze)
    if experience_type in EXPERIENCE_TYPES:
        stamped["experienceType"] = experience_type
    if content_nature in CONTENT_NATURES:
        stamped["contentNature"] = content_nature
    return stamped


def public_identity_from_frozen(
    public: Mapping[str, Any],
    frozen: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Public labels follow the accepted freeze. A losing request cannot leave its own."""
    reconciled = dict(public)
    reconciled.pop("experienceType", None)
    reconciled.pop("contentNature", None)
    reconciled.update(read_content_identity(frozen))
    return reconciled


def identity_for_publish(
    existing_frozen: Mapping[str, Any] | None,
    experience_type: str | None,
    content_nature: str | None,
) -> dict[str, str]:
    """An existing freeze keeps its labels. A new freeze may receive the request."""
    if existing_frozen is not None:
        return read_content_identity(existing_frozen)
    return read_content_identity(
        {
            "experienceType": experience_type,
            "contentNature": content_nature,
        }
    )
