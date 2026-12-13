"""Regras puras de conversão VENDA ↔ PERDA.

Não acessa banco nem sessão. A rota de edição aplica isto na linha
editada e decide o que fazer com o caixa e o estoque.
"""
from __future__ import annotations

from decimal import Decimal


def _decimal_moeda(valor):
    """Converte valor de formulário ou coluna em Decimal com 2 casas."""
    try:
        return Decimal(str(valor if valor is not None else '0')).quantize(Decimal('0.01'))
    except Exception:
        return Decimal('0.00')


def _edicao_marca_perda(situacao, tipo_operacao) -> bool:
    """True quando o formulário pede PERDA.

    Situação de venda (PENDENTE, PARCIAL, PAGO) reverte a linha para
    VENDA mesmo se o hidden ``tipo_operacao`` ainda vier como PERDA.
    Situação PERDA, ou tipo PERDA sem situação de venda, converte.
    """
    sit = str(situacao or '').strip().upper()
    if sit == 'CONCLUÍDO':
        sit = 'PAGO'
    if sit in ('PENDENTE', 'PARCIAL', 'PAGO'):
        return False
    if sit == 'PERDA':
        return True
    return str(tipo_operacao or '').strip().upper() == 'PERDA'


def _aplicar_regra_perda(venda):
    """Aplica a regra oficial de PERDA na linha. Não mexe em estoque nem no caixa."""
    venda.tipo_operacao = 'PERDA'
    venda.situacao = 'PERDA'
    venda.preco_venda = Decimal('0.00')
    venda.valor_pago = Decimal('0.00')
    venda.forma_pagamento = None
    venda.prazo_dias = None
    venda.data_vencimento = None
    venda.lucro_percentual = Decimal('0.00')


def _ajustar_lancamentos_perda(lancamentos, face_anterior, tem_irma_venda, venda_id, irma_destino_id=None):
    """Remove o recebimento desta linha ou abate a face se o lançamento for do pedido.

    Devolve a lista que o chamador deve apagar. Lançamentos maiores que a
    face (pagamento do pedido inteiro) são reduzidos e, se apontavam para
    a linha perdida, passam a apontar para uma irmã que continua venda.
    """
    face = _decimal_moeda(face_anterior)
    apagar = []
    if not lancamentos:
        return apagar
    if not tem_irma_venda or face <= 0:
        apagar.extend(list(lancamentos))
        return apagar

    compartilhados = []
    for lanc in lancamentos:
        valor = _decimal_moeda(getattr(lanc, 'valor', 0))
        if valor > face + Decimal('0.01'):
            compartilhados.append(lanc)
        else:
            apagar.append(lanc)

    def _abater(tipo):
        candidatos = [
            lanc for lanc in compartilhados
            if str(getattr(lanc, 'tipo', '') or '').upper() == tipo
        ]
        if not candidatos:
            return
        alvo = max(candidatos, key=lambda lanc: _decimal_moeda(lanc.valor))
        alvo.valor = (_decimal_moeda(alvo.valor) - face).quantize(Decimal('0.01'))
        if irma_destino_id and getattr(alvo, 'venda_id', None) == venda_id:
            alvo.venda_id = irma_destino_id
            desc = str(getattr(alvo, 'descricao', '') or '')
            prefixo = f'Venda #{venda_id}'
            if desc.startswith(prefixo):
                alvo.descricao = f'Venda #{irma_destino_id}' + desc[len(prefixo):]

    _abater('ENTRADA')
    _abater('SAIDA')
    return apagar


def _abater_excedente_grupo(lancamentos, face_anterior):
    """Abate a face da linha num recebimento ancorado em outra linha do pedido."""
    face = _decimal_moeda(face_anterior)
    if face <= 0 or not lancamentos:
        return False
    alterou = False
    for tipo in ('ENTRADA', 'SAIDA'):
        candidatos = [
            lanc for lanc in lancamentos
            if str(getattr(lanc, 'tipo', '') or '').upper() == tipo
            and _decimal_moeda(lanc.valor) > face + Decimal('0.01')
        ]
        if not candidatos:
            continue
        alvo = max(candidatos, key=lambda lanc: _decimal_moeda(lanc.valor))
        alvo.valor = (_decimal_moeda(alvo.valor) - face).quantize(Decimal('0.01'))
        alterou = True
    return alterou
