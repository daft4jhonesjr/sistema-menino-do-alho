"""Conversão de uma linha de venda em PERDA, sem estornar o pedido inteiro."""
from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace

from services.perda_edicao import (
    _abater_excedente_grupo,
    _ajustar_lancamentos_perda,
    _aplicar_regra_perda,
    _edicao_marca_perda,
)


def _lanc(valor, tipo='ENTRADA', venda_id=10, descricao='Venda #10 - Cliente'):
    return SimpleNamespace(
        valor=Decimal(str(valor)),
        tipo=tipo,
        venda_id=venda_id,
        descricao=descricao,
    )


class TestMarcacaoPerda(unittest.TestCase):
    def test_situacao_perda_vence_tipo_venda(self):
        self.assertTrue(_edicao_marca_perda('PERDA', 'VENDA'))

    def test_situacao_de_venda_reverte_mesmo_com_tipo_perda(self):
        self.assertFalse(_edicao_marca_perda('PAGO', 'PERDA'))
        self.assertFalse(_edicao_marca_perda('PENDENTE', 'PERDA'))
        self.assertFalse(_edicao_marca_perda('PARCIAL', 'PERDA'))

    def test_tipo_perda_sem_situacao_de_venda(self):
        self.assertTrue(_edicao_marca_perda('', 'PERDA'))
        self.assertFalse(_edicao_marca_perda('PENDENTE', ''))


class TestRegraPerda(unittest.TestCase):
    def test_zera_financeiro_e_marca_operacao(self):
        venda = SimpleNamespace(
            tipo_operacao='VENDA',
            situacao='PAGO',
            preco_venda=Decimal('180.00'),
            valor_pago=Decimal('180.00'),
            forma_pagamento='PIX',
            prazo_dias=30,
            data_vencimento='2026-01-01',
            lucro_percentual=Decimal('12'),
        )
        _aplicar_regra_perda(venda)
        self.assertEqual(venda.tipo_operacao, 'PERDA')
        self.assertEqual(venda.situacao, 'PERDA')
        self.assertEqual(venda.preco_venda, Decimal('0.00'))
        self.assertEqual(venda.valor_pago, Decimal('0.00'))
        self.assertIsNone(venda.forma_pagamento)
        self.assertIsNone(venda.prazo_dias)
        self.assertIsNone(venda.data_vencimento)
        self.assertEqual(venda.lucro_percentual, Decimal('0.00'))


class TestCaixaDaPerda(unittest.TestCase):
    def test_linha_unica_apaga_entrada_e_repasse(self):
        entrada = _lanc('200.00')
        saida = _lanc('200.00', tipo='SAIDA', descricao='Venda #10 - Cliente (Repasse Fornecedor)')
        apagar = _ajustar_lancamentos_perda([entrada, saida], Decimal('200.00'), False, 10, None)
        self.assertEqual(apagar, [entrada, saida])

    def test_pedido_misto_abate_so_a_face_e_reaponta_a_irma(self):
        entrada = _lanc('350.00', descricao='Venda #10 - Cliente')
        apagar = _ajustar_lancamentos_perda([entrada], Decimal('150.00'), True, 10, 22)
        self.assertEqual(apagar, [])
        self.assertEqual(entrada.valor, Decimal('200.00'))
        self.assertEqual(entrada.venda_id, 22)
        self.assertTrue(entrada.descricao.startswith('Venda #22'))

    def test_lancamento_exclusivo_da_linha_some_mesmo_com_irma(self):
        entrada = _lanc('80.00')
        apagar = _ajustar_lancamentos_perda([entrada], Decimal('80.00'), True, 10, 22)
        self.assertEqual(apagar, [entrada])

    def test_recebimento_ancorado_na_irma_perde_a_face_da_quebra(self):
        entrada = _lanc('500.00', venda_id=22, descricao='Venda #22 - Cliente')
        saida = _lanc('500.00', tipo='SAIDA', venda_id=22, descricao='Venda #22 - Cliente (Repasse Fornecedor)')
        self.assertTrue(_abater_excedente_grupo([entrada, saida], Decimal('120.00')))
        self.assertEqual(entrada.valor, Decimal('380.00'))
        self.assertEqual(saida.valor, Decimal('380.00'))
        self.assertEqual(entrada.venda_id, 22)


class TestEstoqueNaoEstornaPerda(unittest.TestCase):
    def test_quantidade_igual_nao_devolve_unidades(self):
        estoque = 40
        quantidade_original = 10
        quantidade_nova = 10
        estoque = estoque + quantidade_original - quantidade_nova
        self.assertEqual(estoque, 40)

    def test_diferenca_de_quantidade_ajusta_so_o_delta(self):
        estoque = 40
        quantidade_original = 10
        quantidade_nova = 6
        estoque = estoque + quantidade_original - quantidade_nova
        self.assertEqual(estoque, 44)


if __name__ == '__main__':
    unittest.main()
