from pathlib import Path

import docx
import fitz
from qdrant_client import QdrantClient

from app.core.db import db_session, init_db
from app.ingestion.pipeline import (
    COLLECTION_NAME,
    chunk_text,
    count_tokens,
    extract_pages,
    ingest_document,
    ingest_folder,
)
from app.ingestion.run import build_parser


class DummyEmbedder:
    """Fast deterministic 8-dim embedder for offline unit tests."""

    def get_sentence_embedding_dimension(self) -> int:
        return 8

    def encode(self, texts: list[str], normalize_embeddings: bool = True) -> list[list[float]]:
        return [[0.1 * ((i % 7) + 1)] * 8 for i in range(len(texts))]


def _make_sample_pdf(path: Path) -> None:
    doc = fitz.open()
    page1 = doc.new_page()
    page1.insert_text((72, 72), "Mekelle University Senate Legislation. Page one discusses attendance.")
    page2 = doc.new_page()
    page2.insert_text((72, 72), "Page two discusses grading and academic probation rules.")
    doc.save(str(path))
    doc.close()


def _make_sample_docx(path: Path) -> None:
    d = docx.Document()
    d.add_heading("CS101 Course Outline", level=1)
    d.add_paragraph("Week 1 covers Python fundamentals and algorithms.")
    d.save(str(path))


def test_extract_pdf_docx_txt_pages(tmp_path: Path):
    pdf_path = tmp_path / "legislation.pdf"
    docx_path = tmp_path / "syllabus.docx"
    txt_path = tmp_path / "notice.txt"

    _make_sample_pdf(pdf_path)
    _make_sample_docx(docx_path)
    txt_path.write_text("Important notice: Semester registration starts Monday.", encoding="utf-8")

    pdf_pages = extract_pages(pdf_path)
    assert len(pdf_pages) == 2
    assert pdf_pages[0][0] == 1
    assert "attendance" in pdf_pages[0][1]
    assert pdf_pages[1][0] == 2
    assert "grading" in pdf_pages[1][1]

    docx_pages = extract_pages(docx_path)
    assert len(docx_pages) == 1
    assert "Python fundamentals" in docx_pages[0][1]

    txt_pages = extract_pages(txt_path)
    assert len(txt_pages) == 1
    assert "registration" in txt_pages[0][1]


def test_chunk_text_respects_token_bounds_and_overlap():
    # Generate ~1,400 tokens across paragraphs
    para = "Mekelle University policy states that students must attend lectures regularly. " * 12
    long_text = "\n\n".join([para.strip() for _ in range(10)])

    chunks = chunk_text(long_text, min_tokens=500, max_tokens=800, overlap_tokens=100)
    assert len(chunks) >= 2
    for ch in chunks[:-1]:
        toks = count_tokens(ch)
        assert 450 <= toks <= 820


def test_ingest_deduplication_and_metadata(tmp_path: Path):
    db_path = tmp_path / "test.db"
    init_db(db_path)
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    embedder = DummyEmbedder()

    pdf_path = tmp_path / "senate_rules.pdf"
    _make_sample_pdf(pdf_path)

    res1 = ingest_document(
        file_path=pdf_path,
        department="Computer Science",
        access_level="student",
        uploaded_by="registrar1",
        db_path=db_path,
        qdrant_client=client,
        embedder=embedder,
    )
    assert res1["status"] == "indexed"
    assert res1["pages_indexed"] == 2
    assert res1["department"] == "COMPUTER SCIENCE"
    assert "student" in res1["allowed_roles"]
    assert "admin" in res1["allowed_roles"]

    # Verify SQLite metadata
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM documents WHERE id = ?", (res1["doc_id"],)).fetchone()
        assert row["title"] == "senate rules"
        assert row["access_level"] == "student"
        assert row["source_path"] == str(pdf_path.resolve())
        assert row["upload_date"]

    # Verify Qdrant payload metadata
    points, _ = client.scroll(collection_name=COLLECTION_NAME, limit=10, with_payload=True)
    assert len(points) >= 2
    assert points[0].payload["doc_id"] == res1["doc_id"]
    assert points[0].payload["page_number"] in (1, 2)

    # Duplicate ingestion must be skipped
    res2 = ingest_document(
        file_path=pdf_path,
        department="Computer Science",
        access_level="student",
        db_path=db_path,
        qdrant_client=client,
        embedder=embedder,
    )
    assert res2["status"] == "skipped_duplicate"
    assert res2["doc_id"] == res1["doc_id"]


def test_ingest_folder_handles_corrupted_file_gracefully(tmp_path: Path):
    db_path = tmp_path / "batch.db"
    init_db(db_path)
    client = QdrantClient(path=str(tmp_path / "qdrant_batch"))
    embedder = DummyEmbedder()

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "valid.txt").write_text("Valid university handbook text.", encoding="utf-8")
    (docs_dir / "broken.pdf").write_bytes(b"not-a-valid-pdf-header")

    summary = ingest_folder(
        folder=docs_dir,
        department="Computer Science",
        access_level="student",
        db_path=db_path,
        qdrant_client=client,
        embedder=embedder,
    )
    assert len(summary["indexed"]) == 1
    assert len(summary["failed"]) == 1
    assert "broken.pdf" in summary["failed"][0]["file_path"]


def test_cli_parser():
    parser = build_parser()
    args = parser.parse_args(
        ["--folder", "./docs", "--department", "Computer Science", "--access", "student"]
    )
    assert args.folder == Path("./docs")
    assert args.department == "Computer Science"
    assert args.access == "student"
