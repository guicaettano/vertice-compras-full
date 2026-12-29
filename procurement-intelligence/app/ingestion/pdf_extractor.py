"""Extração auditável com pdfplumber e fallback Camelot."""
import logging
import re
from io import BytesIO
from pathlib import Path
from typing import Any

import pdfplumber
from pydantic import BaseModel

from app.ingestion.extraction_profiles import Profile, profiles
from app.ingestion.table_parser import ALIASES, parse_table
from app.models.schemas import MappingInput, RawItem, Terms

logger = logging.getLogger(__name__)
DATE = r"\d{2}/\d{2}/\d{4}"
COMMON_TERMS = {
    "fornecedor": r"(?:^|\n)\s*(?:Fornecedor|Empresa)\s*:\s*([^\n]+)",
    "data_cotacao": rf"(?:Data(?: da cota[çc][ãa]o)?|Emiss[ãa]o)\s*:\s*({DATE})",
    "validade": rf"(?:Validade|V[áa]lido at[ée])\s*:\s*({DATE})",
    "frete": r"(?:^|\n)\s*Frete\s*:\s*([^\n]+)",
    "impostos": r"(?:^|\n)\s*Impostos\s*:\s*([^\n]+)",
    "condicoes_pagamento": r"(?:^|\n)\s*(?:Pagamento|Condi[çc][ãa]o de Pagamento)\s*:\s*([^\n]+)",
    "prazo_entrega": r"(?:^|\n)\s*Prazo(?: de entrega)?\s*:\s*([^\n]+)",
    "moeda": r"(?:^|\n)\s*Moeda\s*:\s*(BRL|USD|EUR)\b",
}


class Extracted(BaseModel):
    termos: Terms
    itens: list[RawItem]
    paginas: list[str]
    avisos: list[str]
    perfil: str | None = None


def page_rows(page: Any, profile: Profile | None) -> list[list[list[str | None]]]:
    """Recupera células de borda quando a grade omite a primeira ou última célula."""
    tables = page.find_tables()
    if not profile or not profile.limites_x:
        return [table.extract() for table in tables]
    output = []
    words = page.extract_words()
    for table in tables:
        if len(table.rows) < 3 or max(len(row.cells) for row in table.rows) != len(profile.limites_x) - 1:
            continue
        grid = []
        for row in table.rows:
            row_words = [word for word in words if row.bbox[1] <= (word["top"] + word["bottom"]) / 2 < row.bbox[3]]
            cells = [
                " ".join(word["text"] for word in row_words if left <= (word["x0"] + word["x1"]) / 2 < right) or None
                for left, right in zip(profile.limites_x, profile.limites_x[1:])
            ]
            grid.append(cells)
        output.append(grid)
    return output


def extract(path: Path, mapping: MappingInput | None = None) -> Extracted:
    """Extrai páginas, itens e condições, guardando falhas por página."""
    mapping = mapping or MappingInput()
    allowed = ALIASES.keys()
    if mapping.colunas and ("descricao" not in mapping.colunas or
                            any(key not in allowed or index < 0 for key, index in mapping.colunas.items()) or
                            not {"preco_unitario", "preco_total"} & mapping.colunas.keys()):
        raise ValueError("Mapeamento requer descrição e preço unitário ou total, com índices a partir de zero")
    available = profiles()
    if mapping.perfil and mapping.perfil not in available:
        raise ValueError("Perfil de extração desconhecido")
    items: list[RawItem] = []
    warnings: list[str] = []
    fallback_source: bytes | None = None
    try:
        with pdfplumber.open(path) as pdf:
            pages = [page.extract_text(layout=True) or "" for page in pdf.pages]
            text = "\n".join(pages)
            profile = available.get(mapping.perfil or "") or next(
                (profile for profile in available.values() if profile.detectar
                 and re.search(profile.detectar, text, re.I)), None)
            for idx, page in enumerate(pdf.pages, 1):
                rows: list[RawItem] = []
                for settings in (None, {"vertical_strategy": "text", "horizontal_strategy": "text"}):
                    grids = page_rows(page, profile) if settings is None else (
                        page.extract_tables(settings) if not profile or not profile.colunas else [])
                    offset = 0
                    for grid in grids:
                        rows.extend(parse_table(grid, idx, profile, mapping, offset))
                        offset += len(grid)
                    if rows:
                        break
                if not rows and (mapping.colunas or re.search(r"(?i)pre[çc]o|unit[áa]rio|valor", pages[idx - 1])):
                    for flavor in ("lattice", "stream"):
                        try:
                            import camelot

                            if fallback_source is None:
                                fallback_source = path.read_bytes()
                            offset = 0
                            with BytesIO(fallback_source) as source:
                                tables = camelot.read_pdf(source, pages=str(idx), flavor=flavor, split_text=True)
                            for table in tables:
                                grid = table.df.values.tolist()
                                rows.extend(parse_table(grid, idx, profile, mapping, offset))
                                offset += len(grid)
                            if rows:
                                break
                        except ImportError as exc:
                            logger.info("Camelot indisponível na página %s: %s", idx, type(exc).__name__)
                            break
                        except Exception as exc:
                            logger.info("Camelot %s falhou na página %s: %s", flavor, idx, type(exc).__name__)
                    if not rows:
                        warnings.append(f"Página {idx}: tabela de itens não identificada")
                items.extend(rows)
    except Exception as exc:
        raise ValueError(f"PDF inválido ou ilegível ({type(exc).__name__})") from exc
    if not items:
        warnings.append("Nenhuma linha de item localizada. Confira o mapeamento ou o texto do PDF.")
    patterns = COMMON_TERMS | (profile.termos if profile else {})
    terms: dict[str, Any] = {
        field: match[1].strip() for field, pattern in patterns.items()
        if (match := re.search(pattern, text, re.I | re.M))
    }
    if profile:
        terms.update(profile.constantes)
    if "moeda" not in terms and re.search(r"R\$\s*\d", text):
        terms["moeda"] = "BRL"
    if "moeda" in terms:
        terms["moeda"] = terms["moeda"].upper()
    if delivery := re.fullmatch(r"(\d+)\s+dias?(?:\s+(?:úteis|uteis))?", terms.get("prazo_entrega", ""), re.I):
        terms["prazo_dias"] = int(delivery[1])
    payment = terms.get("condicoes_pagamento", "")
    if single_payment := re.fullmatch(r"(?:boleto\s*\(1x\)\s*)?(\d+)(?:\s+dias?)?", payment, re.I):
        terms["pagamento_dias"] = int(single_payment[1])
    terms["observacoes"] = list(dict.fromkeys(
        line.strip() for line in text.splitlines()
        if re.search(r"estoque/frete:|despesas acess[oó]rias:|pre[çc]os marcados|icms retido", line, re.I)
    ))
    if mapping.termos:
        terms.update(mapping.termos.model_dump(exclude_unset=True))
    for item in items:
        if item.preco_unitario is None and item.preco_total is None:
            warnings.append(f"Página {item.page}, linha {item.row}: preço ausente")
    return Extracted(termos=Terms.model_validate(terms), itens=items, paginas=pages,
                     avisos=warnings, perfil=profile.nome if profile else None)

