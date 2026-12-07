from pathlib import Path

import pytest
from fastapi import HTTPException

from app.auth.service import (
    UserContext,
    authenticate_user,
    can_access_document,
    change_user_password,
    create_user,
    decode_access_token,
    rotate_refresh_token,
    set_document_override,
)
from app.core.config import settings
from app.core.db import db_session, init_db


def test_account_lockout_after_failed_attempts(tmp_path: Path):
    db_path = tmp_path / "auth.db"
    init_db(db_path)
    create_user("stu1", "StrongPass123", "student", "CS", db_path=db_path)

    for idx in range(settings.max_failed_login_attempts):
        with pytest.raises(HTTPException) as exc:
            authenticate_user("stu1", "WrongPassword1", db_path=db_path)
        expected_code = 423 if idx == settings.max_failed_login_attempts - 1 else 401
        assert exc.value.status_code == expected_code

    # Even with the right password, account remains locked
    with pytest.raises(HTTPException) as locked_exc:
        authenticate_user("stu1", "StrongPass123", db_path=db_path)
    assert locked_exc.value.status_code == 423


def test_refresh_rotation_and_password_change_invalidation(tmp_path: Path):
    db_path = tmp_path / "tokens.db"
    init_db(db_path)
    create_user("inst1", "InitialPass123", "instructor", "CS", db_path=db_path)

    _, access1, refresh1 = authenticate_user("inst1", "InitialPass123", db_path=db_path)
    ctx = decode_access_token(access1, db_path=db_path)
    assert ctx.username == "inst1"
    assert ctx.role == "instructor"

    # Rotate refresh token
    access2, refresh2 = rotate_refresh_token(refresh1, db_path=db_path)
    assert access2
    assert refresh2 != refresh1

    # Reusing old refresh token must fail
    with pytest.raises(HTTPException) as reuse_exc:
        rotate_refresh_token(refresh1, db_path=db_path)
    assert reuse_exc.value.status_code == 401

    # Change password -> revokes refresh2 and invalidates access2 if issued before password_changed_at
    change_user_password("inst1", "InitialPass123", "NewStrongPass99", db_path=db_path)
    with pytest.raises(HTTPException) as rev_exc:
        rotate_refresh_token(refresh2, db_path=db_path)
    assert rev_exc.value.status_code == 401


def test_per_document_allow_and_deny_overrides(tmp_path: Path):
    db_path = tmp_path / "overrides.db"
    init_db(db_path)
    create_user("stu_cs", "StudentPass123", "student", "CS", db_path=db_path)

    with db_session(db_path) as conn:
        conn.execute(
            """
            INSERT INTO documents (
                id, doc_name, title, file_path, source_path, file_hash,
                department, access_level, allowed_roles, uploaded_by,
                total_pages, index_status, upload_date, created_at
            )
            VALUES ('doc-reg', 'reg.pdf', 'Reg', '/reg.pdf', '/reg.pdf', 'hash1',
                    'ALL', 'registrar', '["registrar","admin"]', 'admin', 1, 'completed', '2026-01-01', '2026-01-01')
            """
        )
        conn.execute(
            """
            INSERT INTO documents (
                id, doc_name, title, file_path, source_path, file_hash,
                department, access_level, allowed_roles, uploaded_by,
                total_pages, index_status, upload_date, created_at
            )
            VALUES ('doc-cs', 'cs.pdf', 'CS', '/cs.pdf', '/cs.pdf', 'hash2',
                    'CS', 'student', '["student","instructor"]', 'admin', 1, 'completed', '2026-01-01', '2026-01-01')
            """
        )

    user = UserContext(username="stu_cs", role="student", department="CS")

    # By default: denied reg.pdf, allowed cs.pdf
    assert not can_access_document(user, "doc-reg", ["registrar", "admin"], "ALL", db_path=db_path)
    assert can_access_document(user, "doc-cs", ["student", "instructor"], "CS", db_path=db_path)

    # Explicit allow override grants access to reg.pdf
    set_document_override("doc-reg", "stu_cs", "allow", db_path=db_path)
    assert can_access_document(user, "doc-reg", ["registrar", "admin"], "ALL", db_path=db_path)

    # Explicit deny override revokes access to cs.pdf
    set_document_override("doc-cs", "stu_cs", "deny", db_path=db_path)
    assert not can_access_document(user, "doc-cs", ["student", "instructor"], "CS", db_path=db_path)
