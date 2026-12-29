"""Fallback real do Camelot para uma cotação com texto e grade."""
from pathlib import Path

import pytest
from pdfplumber.page import Page

from app.ingestion.pdf_extractor import extract
from app.ingestion.table_parser import header
from examples.seed import quotation_pdf


def test_manufacturer_reference_header_is_not_a_unit() -> None:
    columns = header(["Produto", "NÚMERO DA PEÇA", "UM", "Valor unitário"])
    assert columns == {"descricao": 0, "referencia": 1, "unidade": 2, "preco_unitario": 3}


def test_camelot_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "cotacao.pdf"
    path.write_bytes(quotation_pdf("Comercial Horizonte", [
        ["A-10", "Cimento CP-II saco 50kg", "SC", "2", "R$ 32,90", "Terra", "CP-50"],
        ["A-21", "Tinta acrílica branca 18L", "UN", "1", "R$ 188,00", "Coralina", "TA-18"],
    ]))
    monkeypatch.setattr(Page, "find_tables", lambda *args, **kwargs: [])
    result = extract(path)
    assert [row.codigo for row in result.itens] == ["A-10", "A-21"]
    assert result.itens[0].preco_unitario == "R$ 32,90"

