"""Critérios SQL compartilhados para saldo a receber / pendentes.

Usado pelo Dashboard (KPI + drill-down), Balanço e totalizadores de Vendas
para evitar que linhas filhas dessincronizadas de um pedido já quitado
entrem no "a receber", sem ocultar saldos legítimos de pedidos PARCIAL.
"""

from __future__ import annotations

from sqlalchemy import and_, exists, func, select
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

    Mantida por compatibilidade. NÃO use mais para excluir saldo cobrável —
    prefira ``expr_pedido_quitado_por_soma``: uma irmã ``PAGO`` isolada não
    quita pedidos ``PARCIAL`` multi-linha.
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


def expr_pedido_quitado_por_soma(model=Venda):
    """True se o pedido (empresa+cliente+data+NF) está financeiramente quitado.

    Quitado = soma(``valor_pago``) das linhas financeiras >= soma(face) − 0.01.
    Só vale com NF preenchida — sem NF o agrupamento seria amplo demais.
    """
    irma = aliased(Venda)
    face_irma = irma.preco_venda * irma.quantidade_venda
    mesmo_pedido = and_(
        irma.empresa_id == model.empresa_id,
        irma.cliente_id == model.cliente_id,
        irma.data_venda == model.data_venda,
        irma.nf == model.nf,
        func.upper(func.coalesce(irma.tipo_operacao, 'VENDA')) != 'PERDA',
    )
    soma_face = (
        select(func.coalesce(func.sum(face_irma), 0))
        .where(mesmo_pedido)
        .correlate_except(irma)
        .scalar_subquery()
    )
    soma_pago = (
        select(func.coalesce(func.sum(func.coalesce(irma.valor_pago, 0)), 0))
        .where(mesmo_pedido)
        .correlate_except(irma)
        .scalar_subquery()
    )
    return and_(
        expr_nf_pedido_preenchida(model),
        soma_face > 0,
        soma_pago >= (soma_face - 0.01),
    )


def filtros_linha_pendente_cobravel(model=Venda):
    """Lista de cláusulas SQL para linha ainda cobrável em aberto.

    - situação ``PENDENTE``/``PARCIAL`` (nunca ``PAGO``/``PERDA``)
    - face > 0 e saldo real > 0.01
    - pedido com NF preenchida só é excluído se a soma de ``valor_pago``
      do grupo já cobre a face (pedido de fato quitado). Uma irmã ``PAGO``
      isolada NÃO exclui linhas com saldo — isso preserva pedidos PARCIAL.
    """
    face = face_venda_expr(model)
    saldo = saldo_aberto_expr(model)
    return [
        func.upper(func.coalesce(model.tipo_operacao, 'VENDA')) != 'PERDA',
        func.upper(func.coalesce(model.situacao, '')).in_(['PENDENTE', 'PARCIAL']),
        face > 0,
        saldo > 0.01,
        ~expr_pedido_quitado_por_soma(model),
    ]
