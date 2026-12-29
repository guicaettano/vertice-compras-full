"""Treino real com classes balanceadas e grupos independentes."""
import csv
from pathlib import Path

from app.config import Settings
from app.matching.feature_builder import features
from app.matching.ml_matcher import MLMatcher
from app.ml.train_model import train
from app.models.database import Database
from examples.seed import migrate
from tests.test_matching import item


def test_train_and_predict(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    migrate(settings)
    with (tmp_path / "training_pairs.csv").open("w", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["item_a", "item_b", "target"])
        for i in range(12):
            left = item(f"Ferramenta Série {i}A", codigo_interno=f"a{i}")
            same = item(f"Kit manutenção Série {i}A", codigo_interno=f"a{i}")
            different = item(f"Ferramenta Série {i}B", codigo_interno=f"b{i}")
            writer.writerow([left.model_dump_json(), same.model_dump_json(), 1])
            writer.writerow([left.model_dump_json(), different.model_dump_json(), 0])
    metadata = train(Database(settings), settings)
    assert metadata["pares"] == 24
    model = MLMatcher(settings)
    assert model.version == metadata["version"]
    probability = model.probability(features(left, same))
    assert probability is not None and 0 <= probability <= 1

