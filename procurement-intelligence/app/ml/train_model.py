"""Treinamento supervisionado com avaliação agrupada e publicação atômica."""
import argparse
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.config import Settings
from app.matching.embedding_matcher import EmbeddingMatcher
from app.matching.feature_builder import features
from app.ml.training_dataset import groups, read_pairs
from app.models.database import Database


def train(database: Database, settings: Settings) -> dict[str, Any]:
    """Avalia o classificador e reusa todos os rótulos no artefato publicado."""
    with database.transaction() as session:
        pairs = read_pairs(settings.data_dir / "training_pairs.csv", session)
    targets = [target for _, _, target in pairs]
    if len(pairs) < 8 or min(targets.count(0), targets.count(1)) < 3:
        raise ValueError("O treino requer pelo menos oito pares e três exemplos de cada classe")

    import pandas as pd
    from lightgbm import LGBMClassifier
    from sklearn.metrics import average_precision_score, f1_score, precision_score, recall_score
    from sklearn.model_selection import GroupShuffleSplit

    embedder = EmbeddingMatcher(settings)
    vectors = embedder.encode([item.descricao_normalizada for a, b, _ in pairs for item in (a, b)])
    frame = pd.DataFrame([features(a, b, embedder.similarity(vectors.get(a.descricao_normalizada),
                                                            vectors.get(b.descricao_normalizada)))
                          for a, b, _ in pairs], dtype=float)
    labels = pd.Series(targets)
    group_ids = groups(pairs)
    if len(set(group_ids)) < 2:
        raise ValueError("São necessários grupos de produtos independentes para avaliar o modelo")
    split = next(((left, right) for left, right in GroupShuffleSplit(n_splits=30, test_size=0.3,
                                                                     random_state=42).split(frame, labels, group_ids)
                  if labels.iloc[left].nunique() == 2 and labels.iloc[right].nunique() == 2), None)
    if split is None:
        raise ValueError("Ainda faltam grupos independentes com exemplos das duas classes")
    left, right = split
    classifier = LGBMClassifier(objective="binary", class_weight="balanced", random_state=42,
                                n_jobs=2, min_child_samples=2, verbosity=-1)
    classifier.fit(frame.iloc[left], labels.iloc[left])
    probabilities = classifier.predict_proba(frame.iloc[right])[:, 1]
    predicted = probabilities >= 0.95
    metadata = {"version": uuid4().hex, "features": list(frame.columns), "embedding_model": embedder.name,
                "pares": len(pairs), "pares_avaliacao": len(right),
                "metricas": {"precision_095": precision_score(labels.iloc[right], predicted, zero_division=0),
                             "recall_095": recall_score(labels.iloc[right], predicted, zero_division=0),
                             "f1_095": f1_score(labels.iloc[right], predicted, zero_division=0),
                             "average_precision": average_precision_score(labels.iloc[right], probabilities)}}
    classifier.fit(frame, labels)
    location = settings.model_path
    location.parent.mkdir(parents=True, exist_ok=True)
    temporary = location.with_name(metadata["version"] + ".tmp")
    temporary.write_text(json.dumps({**metadata, "model": classifier.booster_.model_to_string()}),
                         encoding="utf8")
    temporary.replace(location)
    return metadata


def main() -> None:
    """Executa o treino local pela linha de comando."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.data_dir:
        settings.data_dir = args.data_dir
    print(json.dumps(train(Database(settings), settings), indent=2))


if __name__ == "__main__":
    main()

