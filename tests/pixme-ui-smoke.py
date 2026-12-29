"""Execute após o build NETLIFY=true. Simula Pixme e APIs sem usar credenciais reais."""
import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from playwright.sync_api import Error, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HOST = "http://127.0.0.1:3182"
PARENT = "https://usepixme.netlify.app"
SITE = "https://vertice.test"


def smoke(page):
    errors, uploads, analyses = [], [], []
    job_id = "a" * 32
    polls, explanations, priorities = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(12000)
    parent = """
    <script>
      function send(accessToken){
        document.querySelector('iframe').contentWindow.postMessage(
          {type:'pixme:procurement-session',accessToken}, 'https://vertice.test');
      }
      addEventListener('message',e=>{
        if(e.data.type==='vertice:procurement-ready') send('teste.sessao.token');
      });
    </script>
    <iframe width="980" height="800" src="https://vertice.test/compras?aba=vendas"></iframe>
    """

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.url == PARENT + "/analise-demanda":
            return route.fulfill(content_type="text/html", body=parent)
        if not req.url.startswith(SITE + "/"):
            return route.abort()
        if not path.startswith("/api/"):
            response = page.request.get(HOST + req.url[len(SITE):])
            return route.fulfill(response=response)
        assert path.startswith("/api/pixme/demanda/"), path
        assert req.headers["authorization"] == "Bearer teste.sessao.token"
        if path.endswith("/pixme/lojas"):
            return route.fulfill(json={"lojas": ["rr-motos", "rr-autopecas"]})
        if path.endswith("/configuracoes"):
            return route.fulfill(json={})
        if path.endswith("/estoque"):
            return route.fulfill(json={"itens": [], "pagina": 1})
        if path.endswith("/ciclos/analisar"):
            return analyses.append(route)
        if path.endswith("/ciclos/analises/" + job_id):
            assert req.url.endswith("?loja_id=rr-motos&pagina=1")
            polls.append(route)
            if len(polls) == 1:
                return route.fulfill(json={"id": job_id, "status": "executando"})
            return route.fulfill(json={
                "id": job_id, "status": "concluida", "pagina": 1, "total_paginas": 1, "total_linhas": 2,
                "resultado": {"loja_id": "rr-motos", "filtros": {"janela_dias": 365}, "linhas": [{
                    "sku": "001", "descricao": "Filtro Motos", "quantidade": 3,
                    "vendas_periodo": 6, "saldo": 1, "alvo": 4, "unidade": "UN",
                    "consumo_medio": 0.04, "unidade_demanda_nao_validada": True,
                    "situacao": "reposicao_necessaria",
                    "resultado_cobertura": {"adaptativa": {
                        "giro": "medio", "janela_dias": 180, "vendas_30": 2, "vendas_90": 4,
                        "vendas_180": 6, "vendas_365": 7, "pesos": [0.4, 0.35, 0.25],
                    }},
                }, {
                    "sku": "002", "descricao": "Peça sem histórico", "quantidade": 0,
                    "saldo": 0, "alvo": 0, "situacao": "dados_insuficientes",
                }]},
            })
        if path.endswith("/prioridades"):
            assert req.method == "POST" and req.url.endswith("?loja_id=rr-motos")
            return priorities.append(route)
        if path.endswith("/explicacoes"):
            assert req.method == "POST" and req.headers["content-type"] == "application/json"
            return explanations.append(route)
        if path.endswith("/cotacoes/comparar"):
            assert req.url.endswith("?loja_id=rr-autopecas")
            assert "multipart/form-data; boundary=" in req.headers["content-type"]
            assert req.post_data_buffer.count(b'name="cotacoes"') == 2
            assert req.post_data_buffer.count(b'name="fornecedores"') == 2
            return uploads.append(route)
        raise AssertionError(req.url)

    page.route("**/*", respond)
    page.goto(SITE + "/compras?agentes=1")
    expect(page.get_by_role("link", name="Abrir no Pixme")).to_have_attribute("href", PARENT + "/analise-demanda")
    page.goto(PARENT + "/analise-demanda")
    frame = page.frame_locator("iframe")
    nav = frame.locator(".mvp-nav button")
    expect(nav).to_have_text(["Análise de demanda", "Comparar preços"])
    with page.expect_request("**/ciclos/analisar"):
        frame.get_by_role("button", name="Analisar demanda", exact=True).click()
    assert analyses[0].request.post_data_json["janela_dias"] == 365
    expect(nav.last).to_be_disabled()
    motos = frame.get_by_role("tab", name="R&R Motos")
    auto = frame.get_by_role("tab", name="R&R Autopeças")
    expect(auto).to_be_disabled()
    expect(motos).to_be_disabled()
    analyses[0].fulfill(status=503, json={"detail": "Falha simulada"})
    expect(frame.get_by_text("Falha simulada")).to_be_visible()
    with page.expect_request("**/ciclos/analisar"):
        frame.get_by_role("button", name="Analisar demanda", exact=True).click()
    with page.expect_request("**/ciclos/analises/*"):
        analyses[1].fulfill(status=202, json={"id": job_id, "status": "pendente"})
    expect(auto).to_be_disabled()
    expect(frame.get_by_text("Filtro Motos")).to_be_visible(timeout=12000)
    assert len(polls) == 2
    expect(auto).to_be_enabled()
    frame.get_by_text("6 em 180 dias", exact=True).click()
    expect(frame.get_by_text("Giro médio")).to_be_visible()
    expect(frame.get_by_text("1 a 30 dias · 40%")).to_be_visible()
    expect(frame.get_by_text("O histórico de vendas pode estar incompleto.", exact=False)).to_be_visible()
    expect(frame.get_by_text("Confira a equivalência", exact=False)).to_be_visible()
    assert not priorities
    prioritize = frame.get_by_role("button", name="Priorizar compras com GPT-6 Luna")
    with page.expect_request("**/prioridades?loja_id=rr-motos"):
        prioritize.click()
    assert priorities[0].request.post_data_json == {"itens": [{
        "situacao": "reposicao_necessaria", "saldo": 1, "alvo": 4, "quantidade": 3,
        "vendas_periodo": 6, "unidade_pendente": True, "janela_dias": 180, "consumo_medio": 0.04,
    }]}
    expect(frame.get_by_role("button", name="Selecionando prioridades…")).to_be_disabled()
    priorities[0].fulfill(json={"indices": [1], "origem": "luna", "motivos": ["Item inválido"]})
    expect(frame.get_by_text("A seleção de prioridades está incompleta.", exact=False)).to_be_visible()
    with page.expect_request("**/prioridades?loja_id=rr-motos"):
        prioritize.click()
    priorities[1].fulfill(json={"indices": [0], "origem": "luna", "motivos": ["Saldo abaixo do alvo"]})
    expect(frame.get_by_text("Prioridades do GPT-6 Luna", exact=True)).to_be_visible()
    expect(frame.get_by_text("Saldo abaixo do alvo", exact=True)).to_be_visible()
    frame.get_by_role("combobox", name="Mostrar").select_option("compra")
    expect(frame.get_by_text("Saldo abaixo do alvo", exact=True)).to_have_count(0)
    explain = frame.get_by_role("button", name="Explicar com GPT-6 Luna")
    expect(explain).to_be_visible()
    expect(frame.get_by_text("você envia à OpenAI", exact=False)).to_be_visible()
    assert not explanations
    with page.expect_request("**/explicacoes?loja_id=rr-motos"):
        explain.click()
    assert explanations[0].request.post_data_json == {
        "agente": "demanda", "situacao": "reposicao_necessaria", "unidade_pendente": True,
        "janela_dias": 180, "consumo_medio": 0.04,
        "saldo": 1, "alvo": 4, "quantidade": 3, "vendas_periodo": 6,
    }
    expect(frame.get_by_role("button", name="Gerando explicação…")).to_be_disabled()
    explanations[0].fulfill(status=503, json={"detail": "GPT-6 Luna indisponível"})
    expect(frame.get_by_text("GPT-6 Luna indisponível")).to_be_visible()
    expect(frame.get_by_role("row").filter(has_text="Filtro Motos").get_by_text("3", exact=True)).to_be_visible()
    with page.expect_request("**/explicacoes?loja_id=rr-motos"):
        explain.click()
    retry = frame.get_by_role("button", name="Tentar de novo com GPT-6 Luna")
    summary = frame.get_by_text("Resumo automático do Vértice")
    explanations.pop().fulfill(json={"resumo": "Reposição sugerida de 3."})
    expect(summary).to_be_visible()
    expect(frame.get_by_text("Reposição sugerida de 3.", exact=False)).to_be_visible()
    assert len(explanations) == 1
    with page.expect_request("**/explicacoes?loja_id=rr-motos"):
        retry.click()
    explanations.pop().fulfill(status=429, json={
        "detail": "O GPT-6 Luna atingiu o limite de uso.", "resumo": "Saldo atual de 1. Reposição sugerida de 3."
    })
    expect(frame.get_by_text("O GPT-6 Luna atingiu o limite de uso.")).to_be_visible()
    expect(summary).to_be_visible()
    expect(frame.get_by_text("Saldo atual de 1.", exact=False)).to_be_visible()
    expect(retry).to_be_enabled()
    assert len(explanations) == 1
    with page.expect_request("**/explicacoes?loja_id=rr-motos"):
        retry.click()
    expect(frame.get_by_role("button", name="Gerando explicação…")).to_be_disabled()
    expect(summary).to_be_visible()
    explanations[1].fulfill(json={"explicacao": "Teste de demanda"})
    expect(summary).to_have_count(0)
    expect(frame.get_by_text("O GPT-6 Luna atingiu o limite de uso.")).to_have_count(0)
    expect(frame.get_by_text("Teste de demanda", exact=False)).to_be_visible()
    expect(frame.get_by_text("GPT-6 Luna", exact=True)).to_be_visible()
    auto.click()
    expect(frame.get_by_text("Teste de demanda", exact=False)).to_have_count(0)
    expect(frame.get_by_text("Filtro Motos")).to_have_count(0)
    motos.click()
    expect(frame.get_by_text("Filtro Motos")).to_be_visible()
    auto.click()
    nav.last.click()
    store = frame.get_by_role("combobox", name="Loja", exact=True)
    expect(store).to_have_value("rr-autopecas")
    store.select_option("rr-motos")
    store.select_option("rr-autopecas")
    files = frame.get_by_label("Arquivos de cotação")
    files.set_input_files([{"name": "grande.csv", "mimeType": "text/csv", "buffer": b"a" * 4194304}])
    expect(frame.get_by_text("Reduza os arquivos.", exact=False)).to_be_visible()
    files.set_input_files([{"name": name + ".csv", "mimeType": "text/csv", "buffer": b"produto;preco\nA;10"}
                           for name in ("um", "dois")])
    for name in ("um", "dois"):
        frame.get_by_label("Fornecedor de " + name + ".csv").fill(name)
    submit = frame.get_by_role("button", name="Comparar cotações")
    offer = {"item_id": "123", "fornecedor": "Fornecedor confidencial", "moeda": "BRL",
             "descricao_original": "Filtro", "preco_por_unidade_venda": 10, "quantidade_cotada": "5"}
    order = {"fornecedor": "Fornecedor confidencial", "itens": [{
        "oferta": offer, "ofertas": [offer, {**offer, "item_id": "456", "preco_por_unidade_venda": 20}],
        "comparacao": {"base_comparacao": "preco_unitario", "melhor_custo_comparado": "10.00",
                       "economia_percentual": "0.5"},
    }]}
    result = {"fornecedores": [order], "avisos": ["Resultado de teste"], "documentos_com_condicoes": [],
              "pendencias": [{"produto": "Freio", "ofertas": [offer], "motivo": "Sem concorrente"}]}
    for attempt in range(3):
        with page.expect_request("**/cotacoes/comparar?*"):
            submit.click()
        expect(nav.first).to_be_disabled()
        expect(store).to_be_disabled()
        expect(submit).to_be_disabled()
        expect(frame.get_by_text("Resultado de teste")).to_have_count(0)
        expect(frame.get_by_text("Teste de comparação", exact=False)).to_have_count(0)
        if attempt == 0:
            uploads[0].fulfill(json=result)
            expect(frame.get_by_text("Resultado de teste")).to_be_visible()
            expect(store).to_be_enabled()
            expect(frame.get_by_text("você envia à OpenAI", exact=False)).to_be_visible()
            assert len(explanations) == 2
            with page.expect_request("**/explicacoes?loja_id=rr-autopecas"):
                explain.click()
            assert explanations[2].request.post_data_json == {
                "agente": "comparacao", "pendente": False, "total_ofertas": 2,
                "base_comparacao": "preco_unitario", "melhor_custo_comparado": 10,
                "quantidade_cotada": 5, "economia_percentual": 0.5,
            }
            explanations.pop().fulfill(json={"resumo": "O melhor preço anunciado foi 10."})
            expect(summary).to_be_visible()
            expect(frame.get_by_text("O melhor preço anunciado foi 10.", exact=False)).to_be_visible()
            with page.expect_request("**/explicacoes?loja_id=rr-autopecas"):
                retry.click()
            explanations[2].fulfill(json={"explicacao": "Teste de comparação"})
            expect(summary).to_have_count(0)
            expect(frame.get_by_text("Teste de comparação", exact=False)).to_be_visible()
            expect(frame.get_by_text("GPT-6 Luna", exact=True)).to_be_visible()
            frame.get_by_text("1 item a conferir").click()
            frame.get_by_text("Freio", exact=True).click()
            with page.expect_request("**/explicacoes?loja_id=rr-autopecas"):
                explain.click()
            assert explanations[3].request.post_data_json == {
                "agente": "comparacao", "pendente": True, "total_ofertas": 1,
            }
        elif attempt == 1:
            with suppress(Error):
                explanations[3].fulfill(json={"explicacao": "Resposta obsoleta"})
            uploads[1].fulfill(status=503, json={"detail": "Falha na nova comparação"})
            expect(frame.get_by_text("Resposta obsoleta", exact=False)).to_have_count(0)
            expect(frame.get_by_text("Falha na nova comparação")).to_be_visible()
            expect(frame.get_by_text("Resultado de teste")).to_have_count(0)
            expect(submit).to_be_enabled()
        else:
            page.evaluate("send(null)")
            expect(frame.get_by_text("Entre no Pixme para consultar o Vértice.")).to_be_visible()
            with suppress(Error):
                uploads[2].fulfill(json=result)
            page.evaluate("send('teste.sessao.token')")
            expect(files).to_be_visible()
            expect(frame.get_by_text("Resultado de teste")).to_have_count(0)
            expect(frame.get_by_label("Fornecedor de um.csv")).to_have_count(0)
            expect(nav.first).to_be_enabled()
    nav.first.click()
    motos.click()
    with page.expect_request("**/ciclos/analisar"):
        frame.get_by_role("button", name="Analisar demanda", exact=True).click()
    analyses[2].fulfill(status=202, json={"id": job_id, "status": "pendente"})
    with page.expect_request("**/explicacoes?loja_id=rr-motos"):
        explain.click()
    with page.expect_request("**/prioridades?loja_id=rr-motos"):
        prioritize.click()
    page.evaluate("send(null)")
    expect(frame.get_by_text("Entre no Pixme para consultar o Vértice.")).to_be_visible()
    with suppress(Error):
        explanations[4].fulfill(json={"explicacao": "Resposta de outra sessão"})
    with suppress(Error):
        priorities[2].fulfill(json={"indices": [0], "origem": "luna", "motivos": ["Prioridade obsoleta"]})
    page.evaluate("send('teste.sessao.token')")
    expect(motos).to_be_visible()
    expect(frame.get_by_text("Resposta de outra sessão", exact=False)).to_have_count(0)
    expect(frame.get_by_text("Prioridade obsoleta", exact=False)).to_have_count(0)
    expect(frame.get_by_text("Filtro Motos")).to_have_count(0)
    assert not errors, errors
    print("OK: Pixme simulado, análise, comparação, explicações GPT-6 Luna, upload e revogação de sessão")


if __name__ == "__main__":
    server = subprocess.Popen(["node", "node_modules/next/dist/bin/next", "start", "-H", "127.0.0.1", "-p", "3182"],
                              cwd=ROOT, env={**os.environ, "NETLIFY": "true", "PIXME_FRAME_ORIGIN": PARENT})
    try:
        for _ in range(60):
            if server.poll() is not None:
                raise RuntimeError("Servidor indisponível")
            with suppress(OSError):
                with urlopen(HOST + "/compras", timeout=2):
                    break
            time.sleep(0.5)
        else:
            raise TimeoutError(HOST)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            try:
                smoke(browser.new_page())
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=15)
