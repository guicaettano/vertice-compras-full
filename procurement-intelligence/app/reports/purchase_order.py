"""PDF da seleção de itens para compra."""
from collections.abc import Sequence
from io import BytesIO
from typing import Any

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, TableStyle

from app.reports.manual_pairs import BORDER, INK, MUTED, PAPER, pdf_text


def purchase_order_pdf(lines: Sequence[dict[str, Any]], *, store: str, cycle_id: str, version: int) -> bytes:
    out = BytesIO()
    page = SimpleDocTemplate(
        out, pagesize=A4, title="Pedido de compra", topMargin=104, bottomMargin=54,
        leftMargin=40, rightMargin=40,
    )
    body = ParagraphStyle("Item", fontName="Helvetica", fontSize=9, leading=12, textColor=INK)
    metadata = ParagraphStyle("Identificação", parent=body, textColor=MUTED)
    heading = ParagraphStyle("Coluna", parent=body, fontName="Helvetica-Bold", textColor=colors.white)
    quantity = ParagraphStyle("Quantidade", parent=body, alignment=TA_RIGHT, fontName="Helvetica-Bold")
    rows = [[Paragraph(label, heading) for label in ("Código", "Produto", "Qtd.", "Unidade")]]
    for line in lines:
        product = [Paragraph(pdf_text(line["descricao"]), body)]
        identifiers = []
        if line.get("marca"):
            identifiers.append(pdf_text(line["marca"]))
        if line.get("referencia"):
            identifiers.append(f"Ref. {pdf_text(line['referencia'])}")
        if identifiers:
            product.append(Paragraph(" · ".join(identifiers), metadata))
        rows.append([
            Paragraph(pdf_text(line["sku"]), body), product,
            Paragraph(f"{line['quantidade']:,}".replace(",", "."), quantity),
            Paragraph(pdf_text(line["unidade"]), body),
        ])

    table = LongTable(
        rows, colWidths=[86, page.width - 231, 90, 55], repeatRows=1, splitInRow=1,
        style=TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), INK),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PAPER]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.5, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]),
    )

    def decorate(canvas: Canvas, doc: SimpleDocTemplate) -> None:
        width, height = A4
        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 23)
        canvas.drawString(40, height - 46, "Pedido de compra")
        canvas.setFont("Helvetica", 10)
        canvas.setFillColor(MUTED)
        canvas.drawString(40, height - 65, f"{store} · {len(lines)} {'item' if len(lines) == 1 else 'itens'}")
        canvas.setFont("Helvetica", 8)
        canvas.drawString(40, height - 82, f"Lista {cycle_id} · Versão {version}")
        canvas.setStrokeColor(BORDER)
        canvas.line(40, 37, width - 40, 37)
        canvas.drawString(40, 22, "Vértice Compras")
        canvas.drawRightString(width - 40, 22, f"Página {doc.page}")

    page.build([table], onFirstPage=decorate, onLaterPages=decorate)
    return out.getvalue()
