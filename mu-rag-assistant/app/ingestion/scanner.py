import io
import re
import zipfile
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_DANGEROUS_PDF_TOKENS = (
    b"/JavaScript",
    b"/JS",
    b"/Launch",
    b"/OpenAction",
    b"/AA",
    b"/SubmitForm",
    b"/ImportData",
    b"/RichMedia",
    b"/EmbeddedFiles",
)
_XXE_PATTERN = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class UploadValidationError(Exception):
    """Raised when an uploaded file fails validation or malware/active-content checks."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def sanitize_filename(raw_name: str | None) -> str:
    """Strip directory traversal, control chars, and normalize filename safely."""
    base = Path((raw_name or "document.pdf").replace("\x00", "")).name
    stem = _SAFE_FILENAME_RE.sub("_", Path(base).stem).strip("._-") or "document"
    ext = Path(base).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UploadValidationError(
            f"Unsupported file type '{ext}'. Allowed: {sorted(SUPPORTED_EXTENSIONS)}",
            status_code=400,
        )
    return f"{stem[:96]}{ext}"


def read_upload_bounded(upload: UploadFile, max_bytes: int | None = None) -> bytes:
    """Read UploadFile in chunks while enforcing a hard byte limit."""
    limit = max_bytes if max_bytes is not None else settings.max_upload_size_mb * 1024 * 1024
    chunks: list[bytes] = []
    total = 0
    upload.file.seek(0)
    while True:
        block = upload.file.read(65536)
        if not block:
            break
        total += len(block)
        if total > limit:
            raise UploadValidationError(
                f"File exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
                status_code=413,
            )
        chunks.append(block)

    if total == 0:
        raise UploadValidationError("Uploaded file is empty.", status_code=400)
    return b"".join(chunks)


def scan_upload_bytes(filename: str, data: bytes) -> None:
    """Verify magic bytes, container integrity, and absence of active/malicious content."""
    ext = Path(filename).suffix.lower()

    if ext == ".pdf":
        _scan_pdf(data)
    elif ext == ".docx":
        _scan_docx(data)
    elif ext in {".txt", ".md"}:
        _scan_text(data)
    else:
        raise UploadValidationError(f"Unsupported extension: {ext}", status_code=400)


def _scan_pdf(data: bytes) -> None:
    if not data.lstrip().startswith(b"%PDF-"):
        raise UploadValidationError("Invalid PDF header (magic bytes mismatch).", status_code=400)
    for token in _DANGEROUS_PDF_TOKENS:
        if token in data:
            raise UploadValidationError(
                f"PDF rejected: contains potentially dangerous active content ({token.decode('ascii')}).",
                status_code=400,
            )


def _scan_docx(data: bytes) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise UploadValidationError("Invalid DOCX archive header.", status_code=400)
    max_uncompressed = settings.max_upload_size_mb * 1024 * 1024 * 5
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            if "word/document.xml" not in names:
                raise UploadValidationError("Invalid DOCX structure: missing word/document.xml.", status_code=400)

            total_uncompressed = 0
            for info in zf.infolist():
                lower_name = info.filename.lower()
                if "vbaproject.bin" in lower_name or "activex" in lower_name or lower_name.startswith("word/embeddings/"):
                    raise UploadValidationError(
                        "DOCX rejected: macros or embedded OLE objects are not permitted.",
                        status_code=400,
                    )
                total_uncompressed += info.file_size
                if total_uncompressed > max_uncompressed:
                    raise UploadValidationError("DOCX rejected: archive expansion ratio too large.", status_code=400)

                if lower_name.endswith(".xml") or lower_name.endswith(".rels"):
                    xml_bytes = zf.read(info.filename)
                    if _XXE_PATTERN.search(xml_bytes):
                        raise UploadValidationError(
                            "DOCX rejected: XML DOCTYPE/ENTITY declarations are not permitted.",
                            status_code=400,
                        )
    except zipfile.BadZipFile as exc:
        raise UploadValidationError("Corrupted DOCX archive.", status_code=400) from exc


def _scan_text(data: bytes) -> None:
    if b"\x00" in data:
        raise UploadValidationError("Text file rejected: contains binary null bytes.", status_code=400)
    if data.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe")):
        raise UploadValidationError("Text file rejected: executable signature detected.", status_code=400)
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UploadValidationError("Text file must be valid UTF-8.", status_code=400) from exc
