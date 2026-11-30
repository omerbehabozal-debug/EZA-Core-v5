"""Canonical publication target identity shared by receipts and publishers.

Validation is strict and happens before normalization. Coercion is not validation:
bools/floats/numeric strings are not integers; empty strings are not null.

Shared and Business-direct HTTP maxima are aligned to the migration-backed
VARCHAR(64) slug column. Entry points may still differ on blank→omitted vs
blank-invalid without a second identity contract.
"""
from __future__ import annotations

import uuid
from typing import Any, Iterable, Sequence

# Aligned to mirror_network_nodes.slug VARCHAR(64) (Alembic / production DDL).
SLUG_MIN_LEN = 1
SLUG_MAX_LEN = 64
# Business direct HTTP Field also enforces min_length=2 at the request edge.
BUSINESS_DIRECT_SLUG_MIN_LEN = 2
BUSINESS_DIRECT_SLUG_MAX_LEN = 64
VERSION_MIN = 0

_REQUEST_TARGET_KEYS = ("slug", "nodeId", "expectedCurrentVersion")


class PublishTargetValidationError(ValueError):
    def __init__(self, code: str = "invalid_publish_target"):
        self.code = code
        super().__init__(code)


def normalize_publication_slug(
    slug: str | None,
    *,
    max_len: int = SLUG_MAX_LEN,
    min_len: int = SLUG_MIN_LEN,
    allow_blank_as_omitted: bool = False,
) -> str | None:
    """Normalize a slug (or None).

    When ``allow_blank_as_omitted`` is True (shared / image live request), blank
    or whitespace-only input becomes None so callers can auto-generate a slug.
    Historical validation must leave this False — empty string is not null.
    """
    if slug is None:
        return None
    if not isinstance(slug, str):
        raise PublishTargetValidationError("invalid_publication_slug")
    token = slug.strip().lower()
    if not token:
        if allow_blank_as_omitted:
            return None
        raise PublishTargetValidationError("invalid_publication_slug")
    if len(token) < int(min_len) or len(token) > int(max_len):
        raise PublishTargetValidationError("invalid_publication_slug")
    return token


def normalize_publication_node_id(node_id: Any) -> str | None:
    """Normalize a *validated* node id (or None). Empty string is not null."""
    if node_id is None:
        return None
    if isinstance(node_id, uuid.UUID):
        return str(node_id).lower()
    if not isinstance(node_id, str):
        raise PublishTargetValidationError("invalid_publication_node_id")
    if node_id == "" or node_id.strip() == "":
        raise PublishTargetValidationError("invalid_publication_node_id")
    try:
        return str(uuid.UUID(node_id)).lower()
    except (TypeError, ValueError, AttributeError) as exc:
        raise PublishTargetValidationError("invalid_publication_node_id") from exc


def normalize_expected_current_version(value: Any) -> int | None:
    """Normalize a *validated* version pin (or None). No bool/float/str coercion."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise PublishTargetValidationError("invalid_expected_current_version")
    if value < VERSION_MIN:
        raise PublishTargetValidationError("invalid_expected_current_version")
    return value


def normalize_publish_target(
    *,
    slug: Any = None,
    node_id: Any = None,
    expected_current_version: Any = None,
    max_slug_len: int = SLUG_MAX_LEN,
    min_slug_len: int = SLUG_MIN_LEN,
    allow_blank_slug_as_omitted: bool = False,
) -> dict[str, Any]:
    """Validate then normalize — single canonical publish_target contract."""
    return {
        "slug": normalize_publication_slug(
            slug,
            max_len=max_slug_len,
            min_len=min_slug_len,
            allow_blank_as_omitted=allow_blank_slug_as_omitted,
        ),
        "nodeId": normalize_publication_node_id(node_id),
        "expectedCurrentVersion": normalize_expected_current_version(
            expected_current_version
        ),
    }


def normalize_shared_request_publish_target(
    *,
    slug: Any = None,
    node_id: Any = None,
    expected_current_version: Any = None,
) -> dict[str, Any]:
    """Shared V2 live request: slug 1–64; blank/whitespace → omitted (auto-slug)."""
    return normalize_publish_target(
        slug=slug,
        node_id=node_id,
        expected_current_version=expected_current_version,
        max_slug_len=SLUG_MAX_LEN,
        min_slug_len=SLUG_MIN_LEN,
        allow_blank_slug_as_omitted=True,
    )


def normalize_business_direct_request_publish_target(
    *,
    slug: Any = None,
    node_id: Any = None,
    expected_current_version: Any = None,
) -> dict[str, Any]:
    """Business direct live request: slug 2–64; blank is invalid (not omitted)."""
    return normalize_publish_target(
        slug=slug,
        node_id=node_id,
        expected_current_version=expected_current_version,
        max_slug_len=BUSINESS_DIRECT_SLUG_MAX_LEN,
        min_slug_len=BUSINESS_DIRECT_SLUG_MIN_LEN,
        allow_blank_slug_as_omitted=False,
    )


def validate_historical_request_publish_target(
    pinned: Any,
) -> dict[str, Any] | None:
    """Strict historical requestPublishTarget → canonical target, or None.

    Blank slug is never treated as omitted. Max length is the storage limit (64).
    """
    if not isinstance(pinned, dict):
        return None
    for key in _REQUEST_TARGET_KEYS:
        if key not in pinned:
            return None
    try:
        return normalize_publish_target(
            slug=pinned["slug"],
            node_id=pinned["nodeId"],
            expected_current_version=pinned["expectedCurrentVersion"],
            max_slug_len=SLUG_MAX_LEN,
            min_slug_len=SLUG_MIN_LEN,
            allow_blank_slug_as_omitted=False,
        )
    except PublishTargetValidationError:
        return None


def holder_blocks_competitor(
    *,
    holder_pid: int,
    competitor_pid: int,
    blocking_pids: Sequence[int] | Iterable[int] | None,
) -> bool:
    """True only when the intended holder PID blocks the intended competitor PID."""
    if holder_pid == competitor_pid:
        return False
    if blocking_pids is None:
        return False
    return int(holder_pid) in {int(p) for p in blocking_pids}
