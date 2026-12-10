import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from qdrant_client import QdrantClient

from app.auth.service import UserContext
from app.core.config import settings
from app.core.db import db_session
from app.ingestion.pipeline import get_embedder, get_vector_store
from app.retrieval.reranker import LocalCrossEncoderReranker, RerankerProtocol
from app.retrieval.vector_store import VectorStore

_reranker: LocalCrossEncoderReranker | None = None


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    doc_name: str
    title: str = ""
    page_number: int
    source_path: str = ""
    upload_date: str = ""
    department: str = ""
    access_level: str = ""
    content: str
    score: float
    rerank_score: float | None = None


def get_reranker() -> LocalCrossEncoderReranker | None:
    global _reranker
    if not settings.reranker_enabled:
        return None
    if _reranker is None:
        _reranker = LocalCrossEncoderReranker()
    return _reranker


def _fts5_safe_query(query: str) -> str:
    """Extract safe alphanumeric + Ethiopic tokens, preventing FTS5 operator injection."""
    tokens = re.findall(r"[\w\u1200-\u137F]+", query, flags=re.UNICODE)
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"' for t in tokens[:12])


def _keyword_search(
    query: str,
    user: UserContext,
    limit: int,
    db_path: Path | None = None,
) -> list[dict]:
    fts_query = _fts5_safe_query(query)
    if not fts_query:
        return []

    params: list[Any] = [fts_query]
    rbac_clauses: list[str] = []

    if user.role != "admin":
        rbac_clauses.append(
            """(
                COALESCE(
                    (SELECT p.permission FROM document_permissions p WHERE p.doc_id = d.id AND p.username = ?),
                    ''
                ) = 'allow'
                OR (
                    COALESCE(
                        (SELECT p.permission FROM document_permissions p WHERE p.doc_id = d.id AND p.username = ?),
                        ''
                    ) != 'deny'
                    AND EXISTS (SELECT 1 FROM json_each(d.allowed_roles) WHERE value = ?)
                    AND (? = 'ALL' OR d.department IN ('ALL', ?))
                )
            )"""
        )
        params.extend([user.username, user.username, user.role, user.department, user.department])
    else:
        rbac_clauses.append(
            "COALESCE((SELECT p.permission FROM document_permissions p WHERE p.doc_id = d.id AND p.username = ?), '') != 'deny'"
        )
        params.append(user.username)

    where_extra = (" AND " + " AND ".join(rbac_clauses)) if rbac_clauses else ""
    params.append(limit)

    sql = f"""
        SELECT f.chunk_id, f.doc_id, f.doc_name, f.page_number, f.content,
               d.title, d.source_path, d.upload_date, d.department, d.access_level,
               bm25(chunks_fts) AS rank
        FROM chunks_fts f
        JOIN documents d ON f.doc_id = d.id
        WHERE chunks_fts MATCH ?{where_extra}
        ORDER BY rank
        LIMIT ?
    """
    with db_session(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()

    return [
        {
            "chunk_id": row["chunk_id"],
            "doc_id": row["doc_id"],
            "doc_name": row["doc_name"],
            "title": row["title"],
            "page_number": int(row["page_number"]),
            "source_path": row["source_path"],
            "upload_date": row["upload_date"],
            "department": row["department"],
            "access_level": row["access_level"],
            "content": row["content"],
        }
        for row in rows
    ]


def _encode_query(embedder: Any, query: str) -> list[float]:
    if hasattr(embedder, "embed_query"):
        return embedder.embed_query(query)
    vec = embedder.encode(f"query: {query}", normalize_embeddings=True)
    return vec.tolist() if hasattr(vec, "tolist") else list(vec)


def hybrid_retrieve(
    query: str,
    user: UserContext,
    top_k: int | None = None,
    db_path: Path | None = None,
    qdrant_client: QdrantClient | None = None,
    vector_store: VectorStore | None = None,
    embedder: Any | None = None,
    reranker: RerankerProtocol | None = None,
) -> list[RetrievedChunk]:
    k = top_k or settings.top_k_retrieval
    candidate_k = max(k, settings.reranker_candidates)

    active_embedder = embedder or get_embedder()
    dim = (
        active_embedder.dimension
        if hasattr(active_embedder, "dimension")
        else active_embedder.get_sentence_embedding_dimension()
    )
    store = vector_store or get_vector_store(qdrant_client=qdrant_client, vector_dim=dim)

    query_vec = _encode_query(active_embedder, query)
    dense_hits = store.search(
        query_vector=query_vec,
        user_role=user.role,
        user_department=user.department,
        top_k=candidate_k,
        min_score=settings.min_similarity_score,
    )

    dense_map: dict[str, dict] = {}
    rrf_scores: dict[str, float] = {}
    rrf_k = 60

    for rank, hit in enumerate(dense_hits, start=1):
        dense_map[hit.chunk_id] = {
            "chunk_id": hit.chunk_id,
            "doc_id": hit.doc_id,
            "doc_name": hit.doc_name,
            "title": hit.title,
            "page_number": hit.page_number,
            "source_path": hit.source_path,
            "upload_date": hit.upload_date,
            "department": hit.department,
            "access_level": hit.access_level,
            "content": hit.content,
        }
        rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank)

    kw_hits = _keyword_search(query, user, limit=candidate_k, db_path=db_path)
    for rank, item in enumerate(kw_hits, start=1):
        cid = item["chunk_id"]
        if cid not in dense_map:
            dense_map[cid] = item
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)

    ranked_ids = sorted(rrf_scores.keys(), key=lambda x: rrf_scores[x], reverse=True)[:candidate_k]
    candidates = [
        RetrievedChunk(
            chunk_id=dense_map[cid]["chunk_id"],
            doc_id=dense_map[cid]["doc_id"],
            doc_name=dense_map[cid]["doc_name"],
            title=dense_map[cid]["title"],
            page_number=dense_map[cid]["page_number"],
            source_path=dense_map[cid]["source_path"],
            upload_date=dense_map[cid]["upload_date"],
            department=dense_map[cid]["department"],
            access_level=dense_map[cid]["access_level"],
            content=dense_map[cid]["content"],
            score=round(rrf_scores[cid], 6),
        )
        for cid in ranked_ids
    ]

    active_reranker = reranker if reranker is not None else get_reranker()
    if active_reranker is not None and candidates:
        scores = active_reranker.score_pairs(query, [c.content for c in candidates])
        for chunk, r_score in zip(candidates, scores):
            chunk.rerank_score = round(r_score, 6)
        candidates.sort(key=lambda c: c.rerank_score or 0.0, reverse=True)

    return candidates[:k]
