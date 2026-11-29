"""Server-side Yansı V2 grounded continuation binding.

Clients may pass slug + publication version for lookup only. Bundle id,
response policy, and contract material are resolved from sealed server rows.
Invalid / unsealed / hash-mismatched publications fail closed.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from backend.services.yansi import knowledge_bundle as kb
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi.live_sources_loader import LiveSourcesLoadError, load_bundle_live_sources
from backend.services.yansi.public_read import PublicReadError, load_public_v2_rows
from backend.services.yansi.publication_context import (
    GroundedPublicationContext,
    PublicationContextError,
    resolve_grounded_publication_context,
)

# Bind returns None for these (not a grounded public V2 target). Other context
# errors raise so "missing sources" is not confused with "publication not found".
_BIND_SOFT_MISS = frozenset({
    "open_not_grounded",
    "invalid_response_policy",
})


class YansiV2History(list):
    """Continuation marker — distinct from V1 BusinessHistory / BusinessPublication."""

    def __init__(
        self,
        history,
        *,
        slug: str,
        publication_version: int,
        business_id: str,
        contract_hash: str,
        grounded_context: GroundedPublicationContext | None = None,
    ):
        super().__init__(history or [])
        self.slug = slug
        self.publication_version = int(publication_version)
        self.business_id = business_id
        self.contract_hash = contract_hash
        # Server-resolved context for this request (optional cache).
        self._grounded_context = grounded_context
        # Intentionally no client-writable bundleId / responsePolicy fields.

    def __bool__(self) -> bool:
        return True


class ContinuationV2Error(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def reject_client_overrides(payload: dict[str, Any] | None) -> None:
    """Fail closed if the client tries to supply bundle / policy overrides."""
    if not payload:
        return
    forbidden = (
        "bundleId",
        "bundle_id",
        "bundleVersionId",
        "bundle_version_id",
        "knowledgeBundleVersionRef",
        "knowledge_bundle_version_ref",
        "responsePolicy",
        "response_policy",
        "contentManifest",
        "content_manifest",
        "contractHash",
        "contract_hash",
        "manifestHash",
        "manifest_hash",
    )
    for key in forbidden:
        if key in payload and payload[key] is not None:
            raise ContinuationV2Error("client_override_forbidden")


async def load_verified_publication_context(
    db,
    *,
    slug: str,
    publication_version: int,
    expected_contract_hash: str | None = None,
    expected_business_id: str | None = None,
) -> tuple[Any, Any, Any, Any, GroundedPublicationContext]:
    """Single authorized resolution path: public rows + live sources + seal checks."""
    node, publication, bundle, bundle_version = await load_public_v2_rows(
        db,
        slug=slug,
        publication_version=publication_version,
    )
    try:
        business_id = str(UUID(str(getattr(bundle, "business_id", None) or bundle["business_id"]))).lower()
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        raise PublicationContextError("bundle_tenant_required") from exc
    raw_items = getattr(bundle_version, "items_manifest", None)
    if raw_items is None and isinstance(bundle_version, dict):
        raw_items = bundle_version.get("items_manifest")
    try:
        sealed_items = kb.validate_items_manifest(raw_items or [])
    except kb.KnowledgeBundleError as exc:
        raise PublicationContextError(exc.code) from exc
    try:
        live_sources = await load_bundle_live_sources(
            db,
            sealed_items,
            business_id=business_id,
        )
    except LiveSourcesLoadError as exc:
        raise ContinuationV2Error(exc.code) from exc
    context = resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=live_sources,
        expected_contract_hash=expected_contract_hash,
        expected_business_id=expected_business_id,
    )
    return node, publication, bundle, bundle_version, context


async def bind_yansi_v2_history(db, slug, version, history) -> YansiV2History | None:
    """Return a V2 history bind when a public sealed publication exists for slug/version.

    Returns None when the slug is not a public grounded V2 publication so V1
    callers keep their original history object unchanged.

    Stage 04E: ``version`` must be an explicit publication_version (>=1). Omitting
    it must not fall through to ``current_v2_publication_version``.

    Knowledge-only bundles resolve through the same live-sources path as answer.
    Publication/context integrity failures raise ``ContinuationV2Error`` so they
    are not confused with a missing publication.
    """
    if version is None:
        return None
    try:
        pinned = int(version)
    except (TypeError, ValueError):
        return None
    if pinned < 1:
        return None
    try:
        node, publication, _bundle, _bundle_version, context = await load_verified_publication_context(
            db,
            slug=slug,
            publication_version=pinned,
        )
    except PublicReadError:
        return None
    except ContinuationV2Error:
        raise
    except PublicationContextError as exc:
        if exc.code in _BIND_SOFT_MISS:
            return None
        raise ContinuationV2Error(exc.code) from exc

    return YansiV2History(
        history,
        slug=node.slug,
        publication_version=publication.publication_version,
        business_id=context.business_id,
        contract_hash=context.contract_hash,
        grounded_context=context,
    )


async def resolve_server_context(
    db,
    history: YansiV2History,
    *,
    expected_contract_hash: str | None = None,
    reuse_cached: bool = True,
) -> GroundedPublicationContext:
    """Reload and verify publication context from server rows only.

    When ``history`` already carries a same-request grounded context whose
    contract hash matches, reuse it to avoid a duplicate live-source load.
    """
    expected = expected_contract_hash or history.contract_hash
    cached = getattr(history, "_grounded_context", None)
    if (
        reuse_cached
        and isinstance(cached, GroundedPublicationContext)
        and cached.contract_hash == str(expected or "").lower()
        and cached.business_id == str(history.business_id).lower()
        and cached.publication_version == int(history.publication_version)
    ):
        return cached
    try:
        _node, _publication, _bundle, _bundle_version, context = await load_verified_publication_context(
            db,
            slug=history.slug,
            publication_version=history.publication_version,
            expected_contract_hash=expected,
            expected_business_id=history.business_id,
        )
        history._grounded_context = context
        return context
    except PublicReadError as exc:
        raise ContinuationV2Error(exc.code) from exc
    except ContinuationV2Error:
        raise
    except PublicationContextError as exc:
        raise ContinuationV2Error(exc.code) from exc


async def answer_yansi_v2_continuation(
    db,
    question: str,
    history: YansiV2History,
    *,
    provider=None,
    embedder=None,
    search_fn=None,
    authorize_fn=None,
    sibling_loader=None,
    lexical_only: bool = False,
    client_payload: dict[str, Any] | None = None,
    budget_user_id: str | None = None,
    budget_ip_hash: str | None = None,
    enforce_live_answer_budget: bool = False,
    allow_flexible_fixture: bool = False,
    allow_adaptive_fixture: bool = False,
    live_passage_hint: int | None = None,
) -> dict[str, Any]:
    reject_client_overrides(client_payload)
    context = await resolve_server_context(db, history)
    return await run_yansi_v2_grounded_answer(
        db,
        context=context,
        question=question,
        history=list(history),
        provider=provider,
        embedder=embedder,
        search_fn=search_fn,
        authorize_fn=authorize_fn,
        sibling_loader=sibling_loader,
        lexical_only=lexical_only,
        budget_user_id=budget_user_id,
        budget_ip_hash=budget_ip_hash,
        enforce_live_answer_budget=enforce_live_answer_budget,
        allow_flexible_fixture=allow_flexible_fixture,
        allow_adaptive_fixture=allow_adaptive_fixture,
        live_passage_hint=live_passage_hint,
    )
