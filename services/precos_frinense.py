"""Tabela Frinense, comparativo do pedido do cliente e leitura de imagem.

A leitura usa a API de visão já disponível no ambiente (Gemini, senão OpenAI),
via HTTP com ``requests``. Sem chave, a função levanta ``VisaoIndisponivel``
e a rota responde 400 — o processo não cai.

Os preços da Frinense são R$/kg. No cliente, 20x500g e 25x400g podem vir
por pacote: modo explícito ou, no Automático, valor abaixo de R$ 28.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import unicodedata
from datetime import date

logger = logging.getLogger(__name__)

LIMIAR_PACOTE = 28.0
FATORES_PACOTE = {
    '20x500g': 0.5,
    '25x400g': 0.4,
}
PRECO_MAX = 999.99

MENSAGEM_SEM_CHAVE = (
    'A leitura de imagem não está configurada. Adicione a variável de ambiente '
    'GEMINI_API_KEY no painel do Render (Environment) ou no ambiente local e '
    'reinicie o servidor. Se preferir a OpenAI, use OPENAI_API_KEY.'
)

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
    'TRASEIRO L P': 'TRASEIRO',
    'TRASEIRO LP': 'TRASEIRO',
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
    '2X5': '1x30kg',
    '2X5KG': '1x30kg',
    'PRECOUNICO': '1x30kg',
}


class VisaoIndisponivel(Exception):
    """Nenhuma chave de visão está configurada."""


class VisaoFalhou(Exception):
    """A API de visão não devolveu uma leitura utilizável."""


class ImagemInvalida(Exception):
    """Arquivo ausente, grande demais ou que não é uma imagem."""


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
    if 'LARGATO' in s or 'LAGARTO' in s:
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


def detectar_embalagem_texto(texto):
    """Embalagem citada numa descrição livre (pedido ou apelido de coluna)."""
    t = norm(texto)
    c = _compactar(t)
    if not c:
        return None
    if '400' in c:
        return '25x400g'
    if '500' in c:
        return '20x500g'
    if '6X5' in c:
        return '6x5kg'
    if '3X10' in c:
        return '3x10kg'
    if (re.search(r'\b1 KG\b', t) or re.search(r'\b1KG\b', t)) and '1X30' not in c:
        return '1kg'
    if '1X30' in c or '2X5' in c or re.search(r'\bKG\b', t):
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


def mapear_descricao(texto):
    """Linha de pedido → (seção, corte, embalagem) ou None."""
    bruto = str(texto or '').strip()
    if not bruto:
        return None
    t = norm(bruto)
    corte = 'ROJÃO 2X5KG' if 'ROJAO' in t else canon_corte(t)
    if not corte:
        return None
    emb = detectar_embalagem_texto(t)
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

    mapeado = mapear_descricao(texto)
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
    """Aceita o JSON da visão ou a matriz já canônica e devolve só chaves válidas."""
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


def montar_prompt(tipo):
    esquema = json.dumps(schema_publico()['secoes'], ensure_ascii=False)
    if tipo == 'cliente':
        return (
            'Você lê um print de pedido (WhatsApp ou ERP) e devolve SOMENTE JSON válido, '
            'sem markdown e sem texto fora do JSON. Não invente preços. Use ponto decimal. '
            'Campos ausentes ficam null.\n'
            'Extraia cliente_nome da linha de empresa. Exemplo: '
            '"Empresa: 001 Jns Comercio..." vira cliente_nome "JNS" '
            '(primeiro nome útil, sem o código numérico).\n'
            'Mapeie cada item pelo Bruto Unit impresso, sem converter pacote para kg. '
            'unidade é "kg" ou "pacote".\n'
            'Mapeamentos obrigatórios:\n'
            '- "Charque Kg Dianteiro" -> DIANTEIRO / 1x30kg\n'
            '- "Charque 400g Dianteiro" -> DIANTEIRO / 25x400g, unidade pacote\n'
            '- "Charque 500g Traseiro L.P." -> TRASEIRO / 20x500g, unidade pacote\n'
            '- "Charque Kg Cupim" -> CUPIM / 1x30kg\n'
            '- "Charque 1kg" -> embalagem 1kg\n'
            '- "Jerked Beef Kg P.A 2x5" -> PONTA DE AGULHA / 1x30kg\n'
            '- "6x5kk" significa 6x5kg; "LARGATO PLANO" significa LAGARTO PLANO\n'
            '- Maxbeef ou Sabor do Agreste vai na seção maxbeef; charque/jerked em jerkedbeef\n'
            '- "Rojão" -> ROJÃO 2X5KG / 1x30kg na seção maxbeef\n'
            'Seções e cortes permitidos:\n' + esquema + '\n'
            'Formato:\n'
            '{"cliente_nome": null, "itens": [{"secao": "jerkedbeef", "corte": "DIANTEIRO", '
            '"embalagem": "1x30kg", "bruto_unit": 0, "unidade": "kg", "descricao": ""}]}'
        )
    return (
        'Você lê uma foto da tabela de preços DR/Frinense (Jerked Beef e Maxbeef/'
        'Sabor do Agreste) e devolve SOMENTE JSON válido, sem markdown. '
        'Não invente preços. Use ponto decimal. Célula vazia, traço ou ilegível = null. '
        'Os valores já são R$/kg.\n'
        'Extraia data_tabela no formato AAAA-MM-DD quando a data aparecer na imagem.\n'
        'Apelidos: "6x5kk" = "6x5kg"; "LARGATO PLANO" = "LAGARTO PLANO".\n'
        'COXÃO PALETA só tem 1x30kg, 3x10kg e 6x5kg. '
        'ROJÃO 2X5KG tem um preço único na chave 1x30kg, seção maxbeef.\n'
        'Seções e cortes permitidos:\n' + esquema + '\n'
        'Formato:\n'
        '{"data_tabela": null, "jerkedbeef": {"PONTA DE AGULHA": {"1x30kg": null, '
        '"3x10kg": null, "6x5kg": null, "20x500g": null, "25x400g": null, "1kg": null}}, '
        '"maxbeef": {"ROJÃO 2X5KG": {"1x30kg": null}}}'
    )


def provedor_visao():
    """(``gemini``|``openai``, chave) ou None. Gemini tem prioridade."""
    gemini = (os.environ.get('GEMINI_API_KEY') or '').strip()
    openai = (os.environ.get('OPENAI_API_KEY') or '').strip()
    if gemini:
        return ('gemini', gemini)
    if openai:
        return ('openai', openai)
    return None


def visao_configurada():
    return provedor_visao() is not None


def _sem_segredo(texto, segredo):
    bruto = str(texto or '')
    if segredo:
        bruto = bruto.replace(segredo, '***')
    return bruto[:300]


def _modelos_gemini():
    escolhido = (os.environ.get('GEMINI_MODEL') or '').strip()
    if escolhido:
        return (escolhido,)
    return ('gemini-2.5-flash', 'gemini-2.0-flash')


def _texto_gemini(payload):
    candidatos = payload.get('candidates') or []
    if not candidatos or not isinstance(candidatos[0], dict):
        return ''
    partes = ((candidatos[0].get('content') or {}).get('parts') or [])
    return ''.join(
        p.get('text') or '' for p in partes if isinstance(p, dict)
    ).strip()


def _chamar_gemini(jpeg, chave, tipo):
    import requests

    prompt = montar_prompt(tipo)
    b64 = base64.b64encode(jpeg).decode('ascii')
    modelos = _modelos_gemini()
    ultimo = 'falha'
    for indice, modelo in enumerate(modelos):
        url = (
            'https://generativelanguage.googleapis.com/v1beta/models/'
            + modelo
            + ':generateContent'
        )
        corpo = {
            'contents': [{
                'role': 'user',
                'parts': [
                    {'text': prompt},
                    {'inlineData': {'mimeType': 'image/jpeg', 'data': b64}},
                ],
            }],
            'generationConfig': {
                'temperature': 0,
                'maxOutputTokens': 8192,
                'responseMimeType': 'application/json',
            },
        }
        try:
            resp = requests.post(
                url,
                headers={
                    'Content-Type': 'application/json',
                    'x-goog-api-key': chave,
                },
                json=corpo,
                timeout=(10, 25),
            )
        except requests.RequestException as exc:
            logger.warning('Gemini indisponível: %s', exc.__class__.__name__)
            raise VisaoFalhou('rede') from exc
        if resp.status_code == 404 and indice < len(modelos) - 1:
            ultimo = 'modelo'
            continue
        if resp.status_code >= 400:
            logger.warning(
                'Gemini HTTP %s: %s',
                resp.status_code,
                _sem_segredo(resp.text, chave),
            )
            raise VisaoFalhou('http')
        try:
            payload = resp.json()
        except ValueError as exc:
            raise VisaoFalhou('json') from exc
        texto = _texto_gemini(payload)
        if not texto:
            raise VisaoFalhou('vazio')
        return texto
    raise VisaoFalhou(ultimo)


def _chamar_openai(jpeg, chave, tipo):
    import requests

    modelo = (os.environ.get('OPENAI_MODEL') or 'gpt-4o-mini').strip() or 'gpt-4o-mini'
    b64 = base64.b64encode(jpeg).decode('ascii')
    corpo = {
        'model': modelo,
        'temperature': 0,
        'max_tokens': 4096,
        'response_format': {'type': 'json_object'},
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'text', 'text': montar_prompt(tipo)},
                {
                    'type': 'image_url',
                    'image_url': {'url': 'data:image/jpeg;base64,' + b64},
                },
            ],
        }],
    }
    try:
        resp = requests.post(
            'https://api.openai.com/v1/chat/completions',
            headers={
                'Authorization': 'Bearer ' + chave,
                'Content-Type': 'application/json',
            },
            json=corpo,
            timeout=(10, 25),
        )
    except requests.RequestException as exc:
        logger.warning('OpenAI indisponível: %s', exc.__class__.__name__)
        raise VisaoFalhou('rede') from exc
    if resp.status_code >= 400:
        logger.warning(
            'OpenAI HTTP %s: %s',
            resp.status_code,
            _sem_segredo(resp.text, chave),
        )
        raise VisaoFalhou('http')
    try:
        payload = resp.json()
        return payload['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise VisaoFalhou('json') from exc


def preparar_imagem_jpeg(conteudo):
    """Reencoda para JPEG RGB de no máximo 1600 px. Não grava o arquivo."""
    if not conteudo:
        raise ImagemInvalida('A imagem chegou vazia.')
    if len(conteudo) > 8 * 1024 * 1024:
        raise ImagemInvalida('A imagem deve ter até 8 MB.')
    try:
        from PIL import Image
    except ImportError as exc:
        raise VisaoFalhou('Pillow indisponível') from exc
    import io
    try:
        img = Image.open(io.BytesIO(conteudo))
        largura, altura = img.size
        if largura and altura and largura * altura > 24_000_000:
            raise ImagemInvalida('Essa imagem é grande demais para ler.')
        img.load()
    except ImagemInvalida:
        raise
    except Exception as exc:
        nome = exc.__class__.__name__
        if nome == 'DecompressionBombError':
            raise ImagemInvalida('Essa imagem é grande demais para ler.') from exc
        raise ImagemInvalida(
            'Não consegui abrir essa imagem. Envie JPG, PNG ou WEBP.'
        ) from exc
    if img.mode != 'RGB':
        img = img.convert('RGB')
    img.thumbnail((1600, 1600))
    saida = io.BytesIO()
    img.save(saida, format='JPEG', quality=82, optimize=True)
    return saida.getvalue()


def ler_precos_da_imagem(conteudo, tipo):
    """Lê a foto e devolve data/cliente e a matriz já normalizada.

    Sem chave, levanta ``VisaoIndisponivel`` antes de abrir a imagem.
    """
    if tipo not in ('frinense', 'cliente'):
        raise ImagemInvalida('Informe o tipo frinense ou cliente.')
    provedor = provedor_visao()
    if not provedor:
        raise VisaoIndisponivel(MENSAGEM_SEM_CHAVE)
    jpeg = preparar_imagem_jpeg(conteudo)
    nome, chave = provedor
    try:
        if nome == 'gemini':
            texto = _chamar_gemini(jpeg, chave, tipo)
        else:
            texto = _chamar_openai(jpeg, chave, tipo)
        bruto = extrair_json(texto)
    except (VisaoFalhou, ImagemInvalida):
        raise
    except Exception as exc:
        logger.warning('Falha ao interpretar a visão: %s', exc.__class__.__name__)
        raise VisaoFalhou('resposta inválida') from exc
    return normalizar_leitura(bruto, tipo)
