"""Chave composta NF + empresa faturadora + raiz do CNPJ do cliente.

Duas faturadoras (PATY e DESTAK, por exemplo) podem emitir a mesma
numeração. Comparar só o número cruza pedido, boleto e nota fiscal.
Matriz e filial compartilham os 8 primeiros dígitos do CNPJ; empresas
diferentes, não — a mesma NF na mesma faturadora não basta.
O nome curto gravado na venda (``PATY``, ``DESTAK``) nem sempre é o que
o OCR lê na razão social do emitente (``COMERCIAL PATY IMPORTACAO LTDA``).
"""
from __future__ import annotations

import re

# CNPJs de emitente conhecidos (só dígitos) -> nome curto da venda.
# Espelham CNPJ_PATY / CNPJ_DESTAK em app.py, sem importar o app.
_CNPJ_FATURADORA = {
    '03553665000200': 'PATY',
    '30820528000178': 'DESTAK',
}

# Sentinelas que significam "sem empresa faturadora".
# Vendas vazias só se agrupam entre si — nunca com PATY ou DESTAK.
_VAZIOS = frozenset({
    '', 'NENHUM', 'NONE', 'NULL', '-', 'S/N', 'SN', 'N/A', 'NA',
})

_RE_CNPJ_FORMATADO = re.compile(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}')
_RE_DESTAK = re.compile(r'(?:^|[^A-Z])DESTAK(?:[^A-Z]|$)')
_RE_PATY = re.compile(r'(?:^|[^A-Z])PATY(?:[^A-Z]|$)')


def _colapsar(valor) -> str:
    if valor is None:
        return ''
    return re.sub(r'\s+', ' ', str(valor)).strip().upper()


def nf_digitos(nf_val) -> str:
    """NF só com dígitos, para agrupar ``7804`` e ``NF-7804``.

    Não remove zeros à esquerda: ``07804`` e ``7804`` continuam distintos,
    como na tag antiga.
    """
    s = (nf_val or '').strip()
    if not s or s == '-':
        return ''
    return re.sub(r'\D', '', s) or s


def normalizar_empresa_faturadora(valor) -> str:
    """Maiúsculas, espaços colapsados e apelidos conhecidos -> nome curto.

    ``COMERCIAL PATY …`` e ``PATY`` viram ``PATY``. ``DESTAK EMBALAGEM``
    vira ``DESTAK``. Vazio e ``NENHUM`` viram ``''``. Se o texto citar
    PATY e DESTAK ao mesmo tempo, o nome original é mantido (não é seguro
    escolher um dos dois).
    """
    s = _colapsar(valor)
    if s in _VAZIOS:
        return ''
    digitos = re.sub(r'\D', '', s)
    if (
        digitos in _CNPJ_FATURADORA
        and not re.search(r'[A-Z]', s)
    ):
        return _CNPJ_FATURADORA[digitos]
    tokens = _tokens_conhecidos(s)
    if len(tokens) == 1:
        return tokens[0]
    return s


def _tokens_conhecidos(texto_upper: str) -> list:
    found = []
    if texto_upper and _RE_DESTAK.search(texto_upper):
        found.append('DESTAK')
    if texto_upper and _RE_PATY.search(texto_upper):
        found.append('PATY')
    return found


def _faturadora_de(venda) -> str:
    if isinstance(venda, dict):
        return venda.get('empresa_faturadora')
    return getattr(venda, 'empresa_faturadora', None)


def identificar_faturadora_documento(
    texto=None,
    razao_social=None,
    nome_arquivo=None,
    cnpj=None,
    empresa_destak=None,
) -> str:
    """Nome curto do emitente, ou ``''`` se não der para cravar.

    Olha CNPJ formatado de emitente, a flag ``empresa_destak`` (True só
    confirma DESTAK; False não vira PATY), a razão/emitente e o nome do
    arquivo. Razão social de cliente, sem PATY/DESTAK, não vira faturadora.
    Dois sinais diferentes devolvem ``''`` (ambíguo, sem vínculo automático).
    """
    sinais = set()
    if empresa_destak is True:
        sinais.add('DESTAK')

    if cnpj:
        digitos = re.sub(r'\D', '', str(cnpj))
        curto = _CNPJ_FATURADORA.get(digitos)
        if curto:
            sinais.add(curto)

    partes = [p for p in (texto, razao_social, nome_arquivo) if p]
    blob = _colapsar(' '.join(str(p) for p in partes))
    if blob:
        for bruto in _RE_CNPJ_FORMATADO.findall(blob):
            curto = _CNPJ_FATURADORA.get(re.sub(r'\D', '', bruto))
            if curto:
                sinais.add(curto)
        sinais.update(_tokens_conhecidos(blob))

    if len(sinais) == 1:
        return next(iter(sinais))
    return ''


def resolver_candidatas_por_faturadora(vendas, faturadora_doc):
    """Filtra vendas que já bateram a NF (e o tenant).

    Retorna ``(vendas, ambiguo, mensagem)``.

    * Faturadora identificada: só vendas com a mesma chave.
    * Não identificada e a NF existe em mais de uma faturadora:
      lista vazia, ``ambiguo=True`` — o documento fica na fila manual.
    * Não identificada e todas as vendas compartilham a chave
      (inclusive todas vazias): devolve a lista original.
    """
    vendas = list(vendas or [])
    fat = normalizar_empresa_faturadora(faturadora_doc) if faturadora_doc else ''
    chaves = {normalizar_empresa_faturadora(_faturadora_de(v)) for v in vendas}
    rotulos = ', '.join(sorted((c or 'SEM FATURADORA') for c in chaves)) or 'nenhuma'

    if fat:
        filtradas = [
            v for v in vendas
            if normalizar_empresa_faturadora(_faturadora_de(v)) == fat
        ]
        if filtradas or not vendas:
            return filtradas, False, ''
        return [], False, (
            f"NF localizada em {len(vendas)} venda(s), mas nenhuma com a "
            f"empresa faturadora '{fat}' (encontradas: {rotulos}). "
            f"Vínculo automático não realizado para não cruzar faturadoras."
        )

    if len(chaves) > 1:
        return [], True, (
            f"NF ambígua: existem vendas desta nota em faturadoras diferentes "
            f"({rotulos}) e o emitente do documento não foi identificado com "
            f"segurança. Vínculo automático não realizado; o documento "
            f"permanece em Documentos Recém-Chegados para vínculo manual."
        )
    return vendas, False, ''


def _chave_faturadora_arg(valor) -> str:
    if isinstance(valor, str) or valor is None:
        return normalizar_empresa_faturadora(valor)
    if isinstance(valor, dict) or hasattr(valor, 'empresa_faturadora'):
        return normalizar_empresa_faturadora(_faturadora_de(valor))
    return normalizar_empresa_faturadora(valor)


def mesma_faturadora(origem, destino) -> bool:
    """True se as duas faturadoras normalizadas são a mesma chave (inclusive vazia)."""
    return _chave_faturadora_arg(origem) == _chave_faturadora_arg(destino)


def _data_pedido(data_venda):
    """``datetime`` vira ``date``. ``date`` permanece. O resto passa direto."""
    converter = getattr(data_venda, 'date', None)
    if callable(converter):
        try:
            return converter()
        except TypeError:
            return data_venda
    return data_venda


# Transferência entre matriz e filial: 2 ou 3 pedidos. Acima disso a NF
# repetida é ambiguidade (o vínculo automático já recusa mais de 3).
_MAX_PEDIDOS_TRANSFERENCIA = 3


def _raiz_cnpj_cliente(cnpj, cliente_id=None, venda_id=None) -> str:
    """8 primeiros dígitos, ou sentinela única se o CNPJ for vazio/inválido.

    ``00000000`` (e o placeholder ``00000000000000`` de consumidor final)
    não é raiz de empresa: cai no mesmo fallback de CNPJ ausente, para
    clientes sem cadastro nunca serem tratados como filial um do outro.
    """
    limpo = re.sub(r'\D', '', str(cnpj or ''))
    if len(limpo) >= 8:
        raiz = limpo[:8]
        if raiz != '00000000':
            return raiz
    if cliente_id is not None:
        return f'SEM_CNPJ_CLIENTE_{cliente_id}'
    if venda_id is not None:
        return f'SEM_CNPJ_VENDA_{venda_id}'
    return 'SEM_CNPJ_DESCONHECIDO'


def obter_raiz_cnpj_cliente(venda) -> str:
    """Raiz do CNPJ do cliente da venda (8 primeiros dígitos).

    O CNPJ fica em ``venda.cliente.cnpj`` (não há coluna de CNPJ em
    ``Venda``). Também aceita o dict do pedido da listagem
    (``cliente_cnpj`` / ``cliente_id``). Pontuação é ignorada.
    Sem CNPJ válido, devolve ``SEM_CNPJ_CLIENTE_{id}`` ou
    ``SEM_CNPJ_VENDA_{id}`` para não agrupar empresas diferentes.
    """
    if venda is None:
        return 'SEM_CNPJ_DESCONHECIDO'

    cnpj = None
    cliente_id = None
    venda_id = None
    cliente = None
    if isinstance(venda, dict):
        cnpj = venda.get('cliente_cnpj', venda.get('cnpj'))
        cliente_id = venda.get('cliente_id')
        venda_id = venda.get('id', venda.get('primeira_venda_id'))
        cliente = venda.get('cliente')
    else:
        cliente = getattr(venda, 'cliente', None)
        cliente_id = getattr(venda, 'cliente_id', None)
        venda_id = getattr(venda, 'id', None)

    if cliente is not None:
        if cliente_id is None:
            cliente_id = getattr(cliente, 'id', None)
        if not str(cnpj or '').strip():
            cnpj = getattr(cliente, 'cnpj', None)
    return _raiz_cnpj_cliente(cnpj, cliente_id=cliente_id, venda_id=venda_id)


def raiz_cnpj_valida(cnpj) -> str:
    """8 primeiros dígitos do CNPJ, ou ``''`` se ausente/inválido/zerado.

    Diferente de ``_raiz_cnpj_cliente``: não inventa sentinela. Serve para
    comparar o destinatário/pagador extraído do PDF com o cliente da venda
    só quando ambos têm CNPJ real.
    """
    limpo = re.sub(r'\D', '', str(cnpj or ''))
    if len(limpo) < 8:
        return ''
    raiz = limpo[:8]
    if raiz == '00000000':
        return ''
    return raiz


def raiz_cnpj_valida_da_venda(venda) -> str:
    """Raiz real do CNPJ do cliente da venda, ou ``''`` se não houver."""
    if venda is None:
        return ''
    cnpj = None
    cliente = None
    if isinstance(venda, dict):
        cnpj = venda.get('cliente_cnpj', venda.get('cnpj'))
        cliente = venda.get('cliente')
    else:
        cliente = getattr(venda, 'cliente', None)
    if cliente is not None and not str(cnpj or '').strip():
        cnpj = getattr(cliente, 'cnpj', None)
    return raiz_cnpj_valida(cnpj)


def cnpj_documento_compativel_com_venda(cnpj_doc, venda) -> tuple[bool, str]:
    """True se o CNPJ do PDF pode ir para esta venda.

    Só bloqueia quando os dois lados têm raiz válida e elas diferem.
    Sem CNPJ no documento ou no cliente, não impede (não há sinal cruzado).
    """
    raiz_doc = raiz_cnpj_valida(cnpj_doc)
    if not raiz_doc:
        return True, ''
    raiz_venda = raiz_cnpj_valida_da_venda(venda)
    if not raiz_venda:
        return True, ''
    if raiz_doc == raiz_venda:
        return True, ''
    return False, (
        f"CNPJ do destinatário/pagador (raiz {raiz_doc}) diverge da raiz "
        f"do cliente da venda ({raiz_venda})."
    )


def resolver_candidatas_por_cnpj_documento(vendas, cnpj_doc):
    """Filtra vendas pela raiz do CNPJ do destinatário/pagador do PDF.

    Retorna ``(vendas, ambiguo, mensagem)``.

    * Documento sem CNPJ utilizável: devolve a lista original.
    * Com CNPJ: só vendas cuja raiz do cliente confere. Vendas sem CNPJ
      cadastrado ficam de fora — o PDF trouxe sinal forte de outro
      destinatário e o vínculo automático não pode chutar.
    * Nenhuma confere: lista vazia (documento permanece na fila manual).
    """
    vendas = list(vendas or [])
    raiz_doc = raiz_cnpj_valida(cnpj_doc)
    if not raiz_doc:
        return vendas, False, ''

    filtradas = [
        v for v in vendas
        if raiz_cnpj_valida_da_venda(v) == raiz_doc
    ]
    if filtradas:
        return filtradas, False, ''

    raizes_vistas = sorted({
        raiz_cnpj_valida_da_venda(v) or 'SEM_CNPJ'
        for v in vendas
    })
    return [], False, (
        f"Documento com CNPJ de destinatário/pagador (raiz {raiz_doc}) não "
        f"corresponde ao cliente de nenhuma venda candidata com a mesma NF "
        f"(raízes das candidatas: {', '.join(raizes_vistas) or 'nenhuma'}). "
        f"Vínculo automático não realizado; o documento permanece em "
        f"Documentos Recém-Chegados para vínculo manual."
    )


def nf_normalizada(nf_val) -> str:
    """NF só dígitos sem zeros à esquerda — ``0007`` e ``7`` são a mesma nota."""
    digs = re.sub(r'\D', '', str(nf_val or '').strip())
    if not digs:
        return ''
    return digs.lstrip('0') or '0'


def mesma_chave_composta_venda(origem, destino, nf_origem=None, nf_destino=None) -> bool:
    """True se origem e destino compartilham NF + faturadora + raiz de CNPJ.

    Usado em cascata, sincronização e clonagem entre vendas já existentes.
    A NF é normalizada (só dígitos, sem zeros à esquerda) para ``0007`` e
    ``7`` casarem — a proteção contra cruzamento vem da faturadora + raiz
    do CNPJ, não de formatos diferentes do número.
    """
    if origem is None or destino is None:
        return False
    if nf_origem is None:
        if isinstance(origem, dict):
            nf_origem = origem.get('nf')
        else:
            nf_origem = getattr(origem, 'nf', None)
    if nf_destino is None:
        if isinstance(destino, dict):
            nf_destino = destino.get('nf')
        else:
            nf_destino = getattr(destino, 'nf', None)
    nk_o = nf_normalizada(nf_origem)
    nk_d = nf_normalizada(nf_destino)
    if not nk_o or nk_o != nk_d:
        return False
    if not mesma_faturadora(origem, destino):
        return False
    return obter_raiz_cnpj_cliente(origem) == obter_raiz_cnpj_cliente(destino)


def chave_pedido_transferencia(venda):
    """Pedido lógico para transferência: cliente + data (não cada item)."""
    if isinstance(venda, dict):
        cliente_id = venda.get('cliente_id')
        data_venda = venda.get('data_venda')
    else:
        cliente_id = getattr(venda, 'cliente_id', None)
        data_venda = getattr(venda, 'data_venda', None)
    return (cliente_id, _data_pedido(data_venda))


def qtd_pedidos_transferencia(vendas) -> int:
    """Quantidade de pedidos distintos (cliente + data) numa lista de vendas."""
    return len({chave_pedido_transferencia(v) for v in (vendas or [])})


def grupo_dentro_limite_transferencia(vendas) -> bool:
    """True se há 2 ou 3 pedidos distintos (matriz/filial, no máximo 3)."""
    return 1 < qtd_pedidos_transferencia(vendas) <= _MAX_PEDIDOS_TRANSFERENCIA


def montar_chaves_transferencia(linhas):
    """Triplas ``(nf_digitos, faturadora, raiz_cnpj)`` com 2 ou 3 pedidos.

    ``linhas`` é um iterável de
    ``(nf, empresa_faturadora, cliente_id, data[, cnpj[, venda_id]])``.
    Pedido = cliente + data, para um pedido com vários itens não virar
    transferência. A raiz do CNPJ do cliente entra na chave: matriz e
    filial (mesmos 8 primeiros dígitos) agrupam; empresas diferentes,
    não. Faturadora vazia só agrupa com outra vazia. O chamador já
    restringe ao ``empresa_id`` do tenant.
    """
    grupos = {}
    for linha in linhas:
        nf, fat, cliente_id, data_venda = linha[0], linha[1], linha[2], linha[3]
        cnpj = linha[4] if len(linha) > 4 else None
        venda_id = linha[5] if len(linha) > 5 else None
        nk = nf_digitos(nf)
        if not nk:
            continue
        fk = normalizar_empresa_faturadora(fat)
        raiz = _raiz_cnpj_cliente(cnpj, cliente_id=cliente_id, venda_id=venda_id)
        grupos.setdefault((nk, fk, raiz), set()).add(
            (cliente_id, _data_pedido(data_venda)),
        )
    return {
        chave for chave, pedidos in grupos.items()
        if 1 < len(pedidos) <= _MAX_PEDIDOS_TRANSFERENCIA
    }


def formatar_cnpj_humano(cnpj) -> str:
    """CNPJ para leitura: ``42.900.326/0001-15`` ou, se curto, a raiz ``42.900.326``."""
    digitos = re.sub(r'\D', '', str(cnpj or ''))
    if len(digitos) >= 14:
        base = digitos[:14]
        return (
            f'{base[0:2]}.{base[2:5]}.{base[5:8]}/'
            f'{base[8:12]}-{base[12:14]}'
        )
    raiz = raiz_cnpj_valida(cnpj)
    if len(raiz) == 8:
        return f'{raiz[0:2]}.{raiz[2:5]}.{raiz[5:8]}'
    return ''


def explicar_bloqueio_documento_na_venda(
    *,
    numero_nf,
    cnpj_documento,
    razao_documento,
    faturadora_documento,
    cnpj_cliente,
    faturadora_venda,
    curto=False,
) -> str:
    """Texto do aviso quando a NF da fila não pode ir sozinha para esta venda.

    Só há bloqueio nestes casos, os mesmos do vínculo automático:

    * o documento tem raiz de CNPJ e o cliente do pedido não tem;
    * as duas raízes são válidas e diferentes;
    * a faturadora do documento foi identificada e não é a do pedido.

    Sem esses sinais, devolve ``''``. Não altera a regra de vínculo.
    """
    nf = str(numero_nf or '').strip() or 'S/N'
    raiz_doc = raiz_cnpj_valida(cnpj_documento)
    raiz_cli = raiz_cnpj_valida(cnpj_cliente)
    fat_doc = normalizar_empresa_faturadora(faturadora_documento)
    fat_venda = normalizar_empresa_faturadora(faturadora_venda)
    cnpj_bloqueia = bool(raiz_doc) and raiz_doc != raiz_cli
    fat_bloqueia = bool(fat_doc) and fat_doc != fat_venda
    if not cnpj_bloqueia and not fat_bloqueia:
        return ''

    quem = re.sub(r'\s+', ' ', str(razao_documento or '')).strip() or 'outro destinatário'
    cnpj_txt = formatar_cnpj_humano(cnpj_documento) or (
        f'{raiz_doc[0:2]}.{raiz_doc[2:5]}.{raiz_doc[5:8]}' if raiz_doc else ''
    )
    if curto:
        partes = []
        if cnpj_bloqueia:
            partes.append(
                f'NF {nf} na fila pertence a {quem} (CNPJ {cnpj_txt}) — '
                f'cliente do pedido sem CNPJ ou divergente'
            )
        if fat_bloqueia:
            fat_pedido = fat_venda or 'sem faturadora'
            partes.append(
                f'NF {nf} na fila é da faturadora {fat_doc} e este pedido '
                f'está em {fat_pedido}'
            )
        return '. '.join(partes) + '. O vínculo automático foi bloqueado.'

    partes = []
    if cnpj_bloqueia:
        if not raiz_cli:
            motivo_cliente = 'o cliente deste pedido está sem CNPJ cadastrado'
        else:
            raiz_cli_txt = f'{raiz_cli[0:2]}.{raiz_cli[2:5]}.{raiz_cli[5:8]}'
            motivo_cliente = (
                f'o cliente deste pedido possui CNPJ diferente (raiz {raiz_cli_txt})'
            )
        partes.append(
            f'Existe documento da NF {nf} na fila para o CNPJ {cnpj_txt} ({quem}), '
            f'mas {motivo_cliente}.'
        )
    if fat_bloqueia:
        fat_pedido = fat_venda or 'sem empresa faturadora'
        partes.append(
            f'A empresa faturadora do documento ({fat_doc}) diverge da '
            f'faturadora deste pedido ({fat_pedido}).'
        )
    return (
        '⚠️ Atenção: ' + ' '.join(partes)
        + ' O vínculo automático foi bloqueado.'
    )
