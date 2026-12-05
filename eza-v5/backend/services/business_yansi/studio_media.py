"""Choose brand media for an eight-step Yansı without another model call.

The extractive Studio engine still writes the question and the source passage.
This module only accepts asset ids from the brand catalog confirmed on those
exact knowledge versions. A URL, coordinate, or file path is rejected.
"""
from __future__ import annotations

import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError

from backend.models.business_brand_assets import BusinessBrandAsset as Asset
from backend.models.business_brand_assets import BusinessKnowledgeAssetLink as Link
from backend.models.business_yansi import BusinessKnowledgeVersion as Knowledge
from backend.models.business_yansi import BusinessProfile
from backend.models.production import Organization
from backend.services.business_yansi.brand_assets import (
    public_media_allowed,
    studio_generation_media_allowed,
    validate_https_url,
)
from backend.services.business_yansi.service import fail, source_hash, uid


BLOCK_TYPES = {"image": "image", "video": "video", "place": "map", "link": "link"}
_FORBIDDEN = {"url", "locator", "latitude", "longitude", "path", "file", "src", "href", "coordinates"}

# Heuristic tokens for screenshot / UI chrome covers (title, caption, observation text).
_UNSUITABLE_COVER_TOKENS = frozenset({
    "screenshot", "screenshots", "screen shot", "screen-shot",
    "ekran görüntüsü", "ekran goruntusu", "ekrangörüntüsü", "ekrangoruntusu",
    "ui", "gui", "hud", "overlay", "overlays",
    "menu", "menus", "menü", "menuler", "menüler",
    "toolbar", "statusbar", "status bar", "taskbar", "navbar", "nav bar",
    "chat bubble", "chat bubbles", "message bubble", "message bubbles",
    "app screen", "appscreen", "mockup", "wireframe",
    "desktop ui", "mobile ui", "interface screenshot",
})


def empty_plan(count=8):
    return {"coverAssetId": None, "blocks": [[] for _ in range(count)], "seal": None}


def is_unsuitable_cover_candidate(
    *,
    title: str | None = None,
    caption: str | None = None,
    visible_text: str | None = None,
    summary: str | None = None,
    tags: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """True when metadata suggests a screenshot / UI / menu / unrelated-text cover.

    Pure heuristic for proposal + review guidance. Does not revoke coverEligible
    for already-published seals; creators may still pick explicitly.
    """
    parts: list[str] = []
    for value in (title, caption, visible_text, summary):
        if isinstance(value, str) and value.strip():
            parts.append(value)
    if tags:
        parts.extend(str(tag) for tag in tags if isinstance(tag, str) and tag.strip())
    if not parts:
        return False
    blob = " ".join(parts).casefold()
    # Dense unrelated UI chrome often leaves many short UI words in visible_text.
    if visible_text and len(visible_text.strip()) >= 24:
        ui_hits = sum(
            1
            for token in ("menu", "file", "edit", "view", "help", "settings", "window")
            if token in blob
        )
        if ui_hits >= 3:
            return True
    return any(token in blob for token in _UNSUITABLE_COVER_TOKENS)


def media_identity(plan):
    return {"coverAssetId": plan.get("coverAssetId"), "blocks": plan.get("blocks") or []}


def media_seal(plan):
    return source_hash(media_identity(plan))


def _words(text):
    return set(re.findall(r"[^\W_]{3,}", (text or "").casefold(), re.UNICODE))


def _rank(context, assets):
    words = _words(context)
    scored = []
    for asset in assets:
        score = len(words & _words(f"{asset.title} {asset.caption or ''}"))
        if score:
            scored.append((score, str(asset.id), asset))
    return [row[2] for row in sorted(scored, key=lambda item: (-item[0], item[1]))]


def accept_model_choice(choice, assets):
    """A model may name catalog ids. Anything else is refused."""
    if choice is None:
        return None
    if not isinstance(choice, list):
        fail("asset_choice_rejected", 422)
    catalog = {str(asset.id): asset for asset in assets}
    picked = []
    seen = set()
    for item in choice:
        if not isinstance(item, dict) or set(item) != {"type", "assetId"} or set(item) & _FORBIDDEN:
            fail("asset_choice_rejected", 422)
        asset = catalog.get(str(item.get("assetId") or ""))
        if asset is None or BLOCK_TYPES.get(asset.asset_type) != item.get("type") or item["type"] in seen:
            fail("asset_choice_rejected", 422)
        seen.add(item["type"])
        picked.append({"type": item["type"], "assetId": str(asset.id)})
    return picked


def select_step_blocks(question, answer, assets, choice=None):
    chosen = accept_model_choice(choice, assets)
    if chosen is not None:
        return chosen
    picked = []
    seen = set()
    for asset in _rank(f"{question} {answer}", assets):
        block = BLOCK_TYPES[asset.asset_type]
        if block in seen:
            continue
        seen.add(block)
        picked.append({"type": block, "assetId": str(asset.id)})
    return picked


def _measured_video(asset):
    """Return server-measured ticks only. Client fields are not read."""
    duration = getattr(asset, "verified_duration", None)
    scale = getattr(asset, "verified_timescale", None)
    size = getattr(asset, "verified_size_bytes", None)
    if type(duration) is not int or type(scale) is not int or type(size) is not int:
        return None
    if duration < 0 or scale <= 0 or size <= 0:
        return None
    if max(duration, scale, size) > 2**63 - 1:
        return None
    return duration, scale, size


def video_may_be_cover(asset) -> bool:
    """A new video cover needs the duration and size recorded at ingest.

    Locator type does not grant an exception. A video with missing or unusable
    facts is refused. Images are unchanged. This check is not used when an
    already published Yansı is read back.
    """
    if getattr(asset, "asset_type", None) != "video":
        return True
    measured = _measured_video(asset)
    if measured is None:
        return False
    duration, scale, size = measured
    from backend.services.business_yansi.video_ingest import COVER_MAX_BYTES, COVER_MAX_SECONDS
    if size > COVER_MAX_BYTES:
        return False
    if duration > COVER_MAX_SECONDS * scale:
        return False
    heard = getattr(asset, "verified_has_audio", None)
    silent = heard is False or heard == 0
    return silent


def accept_cover_choice(cover_asset_id, assets):
    """A brand may name one eligible image or video. A URL is refused."""
    if cover_asset_id is None or cover_asset_id == "":
        return None
    token = str(cover_asset_id)
    try:
        token = str(uuid.UUID(token))
    except (ValueError, TypeError, AttributeError):
        fail("asset_choice_rejected", 422)
    match = next((asset for asset in assets if str(asset.id) == token and asset.asset_type in {"image", "video"}), None)
    if match is None:
        fail("asset_choice_rejected", 422)
    if not video_may_be_cover(match):
        fail("video_cover_rejected", 422)
    return str(match.id)


def select_cover(title, summary, assets, steps=None):
    """Pick the eligible cover that shares the most words with this Yansı.

    Images and silent video covers use the same score. The context is the
    title, summary, questions, and answers. Asset titles and captions are the
    metadata. A tie uses the asset id in lexicographic order. Job time and
    upload order are not part of the score.
    """
    parts = [title or "", summary or ""]
    for step in steps or []:
        if isinstance(step, dict):
            parts.append(str(step.get("question") or ""))
            parts.append(str(step.get("answer") or ""))
    covers = [asset for asset in assets if asset.asset_type in {"image", "video"} and video_may_be_cover(asset)]
    ranked = _rank(" ".join(parts), covers)
    if not ranked:
        return None
    return str(ranked[0].id)


def public_media_view(plan, eligible_ids):
    """Live public view. A revoked id is omitted and never replaced."""
    if not plan:
        return {"coverAssetId": None, "blocks": []}
    allowed = {str(item) for item in eligible_ids}
    cover = plan.get("coverAssetId")
    return {
        "coverAssetId": cover if cover in allowed else None,
        "blocks": [[block for block in step if block.get("assetId") in allowed] for step in plan.get("blocks") or []],
    }


def plan_is_live(steps, plan, grouped):
    blocks = plan.get("blocks") or []
    if len(blocks) != len(steps):
        return False
    for step, chosen in zip(steps, blocks):
        allowed = set()
        for source in step["sources"]:
            allowed.update(str(asset.id) for asset in grouped.get(uid(source), []))
        if any(block.get("assetId") not in allowed for block in chosen):
            return False
    cover = plan.get("coverAssetId")
    if not cover:
        return True
    covers = {
        str(asset.id)
        for assets in grouped.values()
        for asset in assets
        if asset.asset_type in {"image", "video"}
    }
    return cover in covers


async def eligible_for_versions(db, business_id, version_ids, *, for_studio_generation: bool = False):
    """Rebuild the live eligible pool from current DB attributes.

    Callers hold business_media_lock so concurrent archive/link writers wait.
    populate_existing refreshes identity-map rows for pool members only; reads run
    under no_autoflush so unrelated pending ORM rows are not silently persisted.

    ``for_studio_generation`` admits public assets linked to private Business
    simple/observation sources for proposal catalogs only. Publication paths
    keep the public_media_allowed gate (default).
    """
    business = uid(business_id)
    ids = [uid(value) for value in version_ids]
    fresh = {"populate_existing": True}
    allow = studio_generation_media_allowed if for_studio_generation else public_media_allowed
    with db.no_autoflush:
        profile = await db.get(BusinessProfile, business, **fresh)
        organization = await db.get(Organization, business, **fresh)
        versions = list((await db.scalars(
            select(Knowledge).where(Knowledge.business_id == business, Knowledge.id.in_(ids)).execution_options(populate_existing=True)
        )).all())
        by_id = {row.id: row for row in versions}
        grouped = {row.id: [] for row in versions}
        if not by_id:
            return grouped
        links = list((await db.scalars(
            select(Link).where(
                Link.business_id == business, Link.status == "active", Link.confirmed_version_id.in_(list(by_id))
            ).execution_options(populate_existing=True)
        )).all())
        asset_ids = [link.asset_id for link in links]
        assets = {}
        if asset_ids:
            assets = {
                row.id: row
                for row in (await db.scalars(
                    select(Asset).where(Asset.business_id == business, Asset.id.in_(asset_ids)).execution_options(populate_existing=True)
                )).all()
            }
        for link in links:
            asset = assets.get(link.asset_id)
            knowledge = by_id.get(link.confirmed_version_id)
            if allow(asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization):
                grouped[knowledge.id].append(asset)
        return grouped


def studio_public_video_compatible(asset):
    """Automatic generation must select videos the existing public renderer can serve."""
    return asset.asset_type != "video" or (
        asset.locator_kind == "https" and public_block(asset) is not None
    )


async def studio_media_catalog(db, business_id, version_ids):
    """Bound the provider input to eligible display metadata and opaque IDs."""
    grouped = await eligible_for_versions(
        db, business_id, sorted(version_ids), for_studio_generation=True
    )
    catalog = {}
    for source_id, assets in sorted(grouped.items(), key=lambda pair: str(pair[0])):
        for asset in sorted(assets, key=lambda item: str(item.id)):
            key = str(asset.id)
            kind = BLOCK_TYPES.get(asset.asset_type)
            if kind is None or not studio_public_video_compatible(asset) or (key not in catalog and len(catalog) >= 32):
                continue
            title = asset.title[:120]
            caption = (asset.caption or "")[:160]
            cover_eligible = kind in {"image", "video"} and video_may_be_cover(asset)
            # Soft suitability hint for proposal prompts — does not revoke coverEligible.
            cover_suitable = cover_eligible and not (
                kind == "image"
                and is_unsuitable_cover_candidate(title=title, caption=caption)
            )
            row = catalog.setdefault(key, {
                "type": kind, "title": title, "caption": caption,
                "coverEligible": cover_eligible,
                "coverSuitable": cover_suitable,
                "sourceVersionIds": [],
            })
            if str(source_id) not in row["sourceVersionIds"]:
                row["sourceVersionIds"].append(str(source_id))
    return catalog


async def assert_ready_derivative(db, business_id, asset) -> None:
    """A derivative stays selectable while any ready job still names that file.

    A later interval on the same source is a different job. It must not erase
    an approved cover that already points at this derivative.
    """
    if getattr(asset, "asset_type", None) != "video" or getattr(asset, "source_asset_id", None) is None:
        return
    from backend.services.business_yansi.cover_jobs import ready_result_for

    job = await ready_result_for(db, business_id, asset.id)
    if job is None or str(job.source_asset_id) != str(asset.source_asset_id):
        fail("cover_not_ready", 409)


async def assert_confirmed_interval(db, business_id, asset) -> None:
    """Manual video covers need a cover-segment job. An eligible original is not enough."""
    if getattr(asset, "asset_type", None) != "video":
        return
    from backend.services.business_yansi.cover_jobs import confirmed_ready_result

    job = await confirmed_ready_result(db, business_id, asset.id)
    if job is None:
        fail("cover_interval_required", 409)


async def bind_media_plan(db, business_id, title, summary, steps, media_choices=None, cover_asset_id=None, *, cover_kind=None, automatic_cover_choice=None, public_video_only=False):
    if media_choices is not None and len(media_choices) != len(steps):
        fail("asset_choice_rejected", 422)
    version_ids = [source for step in steps for source in step["sources"]]
    # One rebuild+select pass; suppress autoflush so pending caller ORM is not persisted by pool/ranking SELECTs.
    with db.no_autoflush:
        try:
            from backend.services.business_yansi.cover_jobs import sync_ready_cover_links
            await sync_ready_cover_links(db, business_id)
        except (OperationalError, ProgrammingError):
            pass
        try:
            grouped = await eligible_for_versions(db, business_id, version_ids)
        except (OperationalError, ProgrammingError):
            grouped = {}
        blocks = []
        cover_assets = []
        for index, step in enumerate(steps):
            pool = []
            for source in step["sources"]:
                pool.extend(grouped.get(uid(source), []))
            unique = list({
                asset.id: asset for asset in pool
                if not public_video_only or studio_public_video_compatible(asset)
            }.values())
            choice = None if media_choices is None else media_choices[index]
            blocks.append(select_step_blocks(step["question"], step["answer"], unique, choice))
            cover_assets.extend(asset for asset in unique if asset.asset_type in {"image", "video"})
        pool = list({asset.id: asset for asset in cover_assets}.values())
        if cover_kind not in {None, "video", "image"}:
            fail("cover_type_rejected", 422)
        if cover_kind is not None:
            pool = [asset for asset in pool if asset.asset_type == cover_kind]
        explicit = not (cover_asset_id is None or cover_asset_id == "")
        if cover_kind is not None and not explicit:
            fail("cover_choice_required", 422)
        if explicit:
            chosen = accept_cover_choice(cover_asset_id, pool)
            match = next(asset for asset in pool if str(asset.id) == chosen)
            if cover_kind is not None and match.asset_type != cover_kind:
                fail("cover_type_mismatch", 422)
            await assert_ready_derivative(db, business_id, match)
            if cover_kind == "video":
                await assert_confirmed_interval(db, business_id, match)
            mode = "explicit"
        elif automatic_cover_choice is not None:
            chosen = accept_cover_choice(automatic_cover_choice, pool)
            if chosen:
                match = next(asset for asset in pool if str(asset.id) == chosen)
                await assert_ready_derivative(db, business_id, match)
            mode = "automatic"
        else:
            # Phase 7G-4c.2/3A: optional observation-assisted ranking on the existing
            # eligible pool only. Flag default-off preserves exact select_cover.
            # Callers (create/revise) hold business_media_lock for one rebuild+select+persist pass.
            from backend.services.business_yansi.observation_rank import (
                ranking_enabled,
                select_cover_ranked,
            )

            if ranking_enabled():
                from backend.services.business_yansi.cover_ranking_adapter import (
                    build_cover_ranking_inputs,
                )

                observations, provenances = await build_cover_ranking_inputs(
                    db, business_id, pool,
                )
                chosen = select_cover_ranked(
                    title,
                    summary,
                    pool,
                    steps,
                    observations=observations,
                    provenances=provenances,
                )
            else:
                chosen = select_cover(title, summary, pool, steps)
            mode = "automatic"
        plan = {
            "coverAssetId": chosen,
            "blocks": blocks,
            "seal": None,
            "coverMode": mode,
        }
        if cover_kind in {"video", "image"}:
            plan["coverKind"] = cover_kind
        return plan


def _plan_uses_asset(plan, asset_id):
    if not isinstance(plan, dict):
        return False
    if str(plan.get("coverAssetId") or "") == asset_id:
        return True
    for step in plan.get("blocks") or []:
        for block in step or []:
            if isinstance(block, dict) and str(block.get("assetId") or "") == asset_id:
                return True
    return False


async def sealed_content_uses_asset(db, business_id, asset_id):
    """True when a sealed draft or a publication still shows this asset."""
    from sqlalchemy import String, cast, or_

    from backend.models.business_yansi import BusinessPublication
    from backend.models.business_yansi import BusinessYansiDraft
    from backend.models.mirror_network import YansiPublicationVersionV2
    from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft

    token = str(asset_id)
    business = uid(business_id)
    draft_plans = await db.scalars(select(BusinessYansiDraft.media_plan).where(BusinessYansiDraft.business_id == business))
    for plan in draft_plans:
        if isinstance(plan, dict) and plan.get("seal") and _plan_uses_asset(plan, token):
            return True
    published = await db.scalars(select(BusinessPublication.media_plan).where(BusinessPublication.business_id == business))
    for plan in published:
        if _plan_uses_asset(plan, token):
            return True
    # V2 sealed manifests — conversation drafts and standalone image pubs for this tenant.
    draft_node_ids = list(
        await db.scalars(
            select(YansiV2ConversationDraft.published_node_id).where(
                YansiV2ConversationDraft.business_id == business,
                YansiV2ConversationDraft.published_node_id.is_not(None),
            )
        )
    )
    asset_token = str(asset_id).lower()
    media_path_token = f"/api/business-yansi/public-media/{business}/"
    clauses = [
        cast(YansiPublicationVersionV2.content_manifest, String).ilike(
            f"%{asset_token}%"
        ),
        cast(YansiPublicationVersionV2.content_manifest, String).ilike(
            f"%{media_path_token}%"
        ),
    ]
    if draft_node_ids:
        clauses.append(YansiPublicationVersionV2.node_id.in_(draft_node_ids))
    versions = (
        await db.execute(
            select(YansiPublicationVersionV2.content_manifest).where(or_(*clauses))
        )
    ).all()
    for (manifest,) in versions:
        if _manifest_pins_asset(manifest, asset_id):
            return True
    return False


async def any_media_plan_uses_asset(db, business_id, asset_id):
    """True when any draft or publication media plan still names this asset.

    Soft drafts count: deleting mid-edit must not break an unsaved cover choice.
    """
    from backend.models.business_yansi import BusinessPublication
    from backend.models.business_yansi import BusinessYansiDraft

    token = str(asset_id)
    business = uid(business_id)
    draft_plans = await db.scalars(select(BusinessYansiDraft.media_plan).where(BusinessYansiDraft.business_id == business))
    for plan in draft_plans:
        if isinstance(plan, dict) and _plan_uses_asset(plan, token):
            return True
    published = await db.scalars(select(BusinessPublication.media_plan).where(BusinessPublication.business_id == business))
    for plan in published:
        if _plan_uses_asset(plan, token):
            return True
    return False


@dataclass(frozen=True, slots=True)
class BusinessLockSnapshot:
    """Authoritative Business columns captured while the row lock is held.

    Independent of identity-map attribute state — dirty ORM fields are not overwritten.
    """

    id: object
    status: str
    verified: bool
    official: bool


@asynccontextmanager
async def business_media_lock(db, business_id):
    """Hold the brand row until the content change or the seal commits.

    Every writer takes this lock first, then its own draft, asset, or publication row.
    That order stops an asset update from landing after a seal that it did not see.

    Lock acquisition uses a projected ``SELECT … FOR UPDATE`` under ``no_autoflush``.
    It does not ``populate_existing`` / refresh the Business ORM instance, so pending
    dirty attributes on an already-loaded profile survive. Authorization must still
    read status/verification from this snapshot or ``require_locked_actor``.
    """
    from backend.models.business_yansi import BusinessProfile

    with db.no_autoflush:
        locked = await db.execute(
            select(
                BusinessProfile.id,
                BusinessProfile.status,
                BusinessProfile.verified,
                BusinessProfile.official,
            )
            .where(BusinessProfile.id == uid(business_id))
            .with_for_update()
        )
        row = locked.one_or_none()
        if row is None:
            fail("business_not_found", 404)
        snapshot = BusinessLockSnapshot(
            id=row.id,
            status=str(row.status),
            verified=bool(row.verified),
            official=bool(row.official),
        )
    yield snapshot


async def assert_live_plan(db, business_id, steps, plan, *, sealed_cover_stands: bool = False):
    if plan is None:
        return
    version_ids = [source for step in steps for source in step["sources"]]
    grouped = await eligible_for_versions(db, business_id, version_ids)
    if not plan_is_live(steps, plan, grouped):
        fail("sealed_media_unavailable", 409)
    cover = str((plan or {}).get("coverAssetId") or "")
    if cover:
        chosen = next((asset for rows in grouped.values() for asset in rows if str(asset.id) == cover), None)
        if chosen is not None and not video_may_be_cover(chosen):
            fail("video_cover_rejected", 422)
        # A seal already commits this exact asset. A later job must not unpublish it.
        # New selections still pass through bind_media_plan before any seal exists.
        if chosen is not None and not sealed_cover_stands:
            await assert_ready_derivative(db, business_id, chosen)
            if (plan or {}).get("coverKind") == "video":
                await assert_confirmed_interval(db, business_id, chosen)


def media_asset_ids(blocks):
    """Ids selected for one answer, in display order. Nothing else is durable."""
    kept = []
    seen = set()
    for block in blocks or []:
        raw = block.get("assetId") if isinstance(block, dict) else None
        try:
            asset_id = str(uuid.UUID(str(raw)))
        except (ValueError, TypeError, AttributeError):
            continue
        if asset_id in seen:
            continue
        seen.add(asset_id)
        kept.append(asset_id)
    return kept


async def recall_media(db, business_id, asset_ids):
    """Show the same ids again only while they remain public for this brand."""
    shown = []
    for asset_id in media_asset_ids([{"assetId": item} for item in asset_ids or []]):
        asset = await live_public_asset(db, business_id, asset_id)
        if asset is None:
            continue
        view = public_block(asset)
        if view is not None:
            shown.append(view)
    return shown


def public_block(asset):
    """Public display fields. Storage keys and unvalidated remote addresses stay out."""
    kind = BLOCK_TYPES[asset.asset_type]
    block = {"type": kind, "assetId": str(asset.id), "title": asset.title or ""}
    if kind == "image":
        block["contentPath"] = f"/api/business-yansi/public-media/{asset.business_id}/{asset.id}"
        return block
    if kind == "map":
        if asset.latitude is None or asset.longitude is None:
            return None
        block["caption"] = asset.caption or ""
        block["latitude"] = format(asset.latitude, "f")
        block["longitude"] = format(asset.longitude, "f")
        return block
    try:
        block["href"] = validate_https_url(asset.locator)
    except Exception:
        return None
    if kind == "link":
        block["caption"] = asset.caption or ""
    return block


def draft_preview_block(asset):
    if asset.asset_type in {"image", "video"} and asset.locator_kind == "storage":
        return {"type": BLOCK_TYPES[asset.asset_type], "assetId": str(asset.id),
                "title": asset.title, "authenticated": True}
    if asset.asset_type == "image" and asset.locator_kind == "https":
        try:
            href = validate_https_url(asset.locator)
        except (HTTPException, ValueError):
            return None
        return {"type": "image", "assetId": str(asset.id), "title": asset.title, "externalImageUrl": href}
    if asset.asset_type in {"place", "link", "video"}:
        return public_block(asset)
    return None


async def draft_preview_media(db, business_id, steps, plan):
    """Project saved choices against each step's currently eligible assets."""
    plan = plan or {}
    saved = plan.get("blocks") or []
    cover_id = plan.get("coverAssetId")
    if not cover_id and not any(saved):
        return None, [[] for _ in steps]
    grouped = await eligible_for_versions(
        db, business_id, {source for step in steps for source in step["sources"]}
    )
    cover = None
    result = []
    for index, step in enumerate(steps):
        pool = {
            str(asset.id): asset
            for source in step["sources"]
            for asset in grouped.get(uid(source), [])
        }
        cover_asset = pool.get(cover_id)
        if cover is None and cover_asset is not None and cover_asset.asset_type in {"image", "video"}:
            cover = draft_preview_block(cover_asset)
        shown = []
        choices = (saved[index] or []) if index < len(saved) else []
        for choice in choices:
            asset = pool.get(choice.get("assetId"))
            if asset is None or BLOCK_TYPES.get(asset.asset_type) != choice.get("type"):
                continue
            block = draft_preview_block(asset)
            if block is not None:
                shown.append(block)
        result.append(shown)
    return cover, result


def _manifest_pins_asset(manifest, asset_id: str) -> bool:
    """True when a sealed V2 content_manifest references this image asset id."""
    wanted = str(asset_id).lower()
    blocks = (manifest or {}).get("blocks") or []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "image" and str(block.get("assetId") or "").lower() == wanted:
            return True
        if block.get("type") == "frozen_conversation":
            for turn in block.get("turns") or []:
                if not isinstance(turn, dict):
                    continue
                for media in turn.get("media") or []:
                    if (
                        isinstance(media, dict)
                        and media.get("type") == "image"
                        and str(media.get("assetId") or "").lower() == wanted
                    ):
                        return True
    return False


async def _verified_publication_pins_asset(db, publication, *, business_id, asset_id) -> bool:
    """True when the authoritative V2/V2.1 integrity verifier accepts this seal pin.

    Reuses ``publication_integrity_projection`` / ``verify_contract_integrity`` —
    does not invent a second seal algorithm. Raw manifest pins without verified
    integrity never authorize.
    """
    from backend.models.yansi_knowledge_bundle import YansiKnowledgeBundleVersion
    from backend.services.mirror_network import yansi_v2_contract as pub
    from backend.services.yansi.publication_context import (
        PublicationContextError,
        publication_integrity_projection,
        sealed_contract_validate_payload,
        verify_contract_integrity,
    )

    if not _manifest_pins_asset(publication.content_manifest, asset_id):
        return False
    # Standalone image pubs encode tenant in contentPath; conversation covers may
    # omit path but are scoped via draft/node ownership by the caller.
    manifest = publication.content_manifest or {}
    path_token = f"/api/business-yansi/public-media/{uid(business_id)}/".lower()
    for block in manifest.get("blocks") or []:
        if not isinstance(block, dict) or block.get("type") != "image":
            continue
        if str(block.get("assetId") or "").lower() != str(asset_id).lower():
            continue
        path = str(block.get("contentPath") or "").lower()
        if path and path_token not in path and not path.startswith(path_token):
            # Foreign-tenant path must not authorize this business's media route.
            if "/api/business-yansi/public-media/" in path:
                return False

    kb_hash = None
    if publication.knowledge_bundle_version_id is not None:
        bundle_version = await db.get(
            YansiKnowledgeBundleVersion, publication.knowledge_bundle_version_id
        )
        if bundle_version is None or (bundle_version.status or "").lower() != "sealed":
            return False
        kb_hash = str(bundle_version.bundle_hash or "").lower() or None
    try:
        projection = publication_integrity_projection(
            publication, knowledge_bundle_hash=kb_hash
        )
        verify_contract_integrity(projection, knowledge_bundle_hash=kb_hash)
        pub.validate_contract(sealed_contract_validate_payload(projection))
    except (PublicationContextError, pub.YansiV2ContractError):
        return False
    return True


async def live_v2_publication_asset(db, business_id, asset_id):
    """Serve images pinned in a verified public V2/V2.1 publication seal.

    Authorization requires a verified sealed publication (manifest + contract
    integrity) on a public node with ``published_at``, plus a live approved asset.
    Draft ``cover_asset_id`` alone never authorizes. Standalone image publications
    do not require a conversation-draft mapping.
    """
    from sqlalchemy import String, cast, or_

    from backend.models.mirror_network import MirrorNetworkNode, YansiPublicationVersionV2
    from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
    from backend.services.business_yansi.brand_assets import _active, _published_public

    business = uid(business_id)
    asset = await db.get(Asset, uid(asset_id))
    if asset is None or asset.business_id != business:
        return None
    if asset.asset_type != "image" or not _published_public(asset):
        return None
    profile = await db.get(BusinessProfile, business)
    organization = await db.get(Organization, business)
    if not _active(profile) or not _active(organization):
        return None

    draft_node_ids = list(
        await db.scalars(
            select(YansiV2ConversationDraft.published_node_id).where(
                YansiV2ConversationDraft.business_id == business,
                YansiV2ConversationDraft.published_node_id.is_not(None),
                YansiV2ConversationDraft.status == "published",
            )
        )
    )
    asset_token = str(asset.id).lower()
    media_path_token = f"/api/business-yansi/public-media/{business}/"
    scope = [
        cast(YansiPublicationVersionV2.content_manifest, String).ilike(
            f"%{media_path_token}%"
        )
    ]
    if draft_node_ids:
        scope.append(YansiPublicationVersionV2.node_id.in_(draft_node_ids))

    rows = (
        await db.execute(
            select(YansiPublicationVersionV2, MirrorNetworkNode)
            .join(
                MirrorNetworkNode,
                MirrorNetworkNode.id == YansiPublicationVersionV2.node_id,
            )
            .where(
                MirrorNetworkNode.visibility == "public",
                MirrorNetworkNode.safety_status == "open",
                # Public publication state: published_at set (null = never published).
                MirrorNetworkNode.published_at.is_not(None),
                cast(YansiPublicationVersionV2.content_manifest, String).ilike(
                    f"%{asset_token}%"
                ),
                or_(*scope),
            )
        )
    ).all()
    for publication, _node in rows:
        if await _verified_publication_pins_asset(
            db, publication, business_id=business, asset_id=asset.id
        ):
            # Re-check current asset authorization after seal verification.
            fresh = await db.get(Asset, asset.id)
            if fresh is None or not _published_public(fresh):
                return None
            if fresh.business_id != business:
                return None
            return fresh
    return None


async def live_public_asset(db, business_id, asset_id):
    """Re-check brand, approval, version, and public access at the moment of display."""
    business = uid(business_id)
    asset = await db.get(Asset, uid(asset_id))
    if asset is None or asset.business_id != business:
        return None
    profile = await db.get(BusinessProfile, business)
    organization = await db.get(Organization, business)
    links = list((await db.scalars(select(Link).where(
        Link.asset_id == asset.id, Link.business_id == business, Link.status == "active"
    ))).all())
    for link in links:
        knowledge = await db.get(Knowledge, link.confirmed_version_id)
        if public_media_allowed(asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization):
            return asset
    # V2 sealed publications pin covers/media without Knowledge Asset Links.
    return await live_v2_publication_asset(db, business_id, asset_id)


def _present_chosen(chosen, assets):
    by_id = {str(asset.id): asset for asset in assets}
    shown = []
    for block in chosen:
        asset = by_id.get(str(block.get("assetId")))
        if asset is None or BLOCK_TYPES.get(asset.asset_type) != block.get("type"):
            continue
        view = public_block(asset)
        if view is not None:
            shown.append(view)
    return shown


async def answer_media(db, business_id, answer_text, sources):
    """Media for an answer that already exists. No model call and no quota event."""
    version_ids = []
    for source in sources or []:
        raw = source.get("knowledge_version_id") if isinstance(source, dict) else None
        try:
            version_ids.append(str(uuid.UUID(str(raw))))
        except (ValueError, TypeError, AttributeError):
            continue
    if not version_ids:
        return []
    try:
        grouped = await eligible_for_versions(db, business_id, version_ids)
    except (OperationalError, ProgrammingError):
        return []
    pool = []
    for version_id in version_ids:
        pool.extend(grouped.get(uid(version_id), []))
    unique = list({asset.id: asset for asset in pool}.values())
    return _present_chosen(select_step_blocks(answer_text, answer_text, unique), unique)


async def publication_media(db, slug, version):
    """Sealed Yansı media that is still public. Revoked ids disappear and are not replaced."""
    from backend.models.business_yansi import BusinessPublication
    try:
        row = await db.get(BusinessPublication, (slug, int(version)))
    except (OperationalError, ProgrammingError):
        return None
    plan = getattr(row, "media_plan", None) if row is not None else None
    if not plan:
        return None
    wanted = []
    if plan.get("coverAssetId"):
        wanted.append(plan["coverAssetId"])
    for step in plan.get("blocks") or []:
        for block in step or []:
            if isinstance(block, dict) and block.get("assetId"):
                wanted.append(block["assetId"])
    live = {}
    for asset_id in wanted:
        asset = await live_public_asset(db, row.business_id, asset_id)
        if asset is not None:
            live[str(asset.id)] = asset
    cover = None
    cover_asset = live.get(str(plan.get("coverAssetId")))
    if cover_asset is not None and cover_asset.asset_type in {"image", "video"}:
        cover = public_block(cover_asset)
    steps = [_present_chosen(step or [], live.values()) for step in plan.get("blocks") or []]
    if cover is None and not any(steps):
        return None
    return {"cover": cover, "steps": steps}
