from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Mekelle University Offline Document Assistant"
    environment: str = "development"
    log_level: str = "INFO"

    jwt_secret_key: str = "dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_access_expire_minutes: int = 15
    jwt_refresh_expire_minutes: int = 1440
    max_failed_login_attempts: int = 5
    lockout_minutes: int = 15
    min_password_length: int = 10

    data_encryption_key: str = ""
    audit_hmac_key: str = ""
    encrypt_at_rest: bool = True
    disable_plaintext_fts: bool = False
    audit_log_query_text: bool = False
    max_upload_size_mb: int = 25

    data_dir: Path = Path("./data")
    sqlite_path: Path = Path("./data/mu_rag.db")
    qdrant_path: Path = Path("./data/qdrant_db")
    upload_dir: Path = Path("./data/uploads")
    models_dir: Path = Path("./models")

    embedding_model: str = "intfloat/multilingual-e5-small"
    offline_mode: bool = True

    reranker_enabled: bool = False
    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    reranker_candidates: int = 20

    llm_base_url: str = "http://127.0.0.1:11434"
    llm_model_name: str = "qwen2.5:3b"
    llm_temperature: float = 0.1
    llm_context_size: int = 4096
    llm_max_tokens: int = 512
    conversation_memory_turns: int = 5

    chunk_size: int = 700
    chunk_overlap: int = 100
    top_k_retrieval: int = 5
    min_similarity_score: float = 0.35

    ocr_languages: str = "eng+amh+tir"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.qdrant_path.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def validate_secrets(self) -> None:
        if self.environment.lower() == "production":
            if (
                not self.jwt_secret_key
                or self.jwt_secret_key == "dev-secret-change-in-production"
                or len(self.jwt_secret_key) < 32
            ):
                raise RuntimeError(
                    "Production startup blocked: JWT_SECRET_KEY must be set to a random >=32-char secret."
                )
            if self.encrypt_at_rest and (not self.data_encryption_key or len(self.data_encryption_key) < 32):
                raise RuntimeError(
                    "Production startup blocked: DATA_ENCRYPTION_KEY (>=32 chars) must be set when ENCRYPT_AT_REST=true."
                )


settings = Settings()
