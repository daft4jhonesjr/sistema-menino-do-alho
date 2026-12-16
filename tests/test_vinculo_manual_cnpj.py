"""Trava de CNPJ no vínculo manual e campo de busca do histórico."""
from __future__ import annotations

import ast
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, StrictUndefined

from services.faturadora import raiz_cnpj_valida, raiz_cnpj_valida_da_venda

_ROOT = Path(__file__).resolve().parents[1]


def _funcoes_vinculo():
    """Carrega só os helpers novos, sem subir o app Flask."""
    arvore = ast.parse((_ROOT / 'routes' / 'documentos.py').read_text(encoding='utf-8'))
    nomes = {'_valor_verdadeiro', '_formatar_raiz_cnpj', '_mensagem_divergencia_cnpj'}
    trechos = [
        ast.get_source_segment((_ROOT / 'routes' / 'documentos.py').read_text(encoding='utf-8'), no)
        for no in arvore.body
        if isinstance(no, ast.FunctionDef) and no.name in nomes
    ]
    ns = {
        'raiz_cnpj_valida': raiz_cnpj_valida,
        'raiz_cnpj_valida_da_venda': raiz_cnpj_valida_da_venda,
    }
    exec('\n\n'.join(trechos), ns)
    return ns


class TestTravaCnpjVinculoManual(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fn = _funcoes_vinculo()

    def test_mensagem_raizes_diferentes(self):
        doc = SimpleNamespace(cnpj='42.900.326/0001-15')
        venda = SimpleNamespace(cliente=SimpleNamespace(cnpj='09.590.382/0001-00'))
        self.assertEqual(
            self.fn['_mensagem_divergencia_cnpj'](doc, venda),
            'CNPJ do documento (42.900.326) diverge do cliente da venda (09.590.382). '
            'Confirme se deseja forçar o vínculo.',
        )

    def test_mesma_raiz_nao_bloqueia(self):
        doc = SimpleNamespace(cnpj='42900326000115')
        venda = SimpleNamespace(cliente=SimpleNamespace(cnpj='42.900.326/0002-00'))
        self.assertIsNone(self.fn['_mensagem_divergencia_cnpj'](doc, venda))

    def test_cnpj_ausente_nao_bloqueia(self):
        doc = SimpleNamespace(cnpj='')
        venda = SimpleNamespace(cliente=SimpleNamespace(cnpj='09.590.382/0001-00'))
        self.assertIsNone(self.fn['_mensagem_divergencia_cnpj'](doc, venda))
        doc_sem_cliente = SimpleNamespace(cnpj='42.900.326/0001-15')
        venda_sem_cnpj = SimpleNamespace(cliente=SimpleNamespace(cnpj=None))
        self.assertIsNone(self.fn['_mensagem_divergencia_cnpj'](doc_sem_cliente, venda_sem_cnpj))

    def test_forcar_flag(self):
        flag = self.fn['_valor_verdadeiro']
        self.assertTrue(flag(True))
        self.assertTrue(flag('true'))
        self.assertTrue(flag(1))
        self.assertFalse(flag(False))
        self.assertFalse(flag('false'))
        self.assertFalse(flag(None))

    def test_formatar_raiz(self):
        fmt = self.fn['_formatar_raiz_cnpj']
        self.assertEqual(fmt('42900326'), '42.900.326')
        self.assertEqual(fmt('09590382'), '09.590.382')


class TestHistoricoBuscaTemplate(unittest.TestCase):
    def test_campo_busca_e_paginacao_preservam_q(self):
        env = Environment(
            loader=ChoiceLoader([
                DictLoader({
                    'base.html': '{% block content %}{% endblock %}{% block scripts %}{% endblock %}',
                }),
                FileSystemLoader(str(_ROOT / 'templates')),
            ]),
            autoescape=True,
            undefined=StrictUndefined,
        )

        def url_for(endpoint, **kw):
            if endpoint != 'historico_atividades':
                return '/historico'
            partes = [f'{chave}={valor}' for chave, valor in kw.items() if valor not in (None, '')]
            return '/historico' + (('?' + '&'.join(partes)) if partes else '')

        env.globals['url_for'] = url_for
        log = SimpleNamespace(
            id=1,
            data_hora=datetime(2026, 10, 26, 15, 0),
            usuario_id=None,
            modulo='DOCUMENTOS',
            acao='VINCULAR',
            descricao='Vinculou documento #1184 (NF: 13070) à Venda #2473 (Cliente: GADELHA).',
            arquivo_anexo=None,
            ip_address=None,
        )
        html = env.get_template('historico.html').render(
            logs=[log],
            mapa_usuarios={},
            pagina=1,
            total_paginas=2,
            total=1,
            modulo_filtro='DOCUMENTOS',
            acao_filtro='VINCULAR',
            usuario_filtro='',
            busca_filtro='13070',
            cliente_id_filtro=9,
            cliente_nome_filtro='CA_RIBEIRO',
            mes_filtro='2026-10',
            todos_usuarios=[],
        )
        self.assertIn('name="busca"', html)
        self.assertIn('name="mes"', html)
        self.assertIn('name="cliente_id"', html)
        self.assertIn('value="2026-10"', html)
        self.assertIn('mes=2026-10', html)
        self.assertIn('value="13070"', html)
        self.assertIn('value="CA_RIBEIRO"', html)
        self.assertIn('value="9"', html)
        self.assertIn('VINCULAR', html)
        self.assertIn('AUTO_VINCULO', html)
        self.assertIn('busca=13070', html)
        self.assertIn('cliente_id=9', html)
        self.assertIn('/api/clientes/buscar', html)
