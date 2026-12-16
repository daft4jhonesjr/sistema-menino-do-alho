"""Consolidado do PDF de pedidos no modelo PEDIDO."""
from __future__ import annotations

import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from services.pedido_consolidado import (
    formatar_moeda_br,
    linhas_resumo_clientes_pdf,
    montar_documento_pedido,
    nome_arquivo_pedido_pdf,
    nomes_fornecedores_modelo_pedido,
    parse_ids_selecionados,
)


def _venda(**kwargs):
    produto = SimpleNamespace(
        tipo=kwargs.get('tipo', 'BACALHAU'),
        nome_produto=kwargs.get('produto', 'BACALHAU NORGY 7/9'),
    )
    cliente = SimpleNamespace(
        nome_cliente=kwargs.get('cliente', 'Mercado Silva'),
        cidade=kwargs.get('cidade', 'Petrolina'),
        estado=kwargs.get('estado', 'pe'),
        endereco_para_mapa=kwargs.get('endereco', 'Rua A, 10'),
        endereco='',
    )
    venda = SimpleNamespace(
        id=kwargs.get('id', 1),
        tipo_operacao=kwargs.get('operacao', 'VENDA'),
        produto=produto,
        cliente=cliente,
        cliente_id=kwargs.get('cliente_id', 1),
        cliente_avulso=kwargs.get('avulso', ''),
        quantidade_venda=kwargs.get('qtd', 2),
        preco_venda=Decimal(str(kwargs.get('preco', '10.50'))),
        data_venda=kwargs.get('data', date(2026, 12, 1)),
        nf=kwargs.get('nf', '100'),
        empresa_faturadora=kwargs.get('faturadora', 'Armazem Lacerda'),
    )
    total = kwargs.get('total')

    def calcular_total():
        if str(venda.tipo_operacao).upper() == 'PERDA':
            return Decimal('0')
        if total is not None:
            return Decimal(str(total))
        return Decimal(str(venda.preco_venda)) * Decimal(int(venda.quantidade_venda))

    venda.calcular_total = calcular_total
    return venda


def _fornecedor(nome, modo, empresa_id=1, razao_social=None, ident=None):
    return SimpleNamespace(
        id=ident,
        nome=nome,
        razao_social=razao_social,
        modelo_operacao=modo,
        empresa_id=empresa_id,
    )


class TestSelecaoEFornecedor(unittest.TestCase):
    def test_parse_ignora_lixo_e_duplicata(self):
        self.assertEqual(parse_ids_selecionados(' 1, 2, 2; x, -3, 0 '), [1, 2])
        self.assertEqual(parse_ids_selecionados([1, '2', 2, 'abc']), [1, 2])
        self.assertEqual(parse_ids_selecionados('[3, 4, 3]'), [3, 4])
        self.assertEqual(parse_ids_selecionados(''), [])
        self.assertEqual(parse_ids_selecionados(None), [])

    def test_parse_recusa_acima_do_limite(self):
        with self.assertRaises(ValueError):
            parse_ids_selecionados(list(range(1, 5)), limite=3)

    def test_so_fornecedor_pedido_da_empresa(self):
        nomes = nomes_fornecedores_modelo_pedido([
            _fornecedor('Destak', 'ESTOQUE'),
            _fornecedor('  armazem lacerda ', 'pedido'),
            _fornecedor('Outra', 'PEDIDO', empresa_id=9),
            _fornecedor('', None),
            _fornecedor('', 'PEDIDO', razao_social='Casa do Bacalhau', ident=4),
        ], empresa_id=1)
        self.assertEqual(nomes, ['armazem lacerda', 'Casa do Bacalhau'])

    def test_resumo_de_clientes_para_o_historico(self):
        texto = linhas_resumo_clientes_pdf([
            _venda(id=2670, cliente='FRANCISCO', cliente_id=1),
            _venda(id=2671, cliente='FRANCISCO', cliente_id=1),
            _venda(id=2511, cliente='GADELHA', cliente_id=2),
            _venda(id=9, operacao='PERDA', cliente='FORA', cliente_id=3),
            _venda(id=8, tipo='ALHO', cliente='ALHO', cliente_id=4),
        ], 'BACALHAU')
        self.assertEqual(
            texto,
            'FRANCISCO (Venda #2670, #2671), GADELHA (Venda #2511)',
        )

    def test_nome_de_arquivo_sem_acento(self):
        self.assertEqual(
            nome_arquivo_pedido_pdf('Açúcar', date(2026, 12, 16)),
            'Pedido_Acucar_20261216.pdf',
        )


class TestDocumento(unittest.TestCase):
    def test_moeda(self):
        self.assertEqual(formatar_moeda_br(Decimal('1234.5')), 'R$ 1.234,50')
        self.assertEqual(formatar_moeda_br(None), 'R$ 0,00')
        self.assertEqual(formatar_moeda_br(Decimal('-10')), '-R$ 10,00')

    def test_consolida_por_produto_e_ignora_perda_e_outro_tipo(self):
        doc = montar_documento_pedido([
            _venda(id=1, qtd=2, produto='BACALHAU NORGY 7/9', cliente='Mercado Silva', cliente_id=1),
            _venda(id=2, qtd=3, produto='bacalhau norgy 7/9', cliente='Bar do Zé', cliente_id=2, nf='200'),
            _venda(id=3, qtd=4, produto='BACALHAU NORGY 10/12', cliente='Mercado Silva', cliente_id=1),
            _venda(id=4, operacao='PERDA', qtd=9, produto='BACALHAU NORGY 7/9'),
            _venda(id=5, tipo='ALHO', produto='ALHO 4', qtd=8),
        ], 'bacalhau', hoje=date(2026, 12, 16))

        self.assertEqual(doc['tipo_nome'], 'BACALHAU')
        self.assertEqual(doc['perdas_omitidas'], 1)
        self.assertEqual(doc['itens'], 3)
        self.assertEqual(doc['pedidos'], 2)
        self.assertEqual(doc['quantidade'], 9)
        produtos = {item['produto'].upper(): item['quantidade'] for item in doc['resumo']}
        self.assertEqual(produtos['BACALHAU NORGY 7/9'], 5)
        self.assertEqual(produtos['BACALHAU NORGY 10/12'], 4)
        self.assertEqual(doc['valor_fmt'], 'R$ 94,50')
        self.assertEqual(doc['grupos'][0]['linhas'][0]['cidade'], 'Petrolina/PE')
        self.assertNotIn('id', doc['grupos'][0]['linhas'][0])

    def test_mesmo_cliente_e_nf_conta_um_pedido(self):
        doc = montar_documento_pedido([
            _venda(id=1, produto='BACALHAU NORGY 7/9', nf='10'),
            _venda(id=2, produto='BACALHAU NORGY 10/12', nf='10', qtd=1),
        ], 'BACALHAU')
        self.assertEqual(doc['pedidos'], 1)
        self.assertEqual(doc['itens'], 2)

    def test_dois_fornecedores_somam_no_resumo_geral(self):
        doc = montar_documento_pedido([
            _venda(id=1, qtd=2, faturadora='Lacerda'),
            _venda(id=2, qtd=3, faturadora='lacerda', cliente_id=2, nf='9'),
            _venda(id=3, qtd=4, faturadora='Outro', produto='BACALHAU NORGY 10/12', cliente_id=3, nf='8'),
            _venda(id=4, faturadora='NENHUM', cliente_id=4, nf='S/N'),
        ], 'BACALHAU')
        self.assertEqual([g['fornecedor'] for g in doc['grupos']], ['Lacerda', 'Não informado', 'Outro'])
        sete = next(item for item in doc['resumo'] if item['produto'] == 'BACALHAU NORGY 7/9')
        self.assertEqual(sete['quantidade'], 2 + 3 + 2)
        self.assertEqual(doc['grupos'][1]['linhas'][0]['nf'], '')

    def test_respeita_total_da_venda_e_cliente_avulso(self):
        doc = montar_documento_pedido([
            _venda(
                cliente='DESCONHECIDO',
                avulso='João',
                qtd=2,
                total='30',
                data=datetime(2026, 1, 5, 15, 30),
            ),
        ], 'BACALHAU')
        linha = doc['grupos'][0]['linhas'][0]
        self.assertEqual(linha['cliente'], 'DESCONHECIDO (João)')
        self.assertEqual(linha['data_fmt'], '05/01/2026')
        self.assertEqual(linha['total_fmt'], 'R$ 30,00')
        self.assertEqual(doc['valor_fmt'], 'R$ 30,00')

    def test_nao_repete_cidade_que_ja_esta_no_endereco(self):
        doc = montar_documento_pedido([
            _venda(endereco='Rua A, 10, Petrolina, PE', cidade='Petrolina', estado='PE'),
        ], 'BACALHAU')
        linha = doc['grupos'][0]['linhas'][0]
        self.assertEqual(linha['cidade'], '')
        self.assertIn('Petrolina', linha['endereco'])

    def test_sem_item_elegivel(self):
        self.assertIsNone(montar_documento_pedido([
            _venda(operacao='PERDA'),
            _venda(tipo='ALHO'),
        ], 'BACALHAU'))
        self.assertIsNone(montar_documento_pedido([_venda()], 'GERAL'))
        self.assertIsNone(montar_documento_pedido([], 'BACALHAU'))


if __name__ == '__main__':
    unittest.main()
