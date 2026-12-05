"""08A.9.1 — BiligN-only allowlist + observation USD budget gates."""
from __future__ import annotations

import uuid

import pytest

from backend.services.business_yansi import media_observations as observe
from backend.services.business_yansi import observation_budget as budget


@pytest.fixture(autouse=True)
def _clean_budget(monkeypatch):
    monkeypatch.setenv("BILIGN_OBSERVATION_BUDGET_MEMORY", "true")
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ALLOW_ALL", raising=False)
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_IDS", raising=False)
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_DAILY_USD", raising=False)
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_DAILY_USD", raising=False)
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_REQUEST_USD", raising=False)
    budget.reset_observation_budget_for_tests()
    yield
    budget.reset_observation_budget_for_tests()


def test_empty_allowlist_fail_closed_even_when_flag_on(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    bid = str(uuid.uuid4())
    assert observe.enabled() is True
    assert observe.business_allowed(bid) is False
    assert observe.enabled_for_business(bid) is False


def test_bilign_allowlist_scopes_tenant(monkeypatch):
    bilign = "64fa6237-297a-4056-95e4-fac2b0fee045"
    other = str(uuid.uuid4())
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_IDS", bilign)
    assert observe.enabled_for_business(bilign) is True
    assert observe.enabled_for_business(other) is False
    assert observe.enabled_for_business(bilign.upper()) is True


def test_allow_all_opt_in(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ALLOW_ALL", "true")
    assert observe.enabled_for_business(uuid.uuid4()) is True


def test_inprocess_worker_defaults_on_when_flag_on(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVE_INPROCESS", raising=False)
    assert observe.inprocess_worker_enabled() is True
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVE_INPROCESS", "false")
    assert observe.inprocess_worker_enabled() is False


@pytest.mark.asyncio
async def test_budget_requires_daily_usd(monkeypatch):
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_DAILY_USD", raising=False)
    with pytest.raises(budget.ObservationBudgetError) as raised:
        await budget.reserve_observation(uuid.uuid4(), kind="image")
    assert raised.value.code == "observation_budget_not_configured"


@pytest.mark.asyncio
async def test_budget_platform_cap(monkeypatch):
    # One request fills the daily ceiling; the next reserve must deny.
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_DAILY_USD", "0.002")
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_REQUEST_USD", "0.002")
    first = await budget.reserve_observation(uuid.uuid4(), kind="image")
    await budget.settle_observation(first, outcome="uncertain")
    with pytest.raises(budget.ObservationBudgetError) as raised:
        await budget.reserve_observation(uuid.uuid4(), kind="image")
    assert raised.value.code == "observation_budget_platform"


def test_budget_snapshot_for_deploy_report(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_DAILY_USD", "1.00")
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_DAILY_USD", "0.50")
    snap = budget.snapshot_limits()
    assert snap["budgetConfigured"] is True
    assert snap[budget.DAILY_USD] == "1.00"
    assert snap[budget.BUSINESS_DAILY_USD] == "0.50"
