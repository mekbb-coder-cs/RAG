# Mekelle University — Secure Offline AI Document Assistant

Modular Python 3.11 + FastAPI RAG system sized for **8 GB System RAM, ~2.9 GHz CPU, and 4 GB AMD Radeon GPU** (embedded SQLite FTS5 + embedded Qdrant + Ollama / `llama.cpp`, zero external CDN dependencies).

## Architecture Overview

- **Backend (`app/`)**: FastAPI with Argon2id + JWT RBAC (`auth/`), AES-256-GCM at-rest encryption & HMAC-chained audit logs (`core/`), upload malware/active-content scanning + PyMuPDF/DOCX/OCR ingestion (`ingestion/`), hybrid BM25 + Qdrant retrieval (`retrieval/`), citation-verifying LLM client (`llm/`), and RAG metrics (`eval/`).
- **Frontend (`static/`)**: Responsive offline-first PWA (vanilla HTML/CSS/JS, dark/light mode, SSE streaming chat, clickable citation side panel, admin upload & audit UI).
- **Deployment (`deploy/`, `scripts/`)**: Docker Compose (`ollama`, `backend`, `frontend` Nginx), offline `docker save`/`load` bundle script, systemd units, health monitor, and consistent SQLite/Qdrant backup & restore.

---

## Option A: Air-Gapped Docker Deployment (Recommended for Linux Server)

### 1. On an Online Build Machine
```bash
cd mu-rag-assistant
# Download embedding model locally
python -c "from huggingface_hub import snapshot_download; snapshot_download('intfloat/multilingual-e5-small', local_dir='./models/multilingual-e5-small')"

# Build & export Docker images + SHA-256 checksum
bash deploy/offline-docker-bundle.sh export ./offline_bundle
```
*(Also pull/export your Ollama model directory if pre-seeding `ollama_models`, e.g., `qwen2.5:3b`.)*

### 2. On the Offline University Server
```bash
cd /opt/mu-rag-assistant
cp .env.example .env
# Edit .env: set ENVIRONMENT=production, JWT_SECRET_KEY, DATA_ENCRYPTION_KEY, AUDIT_HMAC_KEY (>=32 chars each)

bash deploy/offline-docker-bundle.sh import ./offline_bundle
docker compose up -d
```

Open `http://<server-ip>/` in your browser. Default seeded admin: `admin` / `ChangeMe123!` (change immediately).

---

## Option B: Native Windows / 8 GB RAM Setup (Zero Docker Overhead)

### 1. Prepare Offline Bundle (Online PC)
```powershell
cd mu-rag-assistant
mkdir wheels
pip download -r requirements.txt -d .\wheels --python-version 3.11
python -c "from huggingface_hub import snapshot_download; snapshot_download('intfloat/multilingual-e5-small', local_dir='./models/multilingual-e5-small')"
```
Download `llama-*-bin-win-vulkan-x64.zip` (`llama-server.exe` -> `.\bin\`) and `Qwen2.5-3B-Instruct-Q4_K_M.gguf` (`.\models\`), plus Tesseract OCR (`eng`, `amh`, `tir`).

### 2. Install & Run Offline
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --no-index --find-links=.\wheels -r requirements.txt
Copy-Item .env.example .env
.\scripts\start-offline.ps1
```

---

## Tests, Coverage & RAG Evaluation

```powershell
# Unit, integration, RBAC, and security tests with coverage report
pytest -v --cov=app --cov-report=term-missing --cov-report=html:reports/coverage_html --cov-report=json:reports/coverage.json

# Offline mock evaluation (verifies 50-item dataset & report table generation)
python -m eval.run_evaluation --mode mock --dataset eval/rag_eval_dataset.json

# Live RAG evaluation against indexed docs & local LLM
python -m eval.run_evaluation --mode live --dataset eval/rag_eval_dataset.json

# Generate candidate Q/A pairs from your indexed chunks
python -m eval.generate_candidates --limit 50 --out eval/candidates_generated.json

# Lint and format
ruff check app tests eval scripts
black --check app tests eval scripts
```

---

## Documentation
- [Administrator Manual](docs/ADMIN_MANUAL.md)
- [User Manual](docs/USER_MANUAL.md)
- [Security Architecture & STRIDE Threat Model](SECURITY.md)
- [Project Report Outline](docs/PROJECT_REPORT_OUTLINE.md)
