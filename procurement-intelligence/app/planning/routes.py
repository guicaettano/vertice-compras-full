"""Simulações locais, sem autorização de compra ou alteração de política."""
from fastapi import APIRouter, Body, Depends

from app.api.dependencies import local_replenishments

from .demand import Simulation, coverage
from .scenarios import Scenario, simulate

router = APIRouter(
    prefix="/api/compras/v1", tags=["Simulação de compras"], dependencies=[Depends(local_replenishments)],
)

EXAMPLE_COVERAGE = {
    "politica": {"prazo_dias": 5, "cobertura_dias": 20, "seguranca_dias": 3},
    "leitura": {
        "sku": "0001", "unidade": "UN", "data_corte": "2026-12-13", "saldo": 14, "reservas": 2,
        "entradas": [{"id": "pedido-81", "dia": 4, "pendente": 10, "confirmada": True}],
        "janelas": [{"dias": 30, "vendas": 60, "devolucoes": 0, "dias_observados": 30}],
    },
}

EXAMPLE_SCENARIO = {
    "data_referencia": "2026-12-13",
    "linhas": [{"id": "1", "sku": "0001", "quantidade": 34, "excesso_autorizado": 2}],
    "ofertas": [
        {"id": "a", "sku": "0001", "entrega_id": "A", "preco_centavos": 5400, "saldo_volumes": 6,
         "embalagem": 6, "prazo_dias": 5, "validade": "2026-12-15"},
        {"id": "b", "sku": "0001", "entrega_id": "B", "preco_centavos": 1000, "saldo_volumes": 34,
         "embalagem": 1, "prazo_dias": 5, "validade": "2026-12-15"},
    ],
    "entregas": [
        {"id": "A", "fornecedor": "A", "frete_centavos": 4000, "outros_custos_centavos": 0},
        {"id": "B", "fornecedor": "B", "frete_centavos": 0, "outros_custos_centavos": 0},
    ],
}


@router.post("/politicas/simular")
def simulate_policy(payload: Simulation = Body(examples=[EXAMPLE_COVERAGE])) -> dict:
    result = coverage(payload.leitura, payload.politica)
    if payload.comparar_com:
        before = coverage(payload.leitura, payload.comparar_com)
        old, new = before["necessidade"], result["necessidade"]
        result["comparacao"] = {
            "necessidade_anterior": old,
            "diferenca": new - old if old is not None and new is not None else None,
            "novas_pendencias": sorted(set(result["pendencias"]) - set(before["pendencias"])),
        }
    return result


@router.post("/cenarios/simular")
def simulate_scenarios(payload: Scenario = Body(examples=[EXAMPLE_SCENARIO])) -> dict:
    return simulate(payload)
