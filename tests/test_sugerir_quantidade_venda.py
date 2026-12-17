"""Sugestão de quantidade na Nova Venda a partir do histórico do cliente."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

_RAIZ = Path(__file__).resolve().parents[1]


def _carregar():
    arvore = ast.parse((_RAIZ / 'routes' / 'vendas.py').read_text(encoding='utf-8'))
    nomes = {
        '_moda_quantidade_recente',
        '_passo_sugestao_quantidade',
        '_sugestoes_quantidade',
    }
    nos = [
        no for no in arvore.body
        if isinstance(no, ast.FunctionDef) and no.name in nomes
    ]
    namespace = {}
    exec(compile(ast.Module(body=nos, type_ignores=[]), 'qtd', 'exec'), namespace)
    return namespace


_FUNCOES = _carregar()
_moda_quantidade_recente = _FUNCOES['_moda_quantidade_recente']
_sugestoes_quantidade = _FUNCOES['_sugestoes_quantidade']


class TestSugestaoQuantidade(unittest.TestCase):
    def test_sem_historico_nao_tem_moda(self):
        self.assertIsNone(_moda_quantidade_recente([]))
        self.assertIsNone(_moda_quantidade_recente([0, -3, None]))

    def test_moda_e_a_quantidade_mais_frequente(self):
        self.assertEqual(_moda_quantidade_recente([5, 10, 10, 8]), 10)

    def test_empate_fica_com_a_compra_mais_recente(self):
        # A lista chega da mais nova para a mais antiga.
        self.assertEqual(_moda_quantidade_recente([8, 4, 8, 4]), 8)
        self.assertEqual(_moda_quantidade_recente([4, 8, 4, 8]), 4)

    def test_base_pequena_anda_de_um_em_um(self):
        self.assertEqual(_sugestoes_quantidade(1), [1, 2, 3])
        self.assertEqual(_sugestoes_quantidade(2), [1, 2, 3])
        self.assertEqual(_sugestoes_quantidade(4), [3, 4, 5])

    def test_base_dez_gera_cinco_dez_e_quinze(self):
        self.assertEqual(_sugestoes_quantidade(10), [5, 10, 15])

    def test_base_alta_abre_o_passo(self):
        self.assertEqual(_sugestoes_quantidade(20), [15, 20, 25])
        self.assertEqual(_sugestoes_quantidade(40), [30, 40, 50])

    def test_tres_valores_unicos_e_positivos(self):
        for base in (1, 3, 5, 6, 15, 16, 39, 80):
            opcoes = _sugestoes_quantidade(base)
            self.assertEqual(len(opcoes), 3, base)
            self.assertEqual(opcoes, sorted(set(opcoes)))
            self.assertTrue(all(item >= 1 for item in opcoes))
            self.assertIn(base, opcoes)


class TestContratoQuantidade(unittest.TestCase):
    def test_rota_filtra_a_empresa_logada(self):
        fonte = (_RAIZ / 'routes' / 'vendas.py').read_text(encoding='utf-8')
        self.assertIn(
            "@vendas_bp.route('/api/vendas/sugerir-quantidade', methods=['GET'])",
            fonte,
        )
        self.assertIn('Venda.empresa_id == eid', fonte)
        self.assertIn('Produto.empresa_id == eid', fonte)
        self.assertIn(".limit(limite)", fonte)

    def test_modal_tem_chips_sem_submit(self):
        modal = (_RAIZ / 'templates' / 'vendas' / 'listar.html').read_text(encoding='utf-8')
        self.assertIn('id="sugestoes-qtd-container"', modal)
        self.assertIn('/api/vendas/sugerir-quantidade', modal)
        self.assertIn("btn.type = 'button'", modal)
        self.assertIn("new Event('input'", modal)
        self.assertIn('sugerirQuantidadePorHistorico();', modal)


if __name__ == '__main__':
    unittest.main()
