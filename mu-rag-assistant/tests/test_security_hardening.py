import io
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.core.config import Settings, settings
from app.core.crypto import decrypt_bytes, decrypt_text, encrypt_bytes, encrypt_text
from app.core.db import db_session, init_db, log_audit, verify_audit_log_chain
from app.ingestion.scanner import UploadValidationError, sanitize_filename, scan_upload_bytes
from app.main import app
from app.retrieval.vector_store import QdrantVectorStore, VectorChunk


def test_audit_log_hash_chain_and_append_only(tmp_path: Path):
    db_path = tmp_path / "audit.db"
    init_db(db_path)

    log_audit("alice", "student", "RAG_QUERY", {"question_sha256": "abc"}, db_path=db_path, ip_address="10.0.0.5")
    log_audit("admin", "admin", "USER_CREATED", {"new_user": "bob"}, db_path=db_path, ip_address="10.0.0.1")

    res = verify_audit_log_chain(db_path)
    assert res == {"valid": True, "checked": 2, "broken_at_id": None}

    # SQLite triggers must block UPDATE and DELETE on audit_logs
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with db_session(db_path) as conn:
            conn.execute("UPDATE audit_logs SET details = '{}' WHERE id = 1")

    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with db_session(db_path) as conn:
            conn.execute("DELETE FROM audit_logs WHERE id = 1")


def test_encryption_at_rest_roundtrip_and_qdrant(tmp_path: Path):
    raw = b"Confidential senate minutes page 1"
    enc = encrypt_bytes(raw)
    assert enc != raw
    assert decrypt_bytes(enc) == raw

    enc_txt = encrypt_text("Sensitive student record")
    assert enc_txt.startswith("ENCv1:")
    assert "Sensitive" not in enc_txt
    assert decrypt_text(enc_txt) == "Sensitive student record"

    q_client = QdrantClient(path=str(tmp_path / "qdrant"))
    store = QdrantVectorStore(client=q_client, vector_dim=4)
    chunk = VectorChunk(
        chunk_id="11111111-1111-1111-1111-111111111111",
        doc_id="d1",
        doc_name="secret.pdf",
        title="Secret",
        page_number=1,
        source_path="/secret.pdf",
        upload_date="2026-01-01",
        department="CS",
        access_level="admin",
        allowed_roles=["admin"],
        chunk_index=0,
        content="Top secret policy text",
    )
    store.upsert_chunks([chunk], [[1.0, 0.0, 0.0, 0.0]])

    # Raw payload stored in Qdrant must be encrypted
    points, _ = q_client.scroll(collection_name=store.collection_name, limit=1, with_payload=True)
    assert points[0].payload["content"].startswith("ENCv1:")
    assert "Top secret" not in points[0].payload["content"]

    # Search must transparently decrypt for authorized caller
    hits = store.search([1.0, 0.0, 0.0, 0.0], user_role="admin", user_department="ALL", top_k=1)
    assert len(hits) == 1
    assert hits[0].content == "Top secret policy text"


def test_upload_scanner_rejects_malicious_inputs():
    assert sanitize_filename("../../evil<script>.pdf") == "evil_script.pdf"

    with pytest.raises(UploadValidationError):
        sanitize_filename("payload.exe")

    # PDF with embedded JavaScript
    with pytest.raises(UploadValidationError, match="active content"):
        scan_upload_bytes("bad.pdf", b"%PDF-1.7\n1 0 obj\n<< /JS (app.alert(1)) >>\nendobj")

    # DOCX with XXE entity
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><doc/>')
    with pytest.raises(UploadValidationError, match="DOCTYPE/ENTITY"):
        scan_upload_bytes("bad.docx", buf.getvalue())

    # Executable masquerading as .txt
    with pytest.raises(UploadValidationError, match="executable"):
        scan_upload_bytes("notes.txt", b"MZ\x90\x00\x03\x00")


def test_production_secret_validation():
    prod_bad = Settings(environment="production", jwt_secret_key="dev-secret-change-in-production")
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        prod_bad.validate_secrets()


def test_security_headers_present(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "hdr.db")
    monkeypatch.setattr(settings, "qdrant_path", tmp_path / "qdrant")
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    with TestClient(app) as tc:
        res = tc.get("/health")
        assert res.status_code == 200
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["x-frame-options"] == "DENY"
        assert res.headers["referrer-policy"] == "no-referrer"
        assert "default-src 'self'" in res.headers["content-security-policy"]
