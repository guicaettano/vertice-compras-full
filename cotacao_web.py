import json
import sys
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import quote, urlsplit

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright

from agente import BUSCA_REAL, HOME, da_loja, ler_itens, ofertas_real, registrar, escrever


CAMPO_BUSCA = 'input[aria-label="Buscar por produtos"]:visible'
LINHAS = "article.product-row:visible"
MAX_PAGINAS = 5


def gravar(pasta, estado):
    tmp = pasta / "resultado.tmp"
    tmp.write_text(json.dumps(estado, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(pasta / "resultado.json")


def navegar(page, busca):
    resposta = page.goto(busca, wait_until="domcontentloaded", timeout=30000)
    if resposta and resposta.status in (401, 403):
        raise TimeoutError("Acesso ao catálogo interrompido. Confira a sessão antes de retomar.")
    if not resposta or resposta.status >= 400 or not da_loja(page.url):
        raise ValueError("A loja não liberou a consulta.")


def aguardar_catalogo(page, estado, pasta):
    try:
        page.locator(CAMPO_BUSCA).first.wait_for(timeout=4500)
    except BrowserTimeout:
        estado["status"] = "login"
        gravar(pasta, estado)
        try:
            page.locator(CAMPO_BUSCA).first.wait_for(timeout=180000)
        except BrowserTimeout:
            raise TimeoutError("O login não foi concluído em três minutos.") from None
    estado["status"] = "running"
    gravar(pasta, estado)


def consultar(page, termo, estado, pasta, max_paginas=MAX_PAGINAS):
    primeira = BUSCA_REAL.replace("{termo}", quote(termo, safe=""))
    ofertas = []
    assinaturas = set()
    for numero in range(max_paginas):
        busca = primeira.replace("page=0", f"page={numero}", 1)
        navegar(page, busca)
        if urlsplit(page.url).path.startswith("/auth/"):
            raise TimeoutError("Sessão expirada. Entre novamente para retomar a consulta.")
        try:
            page.locator(LINHAS).first.wait_for(timeout=7000)
        except BrowserTimeout:
            if urlsplit(page.url).path.startswith("/auth/"):
                raise TimeoutError("Sessão expirada durante a consulta.") from None
            else:
                raise ValueError("Consulta incompleta. Saldo desconhecido.") from None
        pagina = list(ofertas_real(page))
        if not pagina:
            raise ValueError("Não foi possível comprovar as ofertas da página.")
        assinatura = tuple((o.codigo, o.nome, o.preco, o.filial) for o in pagina)
        if assinatura in assinaturas:
            break
        assinaturas.add(assinatura)
        ofertas.extend(pagina)
        if page.locator(LINHAS).count() < 12:
            break
    return ofertas, primeira


def busca_alternativa(descricao):
    palavras = descricao.split()
    if len(palavras) < 3:
        return ""
    modificadores = {"DIANT", "TRAS", "DIR", "ESQ", "SUP", "INF", "LAT"}
    parte = [p for p in palavras if p.upper().rstrip(".") not in modificadores][:3]
    termo = " ".join(parte)
    return termo if len(parte) >= 2 and termo != " ".join(palavras) else ""


def resultado_item(item, ofertas, busca, falha):
    livro = Workbook()
    detalhes = livro.create_sheet()
    numero, desc, qtd, codigo = item
    dados_item = (numero, desc, qtd)
    registrar((livro.active, detalhes), dados_item, ofertas, busca, falha, codigo)
    candidatos = []
    comprovadas = []
    for oferta, row in zip(ofertas, detalhes.values):
        comprovada = oferta.saldo is not None and bool(oferta.filial and oferta.codigo)
        if comprovada:
            comprovadas.append(oferta)
        candidatos.append({
            "title": oferta.nome, "code": oferta.codigo, "price": row[2],
            "url": oferta.link, "stock": oferta.estado, "balance": oferta.saldo,
            "reason": row[6] if comprovada else "Confirme saldo, filial e código",
            "branch": oferta.filial, "minimum": oferta.minimo,
            "observedAt": row[7], "verifiedStock": comprovada,
        })
    motivo = falha or ("Revisar disponibilidade" if candidatos and not comprovadas else "")
    decisao = livro.create_sheet()
    registrar((decisao, livro.create_sheet()), dados_item, comprovadas, busca, motivo, codigo)
    resumo = next(decisao.values)
    return {
        "supplier": "Real Duas Rodas", "scope": "resultados exibidos",
        "requiresReview": resumo[3] != "Cotado" or len(comprovadas) != len(candidatos),
        "line": numero, "description": desc, "quantity": qtd, "code": codigo,
        "status": resumo[3], "unitPrice": resumo[4], "subtotal": resumo[5],
        "url": resumo[6], "searchUrl": busca, "searchedAt": resumo[8], "offers": candidatos,
    }


def executar(pasta):
    estado = {"status": "running", "total": 0, "rows": []}
    try:
        itens = list(ler_itens(pasta / "entrada.xlsx", incluir_codigo=True))
        if not itens:
            raise ValueError("A planilha está vazia.")
        if len(itens) > 200:
            raise ValueError("Envie até 200 itens por planilha.")
        estado["total"] = len(itens)
        gravar(pasta, estado)
        with sync_playwright() as pw:
            contexto = pw.chromium.launch_persistent_context(".sessao-loja", channel="msedge", headless=False)
            try:
                pagina = contexto.pages[0] if contexto.pages else contexto.new_page()
                navegar(pagina, HOME)
                aguardar_catalogo(pagina, estado, pasta)
                for item in itens:
                    _, desc, qtd, codigo = item
                    ofertas, busca, falha = [], "", ""
                    if qtd:
                        try:
                            ofertas, busca = consultar(pagina, codigo or desc, estado, pasta)
                            alternativa = busca_alternativa(desc) if not ofertas and not codigo else ""
                            if alternativa:
                                novas, outra_busca = consultar(pagina, alternativa, estado, pasta, max_paginas=1)
                                if novas:
                                    ofertas, busca = novas, outra_busca
                        except (BrowserError, ValueError):
                            ofertas = []
                            if pagina.is_closed():
                                raise ValueError("A janela da loja foi fechada durante a consulta.") from None
                            falha = "Falha na consulta. Confira a sessão da loja."
                    else:
                        falha = "Entrada inválida"
                    estado["rows"].append(resultado_item(item, ofertas, busca, falha))
                    gravar(pasta, estado)
            finally:
                contexto.close()
        estado["status"] = "done"
    except (ValueError, TimeoutError) as erro:
        estado.update(status="error", error=str(erro))
    except Exception as erro:
        print(erro, file=sys.stderr)
        estado.update(status="error", error="Falha ao ler o Excel ou abrir o Edge. Confira o arquivo e a instalação do agente.")
    gravar(pasta, estado)


def exportar():
    dados = json.load(sys.stdin)
    livro = Workbook()
    resumo = livro.active
    resumo.title = "Cotação"
    detalhes = livro.create_sheet("Ofertas")
    resumo.append(["Linha", "Descrição", "Código", "Quantidade", "Resultado", "Preço unitário R$", "Subtotal R$", "Decisão", "Consulta",
                   "Candidatos com preço", "Menor preço candidato R$", "Maior preço candidato R$"])
    detalhes.append(["Linha", "Oferta", "Código", "Preço R$", "Filial", "Estoque", "Saldo", "Mínimo", "Motivo", "Consulta"])
    for item in dados["rows"]:
        decisao = dados["decisions"].get(str(item["line"]), {})
        indice = decisao.get("offer")
        escolhida = item["offers"][indice] if isinstance(indice, int) else None
        dispensada = decisao.get("label") == "Dispensado"
        preco = escolhida["price"] if escolhida else (None if dispensada else item["unitPrice"])
        preco = Decimal(str(preco)) if preco is not None else None
        subtotal = preco * item["quantity"] if preco is not None and item["quantity"] else None
        faixa = item.get("candidatePrices")
        resultado = "Revisar aplicação" if faixa and item["status"] == "Revisar candidatos" else item["status"]
        decisao_texto = "Aprovado após conferência" if decisao.get("manual") else decisao.get("label")
        consulta = (escolhida or item).get("url") or item.get("searchUrl") or next((o["url"] for o in item["offers"] if o["url"]), None)
        escrever(resumo, [item["line"], item["description"], item["code"], item["quantity"], resultado, preco, subtotal, decisao_texto, consulta,
                          faixa["count"] if faixa else 0, faixa["minimum"] if faixa else None, faixa["maximum"] if faixa else None])
        for o in item["offers"]:
            escrever(detalhes, [item["line"], o["title"], o["code"], Decimal(str(o["price"])) if o["price"] is not None else None,
                                o["branch"], o["stock"], o["balance"], o["minimum"], o["reason"], o["url"]])
    for aba, monetarias in [(resumo, ("F", "G", "K", "L")), (detalhes, ("D",))]:
        for coluna in monetarias:
            for celula in aba[coluna][1:]:
                celula.number_format = '"R$" #,##0.00'
    for aba in livro:
        aba.freeze_panes = "A2"
        aba.auto_filter.ref = aba.dimensions
        for i, celulas in enumerate(aba.columns, 1):
            aba.column_dimensions[get_column_letter(i)].width = min(55, max(12, max(len(str(c.value or "")) for c in celulas) + 3))
    buffer = BytesIO()
    livro.save(buffer)
    sys.stdout.buffer.write(buffer.getvalue())


if __name__ == "__main__":
    if sys.argv[1] == "exportar":
        exportar()
    else:
        executar(Path(sys.argv[1]))
