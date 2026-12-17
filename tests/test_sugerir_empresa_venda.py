"""Sugestão de empresa na Nova Venda: produto, histórico e desempate.

As funções de decisão são carregadas direto do fonte de ``routes/vendas.py``
para o teste não depender do bootstrap do Flask.
"""
from __future__ import annotations

import ast
import os
import unittest
from datetime import date, datetime
from pathlib import Path

_RAIZ = Path(__file__).resolve().parents[1]


def _carregar_escolha():
    arvore = ast.parse((_RAIZ / 'routes' / 'vendas.py').read_text(encoding='utf-8'))
    nomes = {
        '_norm_nome_empresa',
        '_ordinal_data_venda',
        '_escolher_empresa_sugerida',
    }
    nos = [
        no for no in arvore.body
        if isinstance(no, ast.FunctionDef) and no.name in nomes
    ]
    namespace = {'date': date, 'datetime': datetime}
    exec(compile(ast.Module(body=nos, type_ignores=[]), 'escolha', 'exec'), namespace)
    return namespace


_FUNCOES = _carregar_escolha()
_escolher_empresa_sugerida = _FUNCOES['_escolher_empresa_sugerida']
_norm_nome_empresa = _FUNCOES['_norm_nome_empresa']


CANDIDATAS = {
    'ALFA': 'Alfa',
    'BETA': 'Beta',
    'GAMA': 'Gama',
}


class TestEscolhaEmpresaSugerida(unittest.TestCase):
    def test_normaliza_maiusculas_e_espacos_das_pontas(self):
        self.assertEqual(_norm_nome_empresa('  alfa '), 'ALFA')
        self.assertEqual(_norm_nome_empresa(None), '')

    def test_sem_candidata(self):
        self.assertEqual(_escolher_empresa_sugerida({}, 'Alfa', []), (None, None))

    def test_candidata_unica_ignora_historico(self):
        uma = {'ALFA': 'Alfa'}
        historico = [('BETA', 9, date(2026, 12, 1))]
        self.assertEqual(
            _escolher_empresa_sugerida(uma, 'Beta', historico),
            ('Alfa', 'unica'),
        )

    def test_historico_escolhe_quem_tem_mais_pedidos(self):
        historico = [
            ('beta', 2, date(2026, 12, 1)),
            ('ALFA', 5, date(2026, 1, 1)),
        ]
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, 'Gama', historico),
            ('Alfa', 'historico_cliente'),
        )

    def test_empate_na_contagem_usa_a_venda_mais_recente(self):
        historico = [
            ('Alfa', 3, date(2026, 6, 1)),
            ('Beta', 3, datetime(2026, 11, 17, 15, 0)),
        ]
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, 'Gama', historico),
            ('Beta', 'historico_cliente'),
        )

    def test_historico_de_quem_nao_vende_o_tipo_e_ignorado(self):
        historico = [('OUTRA', 20, date(2026, 12, 1))]
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, '  beta ', historico),
            ('Beta', 'lote'),
        )

    def test_sem_historico_prioriza_o_fornecedor_do_lote(self):
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, 'gama', []),
            ('Gama', 'lote'),
        )

    def test_sem_historico_e_sem_lote_valido_usa_ordem_alfabetica(self):
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, 'Nao Cadastrado', None),
            ('Alfa', 'padrao'),
        )

    def test_data_texto_entra_no_desempate(self):
        historico = [
            ('Alfa', 1, '2026-01-02'),
            ('Gama', 1, '2026-08-09'),
        ]
        self.assertEqual(
            _escolher_empresa_sugerida(CANDIDATAS, None, historico),
            ('Gama', 'historico_cliente'),
        )


class TestContratoDaTela(unittest.TestCase):
    def test_rota_esta_no_fonte(self):
        fonte = (_RAIZ / 'routes' / 'vendas.py').read_text(encoding='utf-8')
        self.assertIn(
            "@vendas_bp.route('/api/vendas/sugerir-empresa', methods=['GET'])",
            fonte,
        )
        self.assertIn('query_tenant(Produto)', fonte)
        self.assertIn("'historico_cliente'", fonte)
        self.assertIn('Venda.empresa_id == eid', fonte)
        self.assertIn('Produto.empresa_id == eid', fonte)

    def test_modal_nao_usa_empresa_fixa_nem_dispara_troca_de_produto(self):
        with open(_RAIZ / 'templates' / 'vendas' / 'listar.html', encoding='utf-8') as arquivo:
            modal = arquivo.read()
        inicio = modal.index('function definirEmpresaSemTrocarProduto')
        fim = modal.index('async function sugerirEmpresaPorProduto')
        corpo = modal[inicio:fim]
        self.assertNotIn('dispatchEvent', corpo)
        self.assertNotIn('sincronizarProdutosPorEmpresa()', corpo)
        self.assertIn('/api/vendas/sugerir-empresa', modal)
        self.assertNotIn("preferidas = ['DESTAK', 'PATY']", modal)
        self.assertIn('if (produtoDeEstoqueSelecionado()) sugerirEmpresaPorProduto();', modal)


if __name__ == '__main__':
    unittest.main()
