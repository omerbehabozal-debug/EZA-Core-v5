"""Exact match against sealed frozen Yansı Q/A (no LLM).

Normalization folds Turkish letters and strips punctuation/whitespace so
live composer questions can hit the published turn without reordering the
frozen flow.
"""
from __future__ import annotations

import re
from typing import Any

from backend.services.business_yansi.retrieval import fold_turkish

_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE = re.compile(r"\s+")


def normalize_question(text: str) -> str:
    """Fold Turkish characters, drop punctuation, collapse whitespace."""
    raw = text if isinstance(text, str) else str(text or "")
    folded = fold_turkish(raw.strip())
    cleaned = _PUNCT.sub(" ", folded)
    return _SPACE.sub(" ", cleaned).strip()


def frozen_qa_from_manifest(manifest: Any) -> tuple[tuple[str, str, int], ...]:
    """Extract (question, answer, stepIndex) pairs from a sealed content manifest."""
    from backend.services.mirror_network import yansi_v2_contract as pub

    if not manifest:
        return ()
    try:
        block = pub.extract_frozen_conversation_block(manifest)
    except Exception:
        return ()
    if block is None:
        return ()
    pairs: list[tuple[str, str, int]] = []
    for turn in block.turns:
        question = str(turn.question or "").strip()
        answer = str(turn.answer or "").strip()
        if not question or not answer:
            continue
        pairs.append((question, answer, int(turn.stepIndex)))
    return tuple(pairs)


def find_exact_frozen_answer(
    question: str,
    frozen_qa: tuple[tuple[str, str, int], ...] | list[tuple[str, str, int]] | None,
) -> dict[str, Any] | None:
    """Return the sealed answer when normalized question equals a frozen turn.

    First stepIndex match wins — frozen display order is never rewritten.
    """
    needle = normalize_question(question)
    if not needle:
        return None
    for frozen_q, frozen_a, step in frozen_qa or ():
        if normalize_question(frozen_q) == needle:
            return {
                "question": frozen_q,
                "answer": frozen_a,
                "stepIndex": step,
                "normalized": needle,
            }
    return None
