"""Contrato de leitura do portal, sem rede ou sessão real."""
import unittest
from decimal import Decimal
from urllib.parse import urljoin
from unittest.mock import MagicMock, patch

import cotacao_web as portal
from agente import Oferta


class PortalTest(unittest.TestCase):
    def test_expiracao_interrompe_leitura(self):
        page = MagicMock(url=urljoin(portal.HOME, "/auth/login"))
        page.goto.return_value.status = 200
        with self.assertRaisesRegex(TimeoutError, "Sessão expirada"):
            portal.consultar(page, "abc", {}, None)
        page.locator.assert_not_called()

    def test_pagina_sem_evidencia(self):
        page = MagicMock(url=portal.HOME)
        page.goto.return_value.status = 200
        page.locator.return_value.first.wait_for.side_effect = portal.BrowserTimeout("timeout")
        with self.assertRaisesRegex(ValueError, "Saldo desconhecido"):
            portal.consultar(page, "abc", {}, None)

    def test_sessao_revogada(self):
        page = MagicMock(url=portal.HOME)
        page.goto.return_value.status = 403
        with self.assertRaises(TimeoutError):
            portal.consultar(page, "abc", {}, None)

    def test_ofertas_incompletas(self):
        page = MagicMock(url=portal.HOME)
        page.goto.return_value.status = 200
        with patch.object(portal, "ofertas_real", return_value=[]):
            with self.assertRaisesRegex(ValueError, "comprovar"):
                portal.consultar(page, "abc", {}, None)

    def test_saldo_incerto_fica_como_evidencia_sem_subtotal(self):
        offer = Oferta("Cabo", Decimal("5"), portal.HOME, "InStock",
                              codigo="001", filial="Matriz")
        item = portal.resultado_item((1, "Cabo", 1, "001"), [offer], portal.HOME, "")
        self.assertTrue(item["requiresReview"])
        self.assertIsNone(item["subtotal"])
        self.assertIsNone(item["offers"][0]["balance"])
        self.assertFalse(item["offers"][0]["verifiedStock"])
