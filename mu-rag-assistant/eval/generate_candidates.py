"""Generate candidate RAG evaluation Q/A pairs from indexed chunks or local documents.

Usage:
    python -m eval.generate_candidates --limit 50 --out eval/candidates_generated.json
    python -m eval.generate_candidates --docs-dir ./sample_docs --use-llm --limit 50
"""

import argparse
import asyncio
import json
import re
from pathlib import Path

import httpx

from app.core.config import settings
from app.core.crypto import decrypt_text
from app.core.db import db_session
from app.ingestion.pipeline import SUPPORTED_EXTENSIONS, chunk_text, extract_pages


def _load_chunks_from_db(limit: int, db_path: Path | None = None) -> list[dict]:
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT c.doc_id, c.doc_name, c.page_number, c.content, d.department, d.access_level
            FROM chunks c
            JOIN documents d ON c.doc_id = d.id
            ORDER BY d.created_at DESC, c.page_number ASC, c.chunk_index ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    return [
        {
            "doc_name": r["doc_name"],
            "page_number": int(r["page_number"]),
            "department": r["department"],
            "role": r["access_level"] or "student",
            "content": decrypt_text(r["content"]),
        }
        for r in rows
    ]


def _load_chunks_from_dir(docs_dir: Path, limit: int) -> list[dict]:
    items: list[dict] = []
    for path in sorted(docs_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        for page_num, text in extract_pages(path):
            for chunk in chunk_text(text):
                items.append(
                    {
                        "doc_name": path.name,
                        "page_number": page_num,
                        "department": "ALL",
                        "role": "student",
                        "content": chunk,
                    }
                )
                if len(items) >= limit:
                    return items
    return items


def _extractive_candidate(chunk: dict, idx: int) -> dict:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?።])\s+", chunk["content"]) if len(s.strip()) > 25]
    anchor = sentences[0] if sentences else chunk["content"][:180].strip()
    return {
        "id": f"CAND_{idx:03d}",
        "question": f"What does {chunk['doc_name']} (page {chunk['page_number']}) state regarding: {anchor[:80]}?",
        "expected_answer": anchor,
        "expected_doc": chunk["doc_name"],
        "expected_page": chunk["page_number"],
        "answerable": True,
        "language": "en",
        "category": "auto_candidate",
        "role": chunk["role"],
        "department": chunk["department"],
        "needs_human_review": True,
    }


async def _llm_candidate(chunk: dict, idx: int) -> dict:
    prompt = (
        "Generate ONE concise factual question and its short grounded answer from the excerpt below.\n"
        'Return strict JSON: {"question": "...", "expected_answer": "..."}\n\n'
        f"Excerpt ({chunk['doc_name']}, p. {chunk['page_number']}):\n{chunk['content'][:1200]}"
    )
    url = f"{settings.llm_base_url.rstrip('/')}/api/chat"
    payload = {
        "model": settings.llm_model_name,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {"temperature": 0.2},
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            raw = resp.json()["message"]["content"].strip()
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            parsed = json.loads(match.group(0)) if match else {}
            if parsed.get("question") and parsed.get("expected_answer"):
                return {
                    "id": f"CAND_{idx:03d}",
                    "question": parsed["question"].strip(),
                    "expected_answer": parsed["expected_answer"].strip(),
                    "expected_doc": chunk["doc_name"],
                    "expected_page": chunk["page_number"],
                    "answerable": True,
                    "language": "en",
                    "category": "llm_candidate",
                    "role": chunk["role"],
                    "department": chunk["department"],
                    "needs_human_review": True,
                }
    except Exception:
        pass
    return _extractive_candidate(chunk, idx)


async def generate_candidates(
    limit: int = 50,
    docs_dir: Path | None = None,
    use_llm: bool = False,
    out_path: Path = Path("eval/candidates_generated.json"),
) -> dict:
    chunks = _load_chunks_from_dir(docs_dir, limit) if docs_dir else _load_chunks_from_db(limit)
    items: list[dict] = []
    for idx, chunk in enumerate(chunks, start=1):
        if use_llm:
            items.append(await _llm_candidate(chunk, idx))
        else:
            items.append(_extractive_candidate(chunk, idx))

    payload = {
        "dataset_name": "Generated RAG Evaluation Candidates",
        "version": "1.0",
        "total_items": len(items),
        "items": items,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate candidate Q/A pairs for RAG evaluation.")
    parser.add_argument("--limit", type=int, default=50, help="Maximum number of candidate pairs.")
    parser.add_argument("--docs-dir", type=Path, default=None, help="Optional folder of source documents.")
    parser.add_argument("--use-llm", action="store_true", help="Use local Ollama LLM to draft questions.")
    parser.add_argument("--out", type=Path, default=Path("eval/candidates_generated.json"), help="Output JSON path.")
    args = parser.parse_args()

    result = asyncio.run(
        generate_candidates(
            limit=args.limit,
            docs_dir=args.docs_dir,
            use_llm=args.use_llm,
            out_path=args.out,
        )
    )
    print(f"Generated {result['total_items']} candidate items -> {args.out}")


if __name__ == "__main__":
    main()
