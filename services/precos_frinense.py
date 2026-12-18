"""Tabela Frinense e comparativo do pedido do cliente.

A foto é lida no navegador (Tesseract.js). Este módulo só guarda o esquema,
a higienização do que a tela envia e a conta da diferença. Não chama API
externa e não usa chave.

Os preços da Frinense são R$/kg. No cliente, 20x500g e 25x400g podem vir
por pacote: modo explícito ou, no Automático, valor abaixo de R$ 28.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date

LIMIAR_PACOTE = 28.0
FATORES_PACOTE = {
    '20x500g': 0.5,
    '25x400g': 0.4,
}
PRECO_MAX = 999.99

_CHAVES_LISTA = ('itens', 'items', 'linhas', 'produtos', 'rows')
_CHAVES_IGNORAR = _CHAVES_LISTA + (
    'data_tabela', 'data', 'date', 'cliente_nome', 'cliente', 'empresa',
    'empresa_nome', 'ok', 'tipo', 'aviso', 'celulas', 'unidade', 'unit',
    'modo', 'descricao', 'descrição', 'nome', 'item', 'produto', 'secao',
    'seção', 'marca', 'corte', 'embalagem', 'coluna', 'peso',
)
_STOP_NOME = {
    'LTDA', 'ME', 'EIRELI', 'EPP', 'COMERCIO', 'COMERCIAL', 'ALIMENTOS',
    'DE', 'DA', 'DO', 'DOS', 'DAS', 'E', 'INDUSTRIA', 'DISTRIBUIDORA',
    'EMPRESA', 'COM', 'CIA',
}
_ALIASES_CORTE = {
    'PONTA DE AGULHA': 'PONTA DE AGULHA',
    'P A': 'PONTA DE AGULHA',
    'PA': 'PONTA DE AGULHA',
    'DIANTEIRO': 'DIANTEIRO',
    'TRASEIRO': 'TRASEIRO',
    'CUPIM': 'CUPIM',
    'PEITO/2PELOS': 'PEITO/2PELOS',
    'PEITO/2 PELOS': 'PEITO/2PELOS',
    'PEITO / 2 PELOS': 'PEITO/2PELOS',
    'PEITO 2 PELOS': 'PEITO/2PELOS',
    'PEITO 2PELOS': 'PEITO/2PELOS',
    '2 PELOS': 'PEITO/2PELOS',
    '2PELOS': 'PEITO/2PELOS',
    'LAGARTO PLANO': 'LAGARTO PLANO',
    'LARGATO PLANO': 'LAGARTO PLANO',
    'LAGARTO': 'LAGARTO PLANO',
    'LARGATO': 'LAGARTO PLANO',
    'COXAO PALETA': 'COXÃO PALETA',
    'COXAO': 'COXÃO PALETA',
    'PALETA': 'COXÃO PALETA',
    'PEITO': 'PEITO',
    'ROJAO 2X5KG': 'ROJÃO 2X5KG',
    'ROJAO 2X5 KG': 'ROJÃO 2X5KG',
    'ROJAO 2 X 5 KG': 'ROJÃO 2X5KG',
    'ROJAO': 'ROJÃO 2X5KG',
}
_ALIASES_EMB = {
    '1X30KG': '1x30kg',
    '1X30': '1x30kg',
    '30KG': '1x30kg',
    'KG': '1x30kg',
    'KILO': '1x30kg',
    '3X10KG': '3x10kg',
    '3X10': '3x10kg',
    '6X5KG': '6x5kg',
    '6X5KK': '6x5kg',
    '6X5': '6x5kg',
    '20X500G': '20x500g',
    '20X500': '20x500g',
    '500G': '20x500g',
    '25X400G': '25x400g',
    '25X400': '25x400g',
    '400G': '25x400g',
    '1KG': '1kg',
    '1KGS': '1kg',
    '2X5': '6x5kg',
    '2X5KG': '6x5kg',
    'PRECOUNICO': '1x30kg',
}


def _emb(identificador, rotulo=None, opcional=False):
    return {
        'id': identificador,
        'rotulo': rotulo or identificador,
        'opcional': opcional,
    }


_EMBALAGENS_JERKED = (
    _emb('1x30kg'),
    _emb('3x10kg'),
    _emb('6x5kg'),
    _emb('20x500g'),
    _emb('25x400g'),
    _emb('1kg', opcional=True),
)
_EMBALAGENS_PALETA = (
    _emb('1x30kg'),
    _emb('3x10kg'),
    _emb('6x5kg'),
)


def _corte(nome, embalagens):
    return {'nome': nome, 'embalagens': embalagens}


SECOES = (
    {
        'id': 'jerkedbeef',
        'titulo': 'FRINENSE JERKEDBEEF',
        'cortes': (
            _corte('PONTA DE AGULHA', _EMBALAGENS_JERKED),
            _corte('DIANTEIRO', _EMBALAGENS_JERKED),
            _corte('TRASEIRO', _EMBALAGENS_JERKED),
            _corte('CUPIM', _EMBALAGENS_JERKED),
            _corte('PEITO/2PELOS', _EMBALAGENS_JERKED),
            _corte('LAGARTO PLANO', _EMBALAGENS_JERKED),
            _corte('COXÃO PALETA', _EMBALAGENS_PALETA),
        ),
    },
    {
        'id': 'maxbeef',
        'titulo': 'MAXBEEF / SABOR DO AGRESTE',
        'cortes': (
            _corte('PONTA DE AGULHA', (_emb('1x30kg'), _emb('6x5kg'))),
            _corte('DIANTEIRO', (_emb('1x30kg'), _emb('6x5kg'))),
            _corte('PEITO', (_emb('1x30kg'),)),
            _corte('TRASEIRO', (_emb('1x30kg'),)),
            _corte('ROJÃO 2X5KG', (_emb('1x30kg', 'Preço único'),)),
        ),
    },
)

# (seção, corte) → ids de embalagem permitidos nessa linha.
INDICE = {
    (secao['id'], corte['nome']): tuple(emb['id'] for emb in corte['embalagens'])
    for secao in SECOES
    for corte in secao['cortes']
}


def schema_publico():
    """Estrutura enviada ao template e ao prompt de visão."""
    secoes = []
    for secao in SECOES:
        cortes = []
        for corte in secao['cortes']:
            cortes.append({
                'nome': corte['nome'],
                'embalagens': [
                    {
                        'id': emb['id'],
                        'rotulo': emb['rotulo'],
                        'opcional': bool(emb.get('opcional')),
                        'pacote': emb['id'] in FATORES_PACOTE,
                    }
                    for emb in corte['embalagens']
                ],
            })
        secoes.append({
            'id': secao['id'],
            'titulo': secao['titulo'],
            'cortes': cortes,
        })
    return {
        'limiar_pacote': LIMIAR_PACOTE,
        'fatores_pacote': dict(FATORES_PACOTE),
        'secoes': secoes,
    }


def norm(texto):
    """Maiúsculas, sem acento, com barra preservada."""
    base = unicodedata.normalize('NFKD', str(texto or ''))
    base = ''.join(ch for ch in base if not unicodedata.combining(ch))
    base = base.upper().replace('.', ' ')
    base = re.sub(r'[^A-Z0-9/]+', ' ', base)
    return re.sub(r'\s+', ' ', base).strip()


def _compactar(texto):
    return re.sub(r'[^A-Z0-9]', '', norm(texto))


def canon_secao(chave):
    s = norm(chave)
    if not s:
        return None
    if 'MAXBEEF' in s or 'SABOR DO AGRESTE' in s:
        return 'maxbeef'
    if 'JERKED' in s or s in ('CHARQUE', 'FRINENSE', 'FRINENSE JERKEDBEEF'):
        return 'jerkedbeef'
    return None


def canon_corte(valor):
    s = norm(valor)
    if not s:
        return None
    if s in _ALIASES_CORTE:
        return _ALIASES_CORTE[s]
    if 'ROJAO' in s:
        return 'ROJÃO 2X5KG'
    if 'LARGATO' in s or 'LAGARTO' in s or re.search(r'\bL P\b', s) or re.search(r'\bLP\b', s):
        return 'LAGARTO PLANO'
    if 'COXAO' in s or re.search(r'\bPALETA\b', s):
        return 'COXÃO PALETA'
    if '2 PELOS' in s or '2PELOS' in s.replace(' ', '') or 'PEITO/2' in s:
        return 'PEITO/2PELOS'
    if 'CUPIM' in s:
        return 'CUPIM'
    if 'DIANTEIRO' in s:
        return 'DIANTEIRO'
    if 'TRASEIRO' in s:
        return 'TRASEIRO'
    if 'PONTA DE AGULHA' in s or re.search(r'\bP A\b', s) or re.search(r'\bPA\b', s):
        return 'PONTA DE AGULHA'
    if re.search(r'\bPEITO\b', s):
        return 'PEITO'
    return None


def detectar_embalagem_texto(texto, pedido_cliente=False):
    """Embalagem citada numa descrição livre (pedido ou apelido de coluna).

    400g e 500g vêm antes de qualquer ``kg``. No pedido do cliente, ``2x5``,
    ``6x5``, ``5kg`` e o ``Kg`` isolado (``Charque Kg ...``) vão para ``6x5kg``.
    Fora do pedido, ``Charque Kg`` sem gramagem continua a peça de 30 kg.
    """
    t = norm(texto)
    c = _compactar(t)
    if not c:
        return None
    if '400' in c and 'G' in c and 'KG' not in c:
        return '25x400g'
    if '500' in c and 'G' in c and 'KG' not in c:
        return '20x500g'
    if pedido_cliente:
        if '3X10' in c or re.search(r'\b10\s*KG\b', t):
            return '3x10kg'
        if '1X30' in c or re.search(r'\b30\s*KG\b', t):
            return '1x30kg'
        if re.search(r'(?:^|\s)[1IL]\s*KG\b', t):
            return '1kg'
        if '6X5' in c or '2X5' in c or re.search(r'\b5\s*KG\b', t):
            return '6x5kg'
        if re.search(r'\bKG\b', t):
            return '6x5kg'
        return None
    if '6X5' in c or '2X5' in c or re.search(r'(?<!\d)5\s*KG\b', t):
        return '6x5kg'
    if '3X10' in c:
        return '3x10kg'
    if '1X30' in c:
        return '1x30kg'
    if re.search(r'\b1\s*KG\b', t):
        return '1kg'
    if re.search(r'\bKG\b', t):
        return '1x30kg'
    return None


def canon_embalagem(valor):
    if valor is None:
        return None
    c = _compactar(valor)
    if not c:
        return None
    direto = _ALIASES_EMB.get(c)
    if direto:
        return direto
    # Rótulos curtos ("6x5kk", "500g"). Frases longas ficam com o parser de item.
    if len(c) <= 12:
        return detectar_embalagem_texto(str(valor))
    return None


def _texto_maxbeef(texto):
    t = norm(texto)
    return 'MAXBEEF' in t or ('SABOR' in t and 'AGRESTE' in t)


def _hint_secao(secao_hint):
    if secao_hint in ('jerkedbeef', 'maxbeef'):
        return secao_hint
    return canon_secao(secao_hint) or ''


def resolver_destino(secao_hint, corte, emb, texto=''):
    """Devolve (seção, corte canônico, embalagem) ou None se a combinação não existe."""
    corte_n = canon_corte(corte)
    emb_n = canon_embalagem(emb)
    if not corte_n or not emb_n:
        return None
    candidatos = [
        secao_id
        for (secao_id, nome), embs in INDICE.items()
        if nome == corte_n and emb_n in embs
    ]
    hint = _hint_secao(secao_hint)
    texto_n = norm(texto)
    if hint == 'jerkedbeef' and _texto_maxbeef(texto_n) and 'maxbeef' in candidatos:
        return 'maxbeef', corte_n, emb_n
    if hint in candidatos:
        return hint, corte_n, emb_n
    if _texto_maxbeef(texto_n) and 'maxbeef' in candidatos:
        return 'maxbeef', corte_n, emb_n
    if 'jerkedbeef' in candidatos and not _texto_maxbeef(texto_n):
        return 'jerkedbeef', corte_n, emb_n
    if len(candidatos) == 1:
        return candidatos[0], corte_n, emb_n
    return None


def _opcao_unica(corte, secao_hint):
    """(seção, embalagem) quando o corte só tem uma coluna possível."""
    hint = _hint_secao(secao_hint)
    pares = []
    for (secao_id, nome), embs in INDICE.items():
        if nome != corte:
            continue
        if hint and secao_id != hint:
            continue
        if len(embs) == 1:
            pares.append((secao_id, embs[0]))
    if hint:
        return pares
    if len(pares) == 1:
        return pares
    return []


def parse_preco(valor):
    """Número positivo até 999,99. Aceita ``18,00``, ``R$ 23,05`` e dict com valor."""
    if isinstance(valor, dict):
        for chave in ('valor', 'preco', 'preço', 'bruto_unit', 'bruto', 'unitario', 'unitário'):
            if chave in valor and valor[chave] not in (None, ''):
                return parse_preco(valor[chave])
        return None
    if isinstance(valor, bool) or valor is None:
        return None
    if isinstance(valor, (int, float)):
        numero = float(valor)
    else:
        s = str(valor).strip()
        if not s or s.lower() in ('null', 'none', '-', '—', '–', 'n/a', 'na'):
            return None
        s = s.replace('R$', '').replace(' ', '')
        if not s:
            return None
        if ',' in s and '.' in s:
            if s.rfind(',') > s.rfind('.'):
                s = s.replace('.', '').replace(',', '.')
            else:
                s = s.replace(',', '')
        elif ',' in s:
            s = s.replace(',', '.')
        try:
            numero = float(s)
        except ValueError:
            return None
    if numero != numero or numero <= 0 or numero > PRECO_MAX:
        return None
    return round(numero, 4)


def inferir_modo(embalagem, unidade, modo):
    """``pacote``, ``kg`` ou ``auto``. Fora de 400g/500g o preço já é por kg."""
    if embalagem not in FATORES_PACOTE:
        return 'kg'
    m = norm(modo)
    if m in ('PACOTE', 'KG', 'AUTO'):
        return m.lower()
    u = norm(unidade)
    compacto = _compactar(u)
    if (
        'PACOTE' in u
        or u in ('UN', 'UND', 'UNIDADE', 'PC', 'PCT')
        or compacto in ('400G', '500G', 'G', 'GR', 'GRS')
    ):
        return 'pacote'
    if u in ('KG', 'KILO', 'QUILO', 'QUILOS') or compacto in ('KG', 'KGS'):
        return 'kg'
    return 'auto'


def normalizar_celula(cel, embalagem, tipo):
    if isinstance(cel, dict):
        valor = parse_preco(cel)
        unidade = cel.get('unidade') or cel.get('unit') or ''
        modo = cel.get('modo') or ''
    else:
        valor = parse_preco(cel)
        unidade = ''
        modo = ''
    if valor is None:
        return None
    if tipo == 'frinense':
        return valor
    return {
        'valor': valor,
        'modo': inferir_modo(embalagem, unidade, modo),
    }


def _descricao_indica_pacote(descricao, embalagem):
    t = norm(descricao)
    if embalagem == '25x400g' and '400' in t:
        return True
    if embalagem == '20x500g' and '500' in t:
        return True
    return False


def gravar(destino, secao_hint, corte, emb, cel, texto, tipo, modo_extra=''):
    resolvido = resolver_destino(secao_hint, corte, emb, texto)
    if not resolvido:
        return False
    secao_id, corte_n, emb_n = resolvido
    normal = normalizar_celula(cel, emb_n, tipo)
    if normal is None:
        return False
    if (
        modo_extra
        and tipo == 'cliente'
        and isinstance(normal, dict)
        and normal.get('modo') == 'auto'
    ):
        normal['modo'] = modo_extra
    destino.setdefault(secao_id, {}).setdefault(corte_n, {})[emb_n] = normal
    return True


def mapear_descricao(texto, pedido_cliente=False):
    """Linha de pedido → (seção, corte, embalagem) ou None."""
    bruto = str(texto or '').strip()
    if not bruto:
        return None
    t = norm(bruto)
    corte = 'ROJÃO 2X5KG' if 'ROJAO' in t else canon_corte(t)
    if not corte:
        return None
    emb = detectar_embalagem_texto(t, pedido_cliente=pedido_cliente)
    secao_hint = ''
    if corte == 'ROJÃO 2X5KG' or _texto_maxbeef(t):
        secao_hint = 'maxbeef'
    elif corte == 'PEITO/2PELOS':
        secao_hint = 'jerkedbeef'
    elif corte == 'PEITO':
        secao_hint = 'maxbeef'
    if corte == 'ROJÃO 2X5KG':
        emb = '1x30kg'
    if emb is None:
        unica = _opcao_unica(corte, secao_hint)
        if len(unica) == 1:
            return unica[0][0], corte, unica[0][1]
        return None
    return resolver_destino(secao_hint, corte, emb, t)


def _extrair_valor_item(item):
    for chave in ('bruto_unit', 'bruto', 'valor', 'preco', 'preço', 'unitario', 'unitário'):
        if chave in item and item[chave] not in (None, ''):
            return item[chave]
    return None


def _com_unidade(cel, unidade, modo):
    if not unidade and not modo:
        return cel
    if isinstance(cel, dict):
        novo = dict(cel)
        if unidade and not novo.get('unidade'):
            novo['unidade'] = unidade
        if modo and not novo.get('modo'):
            novo['modo'] = modo
        return novo
    return {'valor': cel, 'unidade': unidade, 'modo': modo}


def aplicar_item(destino, item, secao_hint, tipo):
    if not isinstance(item, dict):
        return
    partes_desc = []
    for chave in ('descricao', 'descrição', 'nome', 'item', 'produto'):
        texto = str(item.get(chave) or '').strip()
        if texto:
            partes_desc.append(texto)
    descricao = ' '.join(partes_desc)
    corte_bruto = str(item.get('corte') or '').strip()
    emb_bruto = str(item.get('embalagem') or item.get('coluna') or item.get('peso') or '').strip()
    secao_item = str(item.get('secao') or item.get('seção') or item.get('marca') or '').strip()
    unidade = item.get('unidade') or item.get('unit') or ''
    modo = item.get('modo') or ''
    valor = _extrair_valor_item(item)
    texto = ' '.join(p for p in (secao_item, descricao, corte_bruto, emb_bruto) if p)
    hint = secao_item or secao_hint or ''

    corte_explicito = canon_corte(corte_bruto) if corte_bruto else None
    if corte_explicito:
        gravou_coluna = False
        for chave, cel in item.items():
            emb = canon_embalagem(chave)
            if not emb:
                continue
            extra = ''
            if (
                tipo == 'cliente'
                and not modo
                and not unidade
                and descricao
                and _descricao_indica_pacote(descricao, emb)
            ):
                extra = 'pacote'
            if gravar(
                destino, hint, corte_explicito, emb,
                _com_unidade(cel, unidade, modo), texto, tipo, extra,
            ):
                gravou_coluna = True
        if gravou_coluna:
            return

    mapeado = mapear_descricao(texto, pedido_cliente=(tipo == 'cliente'))
    corte = corte_explicito or (mapeado[1] if mapeado else None)
    emb = canon_embalagem(emb_bruto) if emb_bruto else None
    if emb is None and mapeado:
        emb = mapeado[2]
    if mapeado and not secao_item and not secao_hint:
        hint = mapeado[0]
    elif mapeado and not hint:
        hint = mapeado[0]
    if not corte or not emb or valor is None:
        return
    modo_extra = ''
    if (
        tipo == 'cliente'
        and not modo
        and not unidade
        and descricao
        and _descricao_indica_pacote(descricao, emb)
    ):
        modo_extra = 'pacote'
    gravar(
        destino, hint, corte, emb,
        _com_unidade(valor, unidade, modo), texto, tipo, modo_extra,
    )


def aplicar_mapa(destino, mapa, secao_hint, tipo):
    if isinstance(mapa, list):
        for item in mapa:
            aplicar_item(destino, item, secao_hint, tipo)
        return
    if not isinstance(mapa, dict):
        return
    for chave, valor in mapa.items():
        if chave in _CHAVES_IGNORAR:
            continue
        secao_id = canon_secao(chave)
        if secao_id and isinstance(valor, (dict, list)):
            aplicar_mapa(destino, valor, secao_id, tipo)
            continue
        corte = canon_corte(chave)
        if not corte:
            continue
        if isinstance(valor, dict):
            for emb_chave, cel in valor.items():
                if emb_chave in _CHAVES_IGNORAR:
                    continue
                emb = canon_embalagem(emb_chave)
                if not emb:
                    continue
                gravar(destino, secao_hint, corte, emb, cel, '', tipo)
            continue
        if isinstance(valor, list):
            aplicar_mapa(destino, valor, secao_hint, tipo)
            continue
        unica = _opcao_unica(corte, secao_hint)
        if len(unica) == 1:
            gravar(destino, unica[0][0], corte, unica[0][1], valor, '', tipo)
    for chave_lista in _CHAVES_LISTA:
        if isinstance(mapa.get(chave_lista), list):
            aplicar_mapa(destino, mapa[chave_lista], secao_hint, tipo)


def contar_celulas(dados):
    total = 0
    for cortes in (dados or {}).values():
        if not isinstance(cortes, dict):
            continue
        for embs in cortes.values():
            if isinstance(embs, dict):
                total += len(embs)
    return total


def extrair_json(texto):
    if isinstance(texto, (dict, list)):
        return texto
    s = str(texto or '').strip()
    if s.startswith('```'):
        s = re.sub(r'^```(?:json)?\s*', '', s, flags=re.IGNORECASE)
        s = re.sub(r'\s*```$', '', s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        ini = s.find('{')
        fim = s.rfind('}')
        if ini >= 0 and fim > ini:
            return json.loads(s[ini:fim + 1])
        raise


def normalizar_data(valor):
    if valor is None:
        return None
    s = str(valor).strip()
    if not s or s.lower() in ('null', 'none'):
        return None
    s = s.split('T')[0].split(' ')[0]
    iso = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})', s)
    if iso:
        return _data_iso(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    br = re.fullmatch(r'(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})', s)
    if br:
        dia, mes, ano = int(br.group(1)), int(br.group(2)), int(br.group(3))
        if ano < 100:
            ano += 2000
        return _data_iso(ano, mes, dia)
    return None


def _data_iso(ano, mes, dia):
    if ano < 2000 or ano > 2100:
        return None
    try:
        return date(ano, mes, dia).isoformat()
    except ValueError:
        return None


def extrair_nome_curto(valor):
    """``Empresa: 001 Jns Comercio...`` vira ``JNS``."""
    s = str(valor or '').strip()
    s = re.sub(r'(?i)^empresa\s*:\s*', '', s)
    s = re.sub(r'^\d+\s*', '', s).strip(' -:')
    if not s:
        return None
    tokens = [t for t in norm(s).split() if t]
    uteis = [t for t in tokens if t not in _STOP_NOME and len(t) > 1]
    escolhido = uteis[0] if uteis else (tokens[0] if tokens else '')
    if not escolhido:
        return None
    return escolhido[:150]


def limpar_nome_cliente(valor):
    """Nome digitado na tela: preserva a caixa e corta em 150 caracteres."""
    if valor is None:
        return None
    s = re.sub(r'[\r\n\t]+', ' ', str(valor).replace('\x00', ''))
    s = re.sub(r'\s+', ' ', s).strip()
    if not s:
        return None
    return s[:150]


def carregar_matriz(texto):
    if isinstance(texto, dict):
        return texto
    if not texto:
        return {}
    try:
        dados = json.loads(texto)
    except (TypeError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def normalizar_leitura(bruto, tipo):
    """Aceita a matriz da tela, ou linhas de pedido, e devolve só chaves válidas."""
    if isinstance(bruto, str):
        bruto = extrair_json(bruto)
    if isinstance(bruto, list):
        bruto = {'itens': bruto}
    if not isinstance(bruto, dict):
        bruto = {}
    tipo = tipo if tipo in ('frinense', 'cliente') else 'frinense'
    dados = {}
    for extra in ('tabela', 'dados', 'precos', 'preços'):
        if isinstance(bruto.get(extra), dict):
            aplicar_mapa(dados, bruto[extra], '', tipo)
    aplicar_mapa(dados, bruto, '', tipo)
    data_tabela = None
    cliente_nome = None
    if tipo == 'frinense':
        data_tabela = normalizar_data(
            bruto.get('data_tabela') if 'data_tabela' in bruto else bruto.get('data') or bruto.get('date')
        )
    else:
        cliente_nome = extrair_nome_curto(
            bruto.get('cliente_nome') or bruto.get('cliente') or bruto.get('empresa') or bruto.get('empresa_nome')
        )
    return {
        'data_tabela': data_tabela,
        'cliente_nome': cliente_nome,
        'dados': dados,
        'celulas': contar_celulas(dados),
    }


def sanitizar_para_salvar(bruto, tipo):
    if isinstance(bruto, str):
        bruto = carregar_matriz(bruto)
    if not isinstance(bruto, dict):
        return {}
    return normalizar_leitura(bruto, tipo)['dados']


def espelhar_1kg_frinense(dados):
    """Na Frinense, o 1kg vazio recebe o 20x500g do mesmo corte.

    Um 1kg já preenchido permanece. A matriz do cliente não passa por aqui.
    """
    if not isinstance(dados, dict):
        return {}
    jerked = dados.get('jerkedbeef')
    if not isinstance(jerked, dict):
        return dados
    for (secao, corte), embs in INDICE.items():
        if secao != 'jerkedbeef' or '20x500g' not in embs or '1kg' not in embs:
            continue
        linha = jerked.get(corte)
        if not isinstance(linha, dict):
            continue
        origem = parse_preco(linha.get('20x500g'))
        if origem is None:
            continue
        if parse_preco(linha.get('1kg')) is not None:
            continue
        linha['1kg'] = origem
    return dados


def preco_comparavel(celula, embalagem):
    """Preço do cliente em R$/kg. Pacote de 400g divide por 0,4; 500g por 0,5.

    A mesma regra está em ``static/js/precos-frinense.js``. O limiar e os
    fatores saem de ``schema_publico`` para os dois lados usarem o mesmo número.
    """
    if isinstance(celula, dict):
        valor = parse_preco(celula.get('valor'))
        modo = str(celula.get('modo') or 'auto').lower()
    else:
        valor = parse_preco(celula)
        modo = 'auto'
    if valor is None:
        return None
    fator = FATORES_PACOTE.get(embalagem)
    if not fator or modo == 'kg':
        return valor
    if modo == 'pacote' or valor < LIMIAR_PACOTE:
        return round(valor / fator, 4)
    return valor


def diferenca_reais(preco_frinense, celula_cliente, embalagem):
    """Cliente por kg menos a tabela. Positivo quando o cliente cobre a Frinense."""
    fri = parse_preco(preco_frinense)
    cli = preco_comparavel(celula_cliente, embalagem)
    if fri is None or cli is None:
        return None
    return round(cli - fri, 4)
