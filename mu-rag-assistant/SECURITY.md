# Security Architecture, STRIDE Threat Model & Privacy Guide

**System**: Mekelle University Offline AI Document Assistant (`mu-rag-assistant`)

---

## 1. Trust Boundaries

1. **Client Browser / PWA <-> FastAPI Backend**: Untrusted campus LAN/localhost HTTP traffic; authenticated via short-lived JWT access tokens + rotating refresh tokens.
2. **Uploaded Files <-> Ingestion Pipeline**: Untrusted `.pdf`, `.docx`, `.txt`, `.md` files parsed by PyMuPDF, `python-docx`, and Tesseract OCR.
3. **Document Chunks <-> Local LLM (`llama.cpp` / Ollama)**: Document text is untrusted reference data and may contain indirect prompt-injection payloads.
4. **Application <-> Local Disk (`./data`)**: SQLite DB (`mu_rag.db`), Qdrant (`qdrant_db/`), and uploaded files (`uploads/`).

---

## 2. STRIDE Threat Model

| Category | Threat | Impact | Implemented Controls |
| :--- | :--- | :--- | :--- |
| **Spoofing** | Stolen/forged JWT, brute-force login, or spoofed client IP | Unauthorized access to restricted university documents | Argon2id password hashing; 5-attempt account lockout; HS256 JWT with 15-min access TTL + rotating refresh tokens (`jti` revocation); `request.client.host` used for audit IPs |
| **Tampering** | Altering audit logs to hide queries, or uploading malicious PDF/DOCX/XXE payloads | Loss of forensic integrity; parser exploits / RCE | Append-only `audit_logs` with HMAC-SHA256 hash chaining (`prev_hash` -> `entry_hash`), SQLite `BEFORE UPDATE`/`DELETE` abort triggers, and `/admin/audit-logs/verify`; `scanner.py` magic-byte, size, macro, PDF `/JS`, and XML `<!ENTITY` checks |
| **Repudiation** | User denies querying or deleting a sensitive document | Inability to investigate data leaks | Tamper-evident `audit_logs` recording `username`, `role`, `action`, `ip_address`, `created_at`, and retrieved `doc_id`s |
| **Information Disclosure** | Disk theft exposing plaintext documents/vectors; cross-department leakage; XSS/clickjacking | Exposure of confidential senate/registrar/exam documents | AES-256-GCM at-rest encryption (`crypto.py`) for uploaded files, `chunks.content`, and Qdrant payloads; pre-retrieval RBAC + department filtering in Qdrant & SQLite; security headers (`CSP`, `X-Frame-Options: DENY`, `Cache-Control: no-store`) |
| **Denial of Service** | Giant file uploads, zip bombs, unbounded queries, or request floods | 8 GB RAM exhaustion / service outage | Per-IP sliding-window rate limiter; `MAX_UPLOAD_SIZE_MB` streaming byte cap; DOCX 5x expansion ratio cap; `ChatRequest.question` max 4000 chars; bounded `conversation_memory_turns` |
| **Elevation of Privilege** | Student invoking admin/upload routes, or prompt injection overriding system rules | Unauthorized indexing, user creation, or data exfiltration | `require_roles(...)` FastAPI dependencies; instructor department lock; `<untrusted_document_context>` delimiters + `sanitize_and_verify_citations()` stripping hallucinated citations |

---

## 3. Hardening & Mitigation Checklist

- [x] **Secrets Management**: `Settings.validate_secrets()` blocks production startup if `JWT_SECRET_KEY` or `DATA_ENCRYPTION_KEY` is missing, default, or `< 32` characters.
- [x] **Tamper-Evident Audit Logs**: HMAC-SHA256 hash chain + SQLite append-only triggers + `GET /admin/audit-logs/verify`.
- [x] **At-Rest Encryption**: AES-256-GCM (HKDF-SHA256 derived key) for uploaded files, `chunks.content`, and Qdrant payloads; in-memory decryption during ingestion.
- [x] **Upload Scanning & Input Validation**: Filename sanitization, bounded streaming read (`413` on >25 MB), magic-byte validation, PDF active-content blocking, DOCX macro/XXE/zip-bomb checks, and Pydantic length/regex constraints.
- [x] **Secure HTTP Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, strict `Content-Security-Policy`, `Cache-Control: no-store` on API routes, and `Strict-Transport-Security` over HTTPS.
- [ ] **Operational (Deployment)**: Place FastAPI behind a local TLS reverse proxy (Caddy/Nginx) on campus LAN, restrict OS file permissions on `./data` and `.env` to the service account, and back up `DATA_ENCRYPTION_KEY` + `AUDIT_HMAC_KEY` in an offline vault.

---

## 4. Privacy Considerations for Confidential Documents

1. **Query Data Minimization**: By default (`AUDIT_LOG_QUERY_TEXT=false`), `/chat` and `/ask` audit logs store only `question_sha256`, `question_length`, `retrieved_docs`, `ip_address`, and `created_at` — never raw query text or retrieved chunk content.
2. **FTS5 Plaintext Trade-off**: SQLite FTS5 (`chunks_fts`) requires tokenized text for BM25 keyword search. For highly confidential deployments where zero plaintext may exist in SQLite, set `DISABLE_PLAINTEXT_FTS=true` (relies on encrypted Qdrant semantic search only).
3. **Pre-Retrieval RBAC Isolation**: Role, department, and per-user `document_permissions` (`allow`/`deny`) are enforced *before* chunks reach the LLM prompt, preventing cross-department leakage in generated answers.
4. **Offline / Air-Gapped Execution**: Embeddings (`multilingual-e5-small`) and LLM inference (`llama.cpp` / Ollama) run locally (`OFFLINE_MODE=true`), ensuring confidential documents never leave campus infrastructure.
5. **Right to Erasure**: `DELETE /documents/{doc_id}` removes the document metadata, SQLite chunks/FTS entries, and Qdrant vectors.
6. **PWA Caching**: The service worker (`static/sw.js`) caches only the static UI shell and explicitly bypasses `/auth/*`, `/documents/*`, `/admin/*`, `/chat`, and `/ask`.
