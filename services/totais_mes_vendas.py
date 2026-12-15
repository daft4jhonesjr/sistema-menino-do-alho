"""Totais de Valor e Lucro por mês na listagem de vendas.

O valor somado é o número principal da coluna Valor Total: saldo devedor
quando o pedido parcial já tem pagamento, ``total_valor`` nos demais, e
zero em PERDA. O lucro é o ``total_lucro`` da coluna, inclusive o
prejuízo da quebra.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

_CENTAVO = Decimal('0.01')
NOMES_MESES = (
    '',
    'Janeiro',
    'Fevereiro',
    'Março',
    'Abril',
    'Maio',
    'Junho',
    'Julho',
    'Agosto',
    'Setembro',
    'Outubro',
    'Novembro',
    'Dezembro',
)


def _campo(pedido, nome):
    if isinstance(pedido, dict):
        return pedido.get(nome)
    return getattr(pedido, nome, None)


def _centavos(valor) -> Decimal:
    if valor is None or valor == '':
        return Decimal('0.00')
    try:
        return Decimal(str(valor)).quantize(_CENTAVO, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def formatar_moeda_br(valor) -> str:
    """Mesmo texto de ``formato_moeda``: ``R$ 1.234,56`` e ``-R$ 10,00``."""
    num = _centavos(valor)
    negativo = num < 0
    texto = f'{abs(num):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f'-R$ {texto}' if negativo else f'R$ {texto}'


def chave_ano_mes_venda(valor) -> str:
    """``YYYY-MM``. Ignora vazio e texto que não começa em ano-mês."""
    if valor is None or valor == '':
        return ''
    if isinstance(valor, datetime):
        texto = valor.strftime('%Y-%m-%d')
    elif isinstance(valor, date):
        texto = valor.isoformat()
    else:
        texto = str(valor).strip()
    if len(texto) < 7 or texto[4] != '-':
        return ''
    ano, mes = texto[:4], texto[5:7]
    if not (ano.isdigit() and mes.isdigit()):
        return ''
    if not 1 <= int(mes) <= 12:
        return ''
    return f'{ano}-{mes}'


def nome_mes_ano(chave: str) -> str:
    """``Dezembro / 2026``. O CSS coloca em maiúsculas na faixa."""
    ano, _, mes = (chave or '').partition('-')
    try:
        indice = int(mes)
    except (TypeError, ValueError):
        indice = 0
    nome = NOMES_MESES[indice] if 1 <= indice <= 12 else (mes or chave or '')
    if not ano:
        return nome
    return f'{nome} / {ano}'


def valor_total_exibido_listagem(pedido) -> Decimal:
    """Número principal da coluna Valor Total. PERDA fica de fora."""
    situacao = str(_campo(pedido, 'situacao') or '').strip().upper()
    if situacao == 'PERDA':
        return Decimal('0.00')
    pago = _centavos(_campo(pedido, 'total_valor_pago'))
    if situacao == 'PARCIAL' and pago > 0:
        return _centavos(_campo(pedido, 'total_saldo_devedor'))
    return _centavos(_campo(pedido, 'total_valor'))


def lucro_total_exibido_listagem(pedido) -> Decimal:
    return _centavos(_campo(pedido, 'total_lucro'))


def totais_por_mes_pedidos(pedidos) -> dict:
    """Soma valor e lucro por ``YYYY-MM``. Pedido sem data não entra.

    Em dicts, grava ``valor_coluna`` com o mesmo número somado.
    Não altera a ordem da lista.
    """
    acumulado: dict[str, list[Decimal]] = {}
    for pedido in pedidos or []:
        valor = valor_total_exibido_listagem(pedido)
        if isinstance(pedido, dict):
            pedido['valor_coluna'] = float(valor)
        chave = chave_ano_mes_venda(_campo(pedido, 'data_venda'))
        if not chave:
            continue
        lucro = lucro_total_exibido_listagem(pedido)
        slot = acumulado.setdefault(chave, [Decimal('0.00'), Decimal('0.00')])
        slot[0] += valor
        slot[1] += lucro

    totais = {}
    for chave, (valor, lucro) in acumulado.items():
        valor_q = valor.quantize(_CENTAVO, rounding=ROUND_HALF_UP)
        lucro_q = lucro.quantize(_CENTAVO, rounding=ROUND_HALF_UP)
        totais[chave] = {
            'valor': float(valor_q),
            'lucro': float(lucro_q),
            'valor_fmt': formatar_moeda_br(valor_q),
            'lucro_fmt': formatar_moeda_br(lucro_q),
            'nome': nome_mes_ano(chave),
        }
    return totais
