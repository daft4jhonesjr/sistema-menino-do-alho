"""Chave composta NF + empresa faturadora.

Duas faturadoras (PATY e DESTAK, por exemplo) podem emitir a mesma
numeração. Comparar só o número cruza pedido, boleto e nota fiscal.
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


def montar_chaves_transferencia(linhas):
    """Pares ``(nf_digitos, faturadora)`` com mais de um pedido.

    ``linhas`` é um iterável de ``(nf, empresa_faturadora, cliente_id, data)``.
    Pedido = cliente + data, para um pedido com vários itens não virar
    transferência. Faturadora vazia só agrupa com outra vazia.
    """
    grupos = {}
    for nf, fat, cliente_id, data_venda in linhas:
        nk = nf_digitos(nf)
        if not nk:
            continue
        fk = normalizar_empresa_faturadora(fat)
        grupos.setdefault((nk, fk), set()).add((cliente_id, _data_pedido(data_venda)))
    return {chave for chave, pedidos in grupos.items() if len(pedidos) > 1}
