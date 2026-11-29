"""Deterministic local adaptive-retrieval benchmarks (07I.6).

Synthetic fixtures only — results are not production performance claims.
No paid embedding or provider calls.
"""
from __future__ import annotations

import time
from typing import Any

from backend.services.yansi.adaptive_retrieval import (
    CorpusEstimate,
    estimate_chars_to_tokens,
    plan_to_public_dict,
    select_retrieval_strategy,
    threshold_snapshot,
)


def _corpus(*, passages: int, docs: int, chars_per: int = 1200) -> CorpusEstimate:
    chars = passages * chars_per
    return CorpusEstimate(
        authorized_document_count=docs,
        authorized_passage_estimate=passages,
        estimated_chars=chars,
        estimated_tokens=estimate_chars_to_tokens(chars),
        has_knowledge_versions=docs > 0,
        has_creator_or_frozen=True,
        source="benchmark_fixture",
    )


def run_local_benchmarks() -> dict[str, Any]:
    """Measure strategy selection + synthetic candidate/context estimates."""
    fixtures = {
        "small_business": {
            "corpus": _corpus(passages=8, docs=2),
            "question": "Kruvasanlarınız her gün taze mi?",
            "index_ready": True,
        },
        "medium_multi_product": {
            "corpus": _corpus(passages=35, docs=12),
            "question": "WX-100 garantisi kaç yıl?",
            "index_ready": True,
        },
        "large_corporate": {
            "corpus": _corpus(passages=120, docs=40),
            "question": "Kurumsal destek süreci nasıl işler?",
            "index_ready": True,
        },
        "large_corporate_no_index": {
            "corpus": _corpus(passages=120, docs=40),
            "question": "Kurumsal destek süreci nasıl işler?",
            "index_ready": False,
        },
    }

    results = []
    for name, fix in fixtures.items():
        t0 = time.perf_counter()
        plan = select_retrieval_strategy(
            corpus=fix["corpus"],
            question=fix["question"],
            lexical_only=False,
            index_ready=fix["index_ready"],
            allow_fixture=True,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # Synthetic candidate / context sizes (local estimates only).
        authorized = plan.corpus.authorized_passage_estimate
        if plan.candidate_limit is not None:
            candidates = min(authorized, plan.candidate_limit)
        elif plan.use_lexical_only:
            candidates = min(authorized, plan.thresholds["smallPassageMax"] * 2)
        else:
            candidates = min(authorized, 50)
        # Final context never loads the full large corpus into the prompt estimate.
        final_context_passages = min(
            candidates,
            plan.thresholds["smallPassageMax"] if plan.use_lexical_only else candidates,
        )
        est_prompt_tokens = estimate_chars_to_tokens(
            final_context_passages * 1200 + len(fix["question"]) + 800
        )
        embed_calls = 0 if plan.use_lexical_only else 1
        # Mock cost units: embed≈1, answer≈1 — not USD.
        est_cost_units = embed_calls + 1
        results.append({
            "fixture": name,
            "latencyMsLocal": round(elapsed_ms, 4),
            "plan": plan_to_public_dict(plan),
            "candidatePassageCount": candidates,
            "authorizedPassageCount": authorized,
            "finalContextPassageEstimate": final_context_passages,
            "estimatedPromptTokens": est_prompt_tokens,
            "providerInvocationEstimate": 1,
            "embeddingInvocationEstimate": embed_calls,
            "estimatedExecutionCostUnits": est_cost_units,
            "expectedEvidenceSelection": (
                "bounded_lexical" if plan.use_lexical_only else "hybrid_ranked_candidates"
            ),
            "productionClaim": False,
        })

    return {
        "schemaVersion": "adaptive-retrieval-benchmark-v1",
        "environment": "local_synthetic",
        "thresholds": threshold_snapshot(),
        "note": (
            "Local synthetic benchmark only. Not production scalability proof. "
            "No paid embedding or provider calls were executed."
        ),
        "results": results,
    }
