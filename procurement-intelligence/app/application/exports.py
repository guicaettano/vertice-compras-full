"""Exportações da compra. Textos externos nunca viram fórmula."""
from decimal import Decimal
from io import BytesIO
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from app.reports.purchase_order import purchase_order_pdf
from app.storage.repositories import Conflict
from app.workflows.proposals import spreadsheet
from app.workflows.purchase_cycle import check_demand_commercial_units, check_demand_completion


RFQ_COLUMNS = (
    "codigo_interno", "descricao", "marca", "referencia", "unidade",
    "quantidade", "preco", "disponibilidade", "observacoes",
)
INTERNAL_COLUMNS = (
    "sku", "descricao", "marca", "categoria", "referencia", "unidade", "estoque_atual",
    "vendas_periodo", "consumo_medio", "dias_cobertura", "quantidade_sugerida",
    "quantidade_decidida", "custo_referencia", "subtotal_estimado", "prioridade",
    "situacao", "motivo_sugestao",
)
RESTOCK_EVIDENCE_COLUMNS = {
    "suggestedQuantity": "quantidade_plano", "distinctSales": "vendas_distintas_plano",
    "leadTimeDays": "prazo_plano_dias", "safetyStock": "estoque_seguranca_plano", "reorderPoint": "ponto_reposicao_plano",
    "estado_custo_catalogo": "estado_custo_catalogo",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    raw = ILLEGAL_CHARACTERS_RE.sub("", str(value))
    if raw[:1] in {"=", "+", "-", "@"}:
        return "'" + raw
    return raw


def workbook(sheets: dict[str, list[list[Any]]]) -> bytes:
    book = Workbook()
    first = True
    for title, rows in sheets.items():
        sheet = book.active if first else book.create_sheet()
        first = False
        sheet.title = title[:31]
        for index, row in enumerate(rows, 1):
            for column, value in enumerate(row, 1):
                cell = sheet.cell(index, column)
                if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
                    cell.value = value
                else:
                    cell.value = _text(value)
                    cell.data_type = "s"
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def _selected_lines(cycle_view: dict[str, Any]) -> list[dict[str, Any]]:
    return [row for row in cycle_view["linhas"] if not row.get("excluida") and int(row.get("quantidade") or 0) > 0]


def export_order_pdf(cycle_view: dict[str, Any], *, store: str, cycle_id: str, version: int) -> bytes:
    lines = _selected_lines(cycle_view)
    if not lines:
        raise Conflict("Não há itens selecionados para gerar o pedido.")
    return purchase_order_pdf(lines, store=store, cycle_id=cycle_id, version=version)


def export_list_xlsx(cycle_view: dict[str, Any], kind: str = "cotacao") -> bytes:
    check_demand_completion(cycle_view)
    if kind != "interna":
        check_demand_commercial_units(cycle_view)
    if kind == "interna":
        plan_columns = RESTOCK_EVIDENCE_COLUMNS if cycle_view.get("modo_analise") == "plano_estoque" else {}
        header = [*INTERNAL_COLUMNS, *plan_columns.values()]
        rows = [header]
        for row in cycle_view["linhas"]:
            rows.append([
                row.get("sku"), row.get("descricao"), row.get("marca"), row.get("categoria"),
                row.get("referencia"), row.get("unidade"), row.get("saldo"), row.get("vendas_periodo"),
                row.get("consumo_medio"), row.get("dias_cobertura"), row.get("quantidade_sugerida"),
                row.get("quantidade"), row.get("custo_referencia"), row.get("subtotal_estimado"),
                row.get("prioridade"), row.get("situacao_rotulo") or row.get("situacao"),
                row.get("motivo_sugestao"),
                *((row.get("evidencia_plano") or {}).get(field) for field in plan_columns),
            ])
        return workbook({"Lista interna": rows})
    header = list(RFQ_COLUMNS)
    rows = [header]
    for row in _selected_lines(cycle_view):
        rows.append([
            row.get("sku"), row.get("descricao"), row.get("marca"), row.get("referencia"),
            row.get("unidade"), int(row.get("quantidade") or 0), "", "", "",
        ])
    return workbook({"Cotacao": rows})


def export_orders_bundle(cycle_view: dict[str, Any]) -> bytes:
    check_demand_completion(cycle_view)
    check_demand_commercial_units(cycle_view)
    plan = cycle_view.get("cenario") or {}
    sheets: dict[str, list[list[Any]]] = {}
    comparative = [["sku", "descricao", "quantidade", "fornecedor", "preco", "subtotal", "situacao"]]
    for order in plan.get("pedidos", []):
        title = f"Pedido {order['cnpj'][-4:]}"
        rows = [["sku", "codigo_fornecedor", "descricao", "marca", "quantidade", "unidade",
                 "embalagem", "preco", "subtotal"]]
        for item in order.get("itens", []):
            line = next((row for row in cycle_view["linhas"] if row["sku"] == item["sku"]), {})
            rows.append([
                item.get("sku"), item.get("sku_fornecedor"), item.get("descricao") or line.get("descricao"),
                line.get("marca"), item.get("quantidade"), item.get("unidade") or line.get("unidade"),
                item.get("embalagem"), item.get("preco"), item.get("subtotal"),
            ])
            comparative.append([
                item.get("sku"), item.get("descricao") or line.get("descricao"), item.get("quantidade"),
                order["cnpj"], item.get("preco"), item.get("subtotal"), "alocado",
            ])
        sheets[title] = rows
    missing = [["sku", "descricao", "quantidade", "motivo"]]
    for shortage in plan.get("faltas", []):
        line = next((row for row in cycle_view["linhas"] if row["sku"] == shortage["sku"]), {})
        missing.append([shortage.get("sku"), line.get("descricao"), shortage.get("quantidade"), shortage.get("motivo")])
        comparative.append([shortage.get("sku"), line.get("descricao"), shortage.get("quantidade"), "", "", "", "nao_atendido"])
    sheets["Nao atendidos"] = missing
    sheets["Comparativo"] = comparative
    return workbook(sheets) if sheets else spreadsheet([["Sem pedidos"]])


def rows_to_csv(rows: Iterable[list[Any]]) -> str:
    lines = []
    for row in rows:
        cells = []
        for value in row:
            raw = _text(value)
            cells.append('"' + raw.replace('"', '""') + '"')
        lines.append(";".join(cells))
    return "\ufeff" + "\r\n".join(lines)
