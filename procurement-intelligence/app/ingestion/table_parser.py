"""Mapeamento de tabelas extraídas para o esquema de uma oferta."""
import re

from app.ingestion.extraction_profiles import Profile
from app.models.schemas import MappingInput, RawItem
from app.normalization.text_normalizer import fold, normalize

ALIASES = {
    "descricao": ("descricao", "produto", "descricao do produto", "item descricao"),
    "codigo": ("codigo", "sku", "codigo produto"),
    "codigo_interno": ("codigo interno",),
    "referencia": ("numero da peca", "ref", "referencia", "codigo fabricante"),
    "ean": ("ean", "gtin", "ean gtin", "codigo de barras"),
    "marca": ("marca", "fabricante"), "modelo": ("modelo",),
    "categoria": ("categoria",), "unidade": ("unidade", "um"), "aplicacao": ("aplicacao", "modelo veiculo"),
    "embalagem": ("embalagem", "apresentacao"), "conteudo": ("conteudo", "qtd por embalagem"),
    "quantidade": ("qtd", "qtde", "quantidade", "qtde pedida"),
    "quantidade_disponivel": ("qtde disponivel", "qtd disponivel", "estoque disponivel"),
    "preco_unitario": ("preco imp", "preco unitario", "valor unitario", "vl unitario", "preco"),
    "preco_total": ("total", "preco total", "valor total"),
    "impostos": ("impostos", "ipi"), "frete_rateado": ("frete rateado",),
}
IGNORED = frozenset({"", "-", "--", "---", "—"})


def clean(value: str | None) -> str | None:
    """Remove marcadores de ausência sem transformar valores válidos."""
    return value.strip() if value is not None and value.strip() not in IGNORED else None


def header(row: list[str | None]) -> dict[str, int]:
    """Identifica colunas pelos sinônimos conhecidos."""
    cells = [normalize(cell or "") for cell in row]
    # "Peça" é unidade na descrição de venda, mas é parte do nome desta coluna.
    for index, cell in enumerate(row):
        if re.fullmatch(r"numero\s+da\s+peca", fold(cell or "").strip()):
            cells[index] = "numero da peca"
    return {field: cells.index(name) for field, names in ALIASES.items()
            if (name := next((alias for alias in names if alias in cells), None))}


def parse_table(rows: list[list[str | None]], page: int, profile: Profile | None,
                mapping: MappingInput, offset: int = 0) -> list[RawItem]:
    """Mantém descrição, células originais e localização da ficha."""
    columns = mapping.colunas or (profile.colunas if profile else {})
    start = mapping.primeiras_linhas if mapping.colunas else 0
    if not columns:
        for index, row in enumerate(rows[:10]):
            possible = header(row)
            if "descricao" in possible and {"preco_unitario", "preco_total"} & possible.keys():
                columns, start = possible, index + 1
                break
    elif not mapping.colunas and profile and profile.cabecalho:
        if not rows or "descricao" not in header(rows[0]):
            return []
        start = 1
    output = []
    first_required = max(columns.get("descricao", 0), min(columns.get("preco_unitario", float("inf")),
                                                           columns.get("preco_total", float("inf"))))
    for index, row in enumerate(rows[start:], start + offset + 1):
        if len(row) <= first_required:
            continue
        values = {field: clean(row[column]) if column < len(row) else None
                  for field, column in columns.items()}
        description = values.get("descricao")
        if not description or normalize(description) in {"total", "subtotal", "descricao", "produto"}:
            continue
        if profile and profile.colunas and not mapping.colunas and not values.get("codigo"):
            continue
        if profile:
            for field in profile.juntar:
                if value := values.get(field):
                    values[field] = re.sub(r"\n\s*", "", value)
            if profile.referencia_por_codigo and not values.get("referencia"):
                code = values.get("codigo")
                brand = values.get("marca")
                if code and brand and code.casefold() in description.casefold():
                    values["referencia"] = code
        output.append(RawItem.model_validate({**values, "page": page, "row": index, "raw": row}))
    return output

