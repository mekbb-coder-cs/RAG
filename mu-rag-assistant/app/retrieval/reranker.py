import os
from pathlib import Path
from typing import Protocol, Sequence

from sentence_transformers import CrossEncoder

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class RerankerProtocol(Protocol):
    def score_pairs(self, query: str, passages: Sequence[str]) -> list[float]: ...


class LocalCrossEncoderReranker:
    """Optional offline cross-encoder reranker for top-20 candidates."""

    def __init__(self, model_path: Path | str | None = None, offline_mode: bool | None = None) -> None:
        self.offline = settings.offline_mode if offline_mode is None else offline_mode
        if model_path is not None:
            resolved = Path(model_path)
        else:
            resolved = settings.models_dir / settings.reranker_model.split("/")[-1]

        if self.offline:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            if not resolved.exists():
                raise FileNotFoundError(
                    f"Reranker enabled in offline mode, but model directory not found: {resolved}"
                )
            source = str(resolved)
        else:
            source = str(resolved) if resolved.exists() else settings.reranker_model

        logger.info("Loading local cross-encoder reranker", extra={"extra_data": {"source": source}})
        self._model = CrossEncoder(
            source,
            device="cpu",
            local_files_only=self.offline or resolved.exists(),
        )

    def score_pairs(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        pairs = [(query, p) for p in passages]
        scores = self._model.predict(pairs, show_progress_bar=False)
        return [float(s) for s in scores]
