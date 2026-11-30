"""08A.1 — allowFixture cannot bypass activation without BILIGN_LOCAL_FIXTURE_OVERRIDE."""
from __future__ import annotations

from backend.routers import business_direct as router
from backend.services.business_activation import (
    local_fixture_override_authorized,
    resolve_allow_fixture,
)


def test_resolve_allow_fixture_requires_server_env(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    assert resolve_allow_fixture(False) is False
    assert resolve_allow_fixture(True) is False
    assert local_fixture_override_authorized() is False

    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    assert local_fixture_override_authorized() is True
    assert resolve_allow_fixture(False) is False
    assert resolve_allow_fixture(True) is True

    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "0")
    assert resolve_allow_fixture(True) is False


def test_production_activation_flags_remain_false():
    from backend.services import business_direct_publication as direct
    from backend.services import business_simple_creation as simple
    from backend.services import business_onboarding as onboarding

    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is False
    assert onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False


def test_status_exposes_local_fixture_authorization_flag(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)

    import asyncio

    from backend.services import business_direct_publication as direct

    status = asyncio.run(router.business_direct_status())
    assert status["directPublicationEnabled"] is False
    assert status["localFixtureOverrideAuthorized"] is False
    assert status["confirmationKind"] == direct.CREATOR_DIRECT_CONFIRMATION
