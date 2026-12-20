"""Leitura e comparativo da tabela Frinense, sem subir o Flask."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

from services.precos_frinense import (
    diferenca_reais,
    espelhar_1kg_frinense,
    extrair_nome_curto,
    limpar_nome_cliente,
    normalizar_data,
    detectar_embalagem_texto,
    normalizar_leitura,
    preco_comparavel,
    sanitizar_para_salvar,
    schema_publico,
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
        self.assertEqual(dados['jerkedbeef']['DIANTEIRO']['6x5kg']['valor'], 32.5)
        self.assertEqual(dados['jerkedbeef']['DIANTEIRO']['6x5kg']['modo'], 'kg')
        self.assertNotIn('1x30kg', dados['jerkedbeef']['DIANTEIRO'])
        pacote_400 = dados['jerkedbeef']['DIANTEIRO']['25x400g']
        self.assertEqual(pacote_400['valor'], 18)
        self.assertEqual(pacote_400['modo'], 'pacote')
        self.assertEqual(dados['jerkedbeef']['LAGARTO PLANO']['20x500g']['valor'], 23.05)
        self.assertEqual(dados['jerkedbeef']['LAGARTO PLANO']['20x500g']['modo'], 'pacote')
        self.assertNotIn('TRASEIRO', dados['jerkedbeef'])
        self.assertEqual(dados['jerkedbeef']['CUPIM']['6x5kg']['valor'], 36)
        self.assertNotIn('1x30kg', dados['jerkedbeef']['CUPIM'])
        self.assertEqual(dados['jerkedbeef']['PONTA DE AGULHA']['6x5kg']['valor'], 31.2)
        self.assertNotIn('1x30kg', dados['jerkedbeef']['PONTA DE AGULHA'])
        self.assertEqual(dados['jerkedbeef']['CUPIM']['1kg']['valor'], 40)
        self.assertEqual(dados['jerkedbeef']['LAGARTO PLANO']['6x5kg']['valor'], 30)
        self.assertEqual(dados['maxbeef']['DIANTEIRO']['6x5kg']['valor'], 29)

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

    def test_1kg_frinense_copia_20x500g_e_o_cliente_fica_independente(self):
        dados = espelhar_1kg_frinense({
            'jerkedbeef': {
                'PONTA DE AGULHA': {'20x500g': 36.7},
                'DIANTEIRO': {'20x500g': 30, '1kg': 40},
                'CUPIM': {'20x500g': '0,00'},
                'COXÃO PALETA': {'1x30kg': 27},
            },
            'maxbeef': {'PEITO': {'1x30kg': 26}},
        })
        self.assertEqual(dados['jerkedbeef']['PONTA DE AGULHA']['1kg'], 36.7)
        self.assertEqual(dados['jerkedbeef']['DIANTEIRO']['1kg'], 40)
        self.assertNotIn('1kg', dados['jerkedbeef']['CUPIM'])
        self.assertNotIn('1kg', dados['jerkedbeef']['COXÃO PALETA'])
        self.assertNotIn('1kg', dados['maxbeef']['PEITO'])
        cliente = sanitizar_para_salvar({
            'jerkedbeef': {
                'PONTA DE AGULHA': {'20x500g': {'valor': 23.05, 'modo': 'pacote'}},
            },
        }, 'cliente')
        self.assertNotIn('1kg', cliente['jerkedbeef']['PONTA DE AGULHA'])
        salvo = sanitizar_para_salvar({
            'jerkedbeef': {'PONTA DE AGULHA': {'20x500g': 36.7, '1kg': 36.7}},
        }, 'frinense')
        self.assertEqual(salvo['jerkedbeef']['PONTA DE AGULHA']['1kg'], 36.7)
        self.assertEqual(salvo['jerkedbeef']['PONTA DE AGULHA']['20x500g'], 36.7)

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
        self.assertIn('espelhar_1kg_frinense', rotas)
        self.assertNotIn("/api/precos-frinense/ler-imagem", rotas)
        self.assertNotIn('GEMINI_API_KEY', rotas)
        self.assertNotIn('OPENAI_API_KEY', rotas)
        servico = (_RAIZ / 'services' / 'precos_frinense.py').read_text(encoding='utf-8')
        self.assertNotIn('GEMINI_API_KEY', servico)
        self.assertNotIn('OPENAI_API_KEY', servico)
        exemplo = (_RAIZ / '.env.example').read_text(encoding='utf-8')
        self.assertNotIn('GEMINI_API_KEY', exemplo)
        self.assertNotIn('OPENAI_API_KEY', exemplo)
        pagina = (_RAIZ / 'templates' / 'configuracoes' / 'precos_frinense.html').read_text(encoding='utf-8')
        self.assertIn('Importar Imagem (Frinense / Pedido Cliente)', pagina)
        self.assertIn('accept="image/*" multiple', pagina)
        self.assertIn('resumo-upload-fixo', pagina)
        self.assertIn('Limpar resumo', pagina)
        self.assertIn('Expandir / Minimizar Vazios (Cliente)', pagina)
        self.assertIn('pf-btn-ordem', pagina)
        self.assertIn('Ordem: Frinense', pagina)
        self.assertIn('pf-alerta-ignorados', pagina)
        self.assertNotIn('Ler Foto da Tabela Frinense', pagina)
        self.assertNotIn('Ler Foto do Pedido do Cliente', pagina)
        self.assertIn('Salvar Alterações', pagina)
        self.assertIn('Frinense (R$/kg)', pagina)
        self.assertIn('Cliente (R$)', pagina)
        self.assertIn('Diferença (R$)', pagina)
        self.assertIn('tesseract.js@5/dist/tesseract.min.js', pagina)
        self.assertIn('leitor_precos_frinense.js', pagina)
        self.assertNotIn('GEMINI_API_KEY', pagina)
        self.assertNotIn('OPENAI_API_KEY', pagina)
        leitor = (_RAIZ / 'static' / 'js' / 'leitor_precos_frinense.js').read_text(encoding='utf-8')
        self.assertIn('parsearTabelaFrinense', leitor)
        self.assertIn('parsearPedidoCliente', leitor)
        self.assertIn('normalizarCorteCliente', leitor)
        self.assertIn('ordemCliente', leitor)
        self.assertIn('Tesseract.recognize', leitor)
        pagina_js = (_RAIZ / 'static' / 'js' / 'precos-frinense.js').read_text(encoding='utf-8')
        self.assertIn('ordenarTabelaPorPedidoCliente', pagina_js)
        self.assertIn('ordemPadrao', pagina_js)
        self.assertIn('Ordem: Cliente', pagina_js)
        self.assertIn('Itens do cliente', pagina_js)
        self.assertIn('itens preenchidos', pagina_js)
        self.assertIn('1 item preenchido', pagina_js)
        self.assertNotIn('pedidos/itens preenchidos', pagina_js)
        self.assertIn('data-valor-pacote', pagina_js)
        self.assertIn('data-valor-kg', pagina_js)
        self.assertIn('aplicarModoCliente', pagina_js)
        self.assertIn('aplicarModoExibicaoLinhasCorte', pagina_js)
        self.assertIn('linhas-corte', pagina_js)
        self.assertIn('data-corte-linha', pagina)
        self.assertIn("'por'", leitor)
        self.assertIn('= 2x5', pagina)
        self.assertIn('data-emb="{{ emb.id }}"', pagina)

    def test_kg_isolado_do_cliente_vai_para_6x5_e_a_frinense_nao(self):
        self.assertEqual(detectar_embalagem_texto('Charque Kg Dianteiro'), '1x30kg')
        self.assertEqual(
            detectar_embalagem_texto('Charque Kg Dianteiro', pedido_cliente=True),
            '6x5kg',
        )
        self.assertEqual(
            detectar_embalagem_texto('Charque lkg Dianteiro', pedido_cliente=True),
            '1kg',
        )
        leitura = normalizar_leitura({
            'itens': [
                {'descricao': 'Charque 1kg Dianteiro', 'bruto_unit': '44,5000'},
                {'descricao': 'Charque 1kg Ponta de Agulha', 'bruto_unit': '36,5000'},
                {'descricao': 'Charque 1kg Traseiro L.P.', 'bruto_unit': '49,6000'},
                {'descricao': 'Charque 400g Dianteiro', 'bruto_unit': '18,0000'},
                {'descricao': 'Charque 400g Traseiro Jerked Beef', 'bruto_unit': '18,6400'},
                {'descricao': 'Charque 500g Traseiro L.P.', 'bruto_unit': '23,0500'},
                {'descricao': 'Charque Kg Cupim', 'bruto_unit': '44,8000'},
                {'descricao': 'Charque Kg Dianteiro', 'bruto_unit': '42,2000'},
                {'descricao': 'Charque Kg Traseiro', 'bruto_unit': '43,8000'},
                {'descricao': 'Jerked Beef Kg P.A 2x5', 'bruto_unit': '34,2000'},
            ],
        }, 'cliente')
        dados = leitura['dados']['jerkedbeef']
        self.assertEqual(dados['DIANTEIRO']['1kg']['valor'], 44.5)
        self.assertEqual(dados['PONTA DE AGULHA']['1kg']['valor'], 36.5)
        self.assertEqual(dados['LAGARTO PLANO']['1kg']['valor'], 49.6)
        self.assertEqual(dados['DIANTEIRO']['25x400g']['valor'], 18)
        self.assertEqual(dados['DIANTEIRO']['25x400g']['modo'], 'pacote')
        self.assertEqual(dados['TRASEIRO']['25x400g']['valor'], 18.64)
        self.assertEqual(dados['LAGARTO PLANO']['20x500g']['valor'], 23.05)
        self.assertEqual(dados['LAGARTO PLANO']['20x500g']['modo'], 'pacote')
        self.assertEqual(dados['CUPIM']['6x5kg']['valor'], 44.8)
        self.assertNotIn('1x30kg', dados['CUPIM'])
        self.assertEqual(dados['DIANTEIRO']['6x5kg']['valor'], 42.2)
        self.assertNotIn('1x30kg', dados['DIANTEIRO'])
        self.assertEqual(dados['TRASEIRO']['6x5kg']['valor'], 43.8)
        self.assertNotIn('1x30kg', dados['TRASEIRO'])
        self.assertEqual(dados['PONTA DE AGULHA']['6x5kg']['valor'], 34.2)
        self.assertNotIn('1x30kg', dados['PONTA DE AGULHA'])


if __name__ == '__main__':
    unittest.main()
