"""Critérios SQL compartilhados para saldo a receber / pendentes.

Usado pelo Dashboard (KPI + drill-down), Balanço e totalizadores de Vendas
para evitar que linhas filhas dessincronizadas de um pedido já quitado
entrem no "a receber".
"""

from __future__ import annotations

from sqlalchemy import and_, exists, func
from sqlalchemy.orm import aliased

from models import Venda


def face_venda_expr(model=Venda):
    """Face financeira da linha: ``preco_venda * quantidade_venda``."""
    return model.preco_venda * model.quantidade_venda


def saldo_aberto_expr(model=Venda):
    """Saldo remanescente: face − ``valor_pago`` (pode ser negativo)."""
    return face_venda_expr(model) - func.coalesce(model.valor_pago, 0)


def expr_nf_pedido_preenchida(model=Venda):
    """NF presente e não vazia (chave de agrupamento do pedido)."""
    return and_(
        model.nf.isnot(None),
        func.trim(model.nf) != '',
    )


def expr_tem_irma_pago(model=Venda):
    """True se existe irmã ``PAGO`` no mesmo pedido (empresa+cliente+data+NF).

    Só vale quando a NF está preenchida — sem NF o agrupamento seria
    amplo demais (várias vendas do mesmo dia do cliente).
    """
    irma = aliased(Venda)
    return and_(
        expr_nf_pedido_preenchida(model),
        exists().where(
            irma.empresa_id == model.empresa_id,
            irma.cliente_id == model.cliente_id,
            irma.data_venda == model.data_venda,
            irma.nf == model.nf,
            irma.id != model.id,
            func.upper(func.coalesce(irma.situacao, '')) == 'PAGO',
            func.upper(func.coalesce(irma.tipo_operacao, 'VENDA')) != 'PERDA',
        ),
    )


def filtros_linha_pendente_cobravel(model=Venda):
    """Lista de cláusulas SQL para linha ainda cobrável em aberto.

    - situação ``PENDENTE``/``PARCIAL`` (nunca ``PAGO``/``PERDA``)
    - face > 0 e saldo real > 0.01
    - sem irmã já ``PAGO`` no mesmo pedido (NF preenchida)
    """
    face = face_venda_expr(model)
    saldo = saldo_aberto_expr(model)
    return [
        func.upper(func.coalesce(model.tipo_operacao, 'VENDA')) != 'PERDA',
        func.upper(func.coalesce(model.situacao, '')).in_(['PENDENTE', 'PARCIAL']),
        face > 0,
        saldo > 0.01,
        ~expr_tem_irma_pago(model),
    ]
