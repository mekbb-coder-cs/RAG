from pathlib import Path

from qdrant_client import QdrantClient

from app.core.db import db_session, init_db
from app.ingestion.pipeline import delete_document, ingest_document, resume_indexing
from app.retrieval.vector_store import QdrantVectorStore, VectorChunk


class DummyEmbedder:
    dimension = 4

    def get_sentence_embedding_dimension(self) -> int:
        return self.dimension

    def embed_passages(self, texts: list[str], show_progress: bool = False) -> list[list[float]]:
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    def encode(self, texts: list[str], normalize_embeddings: bool = True) -> list[list[float]]:
        return self.embed_passages(texts)


def test_vector_store_crud_and_rbac(tmp_path: Path):
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    store = QdrantVectorStore(client=client, vector_dim=4)

    chunk = VectorChunk(
        chunk_id="11111111-1111-1111-1111-111111111111",
        doc_id="doc-1",
        doc_name="policy.pdf",
        title="Policy",
        page_number=1,
        source_path="/docs/policy.pdf",
        upload_date="2026-12-06T00:00:00Z",
        department="CS",
        access_level="instructor",
        allowed_roles=["instructor", "admin"],
        chunk_index=0,
        content="Original grading rubric.",
    )
    store.upsert_chunks([chunk], [[1.0, 0.0, 0.0, 0.0]])

    # Student cannot see instructor-only chunk
    assert store.search([1.0, 0.0, 0.0, 0.0], user_role="student", user_department="CS") == []

    # Instructor in CS can see it
    hits = store.search([1.0, 0.0, 0.0, 0.0], user_role="instructor", user_department="CS")
    assert len(hits) == 1
    assert hits[0].content == "Original grading rubric."

    # Update chunks for doc-1
    updated = chunk.model_copy(
        update={
            "chunk_id": "22222222-2222-2222-2222-222222222222",
            "content": "Updated grading rubric.",
        }
    )
    store.update_document_chunks("doc-1", [updated], [[1.0, 0.0, 0.0, 0.0]])
    hits_after = store.search([1.0, 0.0, 0.0, 0.0], user_role="instructor", user_department="CS")
    assert len(hits_after) == 1
    assert hits_after[0].content == "Updated grading rubric."

    # Delete by doc_id
    store.delete_by_doc_id("doc-1")
    assert store.search([1.0, 0.0, 0.0, 0.0], user_role="admin", user_department="ALL") == []


def test_resumable_indexing_and_delete_document(tmp_path: Path):
    db_path = tmp_path / "resume.db"
    init_db(db_path)
    client = QdrantClient(path=str(tmp_path / "qdrant_resume"))
    store = QdrantVectorStore(client=client, vector_dim=4)
    embedder = DummyEmbedder()

    doc_file = tmp_path / "handbook.txt"
    doc_file.write_text("Mekelle University Handbook.", encoding="utf-8")

    res = ingest_document(
        file_path=doc_file,
        department="ALL",
        access_level="student",
        db_path=db_path,
        vector_store=store,
        embedder=embedder,
    )
    doc_id = res["doc_id"]

    # Simulate an interrupted indexing run by resetting chunk is_indexed=0 and status='indexing'
    with db_session(db_path) as conn:
        conn.execute("UPDATE chunks SET is_indexed = 0 WHERE doc_id = ?", (doc_id,))
        conn.execute("UPDATE documents SET index_status = 'indexing' WHERE id = ?", (doc_id,))

    resumed_count = resume_indexing(
        doc_id=doc_id,
        db_path=db_path,
        vector_store=store,
        embedder=embedder,
        show_progress=False,
    )
    assert resumed_count == res["chunks_indexed"]

    with db_session(db_path) as conn:
        status_row = conn.execute(
            "SELECT index_status FROM documents WHERE id = ?", (doc_id,)
        ).fetchone()
        assert status_row["index_status"] == "completed"

    # Full delete removes from SQLite, FTS5, and VectorStore
    delete_document(doc_id=doc_id, db_path=db_path, vector_store=store)
    assert store.search([1.0, 0.0, 0.0, 0.0], user_role="admin", user_department="ALL") == []
    with db_session(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM documents WHERE id = ?", (doc_id,)).fetchone()["c"] == 0
        assert conn.execute("SELECT COUNT(*) AS c FROM chunks_fts WHERE doc_id = ?", (doc_id,)).fetchone()["c"] == 0
