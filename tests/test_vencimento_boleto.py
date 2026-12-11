"""Prazo de PIX, cheque e dinheiro vira vencimento; boleto não."""

from datetime import date
from types import SimpleNamespace

from services.vencimento_boleto import (
    chave_forma_vencida,
    montar_blocos_vencidos,
    pedido_esta_vencido,
    registrar_prazo_comercial,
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
