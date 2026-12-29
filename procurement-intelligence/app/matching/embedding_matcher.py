"""Embeddings opcionais, calculados localmente em lotes."""
from typing import Any

from app.config import Settings


class EmbeddingMatcher:
    def __init__(self, settings: Settings) -> None:
        self.name = settings.embedding_model if settings.embeddings else None
        self.model: Any = None

    def encode(self, descriptions: list[str]) -> dict[str, Any]:
        """Produz vetores normalizados para o cálculo por produto interno."""
        if not self.name or not descriptions:
            return {}
        if self.model is None:
            from sentence_transformers import SentenceTransformer

            self.model = SentenceTransformer(self.name)
        texts = sorted(set(descriptions))
        return dict(zip(texts, self.model.encode(texts, normalize_embeddings=True), strict=True))

    @staticmethod
    def similarity(left: Any, right: Any) -> float | None:
        """Obtém o cosseno quando ambos os vetores existem."""
        return float(left @ right) if left is not None and right is not None else None

