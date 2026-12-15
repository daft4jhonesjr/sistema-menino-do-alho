"""Soma de Valor Total e Lucro Total por mês na listagem de vendas."""

from datetime import date, datetime

from services.totais_mes_vendas import (
    chave_ano_mes_venda,
    formatar_moeda_br,
    totais_por_mes_pedidos,
)


def test_formata_moeda_brasileira_com_milhar_e_negativo():
    assert formatar_moeda_br(1234.5) == 'R$ 1.234,50'
    assert formatar_moeda_br(-10) == '-R$ 10,00'
    assert formatar_moeda_br(None) == 'R$ 0,00'


def test_chave_ignora_vazio_e_texto_fora_do_ano_mes():
    assert chave_ano_mes_venda(None) == ''
    assert chave_ano_mes_venda('') == ''
    assert chave_ano_mes_venda('31/12/2026') == ''
    assert chave_ano_mes_venda(date(2026, 12, 1)) == '2026-12'
    assert chave_ano_mes_venda(datetime(2026, 1, 5, 15, 30)) == '2026-01'
    assert chave_ano_mes_venda('2026-11-30 00:00:00') == '2026-11'


def test_soma_o_numero_da_coluna_e_separa_os_meses():
    pedidos = [
        {
            'data_venda': date(2026, 12, 1),
            'situacao': 'PAGO',
            'total_valor': 1000,
            'total_valor_pago': 1000,
            'total_saldo_devedor': 0,
            'total_lucro': 100,
        },
        {
            'data_venda': datetime(2026, 12, 20, 8, 0),
            'situacao': 'PARCIAL',
            'total_valor': 800,
            'total_valor_pago': 300,
            'total_saldo_devedor': 500,
            'total_lucro': 40,
        },
        {
            'data_venda': date(2026, 12, 28),
            'situacao': 'PERDA',
            'total_valor': 999,
            'total_valor_pago': 0,
            'total_saldo_devedor': 0,
            'total_lucro': -50,
        },
        {
            'data_venda': date(2026, 11, 30),
            'situacao': 'PENDENTE',
            'total_valor': 200,
            'total_valor_pago': 0,
            'total_saldo_devedor': 200,
            'total_lucro': -10,
        },
        {
            'data_venda': None,
            'situacao': 'PAGO',
            'total_valor': 7000,
            'total_lucro': 700,
        },
    ]
    ordem = [p['situacao'] for p in pedidos]

    totais = totais_por_mes_pedidos(pedidos)

    assert [p['situacao'] for p in pedidos] == ordem
    dezembro = totais['2026-12']
    assert dezembro['nome'] == 'Dezembro / 2026'
    assert dezembro['valor_fmt'] == 'R$ 1.500,00'
    assert dezembro['lucro_fmt'] == 'R$ 90,00'
    assert dezembro['valor'] == 1500
    assert dezembro['lucro'] == 90
    novembro = totais['2026-11']
    assert novembro['nome'] == 'Novembro / 2026'
    assert novembro['valor_fmt'] == 'R$ 200,00'
    assert novembro['lucro_fmt'] == '-R$ 10,00'
    assert 'sem-data' not in totais
    assert pedidos[1]['valor_coluna'] == 500
    assert pedidos[2]['valor_coluna'] == 0
    assert pedidos[4]['valor_coluna'] == 7000

    de_novo = totais_por_mes_pedidos(pedidos)
    assert de_novo['2026-12']['valor_fmt'] == 'R$ 1.500,00'
    assert de_novo['2026-12']['lucro_fmt'] == 'R$ 90,00'
