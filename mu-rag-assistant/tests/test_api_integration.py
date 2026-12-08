import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth.service import create_user, seed_default_admin
from app.core.config import settings
from app.core.db import db_session, init_db
from app.core.rate_limit import rate_limiter
from app.main import app
from app.retrieval.hybrid import RetrievedChunk


@pytest.fixture()
def client(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "sqlite_path", tmp_path / "api_test.db")
    monkeypatch.setattr(settings, "qdrant_path", tmp_path / "qdrant")
    monkeypatch.setattr(settings, "upload_dir", tmp_path / "uploads")
    rate_limiter.reset()

    settings.ensure_dirs()
    init_db()
    seed_default_admin()
    create_user("inst_cs", "InstructorPass123", "instructor", "CS")
    create_user("stu_cs", "StudentPass123", "student", "CS")
    create_user("stu_law", "StudentLaw123", "student", "LAW")

    with TestClient(app) as tc:
        yield tc


def _login(tc: TestClient, username: str, password: str) -> dict:
    resp = tc.post("/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return resp.json()


def test_health_and_openapi_and_cors(client: TestClient):
    res = client.get("/health", headers={"Origin": "http://192.168.1.50:3000"})
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert res.headers.get("access-control-allow-origin") == "http://192.168.1.50:3000"

    # Public external origin must NOT receive CORS allow header
    ext = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert ext.headers.get("access-control-allow-origin") is None

    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    assert "/chat" in openapi.json()["paths"]


def test_auth_login_refresh_and_error_format(client: TestClient):
    tokens = _login(client, "admin", "ChangeMe123!")
    assert "access_token" in tokens
    assert "refresh_token" in tokens

    refreshed = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"]

    bad = client.post("/auth/login", json={"username": "admin", "password": "WrongPassword1"})
    assert bad.status_code == 401
    body = bad.json()
    assert "error" in body
    assert body["error"]["code"] == "HTTP_401"


def test_upload_list_delete_by_roles(client: TestClient, monkeypatch):
    # Prevent background task from loading real SentenceTransformer in unit test
    monkeypatch.setattr("app.api.routes._background_ingest", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.api.routes.delete_document", lambda doc_id: None)

    stu_tok = _login(client, "stu_cs", "StudentPass123")["access_token"]
    inst_tok = _login(client, "inst_cs", "InstructorPass123")["access_token"]
    admin_tok = _login(client, "admin", "ChangeMe123!")["access_token"]

    # Student cannot upload (403)
    res_stu = client.post(
        "/documents/upload",
        headers={"Authorization": f"Bearer {stu_tok}"},
        files={"file": ("notes.txt", b"Lecture 1 notes", "text/plain")},
    )
    assert res_stu.status_code == 403

    # Instructor can upload (202 Accepted)
    res_inst = client.post(
        "/documents/upload",
        headers={"Authorization": f"Bearer {inst_tok}"},
        files={"file": ("cs_notes.txt", b"CS Lecture 1 notes", "text/plain")},
        data={"allowed_roles": "student,instructor", "department": "CS"},
    )
    assert res_inst.status_code == 202
    assert res_inst.json()["status"] == "queued"

    # Seed two documents directly to test GET /documents filtering & DELETE /documents/{id}
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, doc_name, title, file_path, source_path, file_hash,
                department, access_level, allowed_roles, uploaded_by,
                total_pages, index_status, upload_date, created_at
            )
            VALUES
              ('d-cs', 'cs_notes.txt', 'CS Notes', '/cs.txt', '/cs.txt', 'h1', 'CS', 'student', '["student","instructor"]', 'inst_cs', 1, 'completed', '2026-01-01', '2026-01-01'),
              ('d-reg', 'reg_only.txt', 'Reg Only', '/reg.txt', '/reg.txt', 'h2', 'ALL', 'registrar', '["registrar","admin"]', 'admin', 1, 'completed', '2026-01-01', '2026-01-01')
            """
        )

    stu_docs = client.get("/documents", headers={"Authorization": f"Bearer {stu_tok}"}).json()["documents"]
    assert [d["id"] for d in stu_docs] == ["d-cs"]

    law_tok = _login(client, "stu_law", "StudentLaw123")["access_token"]
    law_docs = client.get("/documents", headers={"Authorization": f"Bearer {law_tok}"}).json()["documents"]
    assert law_docs == []

    # Student cannot delete (403)
    del_stu = client.delete("/documents/d-cs", headers={"Authorization": f"Bearer {stu_tok}"})
    assert del_stu.status_code == 403

    # Admin can delete (200)
    del_admin = client.delete("/documents/d-reg", headers={"Authorization": f"Bearer {admin_tok}"})
    assert del_admin.status_code == 200
    assert del_admin.json()["status"] == "deleted"


def test_chat_streaming_with_citations(client: TestClient, monkeypatch):
    stu_tok = _login(client, "stu_cs", "StudentPass123")["access_token"]

    sample_chunk = RetrievedChunk(
        chunk_id="c1",
        doc_id="d-cs",
        doc_name="cs_notes.txt",
        title="CS Notes",
        page_number=2,
        content="Python is used in CS101.",
        score=0.92,
    )
    monkeypatch.setattr("app.api.routes.hybrid_retrieve", lambda *args, **kwargs: [sample_chunk])

    async def fake_stream(*args, **kwargs):
        yield f"data: {json.dumps({'type': 'token', 'content': 'Python is used [CS Notes, p. 2].'})}\n\n"
        yield (
            "data: "
            + json.dumps(
                {
                    "type": "done",
                    "answer": "Python is used [CS Notes, p. 2].",
                    "citations": [{"doc_title": "CS Notes", "page_number": 2}],
                    "removed_citations": [],
                    "abstained": False,
                    "retrieved_count": 1,
                }
            )
            + "\n\n"
        )

    monkeypatch.setattr("app.api.routes.stream_answer", fake_stream)

    with client.stream(
        "POST",
        "/chat",
        headers={"Authorization": f"Bearer {stu_tok}"},
        json={"question": "What language is used in CS101?"},
    ) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
        assert "CS Notes" in body
        assert '"abstained": false' in body


def test_rate_limiter_enforced(client: TestClient, monkeypatch):
    monkeypatch.setattr(rate_limiter, "max_requests", 2)
    rate_limiter.reset()

    assert client.get("/health").status_code == 200
    assert client.get("/health").status_code == 200
    third = client.get("/health")
    assert third.status_code == 429
    assert third.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
