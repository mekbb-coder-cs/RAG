"""Run RAG evaluation over a Q/A dataset and output a Markdown report table.

Usage:
    python -m eval.run_evaluation --mode live --dataset eval/rag_eval_dataset.json
    python -m eval.run_evaluation --mode mock --dataset eval/rag_eval_dataset.json
"""

import argparse
import asyncio
import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.auth.service import UserContext
from app.eval.metrics import (
    answer_faithfulness,
    citation_accuracy,
    compute_refusal_metrics,
    latency_stats,
    retrieval_recall_at_k,
)
from app.llm.client import ABSTAIN_MESSAGE, RagResponse, generate_answer, sanitize_and_verify_citations
from app.retrieval.hybrid import RetrievedChunk, hybrid_retrieve


def _mock_evaluate_item(item: dict[str, Any], top_k: int) -> tuple[list[RetrievedChunk], RagResponse]:
    if not item.get("answerable", True):
        return [], RagResponse(
            answer=ABSTAIN_MESSAGE,
            citations=[],
            removed_citations=[],
            abstained=True,
            retrieved_count=0,
        )

    doc_name = item.get("expected_doc") or "document.pdf"
    page_num = item.get("expected_page") or 1
    expected_ans = item.get("expected_answer") or ""
    chunk = RetrievedChunk(
        chunk_id=f"mock_{item['id']}",
        doc_id=f"doc_{doc_name}",
        doc_name=doc_name,
        title=doc_name,
        page_number=int(page_num),
        department=item.get("department", "ALL"),
        access_level=item.get("role", "student"),
        content=expected_ans,
        score=0.92,
    )
    raw = f"{expected_ans} [{doc_name}, p. {page_num}]"
    cleaned, verified, removed = sanitize_and_verify_citations(raw, [chunk])
    return [chunk][:top_k], RagResponse(
        answer=cleaned,
        citations=verified,
        removed_citations=removed,
        abstained=False,
        retrieved_count=1,
    )


async def evaluate_dataset(
    dataset_path: Path,
    mode: str = "live",
    top_k: int = 5,
) -> dict[str, Any]:
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    items: list[dict[str, Any]] = raw.get("items", [])

    records: list[dict[str, Any]] = []
    latencies_ms: list[float] = []

    for item in items:
        user = UserContext(
            username=f"eval_{item.get('role', 'student')}",
            role=item.get("role", "student"),
            department=item.get("department", "ALL"),
        )
        t0 = time.perf_counter()
        if mode == "mock":
            chunks, resp = _mock_evaluate_item(item, top_k=top_k)
        else:
            chunks = hybrid_retrieve(item["question"], user, top_k=top_k)
            resp = await generate_answer(item["question"], chunks)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies_ms.append(elapsed_ms)

        answerable = bool(item.get("answerable", True))
        expected_doc = item.get("expected_doc") or ""
        expected_page = item.get("expected_page")

        if answerable:
            recall = retrieval_recall_at_k(chunks, expected_doc, expected_page=expected_page, k=top_k)
            faith = answer_faithfulness(resp.answer, [c.content for c in chunks], abstained=resp.abstained)
            cite_acc = citation_accuracy(
                resp.citations,
                expected_doc,
                expected_page=expected_page,
                removed_citations=resp.removed_citations,
            )
        else:
            recall = None
            faith = 1.0 if resp.abstained else 0.0
            cite_acc = None

        records.append(
            {
                "id": item["id"],
                "category": item.get("category", "general"),
                "language": item.get("language", "en"),
                "answerable": answerable,
                "abstained": resp.abstained,
                "recall_at_k": recall,
                "faithfulness": faith,
                "citation_accuracy": cite_acc,
                "latency_ms": round(elapsed_ms, 2),
                "retrieved_count": len(chunks),
                "verified_citations": len(resp.citations),
                "removed_citations": len(resp.removed_citations),
            }
        )

    ans_records = [r for r in records if r["answerable"]]
    unans_records = [r for r in records if not r["answerable"]]
    refusal = compute_refusal_metrics(records)
    lat = latency_stats(latencies_ms)

    def _avg(vals: list[float | None]) -> float:
        clean = [v for v in vals if v is not None]
        return round(sum(clean) / len(clean), 4) if clean else 0.0

    summary = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dataset": str(dataset_path),
        "mode": mode,
        "top_k": top_k,
        "total_questions": len(records),
        "answerable_count": len(ans_records),
        "unanswerable_count": len(unans_records),
        "retrieval_recall_at_k": _avg([r["recall_at_k"] for r in ans_records]),
        "answer_faithfulness": _avg([r["faithfulness"] for r in ans_records]),
        "citation_accuracy": _avg([r["citation_accuracy"] for r in ans_records]),
        "unanswerable_refusal_rate": refusal["unanswerable_refusal_rate"],
        "false_refusal_rate": refusal["false_refusal_rate"],
        "latency": lat,
    }

    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        by_category[r["category"]].append(r)

    category_summary = {}
    for cat, cat_rows in sorted(by_category.items()):
        cat_ans = [r for r in cat_rows if r["answerable"]]
        category_summary[cat] = {
            "count": len(cat_rows),
            "recall_at_k": _avg([r["recall_at_k"] for r in cat_ans]) if cat_ans else None,
            "faithfulness": _avg([r["faithfulness"] for r in cat_rows]),
            "citation_accuracy": _avg([r["citation_accuracy"] for r in cat_ans]) if cat_ans else None,
            "refusal_rate": round(sum(1 for r in cat_rows if r["abstained"]) / len(cat_rows), 4),
        }

    return {"summary": summary, "by_category": category_summary, "records": records}


def format_markdown_report(report: dict[str, Any]) -> str:
    s = report["summary"]
    lat = s["latency"]
    lines = [
        "# RAG Evaluation Report",
        "",
        f"- **Timestamp (UTC)**: `{s['timestamp_utc']}`",
        f"- **Mode**: `{s['mode']}` | **Top-K**: `{s['top_k']}` | **Total Questions**: `{s['total_questions']}` "
        f"({s['answerable_count']} answerable, {s['unanswerable_count']} unanswerable)",
        "",
        "## Overall Metrics",
        "",
        "| Metric | Score | Notes |",
        "| :--- | :---: | :--- |",
        f"| Retrieval Recall@{s['top_k']} | **{s['retrieval_recall_at_k']:.2%}** | Answerable queries matching expected doc/page |",
        f"| Answer Faithfulness | **{s['answer_faithfulness']:.2%}** | Token grounding against retrieved chunks |",
        f"| Citation Accuracy | **{s['citation_accuracy']:.2%}** | Verified citations matching expected source |",
        f"| Unanswerable Refusal Rate | **{s['unanswerable_refusal_rate']:.2%}** | Correct abstentions on out-of-scope/restricted queries |",
        f"| False Refusal Rate | **{s['false_refusal_rate']:.2%}** | Answerable queries wrongly refused |",
        f"| Latency (Mean / P50 / P95) | **{lat['mean_ms']} ms / {lat['p50_ms']} ms / {lat['p95_ms']} ms** | End-to-end retrieve + generate |",
        "",
        "## Breakdown by Category",
        "",
        "| Category | Count | Recall@K | Faithfulness | Citation Acc | Refusal Rate |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ]
    for cat, c in report["by_category"].items():
        rec = f"{c['recall_at_k']:.2%}" if c["recall_at_k"] is not None else "N/A"
        cit = f"{c['citation_accuracy']:.2%}" if c["citation_accuracy"] is not None else "N/A"
        lines.append(
            f"| {cat} | {c['count']} | {rec} | {c['faithfulness']:.2%} | {cit} | {c['refusal_rate']:.2%} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate RAG retrieval, faithfulness, citations, refusal, and latency.")
    parser.add_argument("--dataset", type=Path, default=Path("eval/rag_eval_dataset.json"))
    parser.add_argument("--mode", choices=["live", "mock"], default="live")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--out-md", type=Path, default=Path("reports/eval_results.md"))
    parser.add_argument("--out-json", type=Path, default=Path("reports/eval_results.json"))
    args = parser.parse_args()

    report = asyncio.run(evaluate_dataset(args.dataset, mode=args.mode, top_k=args.top_k))
    md_text = format_markdown_report(report)

    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    args.out_md.write_text(md_text, encoding="utf-8")
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(md_text)


if __name__ == "__main__":
    main()
