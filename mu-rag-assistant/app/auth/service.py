import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.core.config import settings
from app.core.db import VALID_ROLES, db_session, log_audit

ph = PasswordHasher()
security = HTTPBearer()


class UserContext(BaseModel):
    username: str
    role: str
    department: str


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def validate_password_strength(password: str) -> None:
    if len(password) < settings.min_password_length:
        raise ValueError(f"Password must be at least {settings.min_password_length} characters long.")
    if not any(c.isupper() for c in password) or not any(c.islower() for c in password):
        raise ValueError("Password must contain both uppercase and lowercase characters.")
    if not any(c.isdigit() for c in password):
        raise ValueError("Password must contain at least one digit.")


def create_access_token(user: UserContext) -> str:
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.jwt_access_expire_minutes)
    payload = {
        "sub": user.username,
        "role": user.role,
        "department": user.department,
        "token_type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": expire,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token(user: UserContext, db_path: Path | None = None) -> str:
    now = datetime.now(timezone.utc)
    expire = now + timedelta(minutes=settings.jwt_refresh_expire_minutes)
    jti = str(uuid.uuid4())
    payload = {
        "sub": user.username,
        "role": user.role,
        "department": user.department,
        "token_type": "refresh",
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": expire,
    }
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO refresh_tokens (jti, username, expires_at, revoked, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (jti, user.username, expire.isoformat(), now.isoformat()),
        )
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_token(token: str, expected_type: str = "access") -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token.",
        ) from exc

    if payload.get("token_type") != expected_type:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token type; expected '{expected_type}'.",
        )
    return payload


def decode_access_token(token: str, db_path: Path | None = None) -> UserContext:
    payload = decode_token(token, expected_type="access")
    username = payload["sub"]

    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT is_active, locked_until, password_changed_at FROM users WHERE username = ?",
            (username,),
        ).fetchone()

    if not row or not row["is_active"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account is inactive.")

    if row["locked_until"]:
        locked_dt = datetime.fromisoformat(row["locked_until"])
        if locked_dt > datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail="Account is temporarily locked.")

    pw_changed_ts = int(datetime.fromisoformat(row["password_changed_at"]).timestamp())
    if int(payload.get("iat", 0)) < pw_changed_ts:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalidated by password change. Please log in again.",
        )

    return UserContext(
        username=username,
        role=payload["role"],
        department=payload["department"],
    )


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)],
) -> UserContext:
    return decode_access_token(credentials.credentials)


def require_roles(*allowed_roles: str):
    def _checker(user: Annotated[UserContext, Depends(get_current_user)]) -> UserContext:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role}' is not permitted for this action.",
            )
        return user

    return _checker


def require_department(*allowed_departments: str):
    normalized = {d.upper() for d in allowed_departments}

    def _checker(user: Annotated[UserContext, Depends(get_current_user)]) -> UserContext:
        if user.role == "admin" or user.department == "ALL":
            return user
        if user.department.upper() not in normalized:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Department '{user.department}' is not permitted for this action.",
            )
        return user

    return _checker


def authenticate_user(
    username: str, password: str, db_path: Path | None = None
) -> tuple[UserContext, str, str]:
    now = datetime.now(timezone.utc)
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

        if not row or not row["is_active"]:
            log_audit(username, "anonymous", "LOGIN_FAILED", {"reason": "unknown_or_inactive"}, db_path)
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

        if row["locked_until"]:
            locked_until = datetime.fromisoformat(row["locked_until"])
            if locked_until > now:
                log_audit(username, row["role"], "LOGIN_LOCKED", {"locked_until": row["locked_until"]}, db_path)
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail="Account is temporarily locked due to repeated failed login attempts.",
                )

        if not verify_password(password, row["password_hash"]):
            attempts = int(row["failed_attempts"]) + 1
            lock_until = None
            if attempts >= settings.max_failed_login_attempts:
                lock_until = (now + timedelta(minutes=settings.lockout_minutes)).isoformat()
            conn.execute(
                "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE username = ?",
                (attempts, lock_until, username),
            )
            log_audit(
                username,
                row["role"],
                "LOGIN_FAILED",
                {"failed_attempts": attempts, "locked": lock_until is not None},
                db_path,
            )
            if lock_until:
                raise HTTPException(
                    status_code=status.HTTP_423_LOCKED,
                    detail="Account locked due to too many failed attempts.",
                )
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")

        conn.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE username = ?",
            (username,),
        )
        user = UserContext(username=row["username"], role=row["role"], department=row["department"])

    access = create_access_token(user)
    refresh = create_refresh_token(user, db_path=db_path)
    log_audit(user.username, user.role, "LOGIN_SUCCESS", {"department": user.department}, db_path)
    return user, access, refresh


def rotate_refresh_token(refresh_token: str, db_path: Path | None = None) -> tuple[str, str]:
    payload = decode_token(refresh_token, expected_type="refresh")
    jti = payload["jti"]
    username = payload["sub"]

    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM refresh_tokens WHERE jti = ? AND username = ?", (jti, username)
        ).fetchone()
        if not row or row["revoked"]:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token revoked.")
        if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token expired.")

        user_row = conn.execute(
            "SELECT username, role, department, is_active FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not user_row or not user_row["is_active"]:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account is inactive.")

        conn.execute("UPDATE refresh_tokens SET revoked = 1 WHERE jti = ?", (jti,))

    user = UserContext(
        username=user_row["username"], role=user_row["role"], department=user_row["department"]
    )
    return create_access_token(user), create_refresh_token(user, db_path=db_path)


def revoke_refresh_token(refresh_token: str, db_path: Path | None = None) -> None:
    payload = decode_token(refresh_token, expected_type="refresh")
    with db_session(db_path) as conn:
        conn.execute("UPDATE refresh_tokens SET revoked = 1 WHERE jti = ?", (payload["jti"],))


def change_user_password(
    username: str,
    current_password: str,
    new_password: str,
    db_path: Path | None = None,
) -> None:
    if current_password == new_password:
        raise ValueError("New password must differ from current password.")
    validate_password_strength(new_password)

    now = datetime.now(timezone.utc).isoformat()
    with db_session(db_path) as conn:
        row = conn.execute(
            "SELECT password_hash, role FROM users WHERE username = ?", (username,)
        ).fetchone()
        if not row or not verify_password(current_password, row["password_hash"]):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Current password is incorrect."
            )
        conn.execute(
            "UPDATE users SET password_hash = ?, password_changed_at = ? WHERE username = ?",
            (hash_password(new_password), now, username),
        )
        conn.execute("UPDATE refresh_tokens SET revoked = 1 WHERE username = ?", (username,))

    log_audit(username, row["role"], "PASSWORD_CHANGED", {}, db_path)


def set_document_override(
    doc_id: str, username: str, permission: str, db_path: Path | None = None
) -> None:
    if permission not in ("allow", "deny"):
        raise ValueError("Permission override must be 'allow' or 'deny'.")
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO document_permissions (doc_id, username, permission)
            VALUES (?, ?, ?)
            ON CONFLICT(doc_id, username) DO UPDATE SET permission = excluded.permission
            """,
            (doc_id, username, permission),
        )


def can_access_document(
    user: UserContext,
    doc_id: str,
    allowed_roles: list[str] | str,
    doc_department: str,
    db_path: Path | None = None,
) -> bool:
    with db_session(db_path) as conn:
        override = conn.execute(
            "SELECT permission FROM document_permissions WHERE doc_id = ? AND username = ?",
            (doc_id, user.username),
        ).fetchone()
    if override:
        return override["permission"] == "allow"

    if user.role == "admin":
        return True

    roles = json.loads(allowed_roles) if isinstance(allowed_roles, str) else allowed_roles
    if user.role not in roles:
        return False
    if user.department != "ALL" and doc_department not in ("ALL", user.department):
        return False
    return True


def seed_default_admin(db_path: Path | None = None) -> None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        if row["cnt"] == 0:
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, department, is_active,
                    failed_attempts, password_changed_at, created_at
                )
                VALUES (?, ?, ?, ?, 1, 0, ?, ?)
                """,
                ("admin", hash_password("ChangeMe123!"), "admin", "ALL", now, now),
            )


def create_user(
    username: str,
    password: str,
    role: str,
    department: str = "ALL",
    db_path: Path | None = None,
) -> None:
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of {VALID_ROLES}.")
    validate_password_strength(password)
    now = datetime.now(timezone.utc).isoformat()
    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO users (
                username, password_hash, role, department, is_active,
                failed_attempts, password_changed_at, created_at
            )
            VALUES (?, ?, ?, ?, 1, 0, ?, ?)
            """,
            (username, hash_password(password), role, department.upper(), now, now),
        )
