"""Consistent backup and restore for MU RAG Assistant (SQLite + Qdrant + encrypted uploads).

Usage:
    python scripts/backup_restore.py backup --data-dir ./data --out-dir ./backups
    python scripts/backup_restore.py restore --archive ./backups/mu_rag_backup_20261215_120000.tar.gz --data-dir ./data
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def create_backup(data_dir: Path, out_dir: Path) -> Path:
    data_dir = data_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    archive_path = out_dir / f"mu_rag_backup_{ts}.tar.gz"

    sqlite_src = data_dir / "mu_rag.db"
    qdrant_src = data_dir / "qdrant_db"
    uploads_src = data_dir / "uploads"

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "bundle"
        stage.mkdir(parents=True, exist_ok=True)

        manifest: dict = {"created_at_utc": ts, "components": []}

        # Online consistent SQLite backup (safe under WAL mode)
        if sqlite_src.exists():
            sqlite_dst = stage / "mu_rag.db"
            src_conn = sqlite3.connect(str(sqlite_src))
            dst_conn = sqlite3.connect(str(sqlite_dst))
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            manifest["components"].append("mu_rag.db")

        if qdrant_src.exists():
            shutil.copytree(qdrant_src, stage / "qdrant_db")
            manifest["components"].append("qdrant_db")

        if uploads_src.exists():
            shutil.copytree(uploads_src, stage / "uploads")
            manifest["components"].append("uploads")

        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(stage, arcname=".")

    digest = _sha256_file(archive_path)
    sha_file = archive_path.with_suffix(archive_path.suffix + ".sha256")
    sha_file.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")
    return archive_path


def restore_backup(archive_path: Path, data_dir: Path, skip_checksum: bool = False) -> None:
    archive_path = archive_path.resolve()
    data_dir = data_dir.resolve()
    if not archive_path.exists():
        raise FileNotFoundError(f"Backup archive not found: {archive_path}")

    sha_file = archive_path.with_suffix(archive_path.suffix + ".sha256")
    if not skip_checksum and sha_file.exists():
        expected = sha_file.read_text(encoding="utf-8").split()[0].strip()
        actual = _sha256_file(archive_path)
        if actual != expected:
            raise ValueError(f"Checksum mismatch! Expected {expected}, got {actual}")

    with tempfile.TemporaryDirectory() as tmp:
        extract_dir = Path(tmp) / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive_path, "r:gz") as tar:
            tar.extractall(extract_dir, filter="data")

        db_extracted = extract_dir / "mu_rag.db"
        if db_extracted.exists():
            conn = sqlite3.connect(str(db_extracted))
            try:
                check = conn.execute("PRAGMA integrity_check;").fetchone()
                if not check or check[0] != "ok":
                    raise RuntimeError(f"SQLite integrity_check failed: {check}")
            finally:
                conn.close()

        data_dir.mkdir(parents=True, exist_ok=True)
        for name in ("mu_rag.db", "qdrant_db", "uploads"):
            src = extract_dir / name
            dst = data_dir / name
            if not src.exists():
                continue
            if dst.exists():
                backup_old = data_dir / f"{name}.pre_restore"
                if backup_old.exists():
                    if backup_old.is_dir():
                        shutil.rmtree(backup_old)
                    else:
                        backup_old.unlink()
                shutil.move(str(dst), str(backup_old))
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backup and restore MU RAG data.")
    sub = parser.add_subparsers(dest="command", required=True)

    b_cmd = sub.add_parser("backup", help="Create a verified backup archive.")
    b_cmd.add_argument("--data-dir", type=Path, default=Path("./data"))
    b_cmd.add_argument("--out-dir", type=Path, default=Path("./backups"))

    r_cmd = sub.add_parser("restore", help="Restore from a backup archive.")
    r_cmd.add_argument("--archive", type=Path, required=True)
    r_cmd.add_argument("--data-dir", type=Path, default=Path("./data"))
    r_cmd.add_argument("--skip-checksum", action="store_true")

    args = parser.parse_args()
    if args.command == "backup":
        out = create_backup(args.data_dir, args.out_dir)
        print(f"Backup created: {out}")
    elif args.command == "restore":
        restore_backup(args.archive, args.data_dir, skip_checksum=args.skip_checksum)
        print(f"Restore completed into: {args.data_dir}")


if __name__ == "__main__":
    main()
