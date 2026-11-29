"""Adaptive retrieval strategy selector (07I.6).

Chooses bounded lexical vs hybrid retrieval from authorized corpus metrics and
query characteristics — not from product kind, subscription, or org size alone.

Activation stays off (``ADAPTIVE_RETRIEVAL_ENABLED=False``). Authorized fixtures
may pass ``allow_fixture=True``. Does not introduce a parallel RAG engine.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

from backend.services.business_yansi.chunking import product_codes
from backend.services.business_yansi.grounded_answers import commercial_topics
from backend.services.business_yansi.retrieval import fold_turkish
from backend.services.yansi.publication_context import GroundedPublicationContext

# Activation isolation — production behavior unchanged until explicitly flipped.
def __getattr__(name: str):
    if name == "ADAPTIVE_RETRIEVAL_ENABLED":
        from backend.services.business_activation import adaptive_retrieval_enabled

        return adaptive_retrieval_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

# --- Configurable thresholds (env-overridable; documented rationale below) ---
#
# SMALL_PASSAGE_MAX (default 20):
#   Typical small Business sealed bundles fit creator notes + a few knowledge
#   versions. Below this, direct/lexical retrieval is cheaper and preserves
#   exact commercial fact resolution without embedding latency/cost.
#
# LARGE_PASSAGE_MIN (default 60):
#   Multi-document Corporate corpora where loading everything into the prompt
#   is wasteful. Hybrid candidate selection is preferred when an index/embedder
#   is ready.
#
# SMALL_TOKEN_ESTIMATE_MAX (default 6000):
#   Rough character/4 estimate of authorized text. Small enough that the
#   context builder can consider most passages without vector shortlisting.
#
# AVG_CHARS_PER_PASSAGE (default 1200):
#   Used when only document counts are known (no live chunk rows). Aligns with
#   chunking.DEFAULT_TARGET (~1600) minus typical title overhead.
#
# These are starting points for local fixtures — not permanent Business vs
# Corporate product hardcodes.

def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


SMALL_PASSAGE_MAX = _env_int("BILIGN_ADAPTIVE_SMALL_PASSAGE_MAX", 20)
LARGE_PASSAGE_MIN = _env_int("BILIGN_ADAPTIVE_LARGE_PASSAGE_MIN", 60)
SMALL_TOKEN_ESTIMATE_MAX = _env_int("BILIGN_ADAPTIVE_SMALL_TOKEN_ESTIMATE_MAX", 6000)
AVG_CHARS_PER_PASSAGE = _env_int("BILIGN_ADAPTIVE_AVG_CHARS_PER_PASSAGE", 1200)

STRATEGY_DIRECT_LEXICAL = "direct_lexical"
STRATEGY_LEXICAL = "lexical"
STRATEGY_HYBRID = "hybrid"
STRATEGY_HYBRID_BOUNDED = "hybrid_bounded"

KNOWN_STRATEGIES = frozenset({
    STRATEGY_DIRECT_LEXICAL,
    STRATEGY_LEXICAL,
    STRATEGY_HYBRID,
    STRATEGY_HYBRID_BOUNDED,
})


@dataclass(frozen=True, slots=True)
class CorpusEstimate:
    authorized_document_count: int
    authorized_passage_estimate: int
    estimated_chars: int
    estimated_tokens: int
    has_knowledge_versions: bool
    has_creator_or_frozen: bool
    source: str


@dataclass(frozen=True, slots=True)
class AdaptiveRetrievalPlan:
    strategy: str
    use_lexical_only: bool
    retrieval_mode: str
    reason: str
    corpus: CorpusEstimate
    query_commercial: bool
    query_has_product_code: bool
    index_ready: bool
    adaptive_applied: bool
    candidate_limit: int | None
    thresholds: dict[str, int]


def adaptive_retrieval_allowed(*, allow_fixture: bool = False) -> bool:
    from backend.services.business_activation import (
        ActivationConfigurationError,
        adaptive_retrieval_enabled,
    )

    try:
        if adaptive_retrieval_enabled():
            return True
    except ActivationConfigurationError:
        return False
    return bool(allow_fixture)


def threshold_snapshot() -> dict[str, int]:
    return {
        "smallPassageMax": SMALL_PASSAGE_MAX,
        "largePassageMin": LARGE_PASSAGE_MIN,
        "smallTokenEstimateMax": SMALL_TOKEN_ESTIMATE_MAX,
        "avgCharsPerPassage": AVG_CHARS_PER_PASSAGE,
    }


def estimate_chars_to_tokens(chars: int) -> int:
    # Conservative ~4 chars/token estimate for Turkish/English mixed text.
    return max(0, (int(chars) + 3) // 4)


def estimate_authorized_corpus(
    context: GroundedPublicationContext,
    *,
    live_passage_hint: int | None = None,
) -> CorpusEstimate:
    """Estimate authorized corpus size from the sealed publication context.

    Prefers explicit ``live_passage_hint`` (tests / loaders with chunk counts).
    Never treats similarity as authorization — this is sizing only.
    """
    kv_count = len(context.usage_knowledge_version_ids or frozenset())
    creator_chars = 0
    creator_passages = 0
    for item in context.items or ():
        kind = str(item.get("sourceKind") or "")
        if kind == "creator_text":
            text = str(item.get("text") or "")
            creator_chars += len(text)
            creator_passages += max(1, (len(text) + AVG_CHARS_PER_PASSAGE - 1) // AVG_CHARS_PER_PASSAGE)
        elif kind == "knowledge_version":
            # Digest-only seal: estimate one passage unit per version unless hinted.
            pass

    frozen_passages = len(context.frozen_qa_pairs or ())
    frozen_chars = sum(
        len(q) + len(a) for q, a, _idx in (context.frozen_qa_pairs or ())
    )

    if live_passage_hint is not None and live_passage_hint >= 0:
        passage_estimate = int(live_passage_hint) + creator_passages + frozen_passages
        est_chars = (
            int(live_passage_hint) * AVG_CHARS_PER_PASSAGE
            + creator_chars
            + frozen_chars
        )
        source = "live_hint+sealed_text"
    else:
        kv_passages = kv_count  # lower bound: one unit per sealed version
        passage_estimate = kv_passages + creator_passages + frozen_passages
        est_chars = (
            kv_passages * AVG_CHARS_PER_PASSAGE
            + creator_chars
            + frozen_chars
        )
        source = "sealed_manifest_estimate"

    return CorpusEstimate(
        authorized_document_count=kv_count + (1 if creator_passages else 0) + (1 if frozen_passages else 0),
        authorized_passage_estimate=passage_estimate,
        estimated_chars=est_chars,
        estimated_tokens=estimate_chars_to_tokens(est_chars),
        has_knowledge_versions=kv_count > 0,
        has_creator_or_frozen=bool(creator_passages or frozen_passages),
        source=source,
    )


def _query_signals(question: str) -> tuple[bool, bool]:
    commercial = bool(commercial_topics(question or ""))
    codes = bool(product_codes(question or ""))
    folded = fold_turkish(question or "")
    # Broad commercial / commitment cues beyond commercial_topics stems.
    extra = bool(re.search(
        r"\b(fiyat|garanti|stok|teslim|iade|ucret|ücret|alerjen|icerik|içerik)\b",
        folded,
    ))
    return commercial or extra, codes


def select_retrieval_strategy(
    *,
    corpus: CorpusEstimate,
    question: str,
    lexical_only: bool,
    index_ready: bool,
    allow_fixture: bool = False,
) -> AdaptiveRetrievalPlan:
    """Deterministic strategy selection.

    When adaptive mode is inactive, preserves the caller's ``lexical_only`` flag
    (existing production behavior).
    """
    thresholds = threshold_snapshot()
    commercial, has_code = _query_signals(question)

    if not adaptive_retrieval_allowed(allow_fixture=allow_fixture):
        strategy = STRATEGY_LEXICAL if lexical_only else STRATEGY_HYBRID
        return AdaptiveRetrievalPlan(
            strategy=strategy,
            use_lexical_only=bool(lexical_only),
            retrieval_mode="bundle_lexical" if lexical_only else "bundle_hybrid",
            reason="adaptive_inactive_caller_flag",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=index_ready,
            adaptive_applied=False,
            candidate_limit=None,
            thresholds=thresholds,
        )

    # Explicit caller lexical_only still honored (tests / controlled fallback).
    if lexical_only:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_LEXICAL,
            use_lexical_only=True,
            retrieval_mode="bundle_lexical",
            reason="caller_lexical_only",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=index_ready,
            adaptive_applied=True,
            candidate_limit=None,
            thresholds=thresholds,
        )

    passages = corpus.authorized_passage_estimate
    tokens = corpus.estimated_tokens

    # Small corpus → bounded direct/lexical; skip embeddings.
    if passages <= SMALL_PASSAGE_MAX and tokens <= SMALL_TOKEN_ESTIMATE_MAX:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_DIRECT_LEXICAL,
            use_lexical_only=True,
            retrieval_mode="bundle_lexical",
            reason="small_authorized_corpus",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=index_ready,
            adaptive_applied=True,
            candidate_limit=None,
            thresholds=thresholds,
        )

    # Commercial / product-code asks on mid-size corpora: prefer lexical to
    # protect exact numeric/unit resolution when vector index is optional.
    if (commercial or has_code) and passages < LARGE_PASSAGE_MIN:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_LEXICAL,
            use_lexical_only=True,
            retrieval_mode="bundle_lexical",
            reason="commercial_or_product_mid_corpus",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=index_ready,
            adaptive_applied=True,
            candidate_limit=None,
            thresholds=thresholds,
        )

    # Large corpus without ready index → explicit bounded lexical fallback.
    if passages >= LARGE_PASSAGE_MIN and not index_ready:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_LEXICAL,
            use_lexical_only=True,
            retrieval_mode="bundle_lexical",
            reason="large_corpus_index_unavailable_lexical_fallback",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=False,
            adaptive_applied=True,
            candidate_limit=max(SMALL_PASSAGE_MAX * 2, 40),
            thresholds=thresholds,
        )

    # Large corpus with index → hybrid with bounded candidates.
    if passages >= LARGE_PASSAGE_MIN and index_ready:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_HYBRID_BOUNDED,
            use_lexical_only=False,
            retrieval_mode="bundle_hybrid",
            reason="large_authorized_corpus_hybrid",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=True,
            adaptive_applied=True,
            candidate_limit=max(SMALL_PASSAGE_MAX * 2, 40),
            thresholds=thresholds,
        )

    # Medium default: hybrid when index ready, else lexical.
    if index_ready:
        return AdaptiveRetrievalPlan(
            strategy=STRATEGY_HYBRID,
            use_lexical_only=False,
            retrieval_mode="bundle_hybrid",
            reason="medium_corpus_hybrid",
            corpus=corpus,
            query_commercial=commercial,
            query_has_product_code=has_code,
            index_ready=True,
            adaptive_applied=True,
            candidate_limit=None,
            thresholds=thresholds,
        )

    return AdaptiveRetrievalPlan(
        strategy=STRATEGY_LEXICAL,
        use_lexical_only=True,
        retrieval_mode="bundle_lexical",
        reason="medium_corpus_lexical_no_index",
        corpus=corpus,
        query_commercial=commercial,
        query_has_product_code=has_code,
        index_ready=False,
        adaptive_applied=True,
        candidate_limit=None,
        thresholds=thresholds,
    )


def plan_to_public_dict(plan: AdaptiveRetrievalPlan) -> dict[str, Any]:
    """Safe metadata for answer payloads — no private locators."""
    return {
        "strategy": plan.strategy,
        "retrievalMode": plan.retrieval_mode,
        "reason": plan.reason,
        "adaptiveApplied": plan.adaptive_applied,
        "useLexicalOnly": plan.use_lexical_only,
        "indexReady": plan.index_ready,
        "queryCommercial": plan.query_commercial,
        "queryHasProductCode": plan.query_has_product_code,
        "candidateLimit": plan.candidate_limit,
        "corpus": {
            "authorizedDocumentCount": plan.corpus.authorized_document_count,
            "authorizedPassageEstimate": plan.corpus.authorized_passage_estimate,
            "estimatedTokens": plan.corpus.estimated_tokens,
            "estimateSource": plan.corpus.source,
            "hasKnowledgeVersions": plan.corpus.has_knowledge_versions,
            "hasCreatorOrFrozen": plan.corpus.has_creator_or_frozen,
        },
        "thresholds": plan.thresholds,
    }


def indexing_lifecycle_notes() -> dict[str, Any]:
    """Documented reuse of existing indexing — no parallel index store."""
    return {
        "sourceCreation": "BusinessKnowledgeVersion + brand assets",
        "chunkGeneration": "business_yansi.chunking.split_knowledge (queued after save)",
        "embeddingCreation": "injected embedder / existing chunk embedding columns",
        "indexReadiness": "embedder configured + chunk embeddings present",
        "indexFailure": "retrieval_unavailable (not concealed by general AI)",
        "sourceRevocation": "sealed allowlist drops unauthorized versions; digests checked",
        "noDuplicateIdenticalVersions": True,
        "noOverwriteImmutableVersions": True,
        "noSilentNewerVersionSubstitution": True,
        "indexMetadataDoesNotChangePublicationHashes": True,
        "paidEmbeddingCallsInDevelopment": False,
    }
