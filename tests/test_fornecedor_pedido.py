"""Fornecedor PEDIDO fica fora dos totais a receber, sem nome fixo."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from sqlalchemy import column
from sqlalchemy.dialects import postgresql, sqlite

from services.fornecedor_pedido import (
    chaves_faturadora,
    expr_eh_fornecedor_pedido,
    faturadora_eh_pedido,
    nomes_fornecedores_pedido,
)
from services.vencimento_boleto import montar_blocos_vencidos


class TestComparacaoPedido(unittest.TestCase):
    def test_chaves_ignoram_sentinela_e_caixa(self):
        self.assertEqual(chaves_faturadora('  nenhum '), frozenset())
        self.assertEqual(chaves_faturadora(None), frozenset())
        self.assertIn('ARMAZEM LACERDA', chaves_faturadora('  armazem   lacerda '))

    def test_casa_nome_exato_e_nao_estoque(self):
        nomes = chaves_faturadora('Armazem Lacerda')
        self.assertTrue(faturadora_eh_pedido('armazem lacerda', nomes))
        self.assertFalse(faturadora_eh_pedido('DESTAK', nomes))
        self.assertFalse(faturadora_eh_pedido('NENHUM', nomes))
        self.assertFalse(faturadora_eh_pedido('Armazem Lacerda', frozenset()))

    def test_apelido_curto_entra_quando_o_conjunto_tem_o_nome(self):
        nomes = chaves_faturadora('COMERCIAL PATY IMPORTACAO LTDA')
        self.assertIn('PATY', nomes)
        self.assertTrue(faturadora_eh_pedido('PATY', nomes))
        self.assertTrue(faturadora_eh_pedido('comercial paty ltda', nomes))

    def test_empresa_invalida_nao_consulta(self):
        self.assertEqual(nomes_fornecedores_pedido(0), frozenset())
        self.assertEqual(nomes_fornecedores_pedido(-3), frozenset())
        self.assertEqual(nomes_fornecedores_pedido('x'), frozenset())

    @patch('services.fornecedor_pedido.db')
    def test_consulta_so_a_empresa_informada(self, mock_db):
        mock_db.session.query.return_value.filter.return_value.filter.return_value.all.return_value = [
            ('Armazem Lacerda',),
        ]
        nomes = nomes_fornecedores_pedido(9)
        self.assertTrue(faturadora_eh_pedido('ARMAZEM LACERDA', nomes))
        self.assertFalse(faturadora_eh_pedido('OUTRO', nomes))
        mock_db.session.query.return_value.filter.assert_called()

    def test_sql_vazio_e_falso_e_com_nome_filtra(self):
        vazio = expr_eh_fornecedor_pedido(column('empresa_faturadora'), frozenset())
        sql_vazio = str(vazio.compile(dialect=sqlite.dialect())).lower()
        self.assertTrue(sql_vazio in ('0', 'false') or 'false' in sql_vazio)

        cheio = expr_eh_fornecedor_pedido(
            column('empresa_faturadora'),
            frozenset({'ARMAZEM LACERDA'}),
        )
        sql = str(cheio.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
        self.assertIn('ARMAZEM LACERDA', sql)
        self.assertNotIn('PATY', sql)

    def test_sql_com_paty_no_conjunto_aceita_razao_longa(self):
        expr = expr_eh_fornecedor_pedido(
            column('empresa_faturadora'),
            frozenset({'PATY'}),
        )
        sql = str(expr.compile(dialect=postgresql.dialect(), compile_kwargs={'literal_binds': True}))
        self.assertIn('PATY', sql)
        self.assertIn('LIKE', sql.upper())


class TestBlocosVencidosIgnoramPedido(unittest.TestCase):
    def test_subtotal_nao_soma_fornecedor_pedido(self):
        pedidos = [
            {
                'forma_pagamento': 'BOLETO',
                'total_saldo_devedor': 100,
                'eh_fornecedor_pedido': False,
            },
            {
                'forma_pagamento': 'BOLETO',
                'total_saldo_devedor': 400,
                'eh_fornecedor_pedido': True,
            },
        ]
        blocos, soma = montar_blocos_vencidos(pedidos)
        self.assertEqual(len(blocos), 1)
        self.assertEqual(len(blocos[0]['pedidos']), 2)
        self.assertEqual(blocos[0]['subtotal'], 100)
        self.assertEqual(soma, 100)


if __name__ == '__main__':
    unittest.main()
