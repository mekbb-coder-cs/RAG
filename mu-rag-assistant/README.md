# Mekelle University — Secure Offline AI Document Assistant

Modular Python 3.11 + FastAPI RAG skeleton sized specifically for **8 GB System RAM, ~2.9 GHz CPU, and 4 GB AMD Radeon GPU** (embedded SQLite FTS5 + embedded Qdrant + `llama.cpp` Vulkan, zero Docker overhead).

## Folder Structure

```text
mu-rag-assistant/
├── .env.example
├── .pre-commit-config.yaml
├── Makefile
├── pyproject.toml
├── requirements.txt
├── README.md
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── api/
│   │   ├── __init__.py
│   │   └── routes.py
│   ├── auth/
│   │   ├── __init__.py
│   │   └── service.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py
│   │   ├── db.py
│   │   └── logging.py
│   ├── ingestion/
│   │   ├── __init__.py
│   │   └── pipeline.py
│   ├── llm/
│   │   ├── __init__.py
│   │   └── client.py
│   └── retrieval/
│       ├── __init__.py
│       └── hybrid.py
├── static/
│   └── index.html
└── tests/
    └── test_rbac.py
```

---

## Step 1: Prepare the Offline Bundle (Run Once While Online)

Run these commands on an internet-connected PC to bundle all Python wheels, models, and binaries so the target server never needs internet access:

### 1.1 Download Python 3.11 Wheels
```powershell
cd "F:\ai assistance\mu-rag-assistant"
mkdir wheels
pip download -r requirements.txt -d .\wheels --python-version 3.11
```

### 1.2 Download the Embedding Model Locally (~470 MB)
```powershell
python -c "from huggingface_hub import snapshot_download; snapshot_download('intfloat/multilingual-e5-small', local_dir='./models/multilingual-e5-small')"
```

### 1.3 Download the Local LLM & `llama.cpp` (Vulkan for 4 GB AMD GPU)
1. Download **`llama-*-bin-win-vulkan-x64.zip`** from the `llama.cpp` GitHub releases and extract `llama-server.exe` (and its `.dll`s) into `.\bin\`.
2. Download **`Qwen2.5-3B-Instruct-Q4_K_M.gguf`** (~2.0 GB) into `.\models\`.

### 1.4 Download Tesseract OCR Offline Installer
Download the Tesseract Windows installer and include **`eng`**, **`amh`** (Amharic), and **`tir`** (Tigrinya) language packs.

---

## Step 2: Air-Gapped Installation (Zero Internet Required)

Copy the `mu-rag-assistant/` folder (including `wheels/`, `models/`, and `bin/`) to the offline server.

```powershell
cd "F:\ai assistance\mu-rag-assistant"
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install all dependencies strictly from local wheels
pip install --no-index --find-links=.\wheels -r requirements.txt

Copy-Item .env.example .env
# Confirm OFFLINE_MODE=true in .env
```

---

## Step 3: Run the System Offline (8 GB RAM Budget)

### Terminal 1 — Start Local LLM on 4 GB AMD GPU (Vulkan)
```powershell
.\bin\llama-server.exe -m .\models\Qwen2.5-3B-Instruct-Q4_K_M.gguf --port 8080 -ngl 99 -c 4096
```
*(Offloading to the 4 GB AMD GPU keeps ~2.2 GB of weights out of your 8 GB system RAM.)*

### Terminal 2 — Start FastAPI Backend & Web UI
```powershell
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://127.0.0.1:8000` in your browser.
- Default seeded admin: `admin` / `ChangeMe123!` (change immediately).

---

## Step 4: Tests & Code Quality

```powershell
# Run RBAC & citation verification tests
pytest -v

# Lint and format
ruff check app tests
black --check app tests
```
