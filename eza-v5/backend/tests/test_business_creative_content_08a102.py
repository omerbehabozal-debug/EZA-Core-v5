# -*- coding: utf-8 -*-
"""08A.10.2 — Business creative / fiction content + invalid model output regressions.

Mocked only — no paid AI. No brand-specific hardcoding of the production incident story.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.services.business_yansi.studio_validation import safe_content
from backend.services.mirror_network.yansi_content_identity import (
    allows_creative_fiction,
    infer_content_identity_from_text,
    read_content_identity,
)
from backend.services.yansi import ai_conversation_proposal_v2 as v2ai
from backend.services.yansi import dual_mode_policy as dual
from backend.services.yansi import flexible_answers as flex
from backend.services.yansi.grounded_v2 import _flexible_without_package


def _passage(text: str, version_id: str = "v1") -> dict:
    return {
        "text": text,
        "versionId": version_id,
        "version": 1,
        "contentHash": "h1",
        "passageHash": "ph1",
        "start": 0,
        "end": len(text),
    }


def _envelope(turns: list[dict], *, curiosity: str | None = None, **extra) -> dict:
    return {
        "insufficientSources": False,
        "result": {
            "title": extra.get("title", "Creative draft title"),
            "summary": extra.get("summary", "Short summary of the arc."),
            "curiosityQuestion": curiosity or turns[0]["question"],
            "rationale": extra.get("rationale", "Creator brief coverage."),
            "coverAssetId": None,
            "coverReason": "",
            "turns": turns,
        },
    }


def test_infer_identity_from_turkish_creator_labels():
    identity = infer_content_identity_from_text(
        "İçerik türü: Eğlence.\nİçerik niteliği: Kurgu.\nHayal ürünü bir dünya."
    )
    assert identity["experienceType"] == "fun"
    assert identity["contentNature"] == "fiction"
    assert allows_creative_fiction(identity)


def test_real_product_knowledge_still_uses_strict_public_gate():
    """Scientific / verified brand copy keeps address-like public review."""
    with pytest.raises(HTTPException) as raised:
        safe_content(
            "Mağaza nerede açıldı?",
            "Ürünlerimiz Cadde boyunca ve her sokakta bulunan şubelerde satılır.",
        )
    assert raised.value.detail["code"] == "public_content_review_required"


def test_absurd_comedy_fiction_allows_imagined_streets():
    identity = {"experienceType": "fun", "contentNature": "fiction"}
    # Same address-like tokens that failed production validation_rejected.
    v2ai.proposal_safe_content(
        "Trafik sorununu nasıl çözdü bu yönetim?",
        "Hayali kentte her sokakta ve cadde boyunca kedi geçitleri açıldı.",
        identity=identity,
    )


def test_fiction_still_blocks_hard_pii():
    identity = {"experienceType": "fun", "contentNature": "fiction"}
    with pytest.raises(HTTPException) as raised:
        v2ai.proposal_safe_content(
            "İletişim nedir?",
            "Bize ornek@firma.com adresinden yazın.",
            identity=identity,
        )
    assert raised.value.detail["code"] == "public_content_review_required"


def test_fiction_label_cannot_bypass_real_personal_address_gate():
    """contentNature=real keeps the full public address gate; fiction cannot re-label past it.

    Imagined geography is allowed only when creative fiction is actually framed.
    A real personal-address shape (mahalle + no.) must still fail closed for real.
    Hard PII remains fail-closed even under an explicit fiction label.
    """
    personal_address = (
        "Evimiz Kadıköy Caferağa Mahallesi Moda Cadde No. 42 daire 3 adresindedir."
    )
    real_identity = {"experienceType": "knowledge", "contentNature": "real"}
    with pytest.raises(HTTPException) as real_raised:
        v2ai.proposal_safe_content(
            "Adresiniz nedir?",
            personal_address,
            identity=real_identity,
        )
    assert real_raised.value.detail["code"] == "public_content_review_required"

    # Fun experience alone must not open the fiction soft-address path when nature is real.
    fun_but_real = {"experienceType": "fun", "contentNature": "real"}
    with pytest.raises(HTTPException) as fun_real_raised:
        v2ai.proposal_safe_content(
            "Adresiniz nedir?",
            personal_address,
            identity=fun_but_real,
        )
    assert fun_real_raised.value.detail["code"] == "public_content_review_required"

    fiction = {"experienceType": "fun", "contentNature": "fiction"}
    with pytest.raises(HTTPException) as fiction_pii_raised:
        v2ai.proposal_safe_content(
            "İletişim?",
            "Hayali mahallede telefon 0532 111 22 33 ve ornek@firma.com yazın.",
            identity=fiction,
        )
    assert fiction_pii_raised.value.detail["code"] == "public_content_review_required"


def test_scientific_real_proposal_marks_unsupported_when_ungrounded():
    snapshot = {
        "sources": [
            {
                "versionId": "11111111-1111-4111-8111-111111111111",
                "version": 1,
                "contentHash": "a" * 64,
                "content": (
                    "The observatory publishes verified telescope maintenance notes each season.\n\n"
                    "Lens cleaning uses only distilled water and approved microfiber cloths."
                ),
            }
        ]
    }
    passages = v2ai.catalog_v2(snapshot)
    key = next(iter(passages))
    out = v2ai.validate_proposal(
        _envelope(
            [
                {
                    "stepIndex": 1,
                    "question": "What secret price guarantee does the observatory offer today?",
                    "answer": "Completely fabricated warranty and secret discount package for VIPs.",
                    "evidence": [{"passageId": key}],
                    "mediaSuggestions": [],
                }
            ]
        ),
        passages,
        snapshot,
        identity={"experienceType": "knowledge", "contentNature": "real"},
    )
    assert out["result"]["turns"][0]["claimSafety"] == "unsupported"


def test_imaginary_story_eight_turns_validate():
    world = (
        "Tamamen hayal ürünü bir liman kentinde tilki liman başkanıdır.\n\n"
        "İçerik türü: Hikâye.\nİçerik niteliği: Kurgu.\n\n"
        "Olaylar ciddi bir liman raporu üslubuyla anlatılır ama kararlar absürtleşir."
    )
    snapshot = {
        "sources": [
            {
                "versionId": "22222222-2222-4222-8222-222222222222",
                "version": 1,
                "contentHash": "b" * 64,
                "content": world,
            }
        ]
    }
    passages = v2ai.catalog_v2(snapshot)
    key = next(iter(passages))
    identity = v2ai.resolve_proposal_identity(snapshot, "absürt liman hikayesi")
    assert identity["contentNature"] == "fiction"
    turns = []
    for i in range(1, 9):
        turns.append(
            {
                "stepIndex": i,
                "question": f"Limanda {i}. günde hangi beklenmedik karar alındı acaba?",
                "answer": (
                    f"Hayali limanda {i}. gün cadde ve sokak boyunca balıkçı standları "
                    f"tilki saatine göre yeniden düzenlendi."
                ),
                "evidence": [{"passageId": key}],
                "mediaSuggestions": [],
            }
        )
    out = v2ai.validate_proposal(
        _envelope(turns, title="Tilki Limanı", summary="Absürt liman kroniği."),
        passages,
        snapshot,
        identity=identity,
    )
    assert len(out["result"]["turns"]) == 8
    assert out["result"]["contentNature"] == "fiction"
    assert all(t["claimSafety"] == "grounded" for t in out["result"]["turns"])


def test_mixed_real_and_fiction_identity_and_prompt():
    identity = {"experienceType": "discussion", "contentNature": "mixed"}
    assert allows_creative_fiction(identity)
    text = v2ai.prompt(
        {"p1": {"text": "A real bakery hosts an invented midnight parade story.", "versionId": "v1"}},
        "mixed real bakery + fiction parade",
        None,
        identity=identity,
    )
    assert '"contentNature": "mixed"' in text or '"contentNature":"mixed"' in text.replace(" ", "")
    assert "imagined-world" in text or "imagined world" in text.lower()


def test_prompt_only_creator_brief_infers_fun_fiction():
    brief = (
        "Completely imaginary classroom where chalk writes the timetable alone.\n"
        "Content type: Fun.\nContent nature: Fiction."
    )
    identity = infer_content_identity_from_text(brief)
    assert identity["experienceType"] == "fun"
    assert identity["contentNature"] == "fiction"


def test_image_plus_prompt_media_optional_in_fiction_prompt():
    text = v2ai.prompt(
        {"p1": {"text": "An invented orchard elects a crow as harvest marshal.", "versionId": "v1"}},
        "fiction orchard",
        {
            "img1": {
                "sourceVersionIds": ["v1"],
                "type": "image",
                "coverEligible": True,
                "coverSuitable": True,
                "title": "Orchard dusk",
            }
        },
        identity={"experienceType": "story", "contentNature": "fiction"},
    )
    assert "never force" in text
    assert "img1" in text
    assert "fiction" in text.lower()


def test_production_failure_shape_address_tokens_now_pass_for_fiction():
    """Regression for generation a1365eb6…: address-like fiction answers must not hard-fail."""
    source = (
        "Bir hayal ürünü şehir yönetimini absürt komedi olarak anlat.\n\n"
        "İçerik türü: Eğlence.\nİçerik niteliği: Kurgu."
    )
    snapshot = {
        "sources": [
            {
                "versionId": "ddcd66f8-ff3f-4517-a37f-9268c3b97287",
                "version": 1,
                "contentHash": "c" * 64,
                "content": source,
            }
        ]
    }
    passages = v2ai.catalog_v2(snapshot)
    key = next(iter(passages))
    identity = v2ai.resolve_proposal_identity(snapshot, source[:500])
    turns = [
        {
            "stepIndex": 1,
            "question": "Trafik sorununu nasıl çözdü bu absürt yönetim?",
            "answer": (
                "Hayali şehirde cadde ve sokak girişlerine geçitler açıldı; "
                "mahalle sakinleri bekleme banklarında uyudu."
            ),
            "evidence": [{"passageId": key}],
            "mediaSuggestions": [],
        }
    ]
    # Pre-fix: real safe_content would reject these address tokens.
    with pytest.raises(HTTPException):
        safe_content(turns[0]["question"], turns[0]["answer"])
    out = v2ai.validate_proposal(_envelope(turns), passages, snapshot, identity=identity)
    assert out["insufficientSources"] is False
    assert out["result"]["turns"][0]["claimSafety"] == "grounded"


@pytest.mark.asyncio
async def test_fiction_live_continuation_uses_world_segment(monkeypatch):
    context = SimpleNamespace(
        frozen_qa_pairs=(
            (
                "Liman başkanı nasıl seçildi?",
                "Hayali limanda tilki liman başkanı seçildi.",
                1,
            ),
        ),
        usage_knowledge_version_ids=frozenset(),
        bundle_version_id="bundle-1",
    )
    # creator/frozen evidence helpers read from context fields used above.
    monkeypatch.setattr(
        "backend.services.yansi.bundle_retrieval.creator_text_evidence",
        lambda _ctx: [{"index": 0, "title": "brief", "text": "İçerik niteliği: Kurgu. Hayali liman."}],
    )
    monkeypatch.setattr(
        "backend.services.yansi.bundle_retrieval.frozen_qa_evidence",
        lambda _ctx: [],
    )
    monkeypatch.setattr(
        "backend.services.yansi.grounded_v2.observation_provenance_notes",
        lambda _ctx: [],
    )

    async def provider(prompt, timeout=12, max_tokens=400):
        assert "fiction" in prompt.lower() or "imagined" in prompt.lower() or "World excerpts" in prompt
        return {"ok": True, "output": '{"kind":"fiction_world","text":"Tilki yeni bir liman bayramı ilan etti."}'}

    result = await _flexible_without_package(
        question="Limanda bundan sonra ne oldu?",
        context=context,
        provider=provider,
        business_id="00000000-0000-0000-0000-000000000099",
        budget_user_id=None,
        budget_ip_hash=None,
        enforce_live_answer_budget=False,
        embedding_calls=0,
        embedding_tokens=0,
        retrieval_mode="none",
        publication={"contentNature": "fiction", "experienceType": "fun"},
    )
    assert result["reason"] == "fiction_world"
    assert result["segments"][0]["kind"] == "fiction_world"
    assert "Tilki" in result["assistant_answer"]


@pytest.mark.asyncio
async def test_fiction_continuation_still_blocks_commercial_invention(monkeypatch):
    context = SimpleNamespace(
        frozen_qa_pairs=(
            ("Dünya nedir?", "Hayali bir liman masalıdır.", 1),
        ),
        usage_knowledge_version_ids=frozenset(),
        bundle_version_id="bundle-1",
    )
    monkeypatch.setattr(
        "backend.services.yansi.bundle_retrieval.creator_text_evidence",
        lambda _ctx: [{"index": 0, "title": "brief", "text": "İçerik niteliği: Kurgu."}],
    )
    monkeypatch.setattr(
        "backend.services.yansi.bundle_retrieval.frozen_qa_evidence",
        lambda _ctx: [],
    )
    monkeypatch.setattr(
        "backend.services.yansi.grounded_v2.observation_provenance_notes",
        lambda _ctx: [],
    )
    provider = AsyncMock(return_value={"ok": True, "output": '{"kind":"fiction_world","text":"nope"}'})
    result = await _flexible_without_package(
        question="Bu limanın güncel fiyat listesi nedir?",
        context=context,
        provider=provider,
        business_id="00000000-0000-0000-0000-000000000099",
        budget_user_id=None,
        budget_ip_hash=None,
        enforce_live_answer_budget=False,
        embedding_calls=0,
        embedding_tokens=0,
        retrieval_mode="none",
        publication={"contentNature": "fiction", "experienceType": "fun"},
    )
    assert result["reason"] == "unsupported_brand_fact"
    assert any(s["kind"] == "missing_brand" for s in result["segments"])
    provider.assert_not_awaited()


def test_corporate_strict_grounding_unchanged():
    policy = dual.resolve_effective_policy(workflow_mode="corporate", workflow_revision=1)
    assert policy["answerPolicy"]["mode"] == "strict_grounded"
    business = dual.resolve_effective_policy(workflow_mode="business", workflow_revision=1)
    assert business["answerPolicy"]["mode"] == "flexible_grounded"


def test_publish_identity_helper_reads_notes_and_inference():
    from backend.services.yansi.publish_conversation_v2 import resolve_publish_content_identity

    draft = SimpleNamespace(
        title="Absürt liman",
        summary="Kurmaca liman günlüğü",
        knowledge_notes=['contentIdentity:{"experienceType":"fun","contentNature":"fiction"}'],
    )
    identity = resolve_publish_content_identity(
        draft=draft,
        sealed_turns=[{"question": "Ne oldu?", "answer": "Hayali limanda fırtına bayramı vardı."}],
    )
    assert read_content_identity(identity) == {
        "experienceType": "fun",
        "contentNature": "fiction",
    }


def test_repair_map_includes_former_validation_rejected_codes():
    from backend.services.business_yansi import studio_execution as execution

    assert "studio_curiosity_mismatch" in execution._REPAIR_INSTRUCTIONS
    assert "studio_turn_order_invalid" in execution._REPAIR_INSTRUCTIONS
    assert "public_content_review_required" in execution._REPAIR_INSTRUCTIONS
