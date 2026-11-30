"""08A.8A.4 Finding 2 — database-independent historical publish_target validation."""
from __future__ import annotations

import uuid

import pytest

from backend.services.yansi.publish_target import (
    PublishTargetValidationError,
    holder_blocks_competitor,
    normalize_publish_target,
    validate_historical_request_publish_target,
)


def _complete(**overrides):
    base = {
        "slug": "valid-slug",
        "nodeId": None,
        "expectedCurrentVersion": None,
    }
    base.update(overrides)
    return base


# --- Exact Codex coercion defects ---


def test_codex_float_version_2_9_not_coerced_to_2():
    assert (
        validate_historical_request_publish_target(
            _complete(expectedCurrentVersion=2.9)
        )
        is None
    )
    # Retry with integer 2 must not match a coerced historical 2.9.
    with pytest.raises(PublishTargetValidationError):
        normalize_publish_target(
            slug="valid-slug",
            node_id=None,
            expected_current_version=2.9,
        )


def test_codex_bool_true_version_not_coerced_to_1():
    assert (
        validate_historical_request_publish_target(
            _complete(expectedCurrentVersion=True)
        )
        is None
    )
    with pytest.raises(PublishTargetValidationError):
        normalize_publish_target(
            slug="valid-slug",
            node_id=None,
            expected_current_version=True,
        )


def test_codex_empty_string_node_id_not_coerced_to_null():
    assert (
        validate_historical_request_publish_target(_complete(nodeId="")) is None
    )
    with pytest.raises(PublishTargetValidationError):
        normalize_publish_target(
            slug="valid-slug",
            node_id="",
            expected_current_version=None,
        )
    # Explicit null remains valid and distinct from empty string.
    ok = validate_historical_request_publish_target(_complete(nodeId=None))
    assert ok is not None
    assert ok["nodeId"] is None


@pytest.mark.parametrize(
    "bad_version",
    [2.0, "2", "1", False, -1, [], {}, object()],
)
def test_version_rejects_non_int_and_invalid_domain(bad_version):
    assert (
        validate_historical_request_publish_target(
            _complete(expectedCurrentVersion=bad_version)
        )
        is None
    )


def test_version_accepts_explicit_null_and_nonnegative_int():
    assert validate_historical_request_publish_target(
        _complete(expectedCurrentVersion=None)
    ) == {
        "slug": "valid-slug",
        "nodeId": None,
        "expectedCurrentVersion": None,
    }
    assert validate_historical_request_publish_target(
        _complete(expectedCurrentVersion=0)
    )["expectedCurrentVersion"] == 0
    assert validate_historical_request_publish_target(
        _complete(expectedCurrentVersion=2)
    )["expectedCurrentVersion"] == 2


@pytest.mark.parametrize(
    "bad_node",
    ["", "   ", "not-a-uuid", 123, [], {}, True, "xxxx"],
)
def test_node_id_rejects_malformed(bad_node):
    assert validate_historical_request_publish_target(_complete(nodeId=bad_node)) is None


def test_node_id_accepts_uuid_string_and_uuid_object():
    nid = uuid.uuid4()
    out = validate_historical_request_publish_target(_complete(nodeId=str(nid)))
    assert out["nodeId"] == str(nid).lower()
    out2 = validate_historical_request_publish_target(_complete(nodeId=nid))
    assert out2["nodeId"] == str(nid).lower()


@pytest.mark.parametrize(
    "bad_slug",
    ["", " ", "x" * 65, 12, True, [], {}],
)
def test_slug_rejects_invalid(bad_slug):
    assert validate_historical_request_publish_target(_complete(slug=bad_slug)) is None


def test_historical_accepts_shared_length_1_to_64():
    for n in (1, 64):
        out = validate_historical_request_publish_target(_complete(slug="s" * n))
        assert out is not None
        assert out["slug"] == "s" * n
    assert validate_historical_request_publish_target(_complete(slug="s" * 65)) is None


def test_slug_explicit_null_permitted():
    out = validate_historical_request_publish_target(_complete(slug=None))
    assert out is not None
    assert out["slug"] is None


def test_slug_normalizes_case_after_validation():
    out = validate_historical_request_publish_target(_complete(slug="Valid-Slug"))
    assert out["slug"] == "valid-slug"


@pytest.mark.parametrize("missing", ["slug", "nodeId", "expectedCurrentVersion"])
def test_missing_required_keys(missing):
    pinned = _complete()
    del pinned[missing]
    assert validate_historical_request_publish_target(pinned) is None


def test_malformed_container_rejected():
    assert validate_historical_request_publish_target(None) is None
    assert validate_historical_request_publish_target("x") is None
    assert validate_historical_request_publish_target([1]) is None


def test_arrays_and_objects_in_scalar_fields_rejected():
    assert validate_historical_request_publish_target(_complete(slug=["a"])) is None
    assert validate_historical_request_publish_target(_complete(nodeId={"id": 1})) is None
    assert (
        validate_historical_request_publish_target(
            _complete(expectedCurrentVersion={"v": 1})
        )
        is None
    )


def test_valid_complete_historical_target():
    nid = str(uuid.uuid4())
    out = validate_historical_request_publish_target(
        {
            "slug": "Biz-Slug",
            "nodeId": nid,
            "expectedCurrentVersion": 3,
        }
    )
    assert out == {
        "slug": "biz-slug",
        "nodeId": nid.lower(),
        "expectedCurrentVersion": 3,
    }


def test_holder_blocks_competitor_predicate():
    assert holder_blocks_competitor(
        holder_pid=10, competitor_pid=20, blocking_pids=[10, 99]
    )
    assert not holder_blocks_competitor(
        holder_pid=10, competitor_pid=20, blocking_pids=[99]
    )
    assert not holder_blocks_competitor(
        holder_pid=10, competitor_pid=10, blocking_pids=[10]
    )
    assert not holder_blocks_competitor(
        holder_pid=10, competitor_pid=20, blocking_pids=None
    )


def test_unrelated_waiter_cannot_satisfy_blocking_relationship():
    holder_pid = 1001
    competitor_pid = 1002
    unrelated_waiter_pid = 1003
    # Observer that only checks "some other PID is waiting" would wrongly pass.
    unrelated_waiters = [unrelated_waiter_pid]
    assert unrelated_waiter_pid != holder_pid
    assert not holder_blocks_competitor(
        holder_pid=holder_pid,
        competitor_pid=competitor_pid,
        blocking_pids=unrelated_waiters,
    )
    # Exact relationship requires holder in competitor's blocking_pids.
    assert holder_blocks_competitor(
        holder_pid=holder_pid,
        competitor_pid=competitor_pid,
        blocking_pids=[holder_pid],
    )
