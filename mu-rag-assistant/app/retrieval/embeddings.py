import os
from pathlib import Path
from typing import Sequence

from sentence_transformers import SentenceTransformer
from tqdm import tqdm

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class LocalEmbedder:
    """Offline-first multilingual embedding wrapper sized for 8 GB RAM (CPU)."""

    def __init__(
        self,
        model_path: Path | str | None = None,
        offline_mode: bool | None = None,
        batch_size: int = 16,
    ) -> None:
        self.offline = settings.offline_mode if offline_mode is None else offline_mode
        self.batch_size = batch_size

        if model_path is not None:
            resolved = Path(model_path)
        else:
            model_name = settings.embedding_model.split("/")[-1]
            resolved = settings.models_dir / model_name

        if self.offline:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            if not resolved.exists():
                raise FileNotFoundError(
                    f"Offline mode is enabled, but local embedding model directory was not found: {resolved}. "
                    "Download it while online using snapshot_download()."
                )
            source = str(resolved)
        else:
            source = str(resolved) if resolved.exists() else settings.embedding_model

        self._is_e5 = "e5" in str(source).lower()
        logger.info("Loading local embedding model", extra={"extra_data": {"source": source}})
        self._model = SentenceTransformer(
            source,
            device="cpu",
            local_files_only=self.offline or resolved.exists(),
        )

    @property
    def dimension(self) -> int:
        return int(self._model.get_sentence_embedding_dimension())

    def embed_passages(self, texts: Sequence[str], show_progress: bool = True) -> list[list[float]]:
        if not texts:
            return []
        prefixed = [f"passage: {t}" if self._is_e5 else t for t in texts]
        vectors: list[list[float]] = []

        iterator = range(0, len(prefixed), self.batch_size)
        if show_progress:
            iterator = tqdm(iterator, desc="Embedding batches", unit="batch")

        for start in iterator:
            batch = prefixed[start : start + self.batch_size]
            vecs = self._model.encode(batch, normalize_embeddings=True, show_progress_bar=False)
            vectors.extend(vecs.tolist())
        return vectors

    def embed_query(self, query: str) -> list[float]:
        text = f"query: {query}" if self._is_e5 else query
        vec = self._model.encode(text, normalize_embeddings=True, show_progress_bar=False)
        return vec.tolist()
