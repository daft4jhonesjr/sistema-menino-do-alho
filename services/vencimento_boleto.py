"""Prazo comercial e vencimento de boleto.

``prazo_dias`` é o prazo combinado (30, 45, à vista). Ele vale para
qualquer forma de pagamento e não cria cobrança.

``data_vencimento`` é a data em que o boleto vence. Ela entra de dois
jeitos:

* vínculo do PDF do boleto (``Venda.aplicar_vencimento_e_prazo``);
* data digitada na edição em massa.

Cheque, PIX, dinheiro e transferência ficam com ``data_vencimento``
vazia quando só o prazo foi informado. Uma data digitada à mão nessas
formas é preservada, mas o alerta de boletos vencidos só conta pedido
que é boleto de fato (forma BOLETO ou arquivo de boleto vinculado).
"""

from __future__ import annotations

from datetime import date, datetime


def _como_data(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return None


def cobranca_de_boleto(forma_pagamento, caminho_boleto=None) -> bool:
    """True quando a cobrança é boleto pela forma ou pelo arquivo vinculado."""
    if 'BOLETO' in str(forma_pagamento or '').strip().upper():
        return True
    return bool(str(caminho_boleto or '').strip())


def registrar_prazo_comercial(venda, prazo_dias):
    """Grava o prazo e não deriva ``data_vencimento``.

    Criar venda, editar venda e editar em massa usam esta função.
    A data de vencimento continua só no vínculo do boleto ou quando
    o operador informa a data explicitamente.
    """
    venda.prazo_dias = prazo_dias


def pedido_conta_como_boleto_vencido(pedido, hoje) -> bool:
    """Pedido pendente, com vencimento ultrapassado, que é cobrança de boleto.

    Cheque ou PIX com prazo (ou até com uma data digitada à mão) não
    entram no alerta nem no filtro de boletos vencidos.
    """
    situacao = str((pedido or {}).get('situacao') or '').strip().upper()
    if situacao not in ('PENDENTE', 'PARCIAL'):
        return False
    vencimento = _como_data((pedido or {}).get('data_vencimento'))
    hoje_data = _como_data(hoje)
    if vencimento is None or hoje_data is None or vencimento >= hoje_data:
        return False
    if cobranca_de_boleto(
        (pedido or {}).get('forma_pagamento'),
        (pedido or {}).get('caminho_boleto'),
    ):
        return True
    for venda in (pedido or {}).get('vendas') or []:
        if isinstance(venda, dict):
            forma = venda.get('forma_pagamento')
            caminho = venda.get('caminho_boleto')
        else:
            forma = getattr(venda, 'forma_pagamento', None)
            caminho = getattr(venda, 'caminho_boleto', None)
        if cobranca_de_boleto(forma, caminho):
            return True
    return False


def filtro_sql_cobranca_boleto(modelo_venda):
    """Cláusula SQL: forma BOLETO ou arquivo de boleto vinculado."""
    from sqlalchemy import and_, func, or_

    return or_(
        func.upper(func.coalesce(modelo_venda.forma_pagamento, '')).like('%BOLETO%'),
        and_(
            modelo_venda.caminho_boleto.isnot(None),
            func.trim(modelo_venda.caminho_boleto) != '',
        ),
    )
