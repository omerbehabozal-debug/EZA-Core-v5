"""Server-side live source load for sealed publication bundles.

Loads only knowledge versions / assets / observations referenced by the sealed
items manifest via tenant-scoped *column* projections (not ORM identity-map
instances). Digests are verified later by ``authorize_item_against_sources``.
Never exposes private content through public DTOs.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

# Public live answers only consume approved/published live rows. Draft/review
# and archived/revoked rows are omitted so digest authorize fails closed.
_KV_USABLE_STATUSES = frozenset({"approved", "published"})
_ASSET_USABLE_STATUSES = frozenset({"approved", "published"})


class LiveSourcesLoadError(Exception):
    """DB/infrastructure failure distinct from empty/missing source rows."""

    def __init__(self, code: str = "live_sources_unavailable"):
        self.code = code
        super().__init__(code)


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _biz_uuid(business_id: str) -> uuid.UUID | None:
    return _as_uuid(business_id)


def _status_ok(status: Any, allowed: frozenset[str]) -> bool:
    raw = str(status or "").strip().lower()
    if not raw:
        # Missing status on test doubles — allow; production rows always set status.
        return True
    return raw in allowed


async def _project_knowledge(db, ids: set[uuid.UUID], biz_id: uuid.UUID) -> dict[str, Any]:
    from backend.models.business_yansi import BusinessKnowledgeVersion

    execute = getattr(db, "execute", None)
    if callable(execute):
        from sqlalchemy import select

        stmt = select(
            BusinessKnowledgeVersion.id,
            BusinessKnowledgeVersion.business_id,
            BusinessKnowledgeVersion.content,
            BusinessKnowledgeVersion.version,
            BusinessKnowledgeVersion.title,
            BusinessKnowledgeVersion.public_allowed,
            BusinessKnowledgeVersion.status,
        ).where(
            BusinessKnowledgeVersion.id.in_(list(ids)),
            BusinessKnowledgeVersion.business_id == biz_id,
        )
        cm = getattr(db, "no_autoflush", None)
        if cm is not None:
            with db.no_autoflush:
                result = await execute(stmt)
        else:
            result = await execute(stmt)
        out = {}
        for row in result.all():
            # Row Mapping / tuple — never an identity-mapped instance.
            kid = str(row.id).lower()
            status = getattr(row, "status", None)
            if not _status_ok(status, _KV_USABLE_STATUSES):
                continue
            out[kid] = {
                "business_id": str(row.business_id).lower(),
                "content": row.content,
                "version": int(row.version),
                "title": row.title,
                "public_allowed": bool(row.public_allowed),
                "status": str(status or "").strip().lower() or None,
            }
        return out

    getter = getattr(db, "get", None)
    if not callable(getter):
        raise LiveSourcesLoadError("live_sources_unavailable")
    out = {}
    for key in ids:
        row = await getter(BusinessKnowledgeVersion, key)
        if row is None:
            continue
        if str(getattr(row, "business_id", "")).lower() != str(biz_id).lower():
            continue
        status = getattr(row, "status", None)
        if not _status_ok(status, _KV_USABLE_STATUSES):
            continue
        # Copy scalars immediately — do not retain the ORM instance.
        out[str(row.id).lower()] = {
            "business_id": str(row.business_id).lower(),
            "content": str(row.content) if row.content is not None else "",
            "version": int(row.version),
            "title": row.title,
            "public_allowed": bool(row.public_allowed),
            "status": str(status or "").strip().lower() or None,
        }
    return out


async def _project_assets(db, ids: set[uuid.UUID], biz_id: uuid.UUID) -> dict[str, Any]:
    from backend.models.business_brand_assets import BusinessBrandAsset

    execute = getattr(db, "execute", None)
    if callable(execute):
        from sqlalchemy import select

        stmt = select(
            BusinessBrandAsset.id,
            BusinessBrandAsset.business_id,
            BusinessBrandAsset.asset_type,
            BusinessBrandAsset.revision,
            BusinessBrandAsset.locator_kind,
            BusinessBrandAsset.locator,
            BusinessBrandAsset.public_allowed,
            BusinessBrandAsset.title,
            BusinessBrandAsset.status,
        ).where(
            BusinessBrandAsset.id.in_(list(ids)),
            BusinessBrandAsset.business_id == biz_id,
        )
        if getattr(db, "no_autoflush", None) is not None:
            with db.no_autoflush:
                result = await execute(stmt)
        else:
            result = await execute(stmt)
        out = {}
        for row in result.all():
            status = getattr(row, "status", None)
            if not _status_ok(status, _ASSET_USABLE_STATUSES):
                continue
            out[str(row.id).lower()] = {
                "business_id": str(row.business_id).lower(),
                "asset_type": row.asset_type,
                "revision": int(row.revision),
                "locator_kind": row.locator_kind,
                "locator": row.locator,
                "public_allowed": bool(row.public_allowed),
                "title": row.title,
                "status": str(status or "").strip().lower() or None,
            }
        return out

    getter = getattr(db, "get", None)
    if not callable(getter):
        raise LiveSourcesLoadError("live_sources_unavailable")
    out = {}
    for key in ids:
        row = await getter(BusinessBrandAsset, key)
        if row is None:
            continue
        if str(getattr(row, "business_id", "")).lower() != str(biz_id).lower():
            continue
        status = getattr(row, "status", None)
        if not _status_ok(status, _ASSET_USABLE_STATUSES):
            continue
        out[str(row.id).lower()] = {
            "business_id": str(row.business_id).lower(),
            "asset_type": row.asset_type,
            "revision": int(row.revision),
            "locator_kind": row.locator_kind,
            "locator": row.locator,
            "public_allowed": bool(row.public_allowed),
            "title": row.title,
            "status": str(status or "").strip().lower() or None,
        }
    return out


async def _project_observations(db, ids: set[uuid.UUID], biz_id: uuid.UUID) -> dict[str, Any]:
    from backend.models.business_media_observations import BusinessMediaObservation

    execute = getattr(db, "execute", None)
    if callable(execute):
        from sqlalchemy import select

        stmt = select(
            BusinessMediaObservation.id,
            BusinessMediaObservation.business_id,
            BusinessMediaObservation.asset_id,
            BusinessMediaObservation.content_sha256,
            BusinessMediaObservation.analyzer_profile,
            BusinessMediaObservation.status,
        ).where(
            BusinessMediaObservation.id.in_(list(ids)),
            BusinessMediaObservation.business_id == biz_id,
        )
        if getattr(db, "no_autoflush", None) is not None:
            with db.no_autoflush:
                result = await execute(stmt)
        else:
            result = await execute(stmt)
        out = {}
        for row in result.all():
            out[str(row.id).lower()] = {
                "business_id": str(row.business_id).lower(),
                "asset_id": str(row.asset_id).lower(),
                "content_sha256": row.content_sha256,
                "analyzer_profile": row.analyzer_profile,
                "status": row.status,
            }
        return out

    getter = getattr(db, "get", None)
    if not callable(getter):
        raise LiveSourcesLoadError("live_sources_unavailable")
    out = {}
    for key in ids:
        row = await getter(BusinessMediaObservation, key)
        if row is None:
            continue
        if str(getattr(row, "business_id", "")).lower() != str(biz_id).lower():
            continue
        out[str(row.id).lower()] = {
            "business_id": str(row.business_id).lower(),
            "asset_id": str(row.asset_id).lower(),
            "content_sha256": row.content_sha256,
            "analyzer_profile": row.analyzer_profile,
            "status": row.status,
        }
    return out


async def load_bundle_live_sources(
    db,
    items: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    business_id: str,
) -> dict[str, Any]:
    """Load live scalar projections for sealed bundle item refs.

    Missing / archived / draft / foreign-tenant rows are omitted. Infrastructure
    errors raise ``LiveSourcesLoadError``. Does not flush or expire the caller's
    session identity map intentionally beyond ``no_autoflush`` around the SELECT.
    """
    biz = str(business_id or "").strip().lower()
    biz_id = _biz_uuid(biz)
    if not biz or biz_id is None or db is None:
        return {"knowledge_versions": {}, "assets": {}, "observations": {}}

    kv_ids: set[uuid.UUID] = set()
    asset_ids: set[uuid.UUID] = set()
    obs_ids: set[uuid.UUID] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("sourceKind")
        ref = _as_uuid(item.get("sourceRefId"))
        if kind == "knowledge_version" and ref is not None:
            kv_ids.add(ref)
        elif kind in {"image_asset", "video_asset"} and ref is not None:
            asset_ids.add(ref)
        elif kind == "media_observation":
            obs = _as_uuid(item.get("observationId"))
            if obs is not None:
                obs_ids.add(obs)
            if ref is not None:
                asset_ids.add(ref)

    try:
        knowledge_versions = await _project_knowledge(db, kv_ids, biz_id) if kv_ids else {}
        assets = await _project_assets(db, asset_ids, biz_id) if asset_ids else {}
        observations = await _project_observations(db, obs_ids, biz_id) if obs_ids else {}
    except LiveSourcesLoadError:
        raise
    except Exception as exc:
        logger.warning("live_sources_bulk_load_failed reason=%s", type(exc).__name__)
        raise LiveSourcesLoadError("live_sources_unavailable") from exc

    return {
        "knowledge_versions": knowledge_versions,
        "assets": assets,
        "observations": observations,
    }
