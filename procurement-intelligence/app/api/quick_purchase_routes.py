"""Recebe a demanda e as cotações da compra rápida."""
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any

import pdfplumber
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.api import dependencies
from app.config import Settings
from app.ingestion.pdf_extractor import Extracted, extract
from app.models.schemas import Terms
from app.pricing.quick_purchase import Quote, load_demand, plan

router = APIRouter()
Config = Annotated[Settings, Depends(dependencies.settings)]


def read_pdf(upload: UploadFile, max_bytes: int) -> tuple[str, bytes]:
    name = Path((upload.filename or "").replace(chr(92), "/")).name
    if not name.casefold().endswith(".pdf") or len(name) > 255:
        raise HTTPException(422, "Envie arquivos com extensão .pdf.")
    data = upload.file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, f"O arquivo {name} excede o limite de tamanho.")
    return name, data


def demand_pdf(data: bytes) -> str:
    try:
        with pdfplumber.open(BytesIO(data)) as document:
            if len(document.pages) > 30:
                raise HTTPException(422, "O PDF do pedido pode ter até 30 páginas.")
            pages = [page.extract_text() for page in document.pages]
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, "O PDF do pedido está inválido ou ilegível.") from exc
    if not pages or any(not (page or "").strip() for page in pages):
        raise HTTPException(422, "Use um PDF de pedido pesquisável ou cole o texto da lista.")
    return "\n".join(pages)


def read_quotes(
    settings: Settings, cotacoes: list[UploadFile], fornecedores: list[str], *, total_limit: int | None = None,
) -> Iterator[tuple[Quote, bytes]]:
    """Lê cotações e mantém os documentos ao alcance de quem precisa preservá-los."""
    if not 1 <= len(cotacoes) <= 10 or len(fornecedores) != len(cotacoes):
        raise HTTPException(422, "Envie de 1 a 10 cotações com um fornecedor por arquivo.")
    names = [name.strip() for name in fornecedores]
    if any(not name or len(name) > 150 for name in names):
        raise HTTPException(422, "Informe um nome de fornecedor de até 150 caracteres para cada arquivo.")
    return extract_quotes(settings, cotacoes, names, total_limit)


def extract_quotes(
    settings: Settings, files: list[UploadFile], suppliers: list[str], total_limit: int | None,
) -> Iterator[tuple[Quote, bytes]]:
    total_bytes = 0
    with TemporaryDirectory(prefix="compra-rapida-") as folder:
        path = Path(folder) / "cotacao.pdf"
        for supplier, upload in zip(suppliers, files, strict=True):
            filename, data = read_pdf(upload, settings.max_pdf_bytes)
            total_bytes += len(data)
            if total_limit is not None and total_bytes > total_limit:
                raise HTTPException(413, f"Os PDFs excedem o limite de {total_limit // (1024 * 1024)} MB por proposta.")
            path.write_bytes(data)
            try:
                extracted = extract(path)
            except ValueError as exc:
                extracted = Extracted(termos=Terms(), itens=[], paginas=[], avisos=[str(exc)])
            yield Quote(supplier, filename, extracted), data


@router.post("/api/compra-rapida")
def quick_purchase(
    settings: Config,
    cotacoes: Annotated[list[UploadFile], File()],
    fornecedores: Annotated[list[str], Form()],
    pedido: Annotated[str | None, Form(max_length=100_000)] = None,
    pedido_pdf: Annotated[UploadFile | None, File()] = None,
) -> dict[str, Any]:
    """Monta o rascunho em uma operação, sem gravar no catálogo."""
    if bool(pedido and pedido.strip()) == bool(pedido_pdf):
        raise HTTPException(422, "Informe o pedido como texto ou PDF.")
    quotes = read_quotes(settings, cotacoes, fornecedores)
    if pedido_pdf:
        _, contents = read_pdf(pedido_pdf, settings.max_pdf_bytes)
        demand = load_demand(demand_pdf(contents), pdf=True)
    else:
        demand = load_demand(pedido or "")
    return plan(demand, [quote for quote, _ in quotes], settings)
