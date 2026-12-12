import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import settings
from app.core.crypto import compute_audit_hmac

VALID_ROLES = ("student", "instructor", "department_head", "registrar", "admin")


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or settings.sqlite_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    with db_session(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('student','instructor','department_head','registrar','admin')),
                department TEXT NOT NULL DEFAULT 'ALL',
                is_active INTEGER NOT NULL DEFAULT 1,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until TEXT,
                password_changed_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS refresh_tokens (
                jti TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS document_permissions (
                doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                username TEXT NOT NULL,
                permission TEXT NOT NULL CHECK(permission IN ('allow', 'deny')),
                PRIMARY KEY (doc_id, username)
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                doc_name TEXT NOT NULL,
                title TEXT NOT NULL,
                file_path TEXT NOT NULL,
                source_path TEXT NOT NULL,
                file_hash TEXT UNIQUE NOT NULL,
                department TEXT NOT NULL DEFAULT 'ALL',
                access_level TEXT NOT NULL DEFAULT 'student',
                allowed_roles TEXT NOT NULL,
                uploaded_by TEXT NOT NULL,
                total_pages INTEGER NOT NULL DEFAULT 0,
                index_status TEXT NOT NULL DEFAULT 'completed',
                upload_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                doc_name TEXT NOT NULL,
                page_number INTEGER NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                is_indexed INTEGER NOT NULL DEFAULT 0
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                content,
                doc_name,
                chunk_id UNINDEXED,
                doc_id UNINDEXED,
                page_number UNINDEXED,
                tokenize='unicode61'
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                role TEXT NOT NULL,
                action TEXT NOT NULL,
                ip_address TEXT NOT NULL DEFAULT 'unknown',
                details TEXT NOT NULL,
                created_at TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );

            CREATE TRIGGER IF NOT EXISTS audit_logs_no_update
            BEFORE UPDATE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only');
            END;

            CREATE TRIGGER IF NOT EXISTS audit_logs_no_delete
            BEFORE DELETE ON audit_logs
            BEGIN
                SELECT RAISE(ABORT, 'audit_logs is append-only');
            END;
            """
        )


def _audit_canonical_string(
    username: str,
    role: str,
    action: str,
    ip_address: str,
    payload: str,
    created_at: str,
    prev_hash: str,
) -> str:
    return f"{username}|{role}|{action}|{ip_address}|{payload}|{created_at}|{prev_hash}"


def log_audit(
    username: str,
    role: str,
    action: str,
    details: dict | str,
    db_path: Path | None = None,
    ip_address: str = "unknown",
) -> None:
    payload = details if isinstance(details, str) else json.dumps(details, ensure_ascii=False, sort_keys=True)
    now = datetime.now(timezone.utc).isoformat()
    safe_ip = (ip_address or "unknown")[:64]
    with db_session(db_path) as conn:
        last = conn.execute("SELECT entry_hash FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = last["entry_hash"] if last else "GENESIS"
        canonical = _audit_canonical_string(username, role, action, safe_ip, payload, now, prev_hash)
        entry_hash = compute_audit_hmac(canonical)
        conn.execute(
            """
            INSERT INTO audit_logs (username, role, action, ip_address, details, created_at, prev_hash, entry_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (username, role, action, safe_ip, payload, now, prev_hash, entry_hash),
        )


def verify_audit_log_chain(db_path: Path | None = None) -> dict:
    """Verify the entire audit_logs HMAC hash chain for tamper detection."""
    with db_session(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, username, role, action, ip_address, details, created_at, prev_hash, entry_hash
            FROM audit_logs
            ORDER BY id ASC
            """
        ).fetchall()

    expected_prev = "GENESIS"
    for row in rows:
        if row["prev_hash"] != expected_prev:
            return {"valid": False, "checked": row["id"], "broken_at_id": row["id"]}
        canonical = _audit_canonical_string(
            row["username"],
            row["role"],
            row["action"],
            row["ip_address"],
            row["details"],
            row["created_at"],
            row["prev_hash"],
        )
        if compute_audit_hmac(canonical) != row["entry_hash"]:
            return {"valid": False, "checked": row["id"], "broken_at_id": row["id"]}
        expected_prev = row["entry_hash"]

    return {"valid": True, "checked": len(rows), "broken_at_id": None}
