import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook
from playwright.sync_api import BrowserType

from agente import HOME, executar
from argparse import Namespace


class CotacaoTest(unittest.TestCase):
    def test_cotacao_com_catalogo_simulado(self):
        produtos = []
        for nome, preco, saldo in [
            ("Corrente 428", 35, 8), ("Corrente 428", 15, 1),
            ("Corrente 420", 12, 8), ("Corrente 428", 37, 2),
        ]:
            produtos.append({
                "@type": "Product", "name": nome, "offers": {
                    "@type": "Offer", "priceCurrency": "BRL", "price": preco,
                    "availability": "https://schema.org/InStock",
                    "inventoryLevel": {"value": saldo}, "url": f"/produto/{preco}",
                },
            })
        html = '<script type="application/ld+json">' + json.dumps(produtos) + '</script>'
        with tempfile.TemporaryDirectory() as pasta:
            raiz = Path(pasta)
            args = Namespace(entrada=raiz/"itens.xlsx", saida=raiz/"saida.xlsx",
                             config=raiz/"loja.json", navegador="msedge")
            livro = Workbook()
            for linha in [("descrição", "quantidade"), ("Corrente 428", 2), ("Pneu", 1), ("Outro", 0)]:
                livro.active.append(linha)
            livro.save(args.entrada)
            args.config.write_text(json.dumps({"busca": HOME + "?q={termo}"}))
            original = BrowserType.launch_persistent_context

            def iniciar(browser, perfil, **kwargs):
                ctx = original(browser, raiz/"perfil", channel="msedge", headless=True)
                ctx.route("**/*", lambda r: r.fulfill(content_type="text/html", body=html))
                return ctx

            with patch.object(BrowserType, "launch_persistent_context", iniciar), patch("builtins.input"):
                executar(args)
            resultado = load_workbook(args.saida)
            linhas = list(resultado.active.values)
            self.assertEqual(linhas[1][3:6], ("Cotado", 35, 70))
            self.assertEqual(linhas[2][3], "Revisar candidatos")
            self.assertEqual(linhas[3][3], "Entrada inválida")
            self.assertEqual(resultado["Ofertas"].max_row, 9)
            resultado.close()
