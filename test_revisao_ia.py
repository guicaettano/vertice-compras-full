import json
import unittest
from unittest.mock import patch

import httpx
from langchain_openai import ChatOpenAI

from revisao_ia import analisar


class RevisaoTest(unittest.TestCase):
    def comparar(self, evidencia, indice=5):
        item = {"pedido": "Corrente Riffel 94L", "codigo": "", "quantidade": 2,
                "ofertas": [{"oferta": 5, "titulo": "Corrente Riffel", "motivo": "Descrição diferente"}]}

        def responder(request):
            body = json.loads(request.content)
            self.assertEqual(body["response_format"]["type"], "json_schema")
            self.assertEqual(json.loads(body["messages"][1]["content"]), item)
            nota = {"oferta": indice, "evidencia": evidencia, "pendencia": "Confirme os 94 elos."}
            return httpx.Response(200, json={
                "id": "teste", "object": "chat.completion", "created": 1, "model": "gpt-4.1-mini",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps({"observacoes": [nota]})}}],
            })

        with httpx.Client(transport=httpx.MockTransport(responder)) as cliente:
            def modelo(**kwargs):
                return ChatOpenAI(http_client=cliente, api_key="teste-simulado", **kwargs)

            with patch("revisao_ia.ChatOpenAI", modelo):
                return analisar(item)

    def test_preserva_indice_da_oferta(self):
        resultado = self.comparar("Corrente Riffel")
        self.assertEqual(resultado["observacoes"][0]["oferta"], 5)

    def test_rejeita_evidencia_inventada(self):
        with self.assertRaises(ValueError):
            self.comparar("94 elos garantidos")

    def test_rejeita_indice_inexistente(self):
        with self.assertRaises(ValueError):
            self.comparar("Corrente Riffel", 0)
