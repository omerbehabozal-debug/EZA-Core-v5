"""08A.9.1 — Business private prepare reuse must not require Knowledge Pool publication."""
from __future__ import annotations

import inspect

from backend.services import business_simple_creation as simple
from backend.routers import business_direct as direct_router


def test_prepare_accepts_private_simple_categories_without_public_allowed():
    src = inspect.getsource(simple.prepare_business_sources)
    assert "CREATOR_SOURCE_CATEGORY" in src
    assert "OBSERVATION_SOURCE_CATEGORY" in src
    assert "is_private_simple" in src
    assert "private_simple_reuse" in src
    # Pool picks still require public_allowed; private simple only needs published.
    assert "not is_private_simple and not row.public_allowed" in src


def test_prepare_json_router_forwards_idempotency_key():
    src = inspect.getsource(direct_router.prepare_sources)
    assert "operation_id=body.idempotencyKey" in src
    body_src = inspect.getsource(direct_router.PrepareSourcesBody)
    assert "idempotencyKey" in body_src


def test_private_simple_categories_are_stable():
    assert simple.CREATOR_SOURCE_CATEGORY == "business_simple_source"
    assert simple.OBSERVATION_SOURCE_CATEGORY == "business_media_observation"
