"""Relatório dos pares selecionados manualmente no painel."""
from collections.abc import Sequence
from decimal import Decimal
from io import BytesIO
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models.schemas import ManualPair

INK = colors.HexColor("#172A23")
MUTED = colors.HexColor("#50645B")
BORDER = colors.HexColor("#DBE4DB")
PAPER = colors.HexColor("#F4F7F3")
Offer = dict[str, Any]
Pair = tuple[Offer, Offer, str | None]


def resolve_manual_pairs(offers: list[Offer], selections: Sequence[ManualPair]) -> list[Pair]:
    """Valida os pares contra as ofertas que pertencem ao lote."""
    by_id = {offer["item_id"]: offer for offer in offers}
    pairs = []
    seen: set[frozenset[str]] = set()
    for pair in selections:
        a, b = by_id.get(pair.oferta_a_id), by_id.get(pair.oferta_b_id)
        if a is None or b is None:
            raise ValueError("Uma das ofertas selecionadas não pertence ao lote.")
        vendor_a = a.get("fornecedor_id") or a["cotacao_id"]
        vendor_b = b.get("fornecedor_id") or b["cotacao_id"]
        if vendor_a == vendor_b:
            raise ValueError("Escolha ofertas de fornecedores diferentes em cada par.")
        key = frozenset((pair.oferta_a_id, pair.oferta_b_id))
        if key in seen:
            raise ValueError("Um par foi incluído mais de uma vez.")
        seen.add(key)
        pairs.append((a, b, pair.observacao))
    return pairs


def pdf_text(value: object) -> str:
    """Preserva o conteúdo dos documentos como texto literal."""
    if value is None or value == "":
        return "Não informado"
    return escape(" ".join(str(value).split()))


def quoted_price(offer: Offer) -> str:
    """Formata o preço original por unidade de venda."""
    value = offer["preco_por_unidade_venda"]
    if value is None:
        return "Não informado"
    amount = format(Decimal(value), "f")
    integer, _, fraction = amount.partition(".")
    decimals = fraction.rstrip("0").ljust(2, "0")
    prefix = "R$" if offer["moeda"] == "BRL" else (offer["moeda"] or "")
    return f"{prefix} {integer},{decimals}".strip()


def manual_pairs_pdf(batch_id: str, pairs: Sequence[Pair]) -> bytes:
    """Exporta os itens, os preços cotados e as fontes de cada par."""
    out = BytesIO()
    page = SimpleDocTemplate(out, pagesize=A4, topMargin=99, bottomMargin=51,
                             leftMargin=40, rightMargin=40, title="Pares escolhidos para conferência")
    title = ParagraphStyle("Par", fontName="Helvetica-Bold", fontSize=11, leading=14,
                           textColor=INK, spaceAfter=4)
    text = ParagraphStyle("Oferta", fontName="Helvetica", fontSize=8.8, leading=11.8,
                          textColor=INK, spaceAfter=3)
    source = ParagraphStyle("Fonte", parent=text, textColor=MUTED)

    def offer_cell(offer: Offer) -> list[Paragraph]:
        description = pdf_text(offer["descricao_original"])
        supplier = pdf_text(offer["fornecedor"])
        return [
            Paragraph(f"<b>{supplier}</b>", text),
            Paragraph(description, text),
            Paragraph(f"<b>Marca</b> {pdf_text(offer['marca'])} &nbsp; <b>Cód.</b> {pdf_text(offer['codigo'])}", text),
            Paragraph(f"<b>Ref. fabricante</b> {pdf_text(offer['referencia'])}", text),
            Paragraph(f"<b>Aplicação</b> {pdf_text(offer['aplicacao'])}", text),
            Paragraph(f"<b>Preço cotado</b> {pdf_text(quoted_price(offer))} &nbsp; <b>Embalagem</b> {pdf_text(offer['embalagem'])}", text),
            Paragraph(f"{pdf_text(offer['arquivo_pdf'])} · pág. {offer['pagina']}, linha {offer['linha']}", source),
        ]

    def decorate(canvas: Canvas, doc: SimpleDocTemplate) -> None:
        width, height = A4
        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 23)
        canvas.drawString(40, height - 46, "Pares escolhidos para conferência")
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 9)
        noun = "par selecionado" if len(pairs) == 1 else "pares selecionados"
        canvas.drawString(40, height - 65, f"{len(pairs)} {noun} · Lote {batch_id[:12]}")
        canvas.setStrokeColor(BORDER)
        canvas.line(40, height - 77, width - 40, height - 77)
        canvas.line(40, 37, width - 40, 37)
        canvas.drawString(40, 22, "Procurement Intelligence")
        canvas.drawRightString(width - 40, 22, f"Página {doc.page}")

    blocks = []
    for index, (a, b, note) in enumerate(pairs, 1):
        table = Table([[offer_cell(a), offer_cell(b)]], colWidths=[page.width / 2] * 2, splitInRow=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), PAPER),
            ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
            ("LINEBEFORE", (1, 0), (1, -1), 0.5, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 9),
            ("RIGHTPADDING", (0, 0), (-1, -1), 9),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        block = [Paragraph(f"Par {index:02d}", title), table]
        if note:
            block.extend([Spacer(1, 3), Paragraph(f"<b>Observação</b> {pdf_text(note)}", text)])
        blocks.extend([KeepTogether(block), Spacer(1, 11)])

    page.build(blocks, onFirstPage=decorate, onLaterPages=decorate)
    return out.getvalue()

