"""Prazo de PIX, cheque e dinheiro vira vencimento; boleto não."""

from datetime import date
from types import SimpleNamespace

from services.vencimento_boleto import (
    chave_forma_vencida,
    classificar_financeiro_pedido,
    consolidar_forma_pagamento,
    linha_e_perda,
    montar_blocos_vencidos,
    pedido_esta_vencido,
    registrar_prazo_comercial,
    vencimento_linhas_venda,
)


def test_prazo_preenche_vencimento_em_pix_cheque_e_dinheiro():
    for forma in ('PIX', 'CHEQUE', 'DINHEIRO', 'Pix', 'cheque'):
        venda = SimpleNamespace(
            forma_pagamento=forma,
            prazo_dias=None,
            data_vencimento=None,
            data_venda=date(2026, 1, 1),
        )
        registrar_prazo_comercial(venda, 30)
        assert venda.prazo_dias == 30
        assert venda.data_vencimento == date(2026, 1, 31)


def test_boleto_nao_deriva_vencimento_do_prazo():
    venda = SimpleNamespace(
        forma_pagamento='BOLETO',
        prazo_dias=None,
        data_vencimento=date(2026, 3, 15),
        data_venda=date(2026, 1, 1),
    )
    registrar_prazo_comercial(venda, 30)
    assert venda.prazo_dias == 30
    assert venda.data_vencimento == date(2026, 3, 15)

    registrar_prazo_comercial(venda, None)
    assert venda.prazo_dias is None
    assert venda.data_vencimento == date(2026, 3, 15)


def test_transferencia_nao_deriva_vencimento_do_prazo():
    venda = SimpleNamespace(
        forma_pagamento='TRANSFERENCIA',
        prazo_dias=None,
        data_vencimento=None,
        data_venda=date(2026, 1, 1),
    )
    registrar_prazo_comercial(venda, 30)
    assert venda.prazo_dias == 30
    assert venda.data_vencimento is None


def test_prazo_vazio_ou_zero_limpa_vencimento_de_pix_cheque_e_dinheiro():
    for forma in ('PIX', 'CHEQUE', 'DINHEIRO'):
        venda = SimpleNamespace(
            forma_pagamento=forma,
            prazo_dias=30,
            data_vencimento=date(2026, 1, 31),
            data_venda=date(2026, 1, 1),
        )
        registrar_prazo_comercial(venda, None)
        assert venda.data_vencimento is None
        registrar_prazo_comercial(venda, 10)
        assert venda.data_vencimento == date(2026, 1, 11)
        registrar_prazo_comercial(venda, 0)
        assert venda.data_vencimento is None


def test_formas_vencidas_entram_no_alerta():
    hoje = date(2026, 12, 11)
    for forma in ('BOLETO', 'CHEQUE', 'DINHEIRO', 'PIX'):
        pedido = {
            'situacao': 'PENDENTE',
            'forma_pagamento': forma,
            'data_vencimento': date(2026, 11, 1),
        }
        assert pedido_esta_vencido(pedido, hoje) is True

    parcial = {
        'situacao': 'PARCIAL',
        'forma_pagamento': 'PIX',
        'data_vencimento': date(2026, 11, 1),
    }
    assert pedido_esta_vencido(parcial, hoje) is True


def test_pago_futuro_e_sem_data_ficam_de_fora():
    hoje = date(2026, 12, 11)
    assert pedido_esta_vencido({
        'situacao': 'PAGO',
        'forma_pagamento': 'BOLETO',
        'data_vencimento': date(2026, 11, 1),
    }, hoje) is False
    assert pedido_esta_vencido({
        'situacao': 'PENDENTE',
        'forma_pagamento': 'CHEQUE',
        'data_vencimento': date(2026, 12, 20),
    }, hoje) is False
    assert pedido_esta_vencido({
        'situacao': 'PENDENTE',
        'forma_pagamento': 'PIX',
        'data_vencimento': None,
    }, hoje) is False
    assert pedido_esta_vencido({
        'situacao': 'PENDENTE',
        'forma_pagamento': 'BOLETO',
        'data_vencimento': hoje,
    }, hoje) is False


def test_pedido_misto_ignora_perda_na_forma_e_no_vencimento():
    """PERDA vem primeiro (id maior) e não pode esconder a venda vencida."""
    perda = {
        'tipo_operacao': 'PERDA',
        'situacao': 'PERDA',
        'forma_pagamento': None,
        'preco_venda': 0,
        'data_vencimento': date(2026, 12, 20),
        'caminho_boleto': None,
    }
    venda = {
        'tipo_operacao': 'VENDA',
        'situacao': 'PENDENTE',
        'forma_pagamento': 'BOLETO',
        'data_vencimento': date(2026, 12, 10),
        'caminho_boleto': 'boletos/7775.pdf',
    }
    linhas = [perda, venda]
    assert linha_e_perda(perda) is True
    assert linha_e_perda(venda) is False
    assert consolidar_forma_pagamento(linhas) == 'BOLETO'
    assert vencimento_linhas_venda(linhas) == date(2026, 12, 10)

    hoje = date(2026, 12, 13)
    pedido = {
        'situacao': 'PENDENTE',
        'forma_pagamento': consolidar_forma_pagamento(linhas),
        'data_vencimento': vencimento_linhas_venda(linhas),
    }
    assert pedido_esta_vencido(pedido, hoje) is True
    assert chave_forma_vencida(pedido['forma_pagamento']) == 'BOLETO'


def test_so_perda_nao_entra_e_boleto_inferido_pelo_arquivo():
    perda = {
        'tipo_operacao': 'PERDA',
        'situacao': 'PERDA',
        'forma_pagamento': '',
        'data_vencimento': date(2026, 12, 1),
    }
    assert linha_e_perda(perda) is True
    assert consolidar_forma_pagamento([perda]) is None
    assert vencimento_linhas_venda([perda]) is None
    assert pedido_esta_vencido({
        'situacao': 'PERDA',
        'forma_pagamento': None,
        'data_vencimento': date(2026, 12, 1),
    }, date(2026, 12, 13)) is False

    sem_forma = {
        'tipo_operacao': 'VENDA',
        'situacao': 'PENDENTE',
        'forma_pagamento': None,
        'caminho_boleto': 'boletos/7775.pdf',
        'data_vencimento': date(2026, 12, 10),
        'preco_venda': 190,
        'quantidade_venda': 20,
        'valor_pago': 0,
    }
    assert consolidar_forma_pagamento([perda, sem_forma]) == 'BOLETO'


def test_pedido_67_jns_misto_entra_vencido_com_saldo_da_venda():
    """NF 7775: 5 cx de perda não zeram as 20 cx pendentes de R$ 3.800."""
    perda = {
        'tipo_operacao': 'PERDA',
        'situacao': 'PERDA',
        'forma_pagamento': None,
        'preco_venda': 0,
        'quantidade_venda': 5,
        'valor_pago': 0,
        'data_vencimento': None,
    }
    venda = {
        'tipo_operacao': 'VENDA',
        'situacao': 'PENDENTE',
        'forma_pagamento': 'BOLETO',
        'preco_venda': 190,
        'quantidade_venda': 20,
        'valor_pago': 0,
        'data_vencimento': date(2026, 12, 10),
    }
    clas = classificar_financeiro_pedido([perda, venda])
    assert clas['situacao'] == 'PENDENTE'
    assert clas['forma_pagamento'] == 'BOLETO'
    assert clas['data_vencimento'] == date(2026, 12, 10)
    assert clas['total_valor'] == 3800
    assert clas['total_saldo_devedor'] == 3800
    assert clas['tem_item_venda'] is True
    assert pedido_esta_vencido(clas, date(2026, 12, 13)) is True
    assert chave_forma_vencida(clas['forma_pagamento']) == 'BOLETO'

    so_perda = classificar_financeiro_pedido([perda])
    assert so_perda['situacao'] == 'PERDA'
    assert so_perda['total_saldo_devedor'] == 0
    assert pedido_esta_vencido(so_perda, date(2026, 12, 13)) is False


def test_blocos_respeitam_ordem_e_pulam_vazios():
    pedidos = [
        {'forma_pagamento': 'PIX', 'total_saldo_devedor': 100},
        {'forma_pagamento': 'BOLETO', 'total_saldo_devedor': 50},
        {'forma_pagamento': 'BOLETO', 'total_saldo_devedor': 25},
        {'forma_pagamento': None, 'total_saldo_devedor': 10},
        {'forma_pagamento': 'TRANSFERENCIA', 'total_saldo_devedor': 5},
    ]
    blocos, soma = montar_blocos_vencidos(pedidos)
    assert [b['chave'] for b in blocos] == ['BOLETO', 'PIX', 'OUTROS']
    assert blocos[0]['quantidade'] == 2
    assert blocos[0]['subtotal'] == 75
    assert blocos[0]['texto_quantidade'] == '2 pedidos'
    assert blocos[1]['texto_quantidade'] == '1 pedido'
    assert blocos[2]['quantidade'] == 2
    assert soma == 190
    assert chave_forma_vencida('cheque') == 'CHEQUE'
    assert chave_forma_vencida('') == 'OUTROS'
