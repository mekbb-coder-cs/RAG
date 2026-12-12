import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

_TEXT_PREFIX = "ENCv1:"
_BYTES_MAGIC = b"ENCv1\x00"
_NONCE_LEN = 12


def _derive_aes_key() -> bytes:
    raw_secret = settings.data_encryption_key or settings.jwt_secret_key
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"mu-rag-at-rest-v1",
        info=b"aes-256-gcm-document-store",
    )
    return hkdf.derive(raw_secret.encode("utf-8"))


def _derive_audit_key() -> bytes:
    raw_secret = settings.audit_hmac_key or settings.jwt_secret_key
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"mu-rag-audit-v1",
        info=b"hmac-sha256-audit-chain",
    )
    return hkdf.derive(raw_secret.encode("utf-8"))


def encrypt_bytes(data: bytes) -> bytes:
    """Encrypt raw bytes using AES-256-GCM with a random 96-bit nonce."""
    if not settings.encrypt_at_rest:
        return data
    if data.startswith(_BYTES_MAGIC):
        return data
    nonce = os.urandom(_NONCE_LEN)
    aes = AESGCM(_derive_aes_key())
    ct = aes.encrypt(nonce, data, None)
    return _BYTES_MAGIC + nonce + ct


def decrypt_bytes(data: bytes) -> bytes:
    """Decrypt AES-256-GCM encrypted bytes; returns input unchanged if not prefixed."""
    if not data.startswith(_BYTES_MAGIC):
        return data
    payload = data[len(_BYTES_MAGIC) :]
    nonce = payload[:_NONCE_LEN]
    ct = payload[_NONCE_LEN:]
    aes = AESGCM(_derive_aes_key())
    return aes.decrypt(nonce, ct, None)


def encrypt_text(plaintext: str) -> str:
    """Encrypt UTF-8 text into a prefixed base64 string."""
    if not settings.encrypt_at_rest or not plaintext:
        return plaintext
    if plaintext.startswith(_TEXT_PREFIX):
        return plaintext
    nonce = os.urandom(_NONCE_LEN)
    aes = AESGCM(_derive_aes_key())
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    token = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
    return f"{_TEXT_PREFIX}{token}"


def decrypt_text(value: str) -> str:
    """Decrypt an ENCv1-prefixed string; returns input unchanged if unencrypted."""
    if not value or not value.startswith(_TEXT_PREFIX):
        return value
    raw = base64.urlsafe_b64decode(value[len(_TEXT_PREFIX) :].encode("ascii"))
    nonce = raw[:_NONCE_LEN]
    ct = raw[_NONCE_LEN:]
    aes = AESGCM(_derive_aes_key())
    return aes.decrypt(nonce, ct, None).decode("utf-8")


def compute_audit_hmac(payload: str) -> str:
    """Compute keyed HMAC-SHA256 hex digest for tamper-evident audit log chaining."""
    return hmac.new(_derive_audit_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_sensitive_text(text: str) -> str:
    """One-way SHA-256 digest for logging query identifiers without storing plaintext."""
    normalized = " ".join(text.strip().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
