"""Prazo comercial e vencimento do pedido.

``prazo_dias`` é o prazo combinado (30, 45, à vista).

Para PIX, cheque e dinheiro, informar ``prazo_dias`` > 0 grava
``data_vencimento = data_venda + prazo_dias``. Limpar o prazo limpa a
data. Boleto não deriva a data do prazo: o vencimento oficial vem do
PDF vinculado ou de uma data digitada à mão.

Qualquer pedido pendente ou parcial com ``data_vencimento`` anterior a
hoje entra no alerta e no filtro de vencidos, seja boleto, cheque,
dinheiro ou PIX.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

FORMAS_VENCIMENTO_POR_PRAZO = frozenset({'PIX', 'CHEQUE', 'DINHEIRO'})

ORDEM_BLOCOS_VENCIDOS = (
    ('BOLETO', 'Boleto'),
    ('CHEQUE', 'Cheque'),
    ('DINHEIRO', 'Dinheiro'),
    ('PIX', 'Pix'),
    ('OUTROS', 'Outros'),
)


def _como_data(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return None


def _forma_norm(forma) -> str:
    return str(forma or '').strip().upper()


def _ler_campo(origem, nome):
    if isinstance(origem, dict):
        return origem.get(nome)
    return getattr(origem, nome, None)


def _tipo_operacao(linha) -> str:
    return str(_ler_campo(linha, 'tipo_operacao') or 'VENDA').strip().upper()


def linha_e_perda(linha) -> bool:
    """Linha de quebra: ``tipo_operacao == 'PERDA'``.

    A forma de pagamento e o vencimento dessa linha não representam a
    cobrança. Pedido misto (perda + venda) continua cobrável: só é perda
    se não restar nenhuma linha de venda.
    """
    if linha is None:
        return False
    return _tipo_operacao(linha) == 'PERDA'


def separar_linhas_pedido(itens):
    """Separa ``ativas`` (venda) de ``perdas``.

    ``ativas`` = tipo diferente de PERDA. ``perdas`` = tipo PERDA.
    Situação vazia da quebra não reclassifica a venda irmã.
    """
    ativas = []
    perdas = []
    for linha in itens or []:
        if linha_e_perda(linha):
            perdas.append(linha)
        else:
            ativas.append(linha)
    return ativas, perdas


def _numero(valor) -> float:
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return 0.0


def _total_linha(linha) -> float:
    """Face da linha. Perda vale zero; objeto com ``calcular_total`` usa o método."""
    if linha_e_perda(linha):
        return 0.0
    calc = getattr(linha, 'calcular_total', None)
    if callable(calc):
        return _numero(calc())
    return _numero(_ler_campo(linha, 'preco_venda')) * _numero(_ler_campo(linha, 'quantidade_venda'))


def classificar_financeiro_pedido(linhas, caminho_boleto=None):
    """Situação, forma, vencimento e saldo só das linhas de venda.

    O pedido é ``PERDA`` apenas quando não há linha ativa (nada a receber).
    ``total_lucro`` fica de fora: o prejuízo da quebra continua somado
    à parte, com todas as linhas.
    """
    ativas, perdas = separar_linhas_pedido(linhas)
    base = {
        'tem_item_perda': bool(perdas),
        'tem_item_venda': bool(ativas),
    }
    if not ativas:
        base.update(
            situacao='PERDA',
            forma_pagamento=None,
            data_vencimento=None,
            total_valor=0.0,
            total_valor_pago=0.0,
            total_saldo_devedor=0.0,
        )
        return base

    total_valor = sum(_total_linha(v) for v in ativas)
    total_pago = sum(_numero(_ler_campo(v, 'valor_pago')) for v in ativas)
    situacoes = [str(_ler_campo(v, 'situacao') or '').strip().upper() for v in ativas]
    todas_pagas = bool(situacoes) and all(s == 'PAGO' for s in situacoes)
    if todas_pagas or (total_valor > 0 and total_pago >= total_valor - 0.01):
        situacao = 'PAGO'
    elif total_pago > 0.01:
        situacao = 'PARCIAL'
    else:
        situacao = 'PENDENTE'
    base.update(
        situacao=situacao,
        forma_pagamento=consolidar_forma_pagamento(ativas, caminho_boleto),
        data_vencimento=vencimento_linhas_venda(ativas),
        total_valor=total_valor,
        total_valor_pago=total_pago,
        total_saldo_devedor=max(total_valor - total_pago, 0.0),
    )
    return base


def consolidar_forma_pagamento(linhas, caminho_boleto=None):
    """Forma da cobrança, ignorando linhas de perda.

    Usa a primeira forma preenchida das linhas de venda. Se nenhuma tiver
    forma mas houver boleto vinculado, devolve ``BOLETO``.
    """
    for linha in linhas or []:
        if linha_e_perda(linha):
            continue
        forma = str(_ler_campo(linha, 'forma_pagamento') or '').strip()
        if forma:
            return forma
        caminho_linha = str(_ler_campo(linha, 'caminho_boleto') or '').strip()
        if caminho_linha and not str(caminho_boleto or '').strip():
            caminho_boleto = caminho_linha
    if str(caminho_boleto or '').strip():
        return 'BOLETO'
    return None


def vencimento_linhas_venda(linhas):
    """Menor vencimento entre as linhas que não são perda."""
    datas = []
    for linha in linhas or []:
        if linha_e_perda(linha):
            continue
        data = _como_data(_ler_campo(linha, 'data_vencimento'))
        if data is not None:
            datas.append(data)
    return min(datas) if datas else None


def cobranca_de_boleto(forma_pagamento, caminho_boleto=None) -> bool:
    """True quando a cobrança é boleto pela forma ou pelo arquivo vinculado."""
    if 'BOLETO' in _forma_norm(forma_pagamento):
        return True
    return bool(str(caminho_boleto or '').strip())


def forma_calcula_vencimento_por_prazo(forma_pagamento) -> bool:
    """PIX, cheque e dinheiro calculam o vencimento a partir do prazo."""
    forma = _forma_norm(forma_pagamento)
    if 'BOLETO' in forma:
        return False
    if forma in FORMAS_VENCIMENTO_POR_PRAZO:
        return True
    return any(token in forma for token in FORMAS_VENCIMENTO_POR_PRAZO)


def registrar_prazo_comercial(venda, prazo_dias):
    """Grava o prazo e, em PIX/cheque/dinheiro, o vencimento derivado.

    Boleto só recebe ``prazo_dias``. A data do boleto continua no vínculo
    do PDF ou na data digitada na edição em massa
    (``aplicar_vencimento_e_prazo``), que não passa por aqui.

    Prazo vazio ou zero em PIX, cheque e dinheiro limpa ``data_vencimento``.
    """
    venda.prazo_dias = prazo_dias
    if not forma_calcula_vencimento_por_prazo(getattr(venda, 'forma_pagamento', None)):
        return

    if prazo_dias is None:
        venda.data_vencimento = None
        return
    try:
        dias = int(prazo_dias)
    except (TypeError, ValueError):
        venda.data_vencimento = None
        return
    if dias <= 0:
        venda.data_vencimento = None
        return

    base = _como_data(getattr(venda, 'data_venda', None))
    if base is None:
        return
    venda.data_vencimento = base + timedelta(days=dias)


def pedido_esta_vencido(pedido, hoje) -> bool:
    """Pedido pendente ou parcial com vencimento anterior a hoje."""
    situacao = str((pedido or {}).get('situacao') or '').strip().upper()
    if situacao not in ('PENDENTE', 'PARCIAL'):
        return False
    vencimento = _como_data((pedido or {}).get('data_vencimento'))
    hoje_data = _como_data(hoje)
    return (
        vencimento is not None
        and hoje_data is not None
        and vencimento < hoje_data
    )


def chave_forma_vencida(forma_pagamento) -> str:
    """Bloco do filtro de vencidos: BOLETO, CHEQUE, DINHEIRO, PIX ou OUTROS."""
    forma = _forma_norm(forma_pagamento)
    if not forma:
        return 'OUTROS'
    if 'BOLETO' in forma:
        return 'BOLETO'
    for chave in ('CHEQUE', 'DINHEIRO', 'PIX'):
        if forma == chave or chave in forma:
            return chave
    return 'OUTROS'


def montar_blocos_vencidos(pedidos):
    """Agrupa pedidos vencidos por forma, na ordem fixa, sem blocos vazios.

    O subtotal é o valor a receber (``total_saldo_devedor``).
    """
    grupos = {chave: [] for chave, _rotulo in ORDEM_BLOCOS_VENCIDOS}
    for pedido in pedidos or []:
        grupos[chave_forma_vencida((pedido or {}).get('forma_pagamento'))].append(pedido)

    blocos = []
    soma = 0.0
    for chave, rotulo in ORDEM_BLOCOS_VENCIDOS:
        itens = grupos[chave]
        if not itens:
            continue
        # Fornecedor PEDIDO continua na lista (o pedido existe), mas o
        # subtotal a receber ignora esse valor: quem cobra é a fornecedora.
        subtotal = sum(
            0.0 if (p or {}).get('eh_fornecedor_pedido') else float((p or {}).get('total_saldo_devedor') or 0)
            for p in itens
        )
        soma += subtotal
        quantidade = len(itens)
        blocos.append({
            'chave': chave,
            'rotulo': rotulo,
            'pedidos': itens,
            'quantidade': quantidade,
            'texto_quantidade': '1 pedido' if quantidade == 1 else f'{quantidade} pedidos',
            'subtotal': subtotal,
        })
    return blocos, soma
