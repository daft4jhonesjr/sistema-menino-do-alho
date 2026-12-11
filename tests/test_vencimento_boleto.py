"""Prazo comercial não vira vencimento; alerta só conta boleto."""

from datetime import date
from types import SimpleNamespace

from services.vencimento_boleto import (
    cobranca_de_boleto,
    pedido_conta_como_boleto_vencido,
    registrar_prazo_comercial,
)


def test_prazo_nao_preenche_vencimento_em_nenhuma_forma():
    for forma in ('CHEQUE', 'PIX', 'BOLETO', 'DINHEIRO', 'TRANSFERENCIA'):
        venda = SimpleNamespace(
            forma_pagamento=forma,
            prazo_dias=None,
            data_vencimento=None,
            data_venda=date(2026, 1, 1),
        )
        registrar_prazo_comercial(venda, 30)
        assert venda.prazo_dias == 30
        assert venda.data_vencimento is None


def test_prazo_preserva_vencimento_informado_a_mao():
    venda = SimpleNamespace(
        forma_pagamento='CHEQUE',
        prazo_dias=10,
        data_vencimento=date(2026, 3, 15),
        data_venda=date(2026, 1, 1),
    )
    registrar_prazo_comercial(venda, 30)
    assert venda.prazo_dias == 30
    assert venda.data_vencimento == date(2026, 3, 15)


def test_cheque_e_pix_com_prazo_nao_entram_no_alerta():
    hoje = date(2026, 12, 11)
    for forma in ('CHEQUE', 'PIX'):
        pedido = {
            'situacao': 'PENDENTE',
            'forma_pagamento': forma,
            'caminho_boleto': None,
            'data_vencimento': date(2026, 11, 1),
            'vendas': [SimpleNamespace(forma_pagamento=forma, caminho_boleto=None)],
        }
        assert pedido_conta_como_boleto_vencido(pedido, hoje) is False


def test_boleto_vencido_entra_no_alerta():
    hoje = date(2026, 12, 11)
    pedido = {
        'situacao': 'PENDENTE',
        'forma_pagamento': 'BOLETO',
        'caminho_boleto': None,
        'data_vencimento': date(2026, 11, 1),
        'vendas': [],
    }
    assert pedido_conta_como_boleto_vencido(pedido, hoje) is True


def test_pix_com_boleto_vinculado_entra_no_alerta():
    hoje = date(2026, 12, 11)
    pedido = {
        'situacao': 'PARCIAL',
        'forma_pagamento': 'PIX',
        'caminho_boleto': 'boletos/a.pdf',
        'data_vencimento': date(2026, 11, 1),
        'vendas': [],
    }
    assert pedido_conta_como_boleto_vencido(pedido, hoje) is True
    assert cobranca_de_boleto('PIX', None) is False
    assert cobranca_de_boleto('CHEQUE', 'boletos/a.pdf') is True


def test_boleto_ainda_nao_vencido_fica_de_fora():
    hoje = date(2026, 12, 11)
    pedido = {
        'situacao': 'PENDENTE',
        'forma_pagamento': 'BOLETO',
        'data_vencimento': date(2026, 12, 20),
        'vendas': [],
    }
    assert pedido_conta_como_boleto_vencido(pedido, hoje) is False
