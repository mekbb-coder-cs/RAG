import asyncio
import json
from pathlib import Path

from app.eval.metrics import (
    answer_faithfulness,
    citation_accuracy,
    compute_refusal_metrics,
    latency_stats,
    retrieval_recall_at_k,
)
from app.llm.client import Citation
from app.retrieval.hybrid import RetrievedChunk
from eval.run_evaluation import evaluate_dataset, format_markdown_report


def test_retrieval_recall_at_k():
    chunks = [
        RetrievedChunk(
            chunk_id="c1",
            doc_id="d1",
            doc_name="senate_legislation.pdf",
            title="Senate Legislation",
            page_number=14,
            content="Attendance must be 80%.",
            score=0.9,
        ),
        RetrievedChunk(
            chunk_id="c2",
            doc_id="d2",
            doc_name="library_regulations.pdf",
            title="Library Regulations",
            page_number=2,
            content="Borrow up to 4 books.",
            score=0.7,
        ),
    ]
    assert retrieval_recall_at_k(chunks, "senate_legislation.pdf", expected_page=14, k=5) == 1.0
    assert retrieval_recall_at_k(chunks, "senate_legislation.pdf", expected_page=99, k=5) == 0.0
    assert retrieval_recall_at_k(chunks, "library_regulations.pdf", k=1) == 0.0
    assert retrieval_recall_at_k(chunks, "library_regulations.pdf", k=2) == 1.0


def test_answer_faithfulness_and_citation_accuracy():
    contexts = ["Students must maintain at least 80% class attendance to sit for final exams."]
    assert answer_faithfulness("Students must maintain 80% class attendance [Senate, p. 14].", contexts) == 1.0
    assert answer_faithfulness("Completely unrelated fabricated claim.", contexts) == 0.0
    assert answer_faithfulness("I could not find this", [], abstained=True) == 1.0

    cit = Citation(doc_title="Senate Legislation", doc_name="senate_legislation.pdf", page_number=14)
    assert citation_accuracy([cit], "senate_legislation.pdf", expected_page=14) == 1.0
    assert citation_accuracy([cit], "senate_legislation.pdf", expected_page=14, removed_citations=["[Fake, p. 1]"]) == 0.5
    assert citation_accuracy([cit], "other_doc.pdf") == 0.0


def test_refusal_metrics_and_latency_stats():
    records = [
        {"answerable": True, "abstained": False},
        {"answerable": True, "abstained": True},
        {"answerable": False, "abstained": True},
        {"answerable": False, "abstained": True},
    ]
    ref = compute_refusal_metrics(records)
    assert ref["unanswerable_refusal_rate"] == 1.0
    assert ref["false_refusal_rate"] == 0.5

    lat = latency_stats([10.0, 20.0, 30.0, 40.0, 100.0])
    assert lat["min_ms"] == 10.0
    assert lat["p50_ms"] == 30.0
    assert lat["p95_ms"] == 100.0
    assert lat["max_ms"] == 100.0


def test_mock_evaluation_pipeline_on_50_item_dataset():
    dataset_path = Path("eval/rag_eval_dataset.json")
    data = json.loads(dataset_path.read_text(encoding="utf-8"))
    assert len(data["items"]) == 50

    report = asyncio.run(evaluate_dataset(dataset_path, mode="mock", top_k=5))
    summary = report["summary"]
    assert summary["total_questions"] == 50
    assert summary["answerable_count"] == 40
    assert summary["unanswerable_count"] == 10
    assert summary["retrieval_recall_at_k"] == 1.0
    assert summary["unanswerable_refusal_rate"] == 1.0

    md = format_markdown_report(report)
    assert "| Retrieval Recall@5 |" in md
    assert "| Unanswerable Refusal Rate |" in md
