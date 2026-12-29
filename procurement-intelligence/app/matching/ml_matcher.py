"""Integração do classificador treinado à política de decisão."""
from app.config import Settings
from app.ml.predict import load_model, predict


class MLMatcher:
    def __init__(self, settings: Settings) -> None:
        self.loaded = load_model(settings.model_path)
        expected = settings.embedding_model if settings.embeddings else None
        if self.loaded and self.loaded[1].get("embedding_model") != expected:
            raise ValueError("Modelo treinado com outra configuração de embeddings")

    @property
    def version(self) -> str | None:
        return self.loaded[1]["version"] if self.loaded else None

    def probability(self, features: dict[str, float | None]) -> float | None:
        """Usa regras quando o artefato treinado está ausente."""
        return predict(self.loaded, features) if self.loaded else None

