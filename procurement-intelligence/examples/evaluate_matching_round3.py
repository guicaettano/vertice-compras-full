"""Avalia o Product Matching nos pares humanos do lote real, em cópia SQLite descartável."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from examples.seed import migrate

LOT_ID = "3cf084c2578d4ba8a21b856eed8989d0"


def post(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    return client.post(path, json=body).raise_for_status().json()


def fraction(count: int, total: int) -> dict[str, int | float | None]:
    return {"count": count, "total": total, "rate": count / total if total else None}


def prepare_copy(source: Path, copy: Path, lot: str) -> dict[str, Any]:
    """Lê o lote original em modo somente leitura e limpa o catálogo novo na cópia."""
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(copy)) as db:
            original.backup(db)
    settings = Settings(data_dir=copy.parent)
    migrate(settings)
    with closing(sqlite3.connect(copy)) as db, db:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute("""
            SELECT i.id, q.fornecedor_id AS supplier_id, s.nome AS supplier, i.dados
            FROM quote_items i JOIN quotes q ON q.id = i.cotacao_id
            JOIN suppliers s ON s.id = q.fornecedor_id
            WHERE q.lote_id = ? ORDER BY q.fornecedor_id, i.id
        """, (lot,))]
        suppliers = sorted({row["supplier_id"] for row in rows})
        if len(suppliers) != 2:
            raise ValueError("O lote precisa ter exatamente dois fornecedores identificados.")
        labels = {}
        exclusions = []
        known_items = {row["id"]: row["supplier_id"] for row in rows}
        for row in db.execute("""
            SELECT c.id, c.item_a_id, c.item_b_id, c.decisao_humana, t.target
            FROM correspondences c JOIN training_labels t ON t.correspondencia_id = c.id
            WHERE c.lote_id = ? AND c.revisado_por IS NOT NULL
            ORDER BY c.id
        """, (lot,)):
            a, b = row["item_a_id"], row["item_b_id"]
            accepted = {"aprovar": 1, "rejeitar": 0}.get(row["decisao_humana"])
            if (a not in known_items or b not in known_items or known_items[a] == known_items[b]
                    or accepted is None or row["target"] != accepted):
                exclusions.append(row["id"])
                continue
            key = tuple(sorted((a, b)))
            if key in labels and labels[key] != accepted:
                raise ValueError(f"Rótulos humanos conflitantes no par {key}.")
            labels[key] = accepted
        history = dict(db.execute("""
            SELECT status, count(*) FROM correspondences WHERE lote_id = ? GROUP BY status
        """, (lot,)).fetchall())
        # As tabelas novas já podem conter outros catálogos ou feedback em uma instalação real.
        for statement in ("DELETE FROM product_matches", "DELETE FROM product_search_keys", "DELETE FROM products"):
            db.execute(statement)
    return {"rows": rows, "labels": labels, "history": history, "excluded_labels": exclusions}


def evaluate(client: TestClient, source: dict[str, Any]) -> dict[str, Any]:
    products = {}
    offer_info = {}
    for row in source["rows"]:
        item = json.loads(row["dados"])
        raw = item["original"]
        product = post(client, "/products", {"quote_item_id": row["id"]})
        products[row["id"]] = product["id"]
        offer_info[row["id"]] = {
            "supplier_id": row["supplier_id"], "supplier": row["supplier"], "sku": product["supplier_sku"],
            "description": product["description"], "reference": product["manufacturer_code"],
            "brand": product["manufacturer"], "unit": raw["unidade"], "application": raw["aplicacao"],
            "packaging": item["embalagem"], "units_per_package": item["quantidade_por_embalagem"],
        }
    if len(set(products.values())) != len(products):
        raise ValueError("A importação consolidou SKUs repetidos. A unidade de avaliação precisa ser revista.")
    quote_ids = {value: key for key, value in products.items()}
    hit_counts: dict[int, Counter[Any]] = {}
    top20_pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for limit in (10, 20):
        hits = Counter()
        for item_id, product_id in products.items():
            rows = post(client, "/matching/search", {"product_id": product_id, "limit": limit})
            for candidate in rows:
                key = tuple(sorted((quote_ids[candidate["product_a_id"]], quote_ids[candidate["product_b_id"]])))
                hits[key] += 1
                if limit == 20:
                    top20_pairs[key] = candidate
        hit_counts[limit] = hits

    def document(pair: tuple[str, str], match: dict[str, Any]) -> dict[str, Any]:
        ev = match["matching_evidence"]
        has_id = ev["same_manufacturer_code"] or ev["same_ean"]
        label = source["labels"].get(pair)
        return {
            "offers": [offer_info[item_id] for item_id in pair], "human_label": label,
            "decision": match["decision"], "match_type": match["match_type"], "score": match["confidence_score"],
            "strong_identity": has_id, "missing_or_partial": ev["missing_or_partial"],
            "conflicts": match["conflicts"],
            "directions_in_top10": hit_counts[10][pair], "directions_in_top20": hit_counts[20][pair],
        }

    labeled = []
    for pair in source["labels"]:
        a, b = pair
        match = post(client, "/matching/compare", {"product_a_id": products[a], "product_b_id": products[b]})
        labeled.append(document(pair, match))

    positives = [row for row in labeled if row["human_label"] == 1]
    negatives = [row for row in labeled if row["human_label"] == 0]
    true_positive = sum(row["decision"] == "AUTO_APPROVED" for row in positives)
    false_positive = sum(row["decision"] == "AUTO_APPROVED" for row in negatives)
    automatic = [key for key, row in top20_pairs.items() if row["decision"] == "AUTO_APPROVED"]
    known_correct_top20 = sum(source["labels"].get(key) == 1 for key in automatic)
    counts = Counter(row["decision"] for row in top20_pairs.values())
    queues = {
        "unlabeled_automatic": [document(key, top20_pairs[key]) for key in automatic if key not in source["labels"]],
        "unlabeled_review": [
            document(key, row) for key, row in sorted(
                top20_pairs.items(), key=lambda item: (-item[1]["confidence_score"], item[0]))
            if row["decision"] == "HUMAN_REVIEW" and key not in source["labels"]
        ],
        "unlabeled_high_score_blocked": [
            document(key, row) for key, row in sorted(
                top20_pairs.items(), key=lambda item: (-item[1]["confidence_score"], item[0]))
            if row["decision"] == "BLOCKED" and row["confidence_score"] >= 90 and key not in source["labels"]
        ],
    }
    return {
        "supplier_counts": Counter(row["supplier"] for row in source["rows"]),
        "historical_correspondences": source["history"], "excluded_human_labels": source["excluded_labels"],
        "labeled_positive": len(positives), "labeled_negative": len(negatives),
        "auto_recall_direct_compare_labeled": fraction(true_positive, len(positives)),
        "auto_precision_direct_compare_labeled": fraction(true_positive, true_positive + false_positive),
        "auto_recall_end_to_end_top20_labeled": fraction(known_correct_top20, len(positives)),
        "auto_precision_observed_top20": None if queues["unlabeled_automatic"] else fraction(known_correct_top20, len(automatic)),
        "auto_coverage_top20_pairs": fraction(len(automatic), len(top20_pairs)),
        "auto_coverage_direct_compare_labeled": fraction(true_positive + false_positive, len(labeled)),
        "candidate_decisions_top20_unique": counts,
        "retrieval": {
            str(k): {
                "positive_pairs_at_least_one_direction": fraction(sum(row[f"directions_in_top{k}"] > 0 for row in positives), len(positives)),
                "positive_search_directions": fraction(sum(row[f"directions_in_top{k}"] for row in positives), 2 * len(positives)),
            }
            for k in (10, 20)
        },
        "labeled_pairs": labeled,
        "queues": queues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/procurement.db"))
    parser.add_argument("--lot", default=LOT_ID)
    parser.add_argument("--json", type=Path, help="Arquivo de saída fora do banco original.")
    args = parser.parse_args()
    if args.json and args.json.resolve() == args.source.resolve():
        parser.error("A saída e o banco original devem estar em arquivos distintos.")
    with TemporaryDirectory() as directory:
        scratch = Path(directory)
        source = prepare_copy(args.source, scratch / "procurement.db", args.lot)
        with TestClient(create_app(Settings(data_dir=scratch))) as client:
            result = evaluate(client, source)
    result["lot"] = args.lot
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        with args.json.open("x", encoding="utf-8") as output:
            json.dump(result, output, ensure_ascii=False, indent=2)
            output.write("\n")
    print(json.dumps({key: value for key, value in result.items() if key not in {"labeled_pairs", "queues"}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
