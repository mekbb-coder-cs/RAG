from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchAny,
    MatchValue,
    PointStruct,
    VectorParams,
)

from app.core.config import settings
from app.core.crypto import decrypt_text, encrypt_text

COLLECTION_NAME = "mu_documents"


class VectorChunk(BaseModel):
    chunk_id: str
    doc_id: str
    doc_name: str
    title: str
    page_number: int
    source_path: str
    upload_date: str
    department: str
    access_level: str
    allowed_roles: list[str]
    chunk_index: int
    content: str


class VectorSearchHit(BaseModel):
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


class VectorStore(ABC):
    """Abstract vector store interface so backends (Qdrant, Chroma, FAISS) can be swapped."""

    @abstractmethod
    def upsert_chunks(self, chunks: list[VectorChunk], vectors: list[list[float]]) -> None:
        """Insert or update chunk vectors and metadata."""

    @abstractmethod
    def delete_by_doc_id(self, doc_id: str) -> None:
        """Delete all vectors belonging to a specific document."""

    def update_document_chunks(
        self, doc_id: str, chunks: list[VectorChunk], vectors: list[list[float]]
    ) -> None:
        """Replace all chunks for a document atomically."""
        self.delete_by_doc_id(doc_id)
        if chunks:
            self.upsert_chunks(chunks, vectors)

    @abstractmethod
    def search(
        self,
        query_vector: list[float],
        user_role: str,
        user_department: str,
        top_k: int = 5,
        min_score: float = 0.0,
    ) -> list[VectorSearchHit]:
        """Similarity search with pre-retrieval RBAC metadata filtering."""


class QdrantVectorStore(VectorStore):
    """Embedded Qdrant implementation (local disk, zero server overhead)."""

    def __init__(
        self,
        qdrant_path: Path | None = None,
        vector_dim: int = 384,
        client: QdrantClient | None = None,
        collection_name: str = COLLECTION_NAME,
    ) -> None:
        self.collection_name = collection_name
        if client is not None:
            self.client = client
        else:
            path = qdrant_path or settings.qdrant_path
            path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(path))

        if not self.client.collection_exists(self.collection_name):
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(size=vector_dim, distance=Distance.COSINE),
            )

    def upsert_chunks(self, chunks: list[VectorChunk], vectors: list[list[float]]) -> None:
        if not chunks:
            return
        points = [
            PointStruct(
                id=c.chunk_id,
                vector=vec,
                payload={
                    "doc_id": c.doc_id,
                    "doc_name": c.doc_name,
                    "title": c.title,
                    "page_number": c.page_number,
                    "source_path": c.source_path,
                    "upload_date": c.upload_date,
                    "department": c.department,
                    "access_level": c.access_level,
                    "allowed_roles": c.allowed_roles,
                    "chunk_index": c.chunk_index,
                    "content": encrypt_text(c.content),
                },
            )
            for c, vec in zip(chunks, vectors)
        ]
        self.client.upsert(collection_name=self.collection_name, points=points)

    def delete_by_doc_id(self, doc_id: str) -> None:
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=FilterSelector(
                filter=Filter(must=[FieldCondition(key="doc_id", match=MatchValue(value=doc_id))])
            ),
        )

    def _build_rbac_filter(self, user_role: str, user_department: str) -> Filter | None:
        if user_role == "admin":
            return None
        conditions = [FieldCondition(key="allowed_roles", match=MatchAny(any=[user_role]))]
        if user_department != "ALL":
            conditions.append(
                FieldCondition(key="department", match=MatchAny(any=["ALL", user_department]))
            )
        return Filter(must=conditions)

    def search(
        self,
        query_vector: list[float],
        user_role: str,
        user_department: str,
        top_k: int = 5,
        min_score: float = 0.0,
    ) -> list[VectorSearchHit]:
        q_filter = self._build_rbac_filter(user_role, user_department)
        hits = self.client.query_points(
            collection_name=self.collection_name,
            query=query_vector,
            query_filter=q_filter,
            limit=top_k,
        ).points

        results: list[VectorSearchHit] = []
        for pt in hits:
            if pt.score < min_score:
                continue
            results.append(
                VectorSearchHit(
                    chunk_id=str(pt.id),
                    doc_id=pt.payload["doc_id"],
                    doc_name=pt.payload["doc_name"],
                    title=pt.payload.get("title", ""),
                    page_number=int(pt.payload["page_number"]),
                    source_path=pt.payload.get("source_path", ""),
                    upload_date=pt.payload.get("upload_date", ""),
                    department=pt.payload.get("department", ""),
                    access_level=pt.payload.get("access_level", ""),
                    content=decrypt_text(pt.payload["content"]),
                    score=float(pt.score),
                )
            )
        return results
