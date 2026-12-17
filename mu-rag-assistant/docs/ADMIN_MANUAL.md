# Mekelle University Offline AI Document Assistant — Administrator Manual

## 1. Initial Setup & Secrets Configuration

1. Copy `.env.example` to `.env`:
   - Set `ENVIRONMENT=production` and `OFFLINE_MODE=true`.
   - Generate 64-character random secrets for `JWT_SECRET_KEY`, `DATA_ENCRYPTION_KEY`, and `AUDIT_HMAC_KEY` (the server refuses to start in `production` if `JWT_SECRET_KEY` or `DATA_ENCRYPTION_KEY` is missing or shorter than 32 characters).
   - Keep `ENCRYPT_AT_REST=true` and `AUDIT_LOG_QUERY_TEXT=false` (privacy-preserving mode).
2. On first startup, a default admin account is seeded (`admin` / `ChangeMe123!`). **Change this password immediately** via `POST /auth/change-password`.

---

## 2. Role-Based Access Control (RBAC)

Supported roles:
- `student`: Can query documents allowed for `student` in their `department` or `ALL`.
- `instructor`: Can query and upload/delete documents within their own `department` (or `ALL` if assigned `ALL`).
- `department_head`: Can query department documents and manage per-user document permission overrides (`allow`/`deny`).
- `registrar`: Can view audit logs, verify audit chain integrity, and manage permission overrides.
- `admin`: Full access, including user creation (`Admin` tab -> `Create User`) and cross-department document management.

---

## 3. Uploading & Managing Documents

1. Sign in and open the **Documents** tab.
2. Under **Upload Document**, select a `.pdf`, `.docx`, `.txt`, or `.md` file (max `25 MB` by default).
   - Files are automatically scanned for magic-byte mismatches, embedded PDF JavaScript/active actions, DOCX macros/XXE, and executable signatures.
   - Accepted files are encrypted with AES-256-GCM before being written to `./data/uploads/`.
3. Set **Department** (`ALL`, `CS`, `LAW`, etc.), **Access Level**, and **Allowed Roles**, then click **Upload & Queue Indexing**.
4. Monitor the **Status** column (`indexing` -> `completed`). Click **Refresh Status** if needed.
5. To remove a document from SQLite, FTS5, and Qdrant, click **Delete** next to the document.

---

## 4. Audit Logs & Tamper Verification

- Open the **Admin** tab to inspect recent security events (`USER_LOGIN`, `RAG_CHAT_STREAM`, `RAG_QUERY`, `DOCUMENT_UPLOAD_QUEUED`, `DOCUMENT_UPLOAD_REJECTED`, `DOCUMENT_DELETED`, `USER_CREATED`).
- Each row is HMAC-SHA256 hash-chained (`prev_hash` -> `entry_hash`) and protected by SQLite `BEFORE UPDATE` / `BEFORE DELETE` triggers.
- Verify chain integrity at any time via `GET /admin/audit-logs/verify` or:
  ```bash
  python scripts/health_monitor.py --api-url http://127.0.0.1:8000
  ```

---

## 5. Backup, Restore & Monitoring

### Backup (Consistent Online Snapshot)
```bash
python scripts/backup_restore.py backup --data-dir ./data --out-dir ./backups
```
Creates a `.tar.gz` archive containing `mu_rag.db`, `qdrant_db/`, and encrypted `uploads/`, plus a `.sha256` checksum file. **Store backups alongside a secure offline copy of your `.env` keys (`DATA_ENCRYPTION_KEY`, `AUDIT_HMAC_KEY`).**

### Restore
```bash
python scripts/backup_restore.py restore --archive ./backups/mu_rag_backup_YYYYMMDD_HHMMSS.tar.gz --data-dir ./data
```
Verifies the SHA-256 checksum and SQLite `PRAGMA integrity_check` before swapping data directories.

### Systemd Service & Health Timer (Linux)
```bash
sudo cp deploy/mu-rag.service /etc/systemd/system/
sudo cp deploy/mu-rag-healthcheck.service deploy/mu-rag-healthcheck.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mu-rag.service mu-rag-healthcheck.timer
```
