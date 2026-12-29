"""Exportação auditável do estado da cotação."""
import json
from decimal import Decimal
from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.models.entities import Audit, Correspondence


def excel(result: dict[str, Any], pending: list[Correspondence], audit: list[Audit]) -> bytes:
    """Gera as quatro abas usando números nativos e texto literal."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    review_rows = []
    for row in pending:
        evidence = row.dados["evidencias"]
        review_rows.append(dict(correspondencia_id=row.id, item_a=evidence["a"]["original"]["descricao"],
                                item_b=evidence["b"]["original"]["descricao"], score=row.dados["score"],
                                probabilidade=row.dados["probabilidade_modelo"],
                                atributos_divergentes=evidence["divergencias"],
                                justificativa=row.dados["justificativa"], decisao_sugerida="Conferir a fonte e decidir"))
    audit_rows = [{"decisao": row.decisao, "evidencias": row.evidencias, "usuario": row.usuario,
                   "data": row.data.isoformat(timespec="seconds"), "versao_modelo": row.versao_modelo} for row in audit]
    sheets = [
        ("Resultado", ("item_canonico descricao_padronizada melhor_fornecedor melhor_preco_unitario "
                       "economia_percentual economia_absoluta justificativa status moeda unidade base_comparacao"), result["recomendacoes"]),
        ("Comparação por item", ("item_canonico fornecedor descricao_original preco_unitario unidade embalagem "
                                 "quantidade frete impostos score_match probabilidade_match status_match justificativa "
                                 "codigo ean marca aplicacao unidade_original quantidade_cotada quantidade_disponivel preco_por_unidade_venda "
                                 "preco_total moeda custo_unitario_completo "
                                 "condicoes_pagamento prazo_entrega arquivo_pdf pagina linha avisos ausencias "
                                 "observacoes_comerciais"), result["ofertas"]),
        ("Revisão humana", ("correspondencia_id item_a item_b score probabilidade atributos_divergentes "
                            "justificativa decisao_sugerida"), review_rows),
        ("Auditoria", "decisao evidencias usuario data versao_modelo", audit_rows),
    ]
    widths = dict.fromkeys(("descricao_original", "descricao_padronizada", "justificativa", "evidencias",
                           "item_a", "item_b", "atributos_divergentes"), 48)
    widths["data"] = 24
    for title, columns, rows in sheets:
        sheet = workbook.create_sheet(title)
        fields = columns.split()
        sheet.append(fields)
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        for row in rows:
            sheet.append([None] * len(fields))
            for index, field in enumerate(fields, 1):
                value = row.get(field)
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, default=str)
                if isinstance(value, Decimal):
                    value = float(value)
                cell = sheet.cell(sheet.max_row, index)
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = "s"
                if "percentual" in field or field in {"score_match", "probabilidade_match", "score", "probabilidade"}:
                    cell.number_format = "0.0%"
                elif any(token in field for token in ("preco", "custo", "economia_absoluta")):
                    cell.number_format = "#,##0.00####"
                cell.font = Font(name="Helvetica Neue", size=10)
                cell.alignment = Alignment(vertical="top", wrap_text=isinstance(value, str))
        sheet.row_dimensions[1].height = 28
        for index, cell in enumerate(sheet[1], 1):
            cell.fill = PatternFill(fill_type="solid", fgColor="233B50")
            cell.font = Font(name="Helvetica Neue", size=10, bold=True, color="FFFFFF")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            width = widths.get(cell.value, max(16, min(29, len(cell.value) + 3)))
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.auto_filter.ref = sheet.dimensions
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()

