"""Business approval attaches to a real sealed Yansı; never fabricate a seal."""
import os
import uuid
from sqlalchemy import select
from .service import (
    access,
    uid,
    fail,
    draft_decision,
    assert_draft_writer_identity,
    park_dirty_draft_content,
    _restore_parked_draft_best_effort,
    published_knowledge,
)
from backend.models.business_yansi import BusinessPublication, BusinessProfile, BusinessYansiDraft as Draft
from backend.models.mirror_network import MirrorNetworkNode
from backend.models.standalone_conversations import StandaloneConversation, StandaloneConversationMessage

def enabled(): return os.getenv('BILIGN_BUSINESS_ENABLED','false').lower()=='true'

def publisher(profile):
    return {'businessId':str(profile.id),'slug':profile.slug,'displayName':profile.name,'logoUrl':profile.logo_url,'verified':bool(profile.verified),'official':bool(profile.official)}

def parse_sealed_publisher(raw):
    """Accept a publish-time businessPublisher snapshot; ignore malformed seals."""
    if not isinstance(raw, dict):
        return None
    business_id = str(raw.get('businessId') or '').strip()
    slug = str(raw.get('slug') or '').strip()
    display_name = str(raw.get('displayName') or '').strip()
    if not business_id or not slug or not display_name:
        return None
    logo = raw.get('logoUrl')
    return {
        'businessId': business_id,
        'slug': slug,
        'displayName': display_name,
        'logoUrl': logo if isinstance(logo, str) or logo is None else None,
        'verified': bool(raw.get('verified')),
        'official': bool(raw.get('official')),
    }

def public_publisher_view(profile, sealed=None):
    """Public brand card: sealed display identity + live availability/badge flags.

    Rename of BusinessProfile.name must not rewrite historical Yansı cards when a
    publish-time ``businessPublisher`` snapshot is present. verified/official stay
    live so revoke-verified only drops the badge.
    """
    live = publisher(profile)
    snap = parse_sealed_publisher(sealed)
    if not snap:
        return live
    if snap['businessId'].lower() != live['businessId'].lower():
        return live
    return {
        **live,
        'slug': snap['slug'] or live['slug'],
        'displayName': snap['displayName'],
        'logoUrl': snap['logoUrl'] if 'logoUrl' in snap else live['logoUrl'],
    }

async def public_publisher(db,slug,version,sealed=None):
    if not enabled(): return None
    link=await db.get(BusinessPublication,(slug,int(version)))
    if not link: return None
    profile=await db.get(BusinessProfile,link.business_id)
    from backend.models.production import Organization
    organization=await db.get(Organization,link.business_id)
    # Identity follows the brand even when verification is later revoked.
    # The verified flag only controls the public badge, not the publisher name.
    if not profile or profile.status!='active' or not organization or organization.status!='active': fail('business_unavailable',404)
    return public_publisher_view(profile, sealed=sealed)

async def export_editorial_conversation(db,business_id,user_id,draft_id):
    await access(db,business_id,user_id,'editor')
    from backend.services.business_yansi.studio_media import business_media_lock
    from backend.services.business_yansi.video_authority import require_locked_actor

    # Business → actor reauth → Draft decision snapshot. Never Draft-first.
    # Policy A: decisions from locked DB projection; dirty ORM Draft attrs stay untouched.
    async with business_media_lock(db, business_id):
        await require_locked_actor(db, business_id, user_id, "editor")
        parked = {}
        draft = None
        primary = None
        try:
            # Keep the whole decision/read path under no_autoflush so pending Draft
            # titles cannot flush before we return or park for a write.
            with db.no_autoflush:
                snap = await draft_decision(db, business_id, draft_id, lock=True)
                if snap.created_by != uid(user_id):
                    fail("editorial_conversation_owner_required")
                if snap.status != "approved":
                    fail("draft_approval_required", 409)
                if snap.conversation_id:
                    conversation = await db.get(StandaloneConversation, snap.conversation_id)
                    return conversation.client_conversation_id
                draft = await db.get(Draft, snap.id)
                if draft is None:
                    fail("draft_not_found", 404)
                # Reject pending id/business_id/created_by before any flush/commit.
                assert_draft_writer_identity(snap, draft, business_id, draft_id)
                # Park before any flush so pending Draft content cannot ride along.
                parked = park_dirty_draft_content(draft, snap)
                # An editorial conversation contains only approved public-source Q/A, never
                # customer conversation text. Existing Ayna/preparation/seal APIs own generation.
                # Use authoritative snap title/summary/steps — never pending dirty ORM values.
                conversation = StandaloneConversation(
                    id=uuid.uuid4(),
                    user_id=uid(user_id),
                    client_conversation_id=str(uuid.uuid4()),
                    title=snap.title,
                    preview=snap.summary,
                    conversation_type="direct",
                    message_count=16,
                    tree_metadata={},
                )
                db.add(conversation)
                await db.flush()
                for index, step in enumerate(snap.steps):
                    for offset, (role, key) in enumerate((("user", "question"), ("assistant", "answer"))):
                        db.add(
                            StandaloneConversationMessage(
                                conversation_id=conversation.id,
                                client_message_id=str(uuid.uuid4()),
                                role=role,
                                content=step[key],
                                sequence=index * 2 + offset + 1,
                            )
                        )
                draft.conversation_id = conversation.id
            await db.commit()
            return conversation.client_conversation_id
        except BaseException as exc:
            primary = exc
            raise
        finally:
            # Operation-local primary only — never ambient sys.exc_info() from caller except.
            _restore_parked_draft_best_effort(draft, parked, primary=primary)

async def publish_draft(db,business_id,user_id,draft_id,slug,revision):
    await access(db, business_id, user_id, "owner")
    from backend.services.business_yansi.studio_media import business_media_lock
    from backend.services.business_yansi.video_authority import require_locked_actor

    # Business → owner+verified reauth → Draft decision. Verification from DB snapshot, not ORM cache.
    # Policy A: authoritative checks use the locked projection; dirty Draft content is preserved
    # and is never silently published into the BusinessPublication or Draft lifecycle write.
    # 07I.5A.4-B-R: shared eligibility — unverified brands cannot seal new public publishes;
    # revoke-verified blocks NEW publishes only (legacy sealed rows/hashes unchanged).
    async with business_media_lock(db, business_id):
        authz = await require_locked_actor(
            db, business_id, user_id, "owner", require_verified=True,
        )
        from backend.services.business_yansi.brand_publication_eligibility import (
            assert_brand_may_publish_public,
        )
        # Re-assert via shared helper (same verified rule; documents shared policy).
        assert_brand_may_publish_public(authz)
        parked = {}
        draft = None
        primary = None
        try:
            with db.no_autoflush:
                snap = await draft_decision(db, business_id, draft_id, lock=True)
                if snap.revision != revision or snap.status != "approved" or not snap.approved_by or not snap.conversation_id:
                    fail("approved_editorial_source_required", 409)
                if len(await published_knowledge(db, business_id, snap.knowledge_snapshot)) != len(snap.knowledge_snapshot):
                    fail("source_snapshot_unavailable", 409)
                node = await db.scalar(select(MirrorNetworkNode).where(MirrorNetworkNode.slug == slug).with_for_update())
                conversation = await db.get(StandaloneConversation, snap.conversation_id)
                if (
                    not node
                    or node.user_id != snap.created_by
                    or str(node.conversation_id) not in {str(conversation.id), conversation.client_conversation_id}
                    or node.visibility != "private"
                    or node.safety_status != "open"
                ):
                    fail("private_owned_yansi_required", 409)
                from backend.services.mirror_network.frozen_journey_artifact import (
                    get_frozen_journey_artifact,
                    to_public_frozen_journey_artifact,
                )
                # DB read only — no external provider call under the Business lock.
                internal = await get_frozen_journey_artifact(db, slug=slug, journey_version=node.journey_version)
                frozen = to_public_frozen_journey_artifact(internal) if internal else None
                expected = [(s["question"], s["answer"]) for s in snap.steps]
                if (
                    not frozen
                    or len(frozen["steps"]) != 8
                    or [(s["publicQuestion"], s["publicAnswer"]) for s in frozen["steps"]] != expected
                ):
                    fail("sealed_draft_mismatch", 409)
                if snap.media_plan is not None:
                    from backend.services.business_yansi.studio_media import assert_live_plan, media_seal
                    from backend.services.yansi.external_video_publish_policy import (
                        assert_media_plan_allows_seal,
                    )
                    if snap.media_plan.get("seal") != media_seal(snap.media_plan):
                        fail("sealed_media_mismatch", 409)
                    await assert_media_plan_allows_seal(db, business_id, snap.media_plan)
                    await assert_live_plan(
                        db, business_id, snap.steps, snap.media_plan, sealed_cover_stands=True,
                    )
                if await db.get(BusinessPublication, (slug, node.journey_version)):
                    fail("publication_already_bound", 409)
                draft = await db.get(Draft, snap.id)
                if draft is None:
                    fail("draft_not_found", 404)
                assert_draft_writer_identity(snap, draft, business_id, draft_id)
                db.add(
                    BusinessPublication(
                        slug=slug,
                        journey_version=node.journey_version,
                        business_id=uid(business_id),
                        draft_id=snap.id,
                        knowledge_snapshot=snap.knowledge_snapshot,
                        media_plan=snap.media_plan,
                        published_by=uid(user_id),
                    )
                )
                node.visibility = "public"
                # Seal brand display on the node so Discover/public read can prefer
                # publish-time identity over a later BusinessProfile rename.
                profile = await db.get(BusinessProfile, uid(business_id))
                if profile is not None:
                    payload = dict(node.public_payload) if isinstance(node.public_payload, dict) else {}
                    payload['businessPublisher'] = publisher(profile)
                    node.public_payload = payload
                parked = park_dirty_draft_content(draft, snap)
                draft.status = "published"
                draft.revision = snap.revision + 1
            await db.commit()
            return node
        except BaseException as exc:
            primary = exc
            raise
        finally:
            # Operation-local primary only — never ambient sys.exc_info() from caller except.
            _restore_parked_draft_best_effort(draft, parked, primary=primary)
