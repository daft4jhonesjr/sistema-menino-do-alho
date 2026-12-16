"""PDF consolidado dos pedidos selecionados na listagem de Vendas.

Usado quando o tipo filtrado opera no modelo PEDIDO (o cliente paga
direto à fornecedora, sem estoque físico). O documento soma a quantidade
por produto e detalha cada cliente. Itens de perda ficam de fora.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

LIMITE_IDS_PDF = 2000
_ID_MAX = 2_000_000_000

_NF_VAZIA = frozenset({'', '-', 'S/N', 'SN', 'N/A', 'NA', 'NONE', 'NULL'})
_FAT_VAZIA = frozenset({'', 'NENHUM', 'NONE', 'NULL', '-', 'S/N', 'SN', 'N/A', 'NA'})


def _texto(valor) -> str:
    return str(valor or '').strip()


def _colapsar(valor) -> str:
    return re.sub(r'\s+', ' ', _texto(valor))


def _upper(valor) -> str:
    return _colapsar(valor).upper()


def _como_decimal(valor) -> Decimal:
    try:
        if isinstance(valor, Decimal):
            numero = valor
        else:
            numero = Decimal(str(0 if valor is None else valor))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal('0')
    return numero


def formatar_moeda_br(valor) -> str:
    """R$ 1.234,50. Negativo sai como ``-R$ 10,00``, no mesmo padrão da listagem."""
    numero = _como_decimal(valor).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    negativo = numero < 0
    texto = f'{abs(numero):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return ('-R$ ' if negativo else 'R$ ') + texto


def _iter_ids_brutos(bruto):
    if bruto is None:
        return
    if isinstance(bruto, (list, tuple)):
        for item in bruto:
            yield item
        return
    texto = str(bruto).strip()
    if not texto:
        return
    if texto.startswith('['):
        try:
            data = json.loads(texto)
        except ValueError:
            data = None
        if isinstance(data, list):
            for item in data:
                yield item
            return
    for parte in re.split(r'[\s,;]+', texto):
        if parte:
            yield parte


def parse_ids_selecionados(bruto, limite=LIMITE_IDS_PDF):
    """IDs positivos e únicos, na ordem recebida.

    Tokens inválidos são ignorados. Acima de ``limite`` levanta ``ValueError``
    com mensagem para o operador.
    """
    ids = []
    vistos = set()
    for parte in _iter_ids_brutos(bruto):
        texto = str(parte).strip()
        if not texto.isdigit():
            continue
        valor = int(texto)
        if valor <= 0 or valor > _ID_MAX or valor in vistos:
            continue
        if len(ids) >= int(limite):
            raise ValueError(f'Selecione no máximo {int(limite)} itens para gerar o PDF.')
        vistos.add(valor)
        ids.append(valor)
    return ids


def nomes_fornecedores_modelo_pedido(fornecedores, empresa_id=None):
    """Nomes dos fornecedores com ``modelo_operacao == 'PEDIDO'``.

    Fornecedor de outra empresa é ignorado. Lista vazia significa que o
    tipo não opera sob pedido.
    """
    nomes = []
    vistos = set()
    for fornecedor in fornecedores or []:
        if empresa_id is not None:
            eid = getattr(fornecedor, 'empresa_id', None)
            if eid is not None and eid != empresa_id:
                continue
        modo = _upper(getattr(fornecedor, 'modelo_operacao', None)) or 'ESTOQUE'
        if modo != 'PEDIDO':
            continue
        nome = _colapsar(getattr(fornecedor, 'nome', None))
        if not nome:
            nome = _colapsar(getattr(fornecedor, 'razao_social', None))
        if not nome:
            ident = getattr(fornecedor, 'id', None)
            nome = f'Fornecedor {ident}' if ident else 'Fornecedor'
        chave = nome.upper()
        if chave in vistos:
            continue
        vistos.add(chave)
        nomes.append(nome)
    nomes.sort(key=lambda item: item.upper())
    return nomes


def linhas_resumo_clientes_pdf(vendas, tipo_nome, limite_clientes=12, limite_ids=6) -> str:
    """Clientes e vendas que entram no PDF, na ordem em que aparecem.

    Ex.: ``FRANCISCO (Venda #2670), GADELHA (Venda #2511)``.
    """
    tipo_alvo = _upper(tipo_nome)
    grupos = {}
    ordem = []
    for venda in vendas or []:
        if _tipo_do_item(venda) != tipo_alvo or _eh_perda(venda):
            continue
        nome = _nome_cliente(venda)
        if nome not in grupos:
            grupos[nome] = []
            ordem.append(nome)
        vid = int(getattr(venda, 'id', 0) or 0)
        if vid and vid not in grupos[nome]:
            grupos[nome].append(vid)
    partes = []
    for nome in ordem[:limite_clientes]:
        ids = grupos[nome]
        refs = ', '.join(f'#{i}' for i in ids[:limite_ids])
        if len(ids) > limite_ids:
            refs += f' +{len(ids) - limite_ids}'
        partes.append(f'{nome} (Venda {refs})' if refs else nome)
    if len(ordem) > limite_clientes:
        partes.append(f'e mais {len(ordem) - limite_clientes}')
    return ', '.join(partes)


def nome_arquivo_pedido_pdf(tipo_nome, quando=None) -> str:
    """Nome ASCII seguro: ``Pedido_BACALHAU_20261216.pdf``."""
    if isinstance(quando, datetime):
        quando = quando.date()
    if not isinstance(quando, date):
        quando = date.today()
    bruto = f'Pedido_{_colapsar(tipo_nome) or "Pedido"}_{quando.strftime("%Y%m%d")}.pdf'
    sem_acento = unicodedata.normalize('NFKD', bruto)
    sem_acento = ''.join(c for c in sem_acento if not unicodedata.combining(c))
    limpo = re.sub(r'[^\w.\-]+', '_', sem_acento).strip('_.')
    if not limpo.lower().endswith('.pdf'):
        limpo = (limpo or 'Pedido') + '.pdf'
    return limpo


def _data_apenas(valor):
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return None


def _eh_perda(venda) -> bool:
    return _upper(getattr(venda, 'tipo_operacao', None)) == 'PERDA'


def _tipo_do_item(venda) -> str:
    produto = getattr(venda, 'produto', None)
    if produto is None:
        return ''
    return _upper(getattr(produto, 'tipo', None))


def _nome_produto(venda) -> str:
    produto = getattr(venda, 'produto', None)
    nome = _colapsar(getattr(produto, 'nome_produto', None) if produto is not None else '')
    return nome or 'Produto'


def _nome_cliente(venda) -> str:
    cliente = getattr(venda, 'cliente', None)
    nome = _colapsar(getattr(cliente, 'nome_cliente', None) if cliente is not None else '') or 'Cliente'
    avulso = _colapsar(getattr(venda, 'cliente_avulso', None))
    if 'DESCONHECIDO' in nome.upper() and avulso:
        return f'{nome} ({avulso})'
    return nome


def _endereco_cliente(cliente) -> str:
    if cliente is None:
        return ''
    mapa = getattr(cliente, 'endereco_para_mapa', None)
    if isinstance(mapa, str) and mapa.strip():
        return _colapsar(mapa)
    return _colapsar(getattr(cliente, 'endereco', None))


def _cidade_cliente(cliente) -> str:
    if cliente is None:
        return ''
    cidade = _colapsar(getattr(cliente, 'cidade', None))
    estado = _upper(getattr(cliente, 'estado', None))
    if cidade and estado:
        return f'{cidade}/{estado}'
    return cidade or estado


def _nf_exibicao(venda) -> str:
    nf = _colapsar(getattr(venda, 'nf', None))
    if nf.upper() in _NF_VAZIA:
        return ''
    return nf


def _fornecedor_exibicao(venda) -> str:
    nome = _colapsar(getattr(venda, 'empresa_faturadora', None))
    if nome.upper() in _FAT_VAZIA:
        return 'Não informado'
    return nome


def _total_linha(venda) -> Decimal:
    calcular = getattr(venda, 'calcular_total', None)
    if not callable(calcular):
        return Decimal('0')
    try:
        return _como_decimal(calcular())
    except (ArithmeticError, TypeError, ValueError):
        return Decimal('0')


def _qtd(venda) -> int:
    try:
        return int(getattr(venda, 'quantidade_venda', 0) or 0)
    except (TypeError, ValueError):
        return 0


def _resumo_publico(itens):
    saida = []
    for item in sorted(itens.values(), key=lambda row: row['produto'].upper()):
        saida.append({
            'produto': item['produto'],
            'quantidade': item['quantidade'],
            'valor_fmt': formatar_moeda_br(item['total']),
        })
    return saida


def _acumular_produto(mapa, produto, quantidade, total):
    chave = produto.upper()
    atual = mapa.get(chave)
    if atual is None:
        atual = {'produto': produto, 'quantidade': 0, 'total': Decimal('0')}
        mapa[chave] = atual
    atual['quantidade'] += quantidade
    atual['total'] += total


def montar_documento_pedido(vendas, tipo_nome, hoje=None):
    """Monta o consolidado ou devolve ``None`` se não houver item elegível.

    Entram só linhas do ``tipo_nome`` que não são PERDA. O resumo soma
    quantidade e valor por nome de produto. Cada grupo segue a
    ``empresa_faturadora`` da venda.
    """
    tipo_alvo = _upper(tipo_nome)
    if not tipo_alvo or tipo_alvo == 'GERAL':
        return None
    if isinstance(hoje, datetime):
        hoje = hoje.date()
    if not isinstance(hoje, date):
        hoje = date.today()

    perdas = 0
    elegiveis = []
    for venda in vendas or []:
        if _tipo_do_item(venda) != tipo_alvo:
            continue
        if _eh_perda(venda):
            perdas += 1
            continue
        elegiveis.append(venda)
    if not elegiveis:
        return None

    grupos = {}
    for venda in elegiveis:
        fornecedor = _fornecedor_exibicao(venda)
        chave_forn = fornecedor.upper()
        grupo = grupos.get(chave_forn)
        if grupo is None:
            grupo = {
                'fornecedor': fornecedor,
                'linhas': [],
                'resumo': {},
                'pedidos': set(),
            }
            grupos[chave_forn] = grupo

        data_v = _data_apenas(getattr(venda, 'data_venda', None))
        nf = _nf_exibicao(venda)
        cliente = getattr(venda, 'cliente', None)
        endereco = _endereco_cliente(cliente)
        cidade = _cidade_cliente(cliente)
        cidade_nome = cidade.split('/')[0].strip()
        if endereco and cidade_nome and cidade_nome.upper() in endereco.upper():
            cidade = ''
        qtd = _qtd(venda)
        total = _total_linha(venda)
        produto = _nome_produto(venda)
        grupo['linhas'].append({
            'data': data_v or date.min,
            'data_fmt': data_v.strftime('%d/%m/%Y') if data_v else '—',
            'cliente': _nome_cliente(venda),
            'endereco': endereco,
            'cidade': cidade,
            'nf': nf,
            'produto': produto,
            'quantidade': qtd,
            'preco_fmt': formatar_moeda_br(getattr(venda, 'preco_venda', 0)),
            'total_fmt': formatar_moeda_br(total),
            'id': int(getattr(venda, 'id', 0) or 0),
        })
        _acumular_produto(grupo['resumo'], produto, qtd, total)
        grupo['pedidos'].add((
            getattr(venda, 'cliente_id', None),
            data_v.isoformat() if data_v else '',
            nf.upper(),
        ))

    consolidado = {}
    grupos_saida = []
    qtd_geral = 0
    total_geral = Decimal('0')
    pedidos_geral = set()
    itens = 0
    for chave in sorted(grupos, key=lambda item: grupos[item]['fornecedor'].upper()):
        grupo = grupos[chave]
        grupo['linhas'].sort(key=lambda ln: (
            ln['data'],
            ln['cliente'].upper(),
            ln['produto'].upper(),
            ln['id'],
        ))
        qtd_grupo = sum(item['quantidade'] for item in grupo['resumo'].values())
        total_grupo = sum((item['total'] for item in grupo['resumo'].values()), Decimal('0'))
        for item in grupo['resumo'].values():
            _acumular_produto(consolidado, item['produto'], item['quantidade'], item['total'])
        grupos_saida.append({
            'fornecedor': grupo['fornecedor'],
            'resumo': _resumo_publico(grupo['resumo']),
            'linhas': [
                {k: v for k, v in ln.items() if k not in ('data', 'id')}
                for ln in grupo['linhas']
            ],
            'quantidade': qtd_grupo,
            'valor_fmt': formatar_moeda_br(total_grupo),
            'pedidos': len(grupo['pedidos']),
            'itens': len(grupo['linhas']),
        })
        qtd_geral += qtd_grupo
        total_geral += total_grupo
        pedidos_geral |= grupo['pedidos']
        itens += len(grupo['linhas'])

    return {
        'tipo_nome': tipo_alvo,
        'data_emissao': hoje,
        'data_emissao_fmt': hoje.strftime('%d/%m/%Y'),
        'resumo': _resumo_publico(consolidado),
        'grupos': grupos_saida,
        'quantidade': qtd_geral,
        'valor_fmt': formatar_moeda_br(total_geral),
        'pedidos': len(pedidos_geral),
        'itens': itens,
        'perdas_omitidas': perdas,
    }
