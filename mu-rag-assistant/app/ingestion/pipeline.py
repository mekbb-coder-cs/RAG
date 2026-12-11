import hashlib
import io
import json
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import docx
import fitz  # PyMuPDF
from PIL import Image
from qdrant_client import QdrantClient
from tqdm import tqdm

from app.core.config import settings
from app.core.crypto import decrypt_bytes, decrypt_text, encrypt_text
from app.core.db import db_session
from app.core.logging import get_logger
from app.retrieval.embeddings import LocalEmbedder
from app.retrieval.vector_store import COLLECTION_NAME, QdrantVectorStore, VectorChunk, VectorStore

logger = get_logger(__name__)
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

ROLE_HIERARCHY: dict[str, list[str]] = {
    "student": ["student", "instructor", "department_head", "registrar", "admin"],
    "instructor": ["instructor", "department_head", "registrar", "admin"],
    "department_head": ["department_head", "registrar", "admin"],
    "registrar": ["registrar", "admin"],
    "admin": ["admin"],
}

_embedder: LocalEmbedder | None = None
_vector_store: VectorStore | None = None


def get_embedder() -> LocalEmbedder:
    global _embedder
    if _embedder is None:
        _embedder = LocalEmbedder()
    return _embedder


def get_vector_store(
    qdrant_client: QdrantClient | None = None,
    vector_dim: int | None = None,
) -> VectorStore:
    global _vector_store
    if qdrant_client is not None:
        return QdrantVectorStore(client=qdrant_client, vector_dim=vector_dim or 384)
    if _vector_store is None:
        dim = vector_dim or get_embedder().dimension
        _vector_store = QdrantVectorStore(qdrant_path=settings.qdrant_path, vector_dim=dim)
    return _vector_store


def compute_file_hash(file_path: Path) -> str:
    sha256 = hashlib.sha256()
    with file_path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            sha256.update(block)
    return sha256.hexdigest()


_BIDI_CONTROL_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = _BIDI_CONTROL_RE.sub("", text)
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _ocr_page(page: fitz.Page) -> str:
    try:
        import pytesseract

        pix = page.get_pixmap(dpi=250)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        return pytesseract.image_to_string(img, lang=settings.ocr_languages)
    except Exception as exc:
        logger.warning("OCR fallback failed", extra={"extra_data": {"error": str(exc)}})
        return ""


def _extract_docx_pages(file_path: Path, raw_bytes: bytes | None = None) -> list[tuple[int, str]]:
    data = raw_bytes if raw_bytes is not None else decrypt_bytes(file_path.read_bytes())
    document = docx.Document(io.BytesIO(data))
    pages: list[tuple[int, str]] = []
    current_lines: list[str] = []
    page_num = 1

    for para in document.paragraphs:
        # Detect explicit page breaks inside XML runs
        has_break = any(
            'w:type="page"' in run._element.xml for run in para.runs
        )
        text = para.text.strip()
        if text:
            current_lines.append(text)
        if has_break and current_lines:
            cleaned = normalize_text("\n".join(current_lines))
            if cleaned:
                pages.append((page_num, cleaned))
            page_num += 1
            current_lines = []

    for table in document.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                current_lines.append(row_text)

    if current_lines:
        cleaned = normalize_text("\n".join(current_lines))
        if cleaned:
            pages.append((page_num, cleaned))

    return pages


def extract_pages(file_path: Path) -> list[tuple[int, str]]:
    """Extract normalized text per 1-indexed page from PDF, DOCX, or TXT/MD (decrypting in memory)."""
    suffix = file_path.suffix.lower()
    pages: list[tuple[int, str]] = []
    raw_bytes = decrypt_bytes(file_path.read_bytes())

    if suffix == ".pdf":
        with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
            for idx, page in enumerate(doc, start=1):
                raw_text = page.get_text("text") or ""
                if len(raw_text.strip()) < 30:
                    ocr_text = _ocr_page(page)
                    if len(ocr_text.strip()) > len(raw_text.strip()):
                        raw_text = ocr_text
                cleaned = normalize_text(raw_text)
                if cleaned:
                    pages.append((idx, cleaned))
    elif suffix == ".docx":
        pages = _extract_docx_pages(file_path, raw_bytes=raw_bytes)
    elif suffix in (".txt", ".md"):
        content = normalize_text(raw_bytes.decode("utf-8", errors="replace"))
        if content:
            pages.append((1, content))
    else:
        raise ValueError(f"Unsupported file format '{suffix}'. Supported: {sorted(SUPPORTED_EXTENSIONS)}")

    return pages


def count_tokens(text: str) -> int:
    """Fast token estimator (~1.3x whitespace-delimited words, works for English and Ge'ez)."""
    words = re.findall(r"\S+", text)
    return max(1, int(len(words) * 1.3)) if words else 0


def _split_into_units(text: str, max_tokens: int) -> list[str]:
    """Split text by paragraphs first, then by sentences (English & Ethiopic) if a paragraph is too long."""
    paragraphs = [p.strip() for p in re.split(r"\n{2,}|\n", text) if p.strip()]
    units: list[str] = []

    for para in paragraphs:
        if count_tokens(para) <= max_tokens:
            units.append(para)
            continue

        sentences = [
            s.strip()
            for s in re.split(r"(?<=[.!?።])\s+", para)
            if s.strip()
        ]
        for sent in sentences:
            if count_tokens(sent) <= max_tokens:
                units.append(sent)
            else:
                # Hard fallback split on words for giant unbroken strings
                words = sent.split()
                step = max(1, int(max_tokens / 1.3))
                for i in range(0, len(words), step):
                    units.append(" ".join(words[i : i + step]))
    return units


def chunk_text(
    text: str,
    min_tokens: int = 500,
    max_tokens: int = 800,
    overlap_tokens: int = 100,
) -> list[str]:
    """Chunk text into 500-800 token windows with ~100 token overlap at paragraph/sentence boundaries."""
    if count_tokens(text) <= max_tokens:
        return [text]

    units = _split_into_units(text, max_tokens=max_tokens)
    chunks: list[str] = []
    current_units: list[str] = []
    current_tokens = 0

    for unit in units:
        u_tokens = count_tokens(unit)
        if current_units and (current_tokens + u_tokens > max_tokens) and current_tokens >= min_tokens:
            chunks.append("\n".join(current_units))
            # Build overlap tail from trailing units
            overlap_units: list[str] = []
            ov_tokens = 0
            for prev in reversed(current_units):
                p_tok = count_tokens(prev)
                if ov_tokens + p_tok > overlap_tokens and overlap_units:
                    break
                overlap_units.insert(0, prev)
                ov_tokens += p_tok
            current_units = overlap_units
            current_tokens = ov_tokens

        elif current_units and (current_tokens + u_tokens > max_tokens):
            chunks.append("\n".join(current_units))
            current_units = []
            current_tokens = 0

        current_units.append(unit)
        current_tokens += u_tokens

    if current_units:
        chunks.append("\n".join(current_units))

    return chunks


def resolve_allowed_roles(access_level: str) -> list[str]:
    key = access_level.strip().lower()
    if key not in ROLE_HIERARCHY:
        raise ValueError(f"Invalid access_level '{access_level}'. Must be one of {list(ROLE_HIERARCHY)}.")
    return ROLE_HIERARCHY[key]


def _encode_batch(embedder: Any, texts: list[str]) -> list[list[float]]:
    if hasattr(embedder, "embed_passages"):
        return embedder.embed_passages(texts, show_progress=False)
    passages = [f"passage: {t}" for t in texts]
    vecs = embedder.encode(passages, normalize_embeddings=True)
    return vecs.tolist() if hasattr(vecs, "tolist") else list(vecs)


def resume_indexing(
    doc_id: str,
    db_path: Path | None = None,
    vector_store: VectorStore | None = None,
    qdrant_client: QdrantClient | None = None,
    embedder: Any | None = None,
    batch_size: int = 16,
    show_progress: bool = True,
) -> int:
    """Embed and upsert only unindexed chunks (is_indexed = 0) for resumable indexing."""
    with db_session(db_path) as conn:
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not doc:
            raise ValueError(f"Document '{doc_id}' not found.")
        pending_rows = conn.execute(
            "SELECT * FROM chunks WHERE doc_id = ? AND is_indexed = 0 ORDER BY page_number, chunk_index",
            (doc_id,),
        ).fetchall()

    if not pending_rows:
        with db_session(db_path) as conn:
            conn.execute("UPDATE documents SET index_status = 'completed' WHERE id = ?", (doc_id,))
        return 0

    active_embedder = embedder or get_embedder()
    roles = json.loads(doc["allowed_roles"])
    dim = (
        active_embedder.dimension
        if hasattr(active_embedder, "dimension")
        else active_embedder.get_sentence_embedding_dimension()
    )
    store = vector_store or get_vector_store(qdrant_client=qdrant_client, vector_dim=dim)

    total_indexed = 0
    batches = range(0, len(pending_rows), batch_size)
    if show_progress:
        batches = tqdm(batches, desc=f"Indexing {doc['doc_name']}", unit="batch")

    for start in batches:
        batch = pending_rows[start : start + batch_size]
        texts = [decrypt_text(r["content"]) for r in batch]
        vectors = _encode_batch(active_embedder, texts)
        v_chunks = [
            VectorChunk(
                chunk_id=r["id"],
                doc_id=doc["id"],
                doc_name=doc["doc_name"],
                title=doc["title"],
                page_number=int(r["page_number"]),
                source_path=doc["source_path"],
                upload_date=doc["upload_date"],
                department=doc["department"],
                access_level=doc["access_level"],
                allowed_roles=roles,
                chunk_index=int(r["chunk_index"]),
                content=plain_text,
            )
            for r, plain_text in zip(batch, texts)
        ]
        store.upsert_chunks(v_chunks, vectors)

        with db_session(db_path) as conn:
            conn.executemany(
                "UPDATE chunks SET is_indexed = 1 WHERE id = ?",
                [(r["id"],) for r in batch],
            )
        total_indexed += len(batch)

    with db_session(db_path) as conn:
        conn.execute("UPDATE documents SET index_status = 'completed' WHERE id = ?", (doc_id,))
    return total_indexed


def delete_document(
    doc_id: str,
    db_path: Path | None = None,
    vector_store: VectorStore | None = None,
    qdrant_client: QdrantClient | None = None,
) -> None:
    """Remove a document and all of its chunks from SQLite, FTS5, and the vector store."""
    store = vector_store or get_vector_store(qdrant_client=qdrant_client)
    store.delete_by_doc_id(doc_id)
    with db_session(db_path) as conn:
        conn.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    logger.info("Document deleted", extra={"extra_data": {"doc_id": doc_id}})


def ingest_document(
    file_path: Path,
    doc_name: str | None = None,
    allowed_roles: list[str] | None = None,
    department: str = "ALL",
    uploaded_by: str = "cli",
    access_level: str = "student",
    title: str | None = None,
    db_path: Path | None = None,
    qdrant_client: QdrantClient | None = None,
    vector_store: VectorStore | None = None,
    embedder: Any | None = None,
    batch_size: int = 16,
) -> dict:
    file_path = Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    file_hash = compute_file_hash(file_path)
    with db_session(db_path) as conn:
        existing = conn.execute(
            "SELECT id, doc_name, index_status FROM documents WHERE file_hash = ?", (file_hash,)
        ).fetchone()
    if existing:
        if existing["index_status"] != "completed":
            resumed = resume_indexing(
                existing["id"],
                db_path=db_path,
                vector_store=vector_store,
                qdrant_client=qdrant_client,
                embedder=embedder,
                batch_size=batch_size,
            )
            return {
                "status": "resumed",
                "doc_id": existing["id"],
                "doc_name": existing["doc_name"],
                "chunks_indexed": resumed,
            }
        logger.info(
            "Skipping duplicate document",
            extra={"extra_data": {"file_path": str(file_path), "existing_doc_id": existing["id"]}},
        )
        return {
            "status": "skipped_duplicate",
            "doc_id": existing["id"],
            "doc_name": existing["doc_name"],
            "file_hash": file_hash,
        }

    pages = extract_pages(file_path)
    if not pages:
        raise ValueError("No readable text found in document (even after OCR).")

    resolved_name = doc_name or file_path.name
    resolved_title = title or file_path.stem.replace("_", " ").replace("-", " ").strip()
    roles = allowed_roles or resolve_allowed_roles(access_level)
    dept = department.strip().upper()
    doc_id = str(uuid.uuid4())
    roles_json = json.dumps(roles)
    now = datetime.now(timezone.utc).isoformat()

    chunk_records: list[dict] = []
    for page_num, page_text in pages:
        for c_idx, c_text in enumerate(chunk_text(page_text)):
            chunk_records.append(
                {
                    "id": str(uuid.uuid4()),
                    "doc_id": doc_id,
                    "doc_name": resolved_name,
                    "title": resolved_title,
                    "page_number": page_num,
                    "chunk_index": c_idx,
                    "content": c_text,
                }
            )

    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, doc_name, title, file_path, source_path, file_hash,
                department, access_level, allowed_roles, uploaded_by,
                total_pages, index_status, upload_date, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'indexing', ?, ?)
            """,
            (
                doc_id,
                resolved_name,
                resolved_title,
                str(file_path),
                str(file_path.resolve()),
                file_hash,
                dept,
                access_level,
                roles_json,
                uploaded_by,
                len(pages),
                now,
                now,
            ),
        )
        for c in chunk_records:
            conn.execute(
                """
                INSERT INTO chunks (id, doc_id, doc_name, page_number, chunk_index, content, is_indexed)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    c["id"],
                    c["doc_id"],
                    c["doc_name"],
                    c["page_number"],
                    c["chunk_index"],
                    encrypt_text(c["content"]),
                ),
            )
            if not settings.disable_plaintext_fts:
                conn.execute(
                    """
                    INSERT INTO chunks_fts (content, doc_name, chunk_id, doc_id, page_number)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (c["content"], c["doc_name"], c["id"], c["doc_id"], c["page_number"]),
                )

    resume_indexing(
        doc_id=doc_id,
        db_path=db_path,
        vector_store=vector_store,
        qdrant_client=qdrant_client,
        embedder=embedder,
        batch_size=batch_size,
    )
    logger.info(
        "Document indexed",
        extra={"extra_data": {"doc_name": resolved_name, "chunks": len(chunk_records), "pages": len(pages)}},
    )

    return {
        "status": "indexed",
        "doc_id": doc_id,
        "doc_name": resolved_name,
        "title": resolved_title,
        "file_hash": file_hash,
        "pages_indexed": len(pages),
        "chunks_indexed": len(chunk_records),
        "access_level": access_level,
        "allowed_roles": roles,
        "department": dept,
    }


def ingest_folder(
    folder: Path,
    department: str = "ALL",
    access_level: str = "student",
    uploaded_by: str = "cli",
    db_path: Path | None = None,
    qdrant_client: QdrantClient | None = None,
    embedder: Any | None = None,
) -> dict:
    folder = Path(folder)
    if not folder.is_dir():
        raise NotADirectoryError(f"Folder does not exist: {folder}")

    files = sorted(
        p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    summary = {"indexed": [], "skipped_duplicates": [], "failed": []}

    for file_path in files:
        try:
            res = ingest_document(
                file_path=file_path,
                department=department,
                access_level=access_level,
                uploaded_by=uploaded_by,
                db_path=db_path,
                qdrant_client=qdrant_client,
                embedder=embedder,
            )
            if res["status"] == "skipped_duplicate":
                summary["skipped_duplicates"].append(res)
            else:
                summary["indexed"].append(res)
        except Exception as exc:
            logger.error(
                "Failed to ingest document",
                extra={"extra_data": {"file_path": str(file_path), "error": str(exc)}},
            )
            summary["failed"].append({"file_path": str(file_path), "error": str(exc)})

    return summary
