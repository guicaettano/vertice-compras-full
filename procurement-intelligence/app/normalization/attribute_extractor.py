"""Extração explícita de atributos e normalização do item."""
import re
from decimal import Decimal

from app.models.schemas import ItemData, RawItem
from app.normalization.price_parser import parse_price
from app.normalization.text_normalizer import identity, normalize
from app.normalization.unit_parser import parse_unit

SPECS = {
    "tensao": r"\b(\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)?)\s*v\b",
    "material": r"\b(aco inox(?:idavel)?|inox(?:idavel)?|nitrilic[ao]|aluminio|cobre|nylon|pvc|aco|lat[aã]o)\b",
    "cor": r"\b(branc[ao]|pret[ao]|azul|vermelh[ao]|amarel[ao]|cinza|verde)\b",
    "dimensao": r"\b(\d+(?:[./]\d+)?\s*(?:milimetro|centimetro|polegada))\b",
    "tamanho": r"\btam(?:anho)?\s+(pp|p|m|g|gg|xg|\d+)\b",
    "norma": r"\b((?:iso|din|nbr|astm)\s+[a-z]?\s*\d+)\b",
    "classe": r"\b(cp\s+(?:iii|iv|ii|i|v)(?:\s+[ezf])?(?:\s+(?:25|32|40))?|classe\s+[\w.]+|(?:304|316|430))\b",
    "capacacidade_tecnica": r"\b(\d+(?:\.\d+)?\s*(?:ah|mah|kva|kw|uf))\b",
    "lado": r"\b(esquerd[ao]|direit[ao]|dianteir[ao]|traseir[ao])\b",
    "diametro": r"\b(?:diametro|diam)\s+(\d+(?:[./]\d+)?(?:\s+(?:milimetro|centimetro|polegada))?)\b",
    "dimensoes": r"\b(\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?(?:\s*x\s*\d+(?:\.\d+)?)?)\b",
    "rolamento": r"\b((?:6[0234]|68|69)\d{2}\s*(?:2\s*rsr?|zz|z|rsr?)?(?:\s*c[2345])?)\b",
    "potencia": r"\b(\d+(?:/\d+)?)\s*w\b",
}


def extract_attributes(raw: RawItem) -> ItemData:
    """Conserva a linha original e registra ausências e erros de conversão."""
    text = normalize(raw.descricao)
    warnings: list[str] = []

    def number(value: str | None, name: str) -> Decimal | None:
        try:
            return parse_price(value)
        except ValueError:
            warnings.append(f"{name} inválido")
            return None

    def labeled(pattern: str) -> str | None:
        match = re.search(pattern, raw.descricao, re.IGNORECASE)
        return match[1] if match else None

    source = raw.descricao
    spec_text = normalize(source).replace("tamanho grama", "tamanho g").replace(
        "tamanho metro", "tamanho m").replace("tam grama", "tam g").replace("tam metro", "tam m")
    specs = {key: match[1] for key, pattern in SPECS.items()
             if (match := re.search(pattern, spec_text))}
    for key in ("material", "cor", "lado"):
        if key in specs:
            specs[key] = re.sub(r"^(branc|pret|vermelh|amarel|esquerd|direit|dianteir|traseir|nitrilic)[ao]$", r"\1o", specs[key])
    if specs.get("material") in {"aco inox", "aco inoxidavel", "inoxidavel"}:
        specs["material"] = "inox"
    for key in ("dimensoes", "rolamento"):
        if key in specs:
            specs[key] = re.sub(r"\s+", "", specs[key])
    try:
        unit, pack, content = parse_unit(source, raw.unidade, raw.embalagem, raw.conteudo)
    except ValueError:
        unit, pack, content = None, None, None
        warnings.append("conteúdo de embalagem inválido")
    if unit is None and raw.unidade:
        warnings.append(f"unidade ou conteúdo desconhecido: {raw.unidade}")
    quantity = number(raw.quantidade, "quantidade cotada")
    unit_price = number(raw.preco_unitario, "preço por unidade de venda")
    total = number(raw.preco_total, "preço total")
    if unit_price is None and raw.preco_unitario is None and total is not None and quantity and quantity > 0:
        unit_price = total / quantity
    if unit_price is not None and total is not None and quantity and abs(total - unit_price * quantity) > Decimal("0.01"):
        warnings.append("preço total divergente da quantidade × preço de venda")
    comparable = (unit_price / content if unit_price is not None and content and content > 0
                  and unit and not any("preço" in warning for warning in warnings) else None)
    values = dict(
        codigo_interno=identity(raw.codigo_interno or labeled(r"\bc[oó]d(?:igo)?\.?\s+interno\s*[:#]\s*([\w./-]+)")),
        ean_gtin=raw.ean or labeled(r"\b(?:ean|gtin)\s*[:#-]?\s*(\d{8,14})\b"),
        referencia=identity(raw.referencia or labeled(r"\bref(?:er[eê]ncia)?\.?\s*[:#]\s*([\w./-]+)")),
        marca=identity(raw.marca or labeled(r"\bmarca\s*[:#]\s*([\w-]+)")),
        modelo=identity(raw.modelo or labeled(r"\bmodelo\s*[:#]\s*([\w./-]+)")),
        categoria=identity(raw.categoria), unidade_padronizada=unit, embalagem=pack,
        quantidade_por_embalagem=content, quantidade_cotada=quantity, preco_original=unit_price,
        quantidade_disponivel=number(raw.quantidade_disponivel, "quantidade disponível"),
        preco_unitario_padronizado=comparable, preco_total=total, impostos=raw.impostos,
        frete_rateado=number(raw.frete_rateado, "frete rateado"),
    )
    return ItemData(original=raw, descricao_normalizada=text,
                    especificacoes=specs, ausencias=[key for key, value in values.items() if value is None],
                    avisos=warnings, **values)

