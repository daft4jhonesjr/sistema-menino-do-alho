"""Métricas da Entrada de Produtos para lote PEDIDO e estoque físico."""
from __future__ import annotations

import os
import unittest
from decimal import Decimal

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from models import Produto, Venda


def _produto(**kwargs):
    base = dict(
        tipo='BACALHAU',
        nacionalidade='N/A',
        marca='N/A',
        tamanho='S/N',
        fornecedor='LACERDA',
        caminhoneiro='PEDIDO',
        preco_custo=Decimal('0.00'),
        quantidade_entrada=0,
        estoque_atual=0,
        nome_produto='BACALHAU LACERDA',
    )
    base.update(kwargs)
    return Produto(**base)


def _venda(produto, *, preco, quantidade, percentual=None, tipo='VENDA'):
    venda = Venda(
        preco_venda=Decimal(str(preco)),
        quantidade_venda=quantidade,
        tipo_operacao=tipo,
        lucro_percentual=None if percentual is None else Decimal(str(percentual)),
        empresa_faturadora='LACERDA',
        situacao='PENDENTE',
    )
    produto.vendas.append(venda)
    return venda


class TestMetricasEntradaPedido(unittest.TestCase):
    def test_pedido_comissao_1_porcento(self):
        produto = _produto()
        _venda(produto, preco='195.00', quantidade=50, percentual='1')

        metricas = produto.metricas_entrada()

        self.assertEqual(metricas['valor_total'], Decimal('9750.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('97.5000'))
        self.assertEqual(metricas['faturamento_realizado'], Decimal('9750.00'))
        self.assertEqual(metricas['margem'], 1.0)
        self.assertEqual(produto.lucro_realizado(), Decimal('97.5000'))

    def test_pedido_soma_vendas_vinculadas(self):
        produto = _produto(caminhoneiro=' pedido ')
        _venda(produto, preco='1000.00', quantidade=5, percentual='1')
        _venda(produto, preco='4750.00', quantidade=1, percentual='1')

        metricas = produto.metricas_entrada()

        self.assertEqual(metricas['valor_total'], Decimal('9750.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('97.5000'))
        self.assertEqual(metricas['margem'], 1.0)

    def test_custo_zero_com_venda_usa_faturamento(self):
        produto = _produto(caminhoneiro='JOAO', preco_custo=Decimal('0.00'))
        _venda(produto, preco='9750.00', quantidade=1, percentual='1')

        metricas = produto.metricas_entrada()

        self.assertTrue(produto.eh_item_pedido())
        self.assertEqual(metricas['valor_total'], Decimal('9750.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('97.50'))
        self.assertEqual(metricas['margem'], 1.0)

    def test_perda_nao_entra_no_faturamento(self):
        produto = _produto()
        _venda(produto, preco='195.00', quantidade=50, percentual='1')
        _venda(produto, preco='195.00', quantidade=10, percentual='1', tipo='PERDA')

        metricas = produto.metricas_entrada()

        self.assertEqual(metricas['faturamento_realizado'], Decimal('9750.00'))
        self.assertEqual(metricas['valor_total'], Decimal('9750.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('97.5000'))
        self.assertEqual(metricas['margem'], 1.0)

    def test_estoque_fisico_mantem_custo_vezes_quantidade(self):
        produto = _produto(
            caminhoneiro='ALEXANDRE',
            preco_custo=Decimal('80.00'),
            quantidade_entrada=100,
            estoque_atual=40,
            fornecedor='DESTAK',
            nome_produto='ALHO 7',
        )
        _venda(produto, preco='120.00', quantidade=60)

        metricas = produto.metricas_entrada()

        self.assertFalse(produto.eh_item_pedido())
        self.assertEqual(metricas['quantidade_entrada'], 100)
        self.assertEqual(metricas['valor_total'], Decimal('8000.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('2400.00'))
        self.assertEqual(metricas['faturamento_realizado'], Decimal('7200.00'))
        self.assertEqual(metricas['margem'], 33.3)

    def test_estoque_fisico_sem_venda_margem_zero(self):
        produto = _produto(
            caminhoneiro='ALEXANDRE',
            preco_custo=Decimal('80.00'),
            quantidade_entrada=20,
            estoque_atual=20,
        )

        metricas = produto.metricas_entrada()

        self.assertEqual(metricas['valor_total'], Decimal('1600.00'))
        self.assertEqual(metricas['lucro_realizado'], Decimal('0'))
        self.assertEqual(metricas['margem'], 0.0)

    def test_custo_zero_sem_venda_nao_vira_pedido(self):
        produto = _produto(
            caminhoneiro='ALEXANDRE',
            preco_custo=Decimal('0.00'),
            quantidade_entrada=4,
            estoque_atual=4,
        )

        metricas = produto.metricas_entrada()

        self.assertFalse(produto.eh_item_pedido())
        self.assertEqual(metricas['valor_total'], Decimal('0.00'))
        self.assertEqual(metricas['margem'], 0.0)


if __name__ == '__main__':
    unittest.main()
