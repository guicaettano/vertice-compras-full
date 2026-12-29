"""Cria um lote com dois fornecedores fictícios, itens e candidaturas reais."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

from app.config import ROOT, Settings
from app.main import create_app
from app.models.database import Database


def quotation_pdf(supplier: str, items: list[list[str]]) -> bytes:
    """Cria uma cotação tabular com valores fictícios para testes e demonstração."""
    buffer = BytesIO()
    table = Table([["Código", "Descrição", "Un.", "Qtd", "Preço unitário", "Marca", "Referência"], *items],
                  colWidths=[52, 181, 38, 35, 68, 62, 74])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
    header = getSampleStyleSheet()["Normal"]
    SimpleDocTemplate(buffer, leftMargin=38, rightMargin=38).build([
        Paragraph(f"Fornecedor: {supplier}", header),
        Paragraph("Data: 01/12/2026", header), Paragraph("Validade: 31/12/2026", header),
        Paragraph("Prazo de entrega: 5 dias", header), table])
    return buffer.getvalue()


def sample_pdfs() -> list[tuple[str, tuple[str, bytes, str]]]:
    """Inclui embalagem equivalente e capacidade incompatível no mesmo lote."""
    rows_a = [
        ["A-10", "Cimento CP-II saco 50kg", "SC", "2", "R$ 32,90", "Terra", "CP-50"],
        ["A-21", "Tinta acrílica branca 18L", "UN", "1", "R$ 188,00", "Coralina", "TA-18"],
        ["A-35", "Parafuso sextavado 1/2 pol", "UN", "4", "R$ 3,20", "Fixal", "FX-12"],
    ]
    rows_b = [
        ["B-77", "Cimento CP II 50 kg SC", "SC", "2", "R$ 29,90", "Terra", "CP-50"],
        ["B-22", "Tinta acrílica branca 3,6L", "UN", "1", "R$ 67,60", "Coralina", "TA-36"],
        ["B-36", "Parafuso sextavado 1/2 pol inox", "UN", "4", "R$ 2,90", "Fixal", "FX-12"],
    ]
    return [("arquivos", (f"exemplo-{suffix}.pdf", quotation_pdf(name, rows), "application/pdf"))
            for suffix, name, rows in [("a", "Comercial Horizonte", rows_a), ("b", "Distribuidora Vale", rows_b)]]


def migrate(settings: Settings) -> None:
    """Prepara um banco com a mesma migration usada pelo servidor."""
    config = Config(str(ROOT / "alembic.ini"))
    engine = Database(settings).engine
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    finally:
        engine.dispose()


def seed(settings: Settings) -> tuple[str, bytes]:
    """Importa, processa e exporta o lote de demonstração."""
    migrate(settings)
    with TestClient(create_app(settings)) as client:
        uploaded = client.post("/cotacoes/upload", files=sample_pdfs())
        uploaded.raise_for_status()
        batch = uploaded.json()["id"]
        client.post(f"/cotacoes/{batch}/processar").raise_for_status()
        report = client.get(f"/relatorios/{batch}/excel")
        report.raise_for_status()
        return batch, report.content


def main() -> None:
    """Gera o exemplo Excel. O banco descartável é o padrão."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--persistir", action="store_true")
    parser.add_argument("--saida", type=Path, default=ROOT / "examples" / "relatorio-exemplo.xlsx")
    options = parser.parse_args()
    with TemporaryDirectory() as temp:
        settings = Settings.from_env() if options.persistir else Settings(data_dir=Path(temp))
        identifier, report = seed(settings)
    options.saida.write_bytes(report)
    print(f"Lote {identifier}. Excel em {options.saida}")


if __name__ == "__main__":
    main()

