import json
import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse

from app.api.schemas import (
    ChangePasswordRequest,
    ChatRequest,
    CreateUserRequest,
    DeleteDocumentResponse,
    DocumentItem,
    DocumentListResponse,
    DocumentOverrideRequest,
    ErrorResponse,
    HealthResponse,
    LoginRequest,
    LoginResponse,
    RefreshRequest,
    RefreshResponse,
    UploadAcceptedResponse,
    UserSummary,
)
from app.auth.service import (
    UserContext,
    authenticate_user,
    can_access_document,
    change_user_password,
    create_user,
    get_current_user,
    require_roles,
    revoke_refresh_token,
    rotate_refresh_token,
    set_document_override,
)
from app.core.config import settings
from app.core.crypto import encrypt_bytes, hash_sensitive_text
from app.core.db import VALID_ROLES, db_session, log_audit, verify_audit_log_chain
from app.core.logging import get_logger
from app.ingestion.pipeline import delete_document, ingest_document
from app.ingestion.scanner import (
    UploadValidationError,
    read_upload_bounded,
    sanitize_filename,
    scan_upload_bytes,
)
from app.llm.client import RagResponse, generate_answer, stream_answer
from app.retrieval.hybrid import hybrid_retrieve

logger = get_logger(__name__)
_DEPT_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"

router = APIRouter(
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    }
)


def _background_ingest(
    file_path: Path,
    doc_name: str,
    allowed_roles: list[str],
    department: str,
    access_level: str,
    uploaded_by: str,
) -> None:
    try:
        result = ingest_document(
            file_path=file_path,
            doc_name=doc_name,
            allowed_roles=allowed_roles,
            department=department,
            access_level=access_level,
            uploaded_by=uploaded_by,
        )
        log_audit(uploaded_by, "system", "DOCUMENT_INDEXED", result)
    except Exception as exc:
        logger.error(
            "Background document ingestion failed",
            extra={"extra_data": {"doc_name": doc_name, "error": str(exc)}},
        )
        log_audit(uploaded_by, "system", "DOCUMENT_INDEX_FAILED", {"doc_name": doc_name, "error": str(exc)})


@router.get("/health", response_model=HealthResponse, tags=["System"])
def health():
    return HealthResponse(
        status="ok",
        offline_mode=settings.offline_mode,
        environment=settings.environment,
    )


@router.post("/auth/login", response_model=LoginResponse, tags=["Authentication"])
def login(body: LoginRequest, request: Request):
    user, access_token, refresh_token = authenticate_user(body.username, body.password)
    log_audit(
        user.username,
        user.role,
        "USER_LOGIN",
        {"department": user.department},
        ip_address=_client_ip(request),
    )
    return LoginResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        user=UserSummary(**user.model_dump()),
    )


@router.post("/auth/refresh", response_model=RefreshResponse, tags=["Authentication"])
def refresh(body: RefreshRequest):
    access_token, new_refresh = rotate_refresh_token(body.refresh_token)
    return RefreshResponse(access_token=access_token, refresh_token=new_refresh)


@router.post("/auth/logout", tags=["Authentication"])
def logout(body: RefreshRequest):
    revoke_refresh_token(body.refresh_token)
    return {"status": "logged_out"}


@router.post("/auth/change-password", tags=["Authentication"])
def change_password(
    body: ChangePasswordRequest,
    current_user: Annotated[UserContext, Depends(get_current_user)],
):
    try:
        change_user_password(current_user.username, body.current_password, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "password_updated"}


@router.post("/admin/users", status_code=status.HTTP_201_CREATED, tags=["Admin"])
def admin_create_user(
    body: CreateUserRequest,
    request: Request,
    current_user: Annotated[UserContext, Depends(require_roles("admin"))],
):
    try:
        create_user(body.username, body.password, body.role, body.department)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Username already exists.") from exc

    log_audit(
        current_user.username,
        current_user.role,
        "USER_CREATED",
        {"new_user": body.username, "role": body.role, "department": body.department},
        ip_address=_client_ip(request),
    )
    return {"status": "created", "username": body.username, "role": body.role}


@router.post(
    "/documents/upload",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=UploadAcceptedResponse,
    tags=["Documents"],
)
def upload_document(
    background_tasks: BackgroundTasks,
    request: Request,
    current_user: Annotated[UserContext, Depends(require_roles("admin", "instructor"))],
    file: UploadFile = File(...),
    allowed_roles: str = Form("student,instructor,department_head,registrar,admin"),
    department: str = Form("ALL"),
    access_level: str = Form("student"),
):
    roles_list = [r.strip() for r in allowed_roles.split(",") if r.strip()]
    invalid = [r for r in roles_list if r not in VALID_ROLES]
    if not roles_list or invalid:
        raise HTTPException(status_code=400, detail=f"Invalid roles: {invalid}")

    if access_level not in VALID_ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid access_level: {access_level}")

    if not _DEPT_RE.match(department.strip()):
        raise HTTPException(status_code=400, detail="Invalid department format.")

    try:
        safe_name = sanitize_filename(file.filename)
        raw_bytes = read_upload_bounded(file)
        scan_upload_bytes(safe_name, raw_bytes)
    except UploadValidationError as exc:
        log_audit(
            current_user.username,
            current_user.role,
            "DOCUMENT_UPLOAD_REJECTED",
            {"filename": file.filename or "unknown", "reason": exc.message},
            ip_address=_client_ip(request),
        )
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    target_dept = department.strip().upper()
    if current_user.role == "instructor" and current_user.department != "ALL":
        target_dept = current_user.department

    settings.ensure_dirs()
    dest_path = settings.upload_dir / safe_name
    dest_path.write_bytes(encrypt_bytes(raw_bytes))

    background_tasks.add_task(
        _background_ingest,
        dest_path,
        safe_name,
        roles_list,
        target_dept,
        access_level,
        current_user.username,
    )
    log_audit(
        current_user.username,
        current_user.role,
        "DOCUMENT_UPLOAD_QUEUED",
        {
            "doc_name": safe_name,
            "department": target_dept,
            "allowed_roles": roles_list,
            "size_bytes": len(raw_bytes),
        },
        ip_address=_client_ip(request),
    )
    return UploadAcceptedResponse(
        doc_name=safe_name,
        department=target_dept,
        allowed_roles=roles_list,
        message="Document accepted, scanned, encrypted, and queued for background ingestion.",
    )


@router.get("/documents", response_model=DocumentListResponse, tags=["Documents"])
def list_accessible_documents(current_user: Annotated[UserContext, Depends(get_current_user)]):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT id, doc_name, title, department, access_level, allowed_roles,
                   total_pages, index_status, upload_date
            FROM documents
            ORDER BY created_at DESC
            """
        ).fetchall()

    docs: list[DocumentItem] = []
    for r in rows:
        roles = json.loads(r["allowed_roles"])
        if not can_access_document(current_user, r["id"], roles, r["department"]):
            continue
        docs.append(
            DocumentItem(
                id=r["id"],
                doc_name=r["doc_name"],
                title=r["title"],
                department=r["department"],
                access_level=r["access_level"],
                allowed_roles=roles,
                total_pages=r["total_pages"],
                index_status=r["index_status"],
                upload_date=r["upload_date"],
            )
        )
    return DocumentListResponse(documents=docs)


@router.delete("/documents/{doc_id}", response_model=DeleteDocumentResponse, tags=["Documents"])
def remove_document(
    doc_id: str,
    current_user: Annotated[UserContext, Depends(require_roles("admin", "instructor"))],
):
    with db_session() as conn:
        row = conn.execute("SELECT id, department FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")

    if (
        current_user.role == "instructor"
        and current_user.department != "ALL"
        and row["department"] != current_user.department
    ):
        raise HTTPException(
            status_code=403, detail="Instructors can only delete documents in their own department."
        )

    delete_document(doc_id)
    log_audit(current_user.username, current_user.role, "DOCUMENT_DELETED", {"doc_id": doc_id})
    return DeleteDocumentResponse(doc_id=doc_id)


@router.post("/documents/{doc_id}/permissions", tags=["Documents"])
def set_doc_permission_override(
    doc_id: str,
    body: DocumentOverrideRequest,
    current_user: Annotated[UserContext, Depends(require_roles("admin", "registrar", "department_head"))],
):
    try:
        set_document_override(doc_id, body.username, body.permission)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_audit(
        current_user.username,
        current_user.role,
        "DOC_PERMISSION_OVERRIDE",
        {"doc_id": doc_id, "target_user": body.username, "permission": body.permission},
    )
    return {"status": "updated", "doc_id": doc_id, "username": body.username, "permission": body.permission}


def _query_audit_payload(question: str, chunks: list, extra: dict | None = None) -> dict:
    payload = {
        "question_sha256": hash_sensitive_text(question),
        "question_length": len(question),
        "retrieved_docs": sorted({f"{c.doc_name}:p{c.page_number}" for c in chunks}),
        "retrieved_doc_ids": sorted({c.doc_id for c in chunks}),
    }
    if settings.audit_log_query_text:
        payload["question"] = question
    if extra:
        payload.update(extra)
    return payload


@router.post("/chat", tags=["Chat"])
async def chat_stream(
    body: ChatRequest,
    request: Request,
    current_user: Annotated[UserContext, Depends(get_current_user)],
):
    """Stream grounded RAG response as Server-Sent Events (SSE) with verified citations."""
    chunks = hybrid_retrieve(body.question, current_user, top_k=body.top_k)
    session_key = f"{current_user.username}:{body.session_id}" if body.session_id else None
    log_audit(
        current_user.username,
        current_user.role,
        "RAG_CHAT_STREAM",
        _query_audit_payload(body.question, chunks),
        ip_address=_client_ip(request),
    )
    return StreamingResponse(
        stream_answer(body.question, chunks, session_key=session_key),
        media_type="text/event-stream",
    )


@router.post("/ask", response_model=RagResponse, tags=["Chat"])
async def ask_question(
    body: ChatRequest,
    request: Request,
    current_user: Annotated[UserContext, Depends(get_current_user)],
):
    chunks = hybrid_retrieve(body.question, current_user, top_k=body.top_k)
    session_key = f"{current_user.username}:{body.session_id}" if body.session_id else None
    response = await generate_answer(body.question, chunks, session_key=session_key)

    log_audit(
        current_user.username,
        current_user.role,
        "RAG_QUERY",
        _query_audit_payload(body.question, chunks, {"abstained": response.abstained}),
        ip_address=_client_ip(request),
    )
    return response


@router.get("/admin/audit-logs", tags=["Admin"])
def get_audit_logs(
    current_user: Annotated[UserContext, Depends(require_roles("admin", "registrar"))],
    limit: int = 50,
):
    bounded_limit = max(1, min(limit, 500))
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT id, username, role, action, ip_address, details, created_at, prev_hash, entry_hash
            FROM audit_logs
            ORDER BY id DESC
            LIMIT ?
            """,
            (bounded_limit,),
        ).fetchall()
    return {"logs": [dict(r) for r in rows]}


@router.get("/admin/audit-logs/verify", tags=["Admin"])
def verify_audit_logs(
    current_user: Annotated[UserContext, Depends(require_roles("admin", "registrar"))],
):
    return verify_audit_log_chain()
