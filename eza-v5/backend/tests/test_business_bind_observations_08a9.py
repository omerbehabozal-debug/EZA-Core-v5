"""08A.9 — observation status + bind helper surface (unit, no paid vision)."""
from __future__ import annotations

import inspect

from backend.services import business_simple_creation as simple


def test_observation_knowledge_body_separates_machine_notes_and_video_disclaimer():
    class Asset:
        id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        title = "Tanıtım"

    body = simple._observation_knowledge_body(
        asset=Asset(),
        summary="Modern bir cephe",
        tags=("mimari",),
        visible_text=None,
        frame_count=3,
        asset_type="video",
    )
    assert "MAKİNE GÖZLEMİ" in body
    assert "DOĞRULANMIŞ MARKA BİLGİSİ DEĞİLDİR" in body
    assert "örneklenmiş karelerden" in body
    assert "Modern bir cephe" in body
    assert "creator" not in body.lower() or "creator_text" not in body


def test_bind_and_status_helpers_are_exported_for_routers():
    assert callable(simple.media_observation_status)
    assert callable(simple.bind_ready_media_observations)
    status_src = inspect.getsource(simple.media_observation_status)
    assert "ensure_observation" not in status_src
    assert "never" in (simple.media_observation_status.__doc__ or "").lower() or "Read-only" in (
        simple.media_observation_status.__doc__ or ""
    )
    bind_src = inspect.getsource(simple.bind_ready_media_observations)
    assert "OBSERVATION_SOURCE_CATEGORY" in bind_src or "business_media_observation" in bind_src
    assert "topicHint" not in bind_src


def test_router_wiring_mentions_bind_observations_and_asset_observation():
    from pathlib import Path

    direct = Path(__file__).resolve().parents[1] / "routers" / "business_direct.py"
    yansi = Path(__file__).resolve().parents[1] / "routers" / "business_yansi.py"
    direct_txt = direct.read_text(encoding="utf-8")
    yansi_txt = yansi.read_text(encoding="utf-8")
    assert "bind-observations" in direct_txt
    assert "bind_ready_media_observations" in direct_txt
    assert "assets/{asset_id}/observation" in yansi_txt
    assert "media_observation_status" in yansi_txt
