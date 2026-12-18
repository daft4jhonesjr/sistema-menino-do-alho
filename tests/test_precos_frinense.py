"""Leitura e comparativo da tabela Frinense, sem subir o Flask."""
from __future__ import annotations

import ast
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from services.precos_frinense import (
    ImagemInvalida,
    MENSAGEM_SEM_CHAVE,
    VisaoIndisponivel,
    diferenca_reais,
    extrair_nome_curto,
    ler_precos_da_imagem,
    limpar_nome_cliente,
    montar_prompt,
    normalizar_data,
    normalizar_leitura,
    preco_comparavel,
    provedor_visao,
    sanitizar_para_salvar,
    schema_publico,
    visao_configurada,
)

_RAIZ = Path(__file__).resolve().parents[1]


class TestPrecoFrinense(unittest.TestCase):
    def test_schema_tem_os_cortes_e_as_colunas(self):
        esquema = schema_publico()
        self.assertEqual(esquema['limiar_pacote'], 28)
        self.assertEqual(esquema['fatores_pacote']['20x500g'], 0.5)
        self.assertEqual(esquema['fatores_pacote']['25x400g'], 0.4)
        secoes = {s['id']: s for s in esquema['secoes']}
        jerked = [c['nome'] for c in secoes['jerkedbeef']['cortes']]
        self.assertEqual(
            jerked,
            [
                'PONTA DE AGULHA',
                'DIANTEIRO',
                'TRASEIRO',
                'CUPIM',
                'PEITO/2PELOS',
                'LAGARTO PLANO',
                'COXÃO PALETA',
            ],
        )
        paleta = next(c for c in secoes['jerkedbeef']['cortes'] if c['nome'] == 'COXÃO PALETA')
        self.assertEqual([e['id'] for e in paleta['embalagens']], ['1x30kg', '3x10kg', '6x5kg'])
        maxbeef = [c['nome'] for c in secoes['maxbeef']['cortes']]
        self.assertEqual(
            maxbeef,
            ['PONTA DE AGULHA', 'DIANTEIRO', 'PEITO', 'TRASEIRO', 'ROJÃO 2X5KG'],
        )
        rojao = secoes['maxbeef']['cortes'][-1]
        self.assertEqual(rojao['embalagens'][0]['rotulo'], 'Preço único')
        self.assertEqual(rojao['embalagens'][0]['id'], '1x30kg')
        ponta = secoes['maxbeef']['cortes'][0]
        self.assertEqual([e['id'] for e in ponta['embalagens']], ['1x30kg', '6x5kg'])

    def test_tabela_frinense_aceita_apelidos_e_descarta_coluna_indevida(self):
        leitura = normalizar_leitura({
            'data_tabela': '18/12/2026',
            'jerkedbeef': {
                'LARGATO PLANO': {'6x5kk': '29,90', '1x30kg': 28.5},
                'COXÃO PALETA': {'1x30kg': 27, '20x500g': 10},
            },
            'maxbeef': {'ROJÃO 2X5KG': 33.4},
            'SECAO_INVALIDA': {'DIANTEIRO': {'1x30kg': 99}},
        }, 'frinense')
        self.assertEqual(leitura['data_tabela'], '2026-12-18')
        dados = leitura['dados']
        self.assertAlmostEqual(dados['jerkedbeef']['LAGARTO PLANO']['6x5kg'], 29.9)
        self.assertAlmostEqual(dados['jerkedbeef']['LAGARTO PLANO']['1x30kg'], 28.5)
        self.assertEqual(list(dados['jerkedbeef']['COXÃO PALETA']), ['1x30kg'])
        self.assertAlmostEqual(dados['maxbeef']['ROJÃO 2X5KG']['1x30kg'], 33.4)
        self.assertNotIn('SECAO_INVALIDA', dados)

    def test_pedido_do_cliente_mapeia_as_linhas_do_erp(self):
        leitura = normalizar_leitura({
            'cliente_nome': 'Empresa: 001 Jns Comercio de Alimentos Ltda',
            'itens': [
                {'descricao': 'Charque Kg Dianteiro', 'bruto_unit': 32.5, 'unidade': 'kg'},
                {'descricao': 'Charque 400g Dianteiro', 'bruto_unit': '18,00'},
                {'descricao': 'Charque 500g Traseiro L.P.', 'bruto_unit': 23.05},
                {'descricao': 'Charque Kg Cupim', 'bruto_unit': 36},
                {'descricao': 'Jerked Beef Kg P.A 2x5', 'bruto_unit': 31.2},
                {'descricao': 'Charque 1kg Cupim', 'bruto_unit': 40},
                {'descricao': 'Largato Plano 6x5kk', 'bruto_unit': 30},
                {'descricao': 'Maxbeef Dianteiro 6x5kg', 'bruto_unit': 29},
            ],
        }, 'cliente')
        self.assertEqual(leitura['cliente_nome'], 'JNS')
        dados = leitura['dados']
        self.assertEqual(dados['jerkedbeef']['DIANTEIRO']['1x30kg']['valor'], 32.5)
        self.assertEqual(dados['jerkedbeef']['DIANTEIRO']['1x30kg']['modo'], 'kg')
        pacote_400 = dados['jerkedbeef']['DIANTEIRO']['25x400g']
        self.assertEqual(pacote_400['valor'], 18)
        self.assertEqual(pacote_400['modo'], 'pacote')
        self.assertEqual(dados['jerkedbeef']['TRASEIRO']['20x500g']['valor'], 23.05)
        self.assertEqual(dados['jerkedbeef']['TRASEIRO']['20x500g']['modo'], 'pacote')
        self.assertEqual(dados['jerkedbeef']['CUPIM']['1x30kg']['valor'], 36)
        self.assertEqual(dados['jerkedbeef']['PONTA DE AGULHA']['1x30kg']['valor'], 31.2)
        self.assertEqual(dados['jerkedbeef']['CUPIM']['1kg']['valor'], 40)
        self.assertEqual(dados['jerkedbeef']['LAGARTO PLANO']['6x5kg']['valor'], 30)
        self.assertEqual(dados['maxbeef']['DIANTEIRO']['6x5kg']['valor'], 29)
        self.assertNotIn('6x5kg', dados['jerkedbeef'].get('DIANTEIRO', {}))

    def test_pacote_vira_preco_por_kg_e_a_diferenca_muda_de_sinal(self):
        self.assertAlmostEqual(
            preco_comparavel({'valor': 18, 'modo': 'auto'}, '25x400g'),
            45,
        )
        self.assertAlmostEqual(
            preco_comparavel({'valor': 23.05, 'modo': 'auto'}, '20x500g'),
            46.1,
        )
        self.assertAlmostEqual(
            preco_comparavel({'valor': 32, 'modo': 'auto'}, '25x400g'),
            32,
        )
        self.assertAlmostEqual(
            preco_comparavel({'valor': 18, 'modo': 'kg'}, '25x400g'),
            18,
        )
        self.assertAlmostEqual(
            preco_comparavel({'valor': 40, 'modo': 'pacote'}, '20x500g'),
            80,
        )
        self.assertAlmostEqual(
            diferenca_reais(40, {'valor': 18, 'modo': 'pacote'}, '25x400g'),
            5,
        )
        self.assertAlmostEqual(
            diferenca_reais(50, {'valor': 45, 'modo': 'kg'}, '1x30kg'),
            -5,
        )

    def test_salvamento_preserva_modo_kg_e_remove_lixo(self):
        limpo = sanitizar_para_salvar({
            'jerkedbeef': {
                'DIANTEIRO': {'25x400g': {'valor': 18, 'modo': 'kg'}},
            },
            'HACK': {'DIANTEIRO': {'1x30kg': 10}},
        }, 'cliente')
        celula = limpo['jerkedbeef']['DIANTEIRO']['25x400g']
        self.assertEqual(celula['modo'], 'kg')
        self.assertEqual(celula['valor'], 18)
        self.assertNotIn('HACK', limpo)
        self.assertIsNone(normalizar_data('32/13/2026'))
        self.assertEqual(normalizar_data('2026-12-18'), '2026-12-18')
        self.assertEqual(limpar_nome_cliente('  jns  '), 'jns')
        self.assertEqual(
            extrair_nome_curto('Empresa: 001 Jns Comercio de Alimentos Ltda'),
            'JNS',
        )

    def test_sem_chave_nao_tenta_ler_a_imagem(self):
        with patch.dict(os.environ, {'GEMINI_API_KEY': '', 'OPENAI_API_KEY': ''}, clear=False):
            self.assertFalse(visao_configurada())
            with self.assertRaises(VisaoIndisponivel) as ctx:
                ler_precos_da_imagem(b'nao-e-imagem', 'frinense')
        self.assertIn('GEMINI_API_KEY', str(ctx.exception))
        self.assertIn('Render', str(ctx.exception))
        self.assertEqual(str(ctx.exception), MENSAGEM_SEM_CHAVE)

    def test_gemini_tem_prioridade_e_tipo_invalido_nao_consulta_a_rede(self):
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'abc', 'OPENAI_API_KEY': 'def'}):
            self.assertEqual(provedor_visao()[0], 'gemini')
        with self.assertRaises(ImagemInvalida):
            ler_precos_da_imagem(b'x', 'outro')

    def test_prompt_cita_os_apelidos_e_os_exemplos_do_pedido(self):
        frinense = montar_prompt('frinense')
        self.assertIn('6x5kk', frinense)
        self.assertIn('LARGATO PLANO', frinense)
        self.assertIn('JSON', frinense)
        cliente = montar_prompt('cliente')
        self.assertIn('Charque 400g Dianteiro', cliente)
        self.assertIn('Jerked Beef Kg P.A 2x5', cliente)
        self.assertIn('cliente_nome', cliente)

    def test_modelo_card_e_rotas_existem(self):
        src = (_RAIZ / 'models.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        classe = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == 'TabelaPrecoFrinense'
        )
        nomes = set()
        for stmt in classe.body:
            if isinstance(stmt, ast.Assign):
                for alvo in stmt.targets:
                    if isinstance(alvo, ast.Name):
                        nomes.add(alvo.id)
        self.assertTrue({
            'empresa_id', 'data_tabela', 'cliente_nome',
            'dados_frinense', 'dados_cliente', 'atualizado_em',
        } <= nomes)
        self.assertIn("__tablename__ = 'tabelas_preco_frinense'", src)
        self.assertIn("ForeignKey('empresas.id'", src)
        card = (_RAIZ / 'templates' / 'configuracoes.html').read_text(encoding='utf-8')
        self.assertIn('Preços Frinense', card)
        self.assertIn('configuracoes.precos_frinense', card)
        self.assertIn('target="_blank"', card)
        self.assertIn('rel="noopener noreferrer"', card)
        self.assertIn('Abrir Preços Frinense', card)
        rotas = (_RAIZ / 'routes' / 'configuracoes.py').read_text(encoding='utf-8')
        self.assertIn("/configuracoes/precos-frinense", rotas)
        self.assertIn("/api/precos-frinense/salvar", rotas)
        self.assertIn("/api/precos-frinense/ler-imagem", rotas)
        self.assertIn('MENSAGEM_SEM_CHAVE', rotas)
        servico = (_RAIZ / 'services' / 'precos_frinense.py').read_text(encoding='utf-8')
        self.assertIn('GEMINI_API_KEY', servico)
        self.assertIn('OPENAI_API_KEY', servico)
        exemplo = (_RAIZ / '.env.example').read_text(encoding='utf-8')
        self.assertIn('GEMINI_API_KEY=', exemplo)
        pagina = (_RAIZ / 'templates' / 'configuracoes' / 'precos_frinense.html').read_text(encoding='utf-8')
        self.assertIn('Ler Foto da Tabela Frinense', pagina)
        self.assertIn('Ler Foto do Pedido do Cliente', pagina)
        self.assertIn('Salvar Alterações', pagina)
        self.assertIn('Frinense (R$/kg)', pagina)
        self.assertIn('Cliente (R$)', pagina)
        self.assertIn('Diferença (R$)', pagina)


if __name__ == '__main__':
    unittest.main()
