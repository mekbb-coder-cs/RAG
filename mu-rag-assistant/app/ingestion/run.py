import argparse
import json
from pathlib import Path

from app.core.config import settings
from app.core.db import init_db
from app.core.logging import setup_logging
from app.ingestion.pipeline import ROLE_HIERARCHY, ingest_folder


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Offline batch document ingestion CLI for Mekelle University RAG Assistant."
    )
    parser.add_argument(
        "--folder",
        type=Path,
        required=True,
        help="Path to folder containing PDF, DOCX, or TXT files.",
    )
    parser.add_argument(
        "--department",
        type=str,
        default="ALL",
        help='Department scope (e.g., "Computer Science", "CS", "ALL").',
    )
    parser.add_argument(
        "--access",
        type=str,
        default="student",
        choices=list(ROLE_HIERARCHY.keys()),
        help="Minimum access level required to view these documents.",
    )
    parser.add_argument(
        "--uploaded-by",
        type=str,
        default="cli",
        help="Username recorded in metadata.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    setup_logging(settings.log_level)
    settings.ensure_dirs()
    init_db()

    parser = build_parser()
    args = parser.parse_args(argv)

    summary = ingest_folder(
        folder=args.folder,
        department=args.department,
        access_level=args.access,
        uploaded_by=args.uploaded_by,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 1 if summary["failed"] and not summary["indexed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
