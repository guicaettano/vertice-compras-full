import argparse
import json
import re
import unicodedata
from datetime import datetime
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from openpyxl import Workbook, load_workbook
from playwright.sync_api import Error as BrowserError, sync_playwright


HOME = "https://loja.realduasrodas.com.br/home"
BUSCA_REAL = "https://loja.realduasrodas.com.br/products/search?page=0&size=12&sort=relevance&vehicleSearch=false&compatibleProducts=false&q={termo}"


@dataclass(frozen=True)
class Oferta:
    nome: str
    preco: Decimal
    link: str
    estado: str
    saldo: int | None = None
    minimo: int = 1
    codigo: str = ""
    filial: str = ""


def normalizar(texto):
    texto = unicodedata.normalize("NFKD", str(texto).casefold())
    return " ".join("".join(c for c in texto if not unicodedata.combining(c)).split())


def da_loja(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == urlsplit(HOME).netloc


def ler_itens(caminho, incluir_codigo=False):
    livro = load_workbook(caminho, read_only=True, data_only=True)
    try:
        aba = livro.active
        primeira = next(aba.iter_rows(max_row=1, values_only=True), ())
        cab = [normalizar(c) for c in primeira]
        cab = ["quantidade" if c.rstrip(".") in {"qtd", "qtde"} else c for c in cab]
        if any(cab.count(c) != 1 for c in ["descricao", "quantidade"]):
            raise ValueError("Na primeira linha da aba ativa, use uma coluna Descrição e uma coluna Quantidade, Qtd ou Qtde.")
        if incluir_codigo and cab.count("codigo") > 1:
            raise ValueError("Use apenas uma coluna código.")
        descricao, quantidade = (cab.index(c) for c in ["descricao", "quantidade"])
        coluna_codigo = cab.index("codigo") if incluir_codigo and "codigo" in cab else None
        ultima_coluna = max(descricao, quantidade, coluna_codigo if coluna_codigo is not None else 0)
        linhas = aba.iter_rows(min_row=2, max_col=ultima_coluna + 1, values_only=True)
        for numero, linha in enumerate(linhas, 2):
            desc, qtd = linha[descricao], linha[quantidade]
            codigo = linha[coluna_codigo] if coluna_codigo is not None else None
            if desc is None and qtd is None and codigo is None:
                continue
            valido = isinstance(desc, str) and desc.strip() and re.fullmatch(r"[1-9]\d*(?:\.0+)?", str(qtd))
            item = (numero, str(desc or "").strip(), int(Decimal(str(qtd))) if valido else None)
            if incluir_codigo:
                item += (str(codigo if codigo is not None else "").strip(),)
            yield item
    finally:
        livro.close()


def objetos(dado):
    if isinstance(dado, list):
        for item in dado:
            yield from objetos(item)
    elif isinstance(dado, dict):
        yield dado
        for item in dado.values():
            yield from objetos(item)


def ofertas_json(blocos, pagina):
    for bloco in blocos:
        try:
            dados = json.loads(bloco)
        except (ValueError, TypeError):
            continue
        for prod in objetos(dados):
            tipos = prod.get("@type", [])
            if "Product" not in (tipos if isinstance(tipos, list) else [tipos]):
                continue
            ofertas = prod.get("offers", [])
            for o in ofertas if isinstance(ofertas, list) else [ofertas]:
                if not isinstance(o, dict) or o.get("@type") != "Offer" or o.get("priceCurrency") != "BRL":
                    continue
                try:
                    preco = Decimal(str(o.get("price")))
                    if not preco.is_finite() or preco <= 0 or preco != preco.quantize(Decimal(".01")):
                        continue
                except InvalidOperation:
                    continue
                url = urljoin(pagina, str(o.get("url") or prod.get("url") or ""))
                nome = prod.get("name")
                if not isinstance(nome, str) or not nome.strip() or not da_loja(url):
                    continue
                saldo = o.get("inventoryLevel")
                saldo = saldo.get("value") if isinstance(saldo, dict) else saldo
                saldo = int(str(saldo)) if re.fullmatch(r"\d+", str(saldo)) else None
                yield Oferta(nome, preco, url, str(o.get("availability", "")).rsplit("/", 1)[-1], saldo)


def preco_brl(valor):
    match = re.fullmatch(r"R\$\s*((?:\d{1,3}(?:\.\d{3})+|\d+),\d{2})", valor.strip())
    return Decimal(match[1].replace(".", "").replace(",", ".")) if match else None


def ofertas_real(pagina):
    linhas = pagina.locator("article.product-row:visible").evaluate_all("""cards => cards.map(c => {
        const texto = (seletor) => c.querySelector(seletor)?.textContent.trim() || '';
        const meta = Object.fromEntries([...c.querySelectorAll('.product-meta-item')]
            .map(e => [e.querySelector('dt')?.textContent.trim(), e.querySelector('dd')?.textContent.trim()]));
        return [texto('.product-title'), texto('.price-value'), texto('.stock-select__status'), texto('.stock-select__branch'), meta];
    })""")
    for nome, bruto, estoque, filial, meta in linhas:
        preco = preco_brl(bruto)
        if not nome or preco is None:
            continue
        status = normalizar(estoque)
        saldo = int(status) if re.fullmatch(r"\d+", status) else None
        if saldo is None:
            quantidade = re.fullmatch(r"(\d+)\s+(?:unidades?|pecas?|pc)\s+(?:em estoque|disponiveis?)", status)
            saldo = int(quantidade[1]) if quantidade else None
        estado = estoque
        if status == "disponivel" or saldo:
            estado = "InStock"
        elif status == "indisponivel" or saldo == 0:
            estado = "OutOfStock"
        campos = {normalizar(chave).rstrip(":. "): valor for chave, valor in meta.items()}
        minimo = campos.get("qtd min", "")
        codigo = campos.get("cod", "")
        yield Oferta(nome, preco, pagina.url, estado, saldo, int(minimo) if minimo.isdecimal() else 1, codigo, filial)


def coletar(pagina, url, cfg):
    if not da_loja(url):
        raise ValueError("A busca precisa usar o domínio da loja.")
    resp = pagina.goto(url, wait_until="domcontentloaded", timeout=30000)
    if not da_loja(pagina.url) or (resp and resp.status >= 400):
        raise ValueError("A loja não liberou esta página de busca na sessão.")
    if cfg.get("catalogo_real"):
        pagina.locator("article.product-row:visible").first.wait_for(timeout=10000)
        return list(dict.fromkeys(ofertas_real(pagina)))
    if cfg.get("campo_busca"):
        campo = pagina.locator(cfg["campo_busca"])
        campo.fill(cfg["_descricao"])
        campo.press("Enter")
    if cfg.get("resultado"):
        pagina.locator(cfg["resultado"]).first.wait_for(timeout=10000)
    else:
        try:
            pagina.wait_for_function("""() => [...document.querySelectorAll('script[type="application/ld+json"]')].some(s => s.textContent.includes('"Product"'))""", timeout=5000)
        except BrowserError:
            pass
    if not da_loja(pagina.url):
        raise ValueError("Consulta redirecionada para fora do catálogo.")
    if pagina.locator('input[type=password]:visible').count():
        raise ValueError("A loja solicitou login.")
    seletor = 'script[type="application/ld+json"]'
    ofertas = list(ofertas_json(pagina.locator(seletor).all_text_contents(), pagina.url))
    if cfg.get("cartao"):
        for card in pagina.locator(cfg["cartao"]).all():
            nome = card.locator(cfg["nome"]).inner_text().strip()
            valor = card.locator(cfg["preco"]).inner_text().strip()
            preco = preco_brl(valor)
            href = card.locator(cfg["link"]).get_attribute("href")
            if nome and preco and href:
                link = urljoin(pagina.url, href)
                if da_loja(link) and preco > 0:
                    saldo = None
                    if cfg.get("saldo"):
                        campo = card.locator(cfg["saldo"])
                        valor = campo.inner_text().strip() if campo.count() == 1 else ""
                        saldo = int(valor) if re.fullmatch(r"\d+", valor) else None
                    ofertas.append(Oferta(nome, preco, link, "InStock" if saldo else "", saldo))
    return list(dict.fromkeys(ofertas))


def registrar(abas, item, ofertas, busca, falha="", codigo=""):
    resumo, detalhes = abas
    numero, desc, qtd = item
    hora = datetime.now().astimezone().isoformat(timespec="seconds")
    validas = []
    pendentes = []
    impedimentos = set()
    for oferta in ofertas:
        nome, preco, link, estado, saldo = oferta.nome, oferta.preco, oferta.link, oferta.estado, oferta.saldo
        motivo = "Descrição diferente"
        coincide = normalizar(oferta.codigo) == normalizar(codigo) if codigo else normalizar(nome) == normalizar(desc)
        if coincide:
            if (saldo is not None and saldo < qtd) or estado in {"OutOfStock", "SoldOut", "Discontinued"}:
                motivo = "Saldo insuficiente"
            elif qtd < oferta.minimo:
                motivo = f"Compra mínima de {oferta.minimo}"
            elif preco <= 0:
                motivo = "Sem preço válido"
            elif estado != "InStock" or (saldo is None and qtd != 1):
                motivo = "Disponibilidade da quantidade a confirmar"
                pendentes.append((preco, link))
            else:
                motivo = "Elegível"
                validas.append((preco, link))
            impedimentos.add(motivo)
        escrever(detalhes, [numero, nome, preco if preco > 0 else None, link, estado, saldo, motivo, hora, oferta.minimo, oferta.codigo])
    if validas:
        preco, link = min(validas)
        escrever(resumo, [numero, desc, qtd, "Cotado", preco, preco*qtd, link, busca, hora])
    elif pendentes:
        preco, link = min(pendentes)
        escrever(resumo, [numero, desc, qtd, "Revisar disponibilidade", preco, preco*qtd, link, busca, hora])
    else:
        motivo = falha or ("Revisar candidatos" if ofertas else "Sem oferta legível na página")
        if len(impedimentos) == 1:
            motivo = impedimentos.pop()
        escrever(resumo, [numero, desc, qtd, motivo, None, None, None, busca, hora])


def escrever(aba, valores):
    aba.append(valores)
    for celula in aba[aba.max_row]:
        if celula.data_type == "f":
            celula.data_type = "s"


def executar(args):
    itens = list(ler_itens(args.entrada))
    if not itens:
        raise ValueError("A planilha está vazia.")
    cfg = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else {"busca": BUSCA_REAL, "catalogo_real": True}
    livro = Workbook()
    resumo = livro.active
    resumo.title = "Cotação"
    detalhes = livro.create_sheet("Ofertas")
    resumo.append(["Linha", "Descrição", "Quantidade", "Resultado", "Preço unitário R$", "Subtotal R$", "Oferta", "Busca", "Consultado em"])
    detalhes.append(["Linha", "Descrição ofertada", "Preço R$", "URL", "Disponibilidade", "Saldo", "Avaliação", "Consultado em", "Compra mínima", "Código"])
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(".sessao-loja", channel=args.navegador, headless=False)
        try:
            pagina = ctx.pages[0] if ctx.pages else ctx.new_page()
            pagina.goto(HOME, wait_until="domcontentloaded")
            modelo = HOME if cfg.get("campo_busca") else cfg.get("busca")
            if cfg.get("campo_busca") and not cfg.get("resultado"):
                raise ValueError("Configure resultado com um seletor exclusivo da tela de resultados.")
            if modelo:
                input("Abra o catálogo, entre se necessário e pressione Enter aqui. ")
            else:
                input("Na loja, pesquise a palavra corrente e pressione Enter aqui com os resultados abertos. ")
                if "corrente" not in pagina.url:
                    raise ValueError("A busca não expôs o termo na URL. Informe a rota de pesquisa em --config se a loja oferecer uma.")
                modelo = pagina.url.replace("corrente", "{termo}", 1)
            if not da_loja(modelo) or ("{termo}" not in modelo and not cfg.get("campo_busca")):
                raise ValueError("O modelo de busca deve conter {termo} no endereço HTTPS da loja.")
            for item in itens:
                _, desc, qtd = item
                busca = modelo.replace("{termo}", quote(desc, safe="")) if qtd else ""
                try:
                    ofertas = coletar(pagina, busca, {**cfg, "_descricao": desc}) if qtd else []
                    if qtd:
                        busca = pagina.url
                    registrar((resumo, detalhes), item, ofertas, busca, "" if qtd else "Entrada inválida")
                except (BrowserError, ValueError) as erro:
                    registrar((resumo, detalhes), item, [], busca, f"Falha de consulta: {str(erro).splitlines()[0]}")
                tmp = args.saida.with_suffix(".parcial.xlsx")
                livro.save(tmp)
                tmp.replace(args.saida)
        finally:
            ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Cotação assistida na Real Duas Rodas")
    parser.add_argument("entrada", type=Path)
    parser.add_argument("--saida", type=Path, default=Path("cotacao.xlsx"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--navegador", choices=["msedge", "chrome"], default="msedge")
    args = parser.parse_args()
    if args.saida.exists() or args.saida.with_suffix(".parcial.xlsx").exists() or args.saida.suffix.lower() != ".xlsx":
        parser.error("Escolha um arquivo .xlsx de saída novo.")
    try:
        executar(args)
    except (ValueError, BrowserError, OSError, KeyError) as erro:
        parser.exit(1, f"{erro}\n")
