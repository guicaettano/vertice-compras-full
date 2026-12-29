"""Mede importação CSV, matching local e alocação em combinações sintéticas do MVP."""
import argparse
import json
import tracemalloc
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from app.agents.runtime import SimulatedProvider
from app.config import Settings
from app.workflows.proposals import scenario
from app.workflows.sourcing import classify, table_rows


def measure(product_count, supplier_count, settings):
    lines = [
        {"sku": f"{n:06}", "descricao": "Cabo de vela Uno Fire", "marca": "Marca sintética",
         "referencia": f"REF-{n:08}", "unidade": "UN", "saldo": 0, "alvo": 3, "quantidade": 3,
         "origem": "benchmark"}
        for n in range(product_count)
    ]
    offers = []
    stages = Counter()
    tracemalloc.start()
    try:
        for index in range(supplier_count):
            supplier = f"simulado-{index}"
            rows = ["sku;descricao;marca;referencia;unidade;embalagem;saldo;preco;frete;outros_custos"]
            rows.extend(f"{line['sku']};{line['descricao']};{line['marca']};{line['referencia']};UN;1;3;{10+index};0;0"
                        for line in lines)
            stage = perf_counter()
            evidence = table_rows(f"cotacao-{index}.csv", "\n".join(rows).encode(), supplier)
            stages["extracao_s"] += perf_counter() - stage
            source = SimpleNamespace(id=str(index), cnpj=supplier, arquivo=f"cotacao-{index}.csv",
                                     evidencia=evidence, canal="tabela")
            stage = perf_counter()
            offers.extend(classify(lines, source, settings))
            stages["matching_s"] += perf_counter() - stage
        stage = perf_counter()
        plan = scenario(SimpleNamespace(leitura={"orcamento": None}),
                        {"linhas": lines, "ofertas": offers, "decisoes": []})
        stages["alocacao_s"] = perf_counter() - stage
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert not plan["faltas"] and not plan["bloqueios"], (product_count, supplier_count, plan)
    return {"produtos": product_count, "fornecedores": supplier_count, "ofertas": len(offers),
            **{key: round(value, 3) for key, value in stages.items()},
            "pico_mib_python": round(peak / 1024**2, 2), "algoritmo": plan["algoritmo"], "total": plan["total"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jsonl", type=Path, help="Arquivo UTF-8 com os resultados.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="vertice-volume-") as directory:
        settings = Settings(data_dir=Path(directory))
        if args.jsonl:
            args.jsonl.write_text("", encoding="utf-8")
        for products in (10, 100, 500, 1000):
            for suppliers in (2, 5, 10):
                with patch.object(SimulatedProvider, "next_turn", side_effect=AssertionError("Chamada inesperada")) as model:
                    result = measure(products, suppliers, settings)
                    line = json.dumps({**result, "chamadas_modelo_simulado": model.call_count})
                    print(line, flush=True)
                    if args.jsonl:
                        with args.jsonl.open("a", encoding="utf-8") as records:
                            records.write(line + "\n")


if __name__ == "__main__":
    main()
