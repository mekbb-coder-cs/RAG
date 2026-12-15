"""Health and integrity monitor for MU RAG Assistant (API, Ollama, SQLite, audit chain, disk).

Usage:
    python scripts/health_monitor.py --api-url http://127.0.0.1:8000
"""

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import httpx

from app.core.config import settings
from app.core.db import verify_audit_log_chain


def run_checks(api_url: str, ollama_url: str, min_free_gb: float = 2.0) -> dict:
    report: dict = {"status": "ok", "checks": {}}

    # 1. Backend /health
    try:
        r = httpx.get(f"{api_url.rstrip('/')}/health", timeout=5.0)
        report["checks"]["backend_api"] = {"ok": r.status_code == 200, "status_code": r.status_code}
    except Exception as exc:
        report["checks"]["backend_api"] = {"ok": False, "error": str(exc)}

    # 2. Ollama /api/tags
    try:
        r = httpx.get(f"{ollama_url.rstrip('/')}/api/tags", timeout=5.0)
        models = [m.get("name", "") for m in r.json().get("models", [])] if r.status_code == 200 else []
        report["checks"]["ollama"] = {"ok": r.status_code == 200, "models_loaded": len(models)}
    except Exception as exc:
        report["checks"]["ollama"] = {"ok": False, "error": str(exc)}

    # 3. SQLite integrity + audit log HMAC chain
    if settings.sqlite_path.exists():
        try:
            conn = sqlite3.connect(str(settings.sqlite_path))
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()
            conn.close()
            chain = verify_audit_log_chain(settings.sqlite_path)
            report["checks"]["sqlite_integrity"] = {"ok": bool(integrity and integrity[0] == "ok")}
            report["checks"]["audit_chain"] = {"ok": bool(chain["valid"]), **chain}
        except Exception as exc:
            report["checks"]["sqlite_integrity"] = {"ok": False, "error": str(exc)}
    else:
        report["checks"]["sqlite_integrity"] = {"ok": False, "error": "Database file not found"}

    # 4. Disk free space
    target_dir = settings.data_dir if settings.data_dir.exists() else Path(".")
    usage = shutil.disk_usage(target_dir)
    free_gb = round(usage.free / (1024**3), 2)
    report["checks"]["disk_space"] = {"ok": free_gb >= min_free_gb, "free_gb": free_gb}

    if any(not c.get("ok", False) for c in report["checks"].values()):
        report["status"] = "degraded"

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run health and integrity checks.")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--ollama-url", default=settings.llm_base_url)
    parser.add_argument("--min-free-gb", type=float, default=2.0)
    args = parser.parse_args()

    result = run_checks(args.api_url, args.ollama_url, min_free_gb=args.min_free_gb)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
