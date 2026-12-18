import math
import re
from collections.abc import Sequence
from typing import Any

_CITATION_TAG_RE = re.compile(r"\[[^\[\],]+?,\s*p\.\s*\d+\]")
_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)


def _content_tokens(text: str) -> list[str]:
    stripped = _CITATION_TAG_RE.sub(" ", text or "")
    tokens = [t.lower() for t in _TOKEN_RE.findall(stripped)]
    return [t for t in tokens if len(t) > 1 and t not in _STOPWORDS]


def _doc_matches(expected_doc: str, doc_name: str, doc_title: str = "") -> bool:
    exp = (expected_doc or "").strip().lower()
    if not exp:
        return False
    name = (doc_name or "").strip().lower()
    title = (doc_title or "").strip().lower()
    return exp == name or exp == title or exp in name or exp in title


def retrieval_recall_at_k(
    retrieved_chunks: Sequence[Any],
    expected_doc: str,
    expected_page: int | None = None,
    k: int = 5,
) -> float:
    """Return 1.0 if expected_doc (and optional expected_page) appears in top-k retrieved chunks."""
    if not expected_doc:
        return 0.0
    for chunk in list(retrieved_chunks)[:k]:
        doc_name = getattr(chunk, "doc_name", None) or (chunk.get("doc_name", "") if isinstance(chunk, dict) else "")
        doc_title = getattr(chunk, "title", None) or (chunk.get("title", "") if isinstance(chunk, dict) else "")
        page_num = getattr(chunk, "page_number", None) if not isinstance(chunk, dict) else chunk.get("page_number")
        if _doc_matches(expected_doc, doc_name, doc_title):
            if expected_page is None or page_num == expected_page:
                return 1.0
    return 0.0


def answer_faithfulness(
    answer: str,
    contexts: Sequence[str],
    abstained: bool = False,
) -> float:
    """Estimate lexical grounding of the answer in retrieved contexts (0.0 to 1.0)."""
    if abstained:
        return 1.0
    if not contexts:
        return 0.0

    answer_tokens = _content_tokens(answer)
    if not answer_tokens:
        return 0.0

    context_vocab = set(_content_tokens("\n".join(contexts)))
    if not context_vocab:
        return 0.0

    grounded = sum(1 for tok in answer_tokens if tok in context_vocab)
    return round(grounded / len(answer_tokens), 4)


def citation_accuracy(
    citations: Sequence[Any],
    expected_doc: str,
    expected_page: int | None = None,
    removed_citations: Sequence[str] | None = None,
) -> float:
    """Score citation correctness against expected source and penalize removed/hallucinated citations."""
    verified = list(citations or [])
    removed = list(removed_citations or [])
    if not verified:
        return 0.0

    source_hit = False
    for cit in verified:
        doc_title = getattr(cit, "doc_title", None) or (cit.get("doc_title", "") if isinstance(cit, dict) else "")
        doc_name = getattr(cit, "doc_name", None) or (cit.get("doc_name", "") if isinstance(cit, dict) else "")
        page_num = getattr(cit, "page_number", None) if not isinstance(cit, dict) else cit.get("page_number")
        if _doc_matches(expected_doc, doc_name, doc_title):
            if expected_page is None or page_num == expected_page:
                source_hit = True
                break

    if not source_hit:
        return 0.0

    precision_factor = len(verified) / (len(verified) + len(removed))
    return round(precision_factor, 4)


def compute_refusal_metrics(records: Sequence[dict[str, Any]]) -> dict[str, float]:
    """Compute true-refusal rate on unanswerable items and false-refusal rate on answerable items."""
    unanswerable = [r for r in records if not r.get("answerable", True)]
    answerable = [r for r in records if r.get("answerable", True)]

    refusal_rate = (
        sum(1 for r in unanswerable if r.get("abstained")) / len(unanswerable)
        if unanswerable
        else 0.0
    )
    false_refusal_rate = (
        sum(1 for r in answerable if r.get("abstained")) / len(answerable)
        if answerable
        else 0.0
    )
    return {
        "unanswerable_refusal_rate": round(refusal_rate, 4),
        "false_refusal_rate": round(false_refusal_rate, 4),
    }


def latency_stats(latencies_ms: Sequence[float]) -> dict[str, float]:
    """Compute mean, p50, p95, min, and max latency in milliseconds."""
    values = sorted(float(x) for x in latencies_ms)
    if not values:
        return {"mean_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "min_ms": 0.0, "max_ms": 0.0}

    def _percentile(p: float) -> float:
        idx = max(0, min(len(values) - 1, math.ceil(p * len(values)) - 1))
        return round(values[idx], 2)

    return {
        "mean_ms": round(sum(values) / len(values), 2),
        "p50_ms": _percentile(0.50),
        "p95_ms": _percentile(0.95),
        "min_ms": round(values[0], 2),
        "max_ms": round(values[-1], 2),
    }
