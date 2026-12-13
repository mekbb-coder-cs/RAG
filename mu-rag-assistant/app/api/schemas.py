from typing import Any

from pydantic import BaseModel, Field, field_validator


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: str
    offline_mode: bool
    environment: str


class UserSummary(BaseModel):
    username: str
    role: str
    department: str


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserSummary


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1)


class RefreshResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=10)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(..., min_length=10, max_length=128)
    role: str = Field(..., min_length=2, max_length=32)
    department: str = Field(default="ALL", min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")


class DocumentOverrideRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    permission: str = Field(..., pattern=r"^(allow|deny)$")


class DocumentItem(BaseModel):
    id: str
    doc_name: str
    title: str
    department: str
    access_level: str
    allowed_roles: list[str]
    total_pages: int
    index_status: str
    upload_date: str


class DocumentListResponse(BaseModel):
    documents: list[DocumentItem]


class UploadAcceptedResponse(BaseModel):
    status: str = "queued"
    doc_name: str
    department: str
    allowed_roles: list[str]
    message: str


class DeleteDocumentResponse(BaseModel):
    status: str = "deleted"
    doc_id: str


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    session_id: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")

    @field_validator("question")
    @classmethod
    def _reject_null_bytes(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("Question contains invalid null bytes.")
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Question cannot be blank.")
        return cleaned
