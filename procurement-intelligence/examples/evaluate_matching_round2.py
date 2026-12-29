"""Simula 144 pares rotulados e mede recuperação e aprovação pela API."""
import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.matching.product_evaluation import evaluate
from app.matching.product_schemas import Decision, MatchType
from examples.seed import migrate

FAMILIES = [
    ("Retentor do pinhão", "RET PINHAO", "Honda", "Biz 125", "29x17x5"),
    ("Bucha da balança", "BUCHA BALANCA", "Honda", "CG 160", "24x18x36"),
    ("Espaçador de roda", "ESPAC RODA", "Honda", "NXR 160 Bros", "25x18x11"),
    ("Pino da pinça", "PINO PINCA", "Honda", "CB 250F", "9x8x42"),
    ("Anel de vedação", "ANEL VED", "Yamaha", "Fazer 250", "25x19x2"),
    ("Arruela do bujão", "ARR BUJAO", "Yamaha", "Factor 150", "18x12x2"),
    ("Bucha do amortecedor", "BUCHA AMORT", "Yamaha", "XTZ 250", "26x16x25"),
    ("Retentor de bengala", "RET BENGALA", "Honda", "XRE 300", "45x33x10"),
    ("Pino do pedal de freio", "PINO PED FREIO", "Dafra", "Apache 150", "11x10x32"),
    ("Espaçador da coroa", "ESPAC COROA", "Honda", "Pop 110i", "30x15x9"),
    ("Bucha do cavalete", "BUCHA CAV", "Suzuki", "Yes 125", "18x10x22"),
    ("Arruela do eixo traseiro", "ARR EIXO TRAS", "Yamaha", "Lander 250", "32x17x3"),
]


def post(client: TestClient, path: str, body: dict[str, Any]) -> Any:
    return client.post(path, json=body).raise_for_status().json()


def run(client: TestClient) -> list[dict[str, Any]]:
    supplier_a, supplier_b = [
        post(client, "/fornecedores", {"nome": f"Fornecedor fictício {name}"})["id"]
        for name in ("A", "B")
    ]
    pairs = []
    for n, (family, short, make, model, size) in enumerate(FAMILIES, 1):
        maker = f"Fabricante {n:02}"
        code = f"BR{n:02}-X"
        fit = {"make": make, "model": model, "year_from": 2021, "year_to": 2024, "version": "STD"}
        technical = {"dimensions": size, "material": "inox"}
        base = {
            "supplier_id": supplier_a, "supplier_sku": f"{n:02}-base", "manufacturer": maker,
            "manufacturer_code": code, "ean": f"789910000{n:04}", "description": f"{family} {model}",
            "category": family, "vehicle_compatibility": [fit], "technical_attributes": technical,
            "unit": "UN", "packaging": "avulso", "units_per_package": 1,
        }
        target = base | {"supplier_id": supplier_b, "ean": None, "description": f"{model} {short}"}
        # O gabarito descreve a intercambialidade comercial. Mudança de conteúdo impede o match,
        # mesmo quando a identidade da peça embalada é exatamente a mesma.
        exact, equivalent, no = MatchType.EXACT_MATCH, MatchType.EQUIVALENT, MatchType.NOT_MATCH
        scenarios = [
            ("Mesmo EAN", exact, {"ean": base["ean"], "manufacturer_code": None}),
            ("Referência com hífen opcional", exact, {"manufacturer_code": code.replace("-", "")}),
            ("Outra marca com referência cruzada", equivalent, {
                "manufacturer": "Marca alternativa", "manufacturer_code": f"ALT-{n:02}",
                "cross_references": [{"manufacturer": maker, "code": code}],
            }),
            ("Outra marca com medida incompatível", no, {
                "manufacturer": "Marca alternativa", "manufacturer_code": f"VAR-{n:02}",
                "technical_attributes": technical | {"dimensions": size + "x2"},
            }),
            ("Mesma apresentação UN e PC", exact, {"unit": "PC"}),
            ("Embalagem de 10 versus 1", no, {"packaging": "caixa", "units_per_package": 10}),
            ("Medida com espaços", exact, {"technical_attributes": technical | {"dimensions": size.replace("x", " x ")}}),
            ("Medida diferente", no, {"technical_attributes": technical | {"dimensions": "1" + size}}),
            ("Material com nome alternativo", exact, {"technical_attributes": technical | {"material": "aço inoxidável"}}),
            ("Material incompatível", no, {"technical_attributes": technical | {"material": "nylon"}}),
            ("Sem referência e sem EAN", exact, {"manufacturer_code": None}),
            ("Aplicação com anos incompatíveis", no, {
                "vehicle_compatibility": [fit | {"year_from": 2008, "year_to": 2012}],
            }),
        ]
        a = post(client, "/products", base)["id"]
        for index, (scenario, label, overrides) in enumerate(scenarios, 1):
            b = post(client, "/products", target | overrides | {"supplier_sku": f"{n:02}-{index:02}"})["id"]
            pairs.append((a, b, family, scenario, label))

    results: dict[str, list[tuple[Decision, MatchType, bool, bool]]] = defaultdict(list)
    recovered = {}
    for a in dict.fromkeys(pair[0] for pair in pairs):
        recovered[a] = [
            {candidate["product_b_id"] for candidate in post(client, "/matching/search", {"product_id": a, "limit": limit})}
            for limit in (10, 20)
        ]
    details = []
    for a, b, family, scenario, label in pairs:
        row = post(client, "/matching/compare", {"product_a_id": a, "product_b_id": b})
        top10, top20 = recovered[a]
        results[scenario].append((Decision(row["decision"]), label, b in top10, b in top20))
        details.append({
            "family": family, "scenario": scenario, "expected": label.value,
            "decision": row["decision"], "confidence_score": row["confidence_score"],
            "top10": b in top10, "top20": b in top20, "conflicts": row["conflicts"],
            "missing": row["matching_evidence"]["missing_or_partial"],
            "normalization": row["matching_evidence"].get("attribute_normalization"),
        })

    def display(rows: list[tuple[Decision, MatchType, bool, bool]]) -> None:
        metrics = evaluate((decision, label, "") for decision, label, _, _ in rows)
        positive = sum(label != MatchType.NOT_MATCH for _, label, _, _ in rows)
        top10 = sum(found and label != MatchType.NOT_MATCH for _, label, found, _ in rows)
        top20 = sum(found and label != MatchType.NOT_MATCH for _, label, _, found in rows)
        decisions = Counter(decision.value for decision, _, _, _ in rows)
        print(f"pares={len(rows)} positivos={positive} busca@10={top10}/{positive} busca@20={top20}/{positive} "
              f"precision={metrics.precision} recall={metrics.recall} cobertura={metrics.automatic_match_coverage} "
              f"VP={metrics.true_positives} FP={metrics.false_positives} VN={metrics.true_negatives} "
              f"FN={metrics.false_negatives} {dict(decisions)}")

    all_rows = [row for rows in results.values() for row in rows]
    assert len(all_rows) == 144
    assert client.get("/matching/metrics").raise_for_status().json()["comparisons"] == len(all_rows)
    for scenario, rows in results.items():
        print(scenario, end=" | ")
        display(rows)
    print("TOTAL", end=" | ")
    display(all_rows)
    return details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, help="Salva os resultados de cada par em JSON.")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        settings = Settings(data_dir=Path(directory))
        migrate(settings)
        with TestClient(create_app(settings)) as client:
            details = run(client)
    if args.json:
        args.json.write_text(json.dumps(details, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
