"""Blueprint ``produtos`` — CRUD de produtos, fornecedores e tipos.

Rotas extraídas do legado ``app.py`` (Fase 2 da refatoração):

Listagem & relatórios
    * GET  /produtos                              listar_produtos
    * POST /produtos/exportar_relatorio           exportar_relatorio_produtos

Fornecedores
    * POST /fornecedores/novo                     novo_fornecedor
    * POST /fornecedores/<id>/editar              editar_fornecedor
    * POST /fornecedores/<id>/editar_ajax         editar_fornecedor_ajax
    * POST /fornecedores/<id>/excluir             excluir_fornecedor

Tipos de produto (admin nas operações destrutivas)
    * POST /tipos/novo                            novo_tipo_produto
    * POST /tipos/deletar/<id>                    deletar_tipo  (admin)
    * POST /tipos/editar/<id>                     editar_tipo   (admin)

Produtos (CRUD)
    * GET/POST /produtos/novo                     novo_produto
    * GET/POST /produtos/editar/<id>              editar_produto
    * POST /produtos/excluir/<id>                 excluir_produto
    * POST /produto/<id>/devolver                 devolver_produto
    * POST /bulk_delete_produtos                  bulk_delete_produtos
    * POST /produtos/atualizar_tipo_batch         produtos_atualizar_tipo_batch
    * GET/POST /produtos/importar                 importar_produtos  (admin)

API
    * GET  /api/produtos/<id>/fotos               get_fotos_produto
    * GET  /api/produto/<id>                      api_produto
    * GET  /api/produtos/disponiveis              api_produtos_disponiveis
    * GET  /api/estoque/fifo                      api_estoque_fifo

Endpoints novos: prefixo ``produtos.`` (ex.: ``produtos.listar_produtos``).

Proteção automática de tenant
-----------------------------
Toda rota deste blueprint exige ``login_required`` + ``tenant_required``.
Aplicamos via ``before_request`` para que rotas novas herdem a proteção
sem risco de esquecer um decorator. Rotas que precisam adicionalmente
de ``@admin_required`` (importar, deletar/editar tipo) mantêm o decorator
no próprio handler.
"""
from datetime import date, datetime
from decimal import Decimal
import csv
import io
import os
import re

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, jsonify, current_app, session, Response,
)
from sqlalchemy import asc, case, desc, extract, func
from sqlalchemy.orm import selectinload
from sqlalchemy.exc import IntegrityError, DataError, DatabaseError
import pandas as pd
from werkzeug.utils import secure_filename
import cloudinary.uploader

from models import db, Produto, ProdutoFoto, Fornecedor, TipoProduto, Venda
from services.auth_utils import (
    tenant_required, admin_required, _is_ajax,
    _checar_permissao_ou_redirecionar,
)
from services.db_utils import query_tenant, empresa_id_atual, _safe_db_commit
from services.cache_utils import limpar_cache_dashboard
from services.error_utils import erro_json
from services.config_helpers import (
    registrar_log, _EXTERNAL_TIMEOUT,
)
from services.files_utils import (
    _arquivo_imagem_permitido, _deletar_cloudinary_seguro,
    _cloudinary_thumb_url,
)
from services.vendas_services import _produto_com_lock
from services.estoque_fifo import listar_lotes_fifo
from services.csv_utils import (
    _msg_linha, _strip_quotes, _normalizar_nome_coluna,
    _normalizar_nome_busca, _parse_preco, _parse_quantidade,
    _parse_data_flex, COLUNA_ARQUIVO_PARA_BANCO,
)
# ``_limpar_valor_moeda`` foi extraído para ``routes/caixa.py`` (helper
# nativo do livro caixa, mas reutilizado aqui em formulários monetários).
from routes.caixa import _limpar_valor_moeda


produtos_bp = Blueprint('produtos', __name__)

# Limites defensivos para campos numéricos do produto.
# Numeric(10, 2) suporta no máximo 8 dígitos inteiros (10 - 2 = 8), ou seja:
# valor máximo = 99.999.999,99. Qualquer valor acima causa DataError no PostgreSQL.
LIMITE_VALOR_MAX = Decimal('99999999.99')
# Máximo de um INTEGER de 32 bits (tipo da coluna quantidade_entrada/estoque_atual).
LIMITE_QTD_MAX = 2_147_483_647


# ============================================================
# Proteção automática de tenant para todo o blueprint
# ============================================================
@produtos_bp.before_request
def _exigir_tenant_em_todas_rotas():
    """Roda antes de cada handler do blueprint — equivale a aplicar
    ``@login_required`` + ``@tenant_required`` em todas as rotas sem
    precisar repetir decorators. Reusa ``tenant_required`` de ``app.py``
    para centralizar as regras de redirecionamento (MASTER → /master-admin,
    sem empresa → /login com flash).
    """
    @tenant_required
    def _ok():
        return None

    resp = _ok()
    if resp is not None:
        return resp
    return _checar_permissao_ou_redirecionar('produtos')


# ============================================================
# Helpers exclusivos de produtos
# ============================================================

_ACENTOS_MAP = str.maketrans({
    'Á': 'A', 'À': 'A', 'Ã': 'A', 'Â': 'A',
    'É': 'E', 'Ê': 'E',
    'Í': 'I',
    'Ó': 'O', 'Ô': 'O', 'Õ': 'O',
    'Ú': 'U',
    'Ç': 'C',
})


def _strip_acentos(s):
    """Uppercase + remoção de acentos comuns em PT-BR. None/vazio -> ''."""
    if not s:
        return ''
    return str(s).strip().upper().translate(_ACENTOS_MAP)


def _carregar_tipos_cadastrados_set():
    """Carrega o set de TipoProduto.nome (uppercase, sem acento) da empresa atual.
    Centraliza a query para reuso entre os call sites do _normalizar_tipo_ui."""
    return {
        _strip_acentos(t.nome)
        for t in query_tenant(TipoProduto).all()
        if t.nome
    }


def _normalizar_tipo_ui(s, tipos_cadastrados=None):
    """Normaliza tipo respeitando os TipoProduto cadastrados pela empresa.

    Retorna o nome canônico (uppercase, sem acento) do tipo se ele estiver
    na lista de tipos cadastrados; caso contrário, devolve 'OUTROS'.

    ``tipos_cadastrados`` é um ``set`` (ou iterável) com os nomes já
    normalizados via ``_strip_acentos``. Se ``None``, a função consulta
    o banco — pattern útil em scripts e em call sites isolados que não
    têm o set pré-carregado. Para evitar N+1 query em listagens grandes,
    sempre prefira passar ``tipos_cadastrados`` pré-carregado.
    """
    t = _strip_acentos(s)
    if not t:
        return 'OUTROS'
    if tipos_cadastrados is None:
        tipos_cadastrados = _carregar_tipos_cadastrados_set()
    if t in tipos_cadastrados:
        return t
    return 'OUTROS'


def _is_placeholder_nome(valor):
    """Retorna True se o valor é vazio ou placeholder não desejado no nome."""
    txt = str(valor or '').strip().upper()
    return txt in {'', 'S/N', 'N/A', 'NA', 'NENHUMA'}


def _montar_nome_produto(*partes):
    """Monta nome do produto ignorando placeholders e espaços extras."""
    partes_validas = []
    for parte in partes:
        txt = str(parte or '').strip()
        if _is_placeholder_nome(txt):
            continue
        partes_validas.append(txt)
    return " ".join(partes_validas)


def gerar_nome_produto(tipo, nacionalidade, marca, data_chegada, tamanho):
    """Gera nome do produto ignorando placeholders como N/A e S/N.

    Exposto module-level para que rotas legadas em ``app.py`` (ex.: vendas
    que reaproveitam a montagem em fluxos antigos) consigam importar via
    ``from routes.produtos import gerar_nome_produto`` se necessário.
    """
    if isinstance(data_chegada, date):
        data_formatada = data_chegada.strftime('%d/%m/%y')
    elif isinstance(data_chegada, str):
        try:
            data_obj = date.fromisoformat(data_chegada)
            data_formatada = data_obj.strftime('%d/%m/%y')
        except Exception:
            data_formatada = date.today().strftime('%d/%m/%y')
    else:
        data_formatada = date.today().strftime('%d/%m/%y')

    tipo_txt = str(tipo or '').strip().upper()
    nacionalidade_txt = str(nacionalidade or '').strip().upper()
    marca_txt = str(marca or '').strip().upper()
    tamanho_txt = str(tamanho or '').strip().upper()
    return _montar_nome_produto(tipo_txt, nacionalidade_txt, marca_txt, data_formatada, tamanho_txt)


def _validar_sacola(tipo, nacionalidade, marca, tamanho):
    """Valida e normaliza campos conforme o tipo. Retorna (nacionalidade, marca, tamanho) ou levanta ValueError."""
    t = (tipo or '').strip().upper()
    nac = (nacionalidade or '').strip().upper().replace('N/A', 'NA')
    tam = (tamanho or '').strip().upper().replace('N/A', 'NA')

    if t == 'SACOLA':
        nacionalidade = 'N/A'
        marca = 'SOPACK'
        tam_clean = tam.replace(' ', '')
        if tam_clean not in ('P', 'M', 'G', 'S/N'):
            raise ValueError('Para SACOLA, tamanho deve ser P, M, G ou S/N.')
        return nacionalidade, marca, tam_clean

    if t == 'ALHO':
        # Nacionalidade e tamanho agora são configuráveis via TipoProduto.
        # A validação fica apenas no frontend (opções dinâmicas do select).
        return (nacionalidade or '').strip(), (marca or '').strip(), tam

    if nac in ('NA', 'N/A', ''):
        nac = 'N/A'
    if tam in ('NA', 'N/A', ''):
        tam = 'N/A'
    return nac, (marca or '').strip(), tam


def _extrair_config_atributos_form(form):
    """Lê campos do formulário e devolve dict compatível com TipoProduto.set_config."""
    def _bool(key):
        v = form.get(key)
        return str(v or '').strip().lower() in ('1', 'on', 'true', 'yes', 'sim')

    return {
        'usa_nacionalidade': _bool('usa_nacionalidade'),
        'nacionalidades_opcoes': str(form.get('nacionalidades_opcoes') or '').strip(),
        'usa_caminhoneiro': _bool('usa_caminhoneiro'),
        'usa_tamanho': _bool('usa_tamanho'),
        'tamanhos_opcoes': str(form.get('tamanhos_opcoes') or '').strip(),
        'usa_marca': _bool('usa_marca'),
        'marcas_opcoes': str(form.get('marcas_opcoes') or '').strip(),
    }


def _row_get(row, *keys):
    for k in keys:
        if k not in row:
            continue
        v = row[k]
        if pd.isna(v):
            continue
        s = str(v).strip()
        if s != '':
            return v
    return None


# Ordem posicional para importação "raw" (sem cabeçalho): coluna 3 = Valor Total (ignorada)
_RAW_IMPORT_MAP = [
    ('nome_produto', 0),       # Produto
    ('preco_custo', 1),        # Preço Custo (string suja -> float no tratamento)
    ('quantidade_entrada', 2), # Quantidade
    None,                      # Index 3: Valor Total (ignorar)
    ('data_chegada', 4),       # Data Chegada
    ('tipo', 5),
    ('fornecedor', 6),
    ('nacionalidade', 7),
    ('tamanho', 8),
    ('marca', 9),
    ('caminhoneiro', 10),
]


def _load_csv_produtos_flexible(filepath):
    """Carrega CSV de importação de produtos com detecção de formato.

    - Se não houver vírgulas na primeira linha, usa Tab (\\t) como separador.
    - Se a primeira linha contiver 'R$', assume formato raw (sem cabeçalho)
      e mapeamento posicional.

    Retorna ``(df, is_raw)``. Em modo raw, ``df`` já tem colunas canônicas.
    """
    try:
        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
            content = f.read()
    except Exception:
        return None, False
    lines = [ln.strip() for ln in content.strip().splitlines() if ln.strip()]
    if not lines:
        return None, False
    first_line = lines[0]
    sep = '\t' if '\t' in first_line else ','
    is_raw = 'R$' in first_line
    if is_raw:
        rows = []
        reader = csv.reader(io.StringIO(content), delimiter=sep, quotechar='"')
        for row in reader:
            if not row:
                continue
            d = {}
            for i, entry in enumerate(_RAW_IMPORT_MAP):
                if entry is None:
                    continue
                key, idx = entry
                d[key] = row[idx] if idx < len(row) else ''
            rows.append(d)
        df = pd.DataFrame(rows)
        return df, True
    df = pd.read_csv(io.StringIO(content), sep=sep, engine='python', quoting=csv.QUOTE_MINIMAL, on_bad_lines='warn')
    return df, False


# ============================================================
# Rotas
# ============================================================

@produtos_bp.route('/produtos')
def listar_produtos():
    """
    Lista produtos do ano ativo com totais por tipo e paginação.

    Query params: ordem_data (crescente|decrescente), pagina, por_pagina.
    """
    ano_ativo = session.get('ano_ativo', datetime.now().year)

    ordem_data = (request.args.get('ordem_data') or 'decrescente').strip().lower()
    if ordem_data not in ('crescente', 'decrescente'):
        ordem_data = 'decrescente'

    # Query base com filtro por ano (data_chegada) e eager loading para evitar Query N+1
    # selectinload(Produto.fotos) evita N+1 ao exibir galeria de fotos no modal
    query_base = query_tenant(Produto).options(selectinload(Produto.fotos)).filter(
        extract('year', Produto.data_chegada) == ano_ativo
    )

    # Ordenação primária: produtos com estoque > 0 primeiro, zerados/negativos depois.
    ordem_estoque = case(
        (Produto.estoque_atual > 0, 0),
        else_=1
    )

    if ordem_data == 'crescente':
        query_ordenada = query_base.order_by(ordem_estoque, asc(Produto.data_chegada), asc(Produto.id))
    else:
        query_ordenada = query_base.order_by(ordem_estoque, desc(Produto.data_chegada), desc(Produto.id))

    # TOTAIS GLOBAIS: Calcular usando TODOS os produtos (sem paginação)
    produtos_todos = query_ordenada.all()

    # Carrega TipoProduto da empresa UMA vez para reutilizar nos buckets de
    # agrupamento (evita N+1 query no _normalizar_tipo_ui).
    tipos_cadastrados_objs = query_tenant(TipoProduto).order_by(TipoProduto.nome).all()
    tipos_cadastrados_set = {
        _strip_acentos(t.nome) for t in tipos_cadastrados_objs if t.nome
    }

    # Otimização: Calcular quantidade_vendida para todos os produtos de uma vez usando query agregada
    # Isso evita Query N+1 ao chamar produto.quantidade_vendida() para cada produto
    quantidade_vendida_por_produto = {}
    if produtos_todos:
        produto_ids = [p.id for p in produtos_todos]
        vendas_agregadas = db.session.query(
            Venda.produto_id,
            func.sum(Venda.quantidade_venda).label('total_vendido')
        ).filter(Venda.produto_id.in_(produto_ids))\
         .group_by(Venda.produto_id).all()

        for produto_id, total_vendido in vendas_agregadas:
            quantidade_vendida_por_produto[produto_id] = int(total_vendido) if total_vendido else 0

    # Calcular quantidade_entrada_real para TODOS os produtos (para totais globais)
    produtos_com_entrada_todos = []
    for produto in produtos_todos:
        quantidade_vendida = quantidade_vendida_por_produto.get(produto.id, 0)
        if produto.quantidade_entrada == 0 or produto.quantidade_entrada < (produto.estoque_atual + quantidade_vendida):
            quantidade_entrada_exibicao = produto.estoque_atual + quantidade_vendida
        else:
            quantidade_entrada_exibicao = produto.quantidade_entrada
        produtos_com_entrada_todos.append({
            'produto': produto,
            'quantidade_entrada_exibicao': quantidade_entrada_exibicao
        })

    # Agrupar TODOS os produtos por tipo para calcular totais globais
    produtos_por_tipo_todos = {}
    for item in produtos_com_entrada_todos:
        tipo_key = _normalizar_tipo_ui(item['produto'].tipo, tipos_cadastrados_set)
        if tipo_key not in produtos_por_tipo_todos:
            produtos_por_tipo_todos[tipo_key] = []
        produtos_por_tipo_todos[tipo_key].append(item)

    # Otimização: Calcular lucro_realizado para todos os produtos de uma vez usando query agregada
    lucro_realizado_por_produto = {}
    if produtos_todos:
        produto_ids = [p.id for p in produtos_todos]
        lucros_agregados = db.session.query(
            Venda.produto_id,
            func.sum((Venda.preco_venda - Produto.preco_custo) * Venda.quantidade_venda).label('lucro_total')
        ).join(Produto, Venda.produto_id == Produto.id)\
         .filter(Venda.produto_id.in_(produto_ids))\
         .group_by(Venda.produto_id).all()

        for produto_id, lucro_total in lucros_agregados:
            lucro_realizado_por_produto[produto_id] = float(lucro_total) if lucro_total else 0.0

    # Lucro médio por unidade: derivado dos dois dicts já agregados (sem novas queries).
    lucro_medio_por_produto = {}
    for pid, lucro in lucro_realizado_por_produto.items():
        qtd = quantidade_vendida_por_produto.get(pid, 0)
        lucro_medio_por_produto[pid] = (lucro / qtd) if qtd else 0.0

    # Margem real (%) sobre o faturamento das unidades já saídas do estoque.
    # qtd_vendida = qtd_entrada - estoque_atual; CMV = qtd_vendida * preço;
    # faturamento = CMV + lucro_realizado; margem = lucro / faturamento * 100.
    margem_percentual_por_produto = {}
    for item in produtos_com_entrada_todos:
        produto = item['produto']
        qtd_entrada = int(item['quantidade_entrada_exibicao'] or 0)
        qtd_vendida = qtd_entrada - int(produto.estoque_atual or 0)
        if qtd_vendida <= 0:
            margem_percentual_por_produto[produto.id] = 0.0
            continue
        lucro_realizado = float(lucro_realizado_por_produto.get(produto.id, 0.0))
        cmv = qtd_vendida * float(produto.preco_custo or 0)
        faturamento = cmv + lucro_realizado
        if faturamento > 0:
            margem_percentual_por_produto[produto.id] = round(
                (lucro_realizado / faturamento) * 100, 1
            )
        else:
            margem_percentual_por_produto[produto.id] = 0.0

    # Calcular totais globais por tipo (usando TODOS os produtos)
    totais_por_tipo = {}
    for tipo, itens in produtos_por_tipo_todos.items():
        investimento_paty = 0.0
        investimento_destak = 0.0
        for it in itens:
            valor = float(it['produto'].preco_custo) * it['quantidade_entrada_exibicao']
            f = (it['produto'].fornecedor or '').upper()
            if f == 'PATY':
                investimento_paty += valor
            elif 'DESTAK' in f or f == 'DESTAK':
                investimento_destak += valor
        totais_por_tipo[tipo] = {
            'total_investido': sum(
                float(it['produto'].preco_custo) * it['quantidade_entrada_exibicao']
                for it in itens
            ),
            'investimento_paty': investimento_paty,
            'investimento_destak': investimento_destak,
            'total_qtd_entrada': sum(it['quantidade_entrada_exibicao'] for it in itens),
            'total_estoque_atual': sum(it['produto'].estoque_atual for it in itens),
            'total_valor_estoque_atual': sum(
                float(it['produto'].preco_custo) * float(it['produto'].estoque_atual or 0)
                for it in itens
            ),
            'total_lucro_realizado': sum(lucro_realizado_por_produto.get(it['produto'].id, 0.0) for it in itens),
        }

    # PAGINAÇÃO: aplicar somente na listagem exibida (totais continuam com todos os produtos).
    is_ajax = request.args.get('ajax', type=int) == 1
    page = request.args.get('page', 1, type=int) or 1
    per_page = 20
    if page < 1:
        page = 1

    pagination = query_ordenada.paginate(page=page, per_page=per_page, error_out=False)

    # Em requisições normais, se vier página além do fim, clamp para a última existente.
    if not is_ajax and pagination.pages and page > pagination.pages:
        page = pagination.pages
        pagination = query_ordenada.paginate(page=page, per_page=per_page, error_out=False)

    # Em requisições AJAX, página além do fim deve retornar vazio para evitar duplicação.
    if is_ajax and not pagination.items:
        return jsonify({'html': '', 'has_next': False, 'page': page})

    produtos_paginados = pagination.items

    # Calcular quantidade_entrada_real apenas para produtos paginados
    produtos_com_entrada_real = []
    for produto in produtos_paginados:
        quantidade_vendida = quantidade_vendida_por_produto.get(produto.id, 0)
        if produto.quantidade_entrada == 0 or produto.quantidade_entrada < (produto.estoque_atual + quantidade_vendida):
            quantidade_entrada_exibicao = produto.estoque_atual + quantidade_vendida
        else:
            quantidade_entrada_exibicao = produto.quantidade_entrada
        produtos_com_entrada_real.append({
            'produto': produto,
            'quantidade_entrada_exibicao': quantidade_entrada_exibicao
        })

    # Agrupar apenas produtos paginados para exibição
    produtos_por_tipo = {}
    for item in produtos_com_entrada_real:
        tipo_key = _normalizar_tipo_ui(item['produto'].tipo, tipos_cadastrados_set)
        if tipo_key not in produtos_por_tipo:
            produtos_por_tipo[tipo_key] = []
        produtos_por_tipo[tipo_key].append(item)

    # Ordenar dentro de cada tipo: ativos primeiro, depois esgotados;
    # em ambos os grupos, ordena por data_chegada (padrão: decrescente).
    for tipo in produtos_por_tipo:
        def _data_key(x):
            d = x['produto'].data_chegada
            if d is None:
                return date.min
            return d.date() if hasattr(d, 'date') else d

        ativos = [it for it in produtos_por_tipo[tipo] if (it['produto'].estoque_atual or 0) > 0]
        inativos = [it for it in produtos_por_tipo[tipo] if (it['produto'].estoque_atual or 0) <= 0]
        desc_data = (ordem_data == 'decrescente')
        ativos.sort(key=_data_key, reverse=desc_data)
        inativos.sort(key=_data_key, reverse=desc_data)
        produtos_por_tipo[tipo] = ativos + inativos

    # Ordem dinâmica multi-tenant: primeiro os TipoProduto cadastrados da empresa
    # (na ordem alfabética do cadastro), depois quaisquer tipos que apareçam em
    # produtos mas não estejam cadastrados (legado), e por fim "OUTROS" como
    # categoria especial coringa no final. Reusa a lista já carregada acima.
    tipos_cadastrados = [
        _strip_acentos(t.nome) for t in tipos_cadastrados_objs if t.nome
    ]

    tipos_em_produtos = [k for k in produtos_por_tipo.keys() if k]
    nao_cadastrados = sorted(
        t for t in tipos_em_produtos
        if t not in tipos_cadastrados and t != 'OUTROS'
    )

    tipos_ordenados = []
    for t in tipos_cadastrados + nao_cadastrados:
        if t not in tipos_ordenados and t != 'OUTROS':
            tipos_ordenados.append(t)
    # Sempre coloca OUTROS no final, mesmo vazio (mantém botão "Corrigir Categoria" acessível).
    tipos_ordenados.append('OUTROS')

    produtos_agrupados = {}
    for tipo in tipos_ordenados:
        produtos_agrupados[tipo] = produtos_por_tipo.get(tipo, [])

    bacalhaus = [it['produto'] for it in produtos_agrupados.get('BACALHAU', [])]

    outros_itens = produtos_agrupados.get('OUTROS', [])
    produtos_outros = [{'id': it['produto'].id, 'nome_produto': it['produto'].nome_produto} for it in outros_itens]

    if is_ajax:
        # Retorna HTML + metadados para o frontend controlar paginação sem duplicar itens.
        html_linhas = render_template(
            '_linhas_entrada.html',
            produtos_agrupados=produtos_agrupados,
            current_page=page,
            quantidade_vendida_por_produto=quantidade_vendida_por_produto,
            lucro_realizado_por_produto=lucro_realizado_por_produto,
            lucro_medio_por_produto=lucro_medio_por_produto,
            margem_percentual_por_produto=margem_percentual_por_produto,
        )
        return jsonify({'html': html_linhas, 'has_next': pagination.has_next, 'page': page})

    fornecedores = query_tenant(Fornecedor).order_by(Fornecedor.nome).all()
    tipos_produto = query_tenant(TipoProduto).order_by(TipoProduto.nome).all()

    # Mapeia id -> config_atributos normalizado para o JS do formulário dinâmico.
    tipos_config_map = {str(t.id): t.get_config() for t in tipos_produto}

    # Radar FIFO: lotes com saldo, do mais antigo ao mais novo.
    try:
        lotes_fifo = listar_lotes_fifo()
    except Exception as e_fifo:
        current_app.logger.warning(f'[produtos] Falha ao montar radar FIFO: {e_fifo}')
        lotes_fifo = []

    return render_template(
        'produtos/listar.html',
        produtos_agrupados=produtos_agrupados,
        bacalhaus=bacalhaus,
        produtos_com_entrada=produtos_com_entrada_real,
        produtos=produtos_paginados,
        produtos_outros=produtos_outros,
        fornecedores=fornecedores,
        tipos_produto=tipos_produto,
        tipos=tipos_produto,
        tipos_config_map=tipos_config_map,
        ordem_data=ordem_data,
        totais_por_tipo=totais_por_tipo,
        pagination=pagination,
        quantidade_vendida_por_produto=quantidade_vendida_por_produto,
        lucro_realizado_por_produto=lucro_realizado_por_produto,
        lucro_medio_por_produto=lucro_medio_por_produto,
        margem_percentual_por_produto=margem_percentual_por_produto,
        lotes_fifo=lotes_fifo,
    )


@produtos_bp.route('/api/estoque/fifo')
def api_estoque_fifo():
    """JSON do radar FIFO: lotes com saldo > 0 ordenados do mais antigo ao mais novo."""
    try:
        lotes = listar_lotes_fifo()
    except Exception as e:
        current_app.logger.error(f'[api_estoque_fifo] {e}', exc_info=True)
        return jsonify(ok=False, mensagem='Falha ao calcular idade do estoque.', lotes=[]), 500
    return jsonify(ok=True, lotes=lotes, total=len(lotes))


@produtos_bp.route('/produtos/exportar_relatorio', methods=['POST'])
def exportar_relatorio_produtos():
    ano_ativo = session.get('ano_ativo', datetime.now().year)
    filtro_fornecedor = (request.form.get('filtro_fornecedor') or 'TODOS').strip().upper()
    filtro_tipo = (request.form.get('filtro_tipo') or 'TODOS').strip().upper()
    filtro_nacionalidade = (request.form.get('filtro_nacionalidade') or 'TODAS').strip().upper()
    colunas_solicitadas = request.form.getlist('colunas')

    colunas_disponiveis = {
        'produto': 'Produto',
        'preco': 'Preco',
        'qtd_entrada': 'Qtd Entrada',
        'valor_total': 'Valor Total',
        'estoque_atual': 'Estoque Atual',
        'lucro_realizado': 'Lucro Realizado',
        'data_chegada': 'Data Chegada',
        'tipo': 'Tipo',
        'fornecedor': 'Fornecedor',
        'nacionalidade': 'Nacionalidade',
    }
    ordem_padrao_colunas = [
        'produto', 'preco', 'qtd_entrada', 'valor_total', 'estoque_atual',
        'lucro_realizado', 'data_chegada', 'tipo', 'fornecedor', 'nacionalidade'
    ]

    colunas = [c for c in ordem_padrao_colunas if c in colunas_solicitadas and c in colunas_disponiveis]
    if not colunas:
        colunas = ordem_padrao_colunas

    query = query_tenant(Produto).filter(extract('year', Produto.data_chegada) == ano_ativo)
    if filtro_fornecedor != 'TODOS':
        query = query.filter(func.upper(func.coalesce(Produto.fornecedor, 'NENHUM')) == filtro_fornecedor)
    if filtro_tipo != 'TODOS':
        query = query.filter(func.upper(func.coalesce(Produto.tipo, 'OUTROS')) == filtro_tipo)
    if filtro_nacionalidade != 'TODAS':
        query = query.filter(func.upper(func.coalesce(Produto.nacionalidade, 'N/A')) == filtro_nacionalidade)

    produtos = query.order_by(asc(Produto.data_chegada), asc(Produto.id)).all()
    produto_ids = [p.id for p in produtos]

    quantidade_vendida_por_produto = {}
    lucro_realizado_por_produto = {}
    if produto_ids:
        vendas_agregadas = db.session.query(
            Venda.produto_id,
            func.sum(Venda.quantidade_venda).label('total_vendido')
        ).filter(Venda.produto_id.in_(produto_ids)).group_by(Venda.produto_id).all()
        for produto_id, total_vendido in vendas_agregadas:
            quantidade_vendida_por_produto[produto_id] = int(total_vendido or 0)

        lucros_agregados = db.session.query(
            Venda.produto_id,
            func.sum((Venda.preco_venda - Produto.preco_custo) * Venda.quantidade_venda).label('lucro_total')
        ).join(Produto, Venda.produto_id == Produto.id)\
         .filter(Venda.produto_id.in_(produto_ids))\
         .group_by(Venda.produto_id).all()
        for produto_id, lucro_total in lucros_agregados:
            lucro_realizado_por_produto[produto_id] = Decimal(str(lucro_total or 0))

    def _qtd_entrada_exibicao(produto):
        qtd_vendida = quantidade_vendida_por_produto.get(produto.id, 0)
        if produto.quantidade_entrada == 0 or produto.quantidade_entrada < (produto.estoque_atual + qtd_vendida):
            return int((produto.estoque_atual or 0) + qtd_vendida)
        return int(produto.quantidade_entrada or 0)

    def _fmt_num(valor):
        try:
            numero = Decimal(str(valor or 0))
        except Exception:
            numero = Decimal('0.00')
        return f"{numero:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')

    def _fmt_data(valor):
        if not valor:
            return ''
        return valor.strftime('%d/%m/%Y') if hasattr(valor, 'strftime') else str(valor)

    def _csv_safe(valor):
        s = '' if valor is None else str(valor)
        return "'" + s if s[:1] in ('=', '+', '-', '@') else s

    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output, delimiter=';')
    writer.writerow([colunas_disponiveis[c] for c in colunas])

    soma_qtd_entrada = 0
    soma_valor_total = Decimal('0.0')
    soma_estoque = 0
    soma_lucro = Decimal('0.0')

    for produto in produtos:
        qtd_entrada = _qtd_entrada_exibicao(produto)
        preco = Decimal(str(produto.preco_custo or 0))
        valor_total = preco * Decimal(str(qtd_entrada))
        estoque_atual = int(produto.estoque_atual or 0)
        lucro_realizado = Decimal(str(lucro_realizado_por_produto.get(produto.id, Decimal('0.0'))))

        soma_qtd_entrada += qtd_entrada
        soma_valor_total += valor_total
        soma_estoque += estoque_atual
        soma_lucro += lucro_realizado

        linha = {
            'produto': _csv_safe(produto.nome_produto or ''),
            'preco': _fmt_num(preco),
            'qtd_entrada': str(qtd_entrada),
            'valor_total': _fmt_num(valor_total),
            'estoque_atual': str(estoque_atual),
            'lucro_realizado': _fmt_num(lucro_realizado),
            'data_chegada': _fmt_data(produto.data_chegada),
            'tipo': _csv_safe(produto.tipo or ''),
            'fornecedor': _csv_safe(produto.fornecedor or 'NENHUM'),
            'nacionalidade': _csv_safe(produto.nacionalidade or 'N/A'),
        }
        writer.writerow([linha[c] for c in colunas])

    linha_total = [''] * len(colunas)
    if linha_total:
        linha_total[0] = 'TOTAL GERAL'
    if 'qtd_entrada' in colunas:
        linha_total[colunas.index('qtd_entrada')] = str(soma_qtd_entrada)
    if 'valor_total' in colunas:
        linha_total[colunas.index('valor_total')] = _fmt_num(soma_valor_total)
    if 'estoque_atual' in colunas:
        linha_total[colunas.index('estoque_atual')] = str(soma_estoque)
    if 'lucro_realizado' in colunas:
        linha_total[colunas.index('lucro_realizado')] = _fmt_num(soma_lucro)
    writer.writerow(linha_total)

    csv_content = output.getvalue()
    output.close()

    data_hoje = datetime.now().strftime('%d-%m-%Y')
    partes = ['relatorio_produtos', data_hoje]

    def _normalizar_nome_arquivo(parte):
        txt = str(parte or '').strip().upper().replace(' ', '_')
        txt = re.sub(r'[^A-Z0-9_\-]', '', txt)
        return txt

    if filtro_fornecedor and filtro_fornecedor != 'TODOS':
        partes.append(_normalizar_nome_arquivo(filtro_fornecedor))
    if filtro_tipo and filtro_tipo != 'TODOS':
        partes.append(_normalizar_nome_arquivo(filtro_tipo))
    if filtro_nacionalidade and filtro_nacionalidade != 'TODAS':
        partes.append(_normalizar_nome_arquivo(filtro_nacionalidade))

    nome_arquivo = f"{'_'.join([p for p in partes if p])}.csv"

    return Response(
        csv_content,
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={nome_arquivo}'}
    )


# ============================================================
# Fornecedores
# ============================================================

# Permitido em CNPJ: dígitos + separadores do formato brasileiro
# (00.000.000/0000-00). Tudo o que não bater nesse charset vira lixo
# e é descartado antes de gravar. Máscara client-side já garante esse
# formato no input do modal, mas blindamos no backend para o caso de
# payload manipulado, copy-paste com caracteres invisíveis ou usuário
# sem JS.
_CNPJ_CARACTERES_PERMITIDOS = re.compile(r'[^0-9./-]')


def _normalizar_cnpj_fornecedor(valor):
    """Normaliza um CNPJ vindo do formulário para o formato persistido.

    Args:
        valor: string crua vinda de ``request.form.get('cnpj')``.

    Returns:
        Uma string com no máximo 20 caracteres (limite da coluna
        ``Fornecedor.cnpj``) — preservando os separadores
        ``00.000.000/0000-00`` quando presentes — ou ``None`` quando o
        usuário deixou o campo em branco.
    """
    if valor is None:
        return None
    bruto = str(valor).strip()
    if not bruto:
        return None
    sanitizado = _CNPJ_CARACTERES_PERMITIDOS.sub('', bruto)
    sanitizado = sanitizado[:20]
    return sanitizado or None


_MODELOS_OPERACAO_FORNECEDOR = frozenset({'ESTOQUE', 'PEDIDO'})


def _valor_requisicao(nome):
    """Lê um campo escalar do JSON ou do formulário."""
    if request.is_json:
        data = request.get_json(silent=True) or {}
        if isinstance(data, dict) and nome in data:
            return data.get(nome)
    return request.form.get(nome)


def _normalizar_modelo_operacao(valor):
    """Aceita apenas ESTOQUE ou PEDIDO. Vazio ou inválido vira ESTOQUE."""
    bruto = str(valor or '').strip().upper()
    if bruto in _MODELOS_OPERACAO_FORNECEDOR:
        return bruto
    return 'ESTOQUE'


def _lista_requisicao(nome):
    """Lê uma lista de formulário ou um array JSON."""
    if request.is_json:
        data = request.get_json(silent=True) or {}
        raw = data.get(nome) if isinstance(data, dict) else None
        if raw is None:
            return []
        if isinstance(raw, (list, tuple)):
            return list(raw)
        return [raw]
    return request.form.getlist(nome)


@produtos_bp.route('/fornecedores/novo', methods=['POST'])
def novo_fornecedor():
    nome = str(_valor_requisicao('nome') or '').strip().upper()
    razao_social = str(_valor_requisicao('razao_social') or '').strip().upper() or None
    cnpj = _normalizar_cnpj_fornecedor(_valor_requisicao('cnpj'))
    endereco = str(_valor_requisicao('endereco') or '').strip() or None
    modelo_operacao = _normalizar_modelo_operacao(_valor_requisicao('modelo_operacao'))
    tipos_ids_raw = _lista_requisicao('tipos_produtos')
    tipos_ids = []
    for tid in tipos_ids_raw:
        try:
            tipos_ids.append(int(tid))
        except (TypeError, ValueError):
            continue
    tipos_selecionados = query_tenant(TipoProduto).filter(TipoProduto.id.in_(tipos_ids)).all() if tipos_ids else []

    if not nome:
        flash('Nome do fornecedor é obrigatório.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    if query_tenant(Fornecedor).filter(func.upper(Fornecedor.nome) == nome).first():
        flash('Fornecedor já cadastrado.', 'warning')
        return redirect(url_for('produtos.listar_produtos'))

    try:
        fornecedor = Fornecedor(
            nome=nome,
            razao_social=razao_social,
            cnpj=cnpj,
            endereco=endereco,
            modelo_operacao=modelo_operacao,
            empresa_id=empresa_id_atual(),
        )
        fornecedor.tipos_produtos = tipos_selecionados
        db.session.add(fornecedor)
        db.session.commit()
        flash('Fornecedor cadastrado com sucesso!', 'success')
    except IntegrityError:
        db.session.rollback()
        flash('Já existe um fornecedor com este nome nesta empresa.', 'warning')
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Falha ao cadastrar fornecedor')
        flash('Erro ao cadastrar fornecedor.', 'error')
    return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/fornecedores/<int:id>/editar', methods=['POST'])
def editar_fornecedor(id):
    fornecedor = query_tenant(Fornecedor).filter_by(id=id).first_or_404()
    nome = str(_valor_requisicao('nome') or '').strip().upper()
    razao_social = str(_valor_requisicao('razao_social') or '').strip().upper() or None
    cnpj = _normalizar_cnpj_fornecedor(_valor_requisicao('cnpj'))
    endereco = str(_valor_requisicao('endereco') or '').strip() or None
    modelo_operacao = _normalizar_modelo_operacao(_valor_requisicao('modelo_operacao'))
    tipos_ids_raw = _lista_requisicao('tipos_produtos')
    tipos_ids = []
    for tid in tipos_ids_raw:
        try:
            tipos_ids.append(int(tid))
        except (TypeError, ValueError):
            continue
    tipos_selecionados = query_tenant(TipoProduto).filter(TipoProduto.id.in_(tipos_ids)).all() if tipos_ids else []

    if not nome:
        flash('Nome do fornecedor é obrigatório.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    ja_existe = query_tenant(Fornecedor).filter(
        func.upper(Fornecedor.nome) == nome,
        Fornecedor.id != fornecedor.id
    ).first()
    if ja_existe:
        flash('Já existe outro fornecedor com este nome.', 'warning')
        return redirect(url_for('produtos.listar_produtos'))

    try:
        fornecedor.nome = nome
        fornecedor.razao_social = razao_social
        fornecedor.cnpj = cnpj
        fornecedor.endereco = endereco
        fornecedor.modelo_operacao = modelo_operacao
        fornecedor.tipos_produtos = tipos_selecionados
        db.session.commit()
        flash('Fornecedor atualizado com sucesso!', 'success')
    except IntegrityError:
        db.session.rollback()
        flash('Já existe outro fornecedor com este nome nesta empresa.', 'warning')
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Falha ao atualizar fornecedor')
        flash('Erro ao atualizar fornecedor.', 'error')

    return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/fornecedores/<int:id>/editar_ajax', methods=['POST'])
def editar_fornecedor_ajax(id):
    fornecedor = query_tenant(Fornecedor).filter_by(id=id).first_or_404()
    try:
        novo_nome = str(_valor_requisicao('nome') or '').strip().upper()
        nova_razao = str(_valor_requisicao('razao_social') or '').strip().upper() or None
        novo_cnpj = _normalizar_cnpj_fornecedor(_valor_requisicao('cnpj'))
        modelo_operacao = _normalizar_modelo_operacao(_valor_requisicao('modelo_operacao'))
        tipos_ids_raw = _lista_requisicao('tipos_produtos')
        tipos_ids = []
        for tid in tipos_ids_raw:
            try:
                tipos_ids.append(int(tid))
            except (TypeError, ValueError):
                continue
        tipos_selecionados = query_tenant(TipoProduto).filter(TipoProduto.id.in_(tipos_ids)).all() if tipos_ids else []

        if not novo_nome:
            return jsonify({'success': False, 'error': 'O Nome Fantasia é obrigatório.'}), 400

        ja_existe = query_tenant(Fornecedor).filter(
            func.upper(Fornecedor.nome) == novo_nome,
            Fornecedor.id != fornecedor.id
        ).first()
        if ja_existe:
            return jsonify({'success': False, 'error': 'Já existe outro fornecedor com este nome.'}), 400

        fornecedor.nome = novo_nome
        fornecedor.razao_social = nova_razao
        fornecedor.cnpj = novo_cnpj
        fornecedor.modelo_operacao = modelo_operacao
        fornecedor.tipos_produtos = tipos_selecionados
        db.session.commit()
        return jsonify({
            'success': True,
            'tipos': [t.nome for t in tipos_selecionados],
            'modelo_operacao': fornecedor.modelo_operacao,
        })
    except IntegrityError:
        db.session.rollback()
        return jsonify({'success': False, 'error': 'Já existe outro fornecedor com este nome nesta empresa.'}), 400
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Falha ao atualizar fornecedor (AJAX)')
        return jsonify({'success': False, 'error': 'Erro no banco de dados. Tente novamente.'}), 500


@produtos_bp.route('/fornecedores/<int:id>/excluir', methods=['POST'])
def excluir_fornecedor(id):
    fornecedor = query_tenant(Fornecedor).filter_by(id=id).first_or_404()
    try:
        db.session.delete(fornecedor)
        db.session.commit()
        return jsonify({'success': True})
    except Exception:
        db.session.rollback()
        return jsonify({'success': False, 'message': 'Erro ao excluir fornecedor.'}), 500


# ============================================================
# Tipos de produto
# ============================================================

@produtos_bp.route('/tipos/novo', methods=['POST'])
def novo_tipo_produto():
    nome = str(request.form.get('nome') or '').strip().upper()

    if not nome:
        flash('Nome do tipo é obrigatório.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    if query_tenant(TipoProduto).filter(func.upper(TipoProduto.nome) == nome).first():
        flash('Tipo já cadastrado.', 'warning')
        return redirect(url_for('produtos.listar_produtos'))

    try:
        novo = TipoProduto(nome=nome, empresa_id=empresa_id_atual())
        novo.set_config(_extrair_config_atributos_form(request.form))
        db.session.add(novo)
        db.session.commit()
        flash('Tipo cadastrado com sucesso!', 'success')
    except IntegrityError:
        db.session.rollback()
        flash('Já existe um tipo com este nome nesta empresa.', 'warning')
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Falha ao cadastrar tipo de produto')
        flash('Erro ao cadastrar tipo.', 'error')
    return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/tipos/deletar/<int:id>', methods=['POST'])
def deletar_tipo(id):
    """Remoção de tipo de produto. Exige admin além do tenant guard global."""
    @admin_required
    def _deletar():
        tipo = query_tenant(TipoProduto).filter_by(id=id).first_or_404()
        tipo_nome = str(tipo.nome or '').strip().upper()
        em_uso = query_tenant(Produto).filter(func.upper(func.coalesce(Produto.tipo, '')) == tipo_nome).first()
        if em_uso:
            flash('Este tipo está em uso e não pode ser apagado', 'error')
            return redirect(url_for('produtos.listar_produtos'))
        try:
            db.session.delete(tipo)
            db.session.commit()
            flash('Tipo removido com sucesso!', 'success')
        except Exception:
            db.session.rollback()
            flash('Erro ao remover tipo.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    return _deletar()


@produtos_bp.route('/tipos/editar/<int:id>', methods=['POST'])
def editar_tipo(id):
    """Edição de tipo de produto. Exige admin além do tenant guard global."""
    @admin_required
    def _editar():
        tipo = query_tenant(TipoProduto).filter_by(id=id).first_or_404()
        novo_nome = str(request.form.get('novo_nome') or '').strip().upper()

        if not novo_nome:
            flash('Nome do tipo é obrigatório.', 'error')
            return redirect(url_for('produtos.listar_produtos'))

        duplicado = query_tenant(TipoProduto).filter(
            func.upper(TipoProduto.nome) == novo_nome,
            TipoProduto.id != tipo.id
        ).first()
        if duplicado:
            flash('Já existe outro tipo com este nome.', 'warning')
            return redirect(url_for('produtos.listar_produtos'))

        nome_antigo = (tipo.nome or '').strip().upper()
        try:
            tipo.nome = novo_nome
            # Só altera config se o form trouxer os campos novos (permite rotas legadas
            # que ainda enviam só 'novo_nome' a continuarem funcionando).
            if 'usa_nacionalidade' in request.form or 'usa_tamanho' in request.form \
                    or 'usa_marca' in request.form or 'usa_caminhoneiro' in request.form:
                tipo.set_config(_extrair_config_atributos_form(request.form))

            # Cascata: produtos guardam tipo como string (não FK rígida). Se o
            # nome mudou, propaga em massa para evitar que produtos fiquem
            # apontando para o nome antigo e caiam em "OUTROS" no agrupamento.
            produtos_atualizados = 0
            if nome_antigo and nome_antigo != novo_nome:
                produtos_atualizados = query_tenant(Produto).filter(
                    func.upper(Produto.tipo) == nome_antigo
                ).update({'tipo': novo_nome}, synchronize_session=False)

            db.session.commit()

            try:
                limpar_cache_dashboard()
            except Exception:
                current_app.logger.exception('Falha ao limpar cache do dashboard apos editar tipo')

            if produtos_atualizados:
                flash(
                    f'Tipo atualizado com sucesso! {produtos_atualizados} produto(s) reclassificados.',
                    'success',
                )
            else:
                flash('Tipo atualizado com sucesso!', 'success')
        except IntegrityError:
            db.session.rollback()
            flash('Já existe outro tipo com este nome nesta empresa.', 'warning')
        except Exception:
            db.session.rollback()
            current_app.logger.exception('Falha ao atualizar tipo de produto')
            flash('Erro ao atualizar tipo.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    return _editar()


# ============================================================
# Produtos (CRUD)
# ============================================================

@produtos_bp.route('/produtos/novo', methods=['GET', 'POST'])
def novo_produto():
    if request.method == 'POST':
        tamanhos_bacalhau_validos = {'7/9', '10/12', '13/15', '16/20', 'DESFIADO'}
        fornecedor = request.form.get('fornecedor', '').strip()
        preco_custo = request.form.get('preco_custo', '').strip()
        caminhoneiro = request.form.get('caminhoneiro', '').strip()

        if not fornecedor:
            msg = '❌ Ops! O campo Fornecedor é obrigatório. Preencha e tente novamente.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return render_template('produtos/formulario.html', produto=None)
        if not preco_custo:
            msg = '❌ Ops! O campo Preço de Custo é obrigatório. Preencha e tente novamente.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return render_template('produtos/formulario.html', produto=None)
        if not caminhoneiro:
            msg = '❌ Ops! O campo Caminhoneiro é obrigatório. Preencha e tente novamente.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return render_template('produtos/formulario.html', produto=None)

        tipo = (request.form.get('tipo') or '').strip()
        tipo_upper = tipo.upper()
        nacionalidade = request.form.get('nacionalidade', '').strip()
        marca = request.form.get('marca', '').strip()
        tamanho = request.form.get('tamanho', '').strip()
        tamanho_bacalhau = (request.form.get('tamanho', '') or '').strip().upper()
        try:
            quantidade_entrada = int(request.form.get('quantidade_entrada', 0))
        except (ValueError, TypeError):
            quantidade_entrada = 0
        data_chegada_raw = request.form.get('data_chegada')
        data_chegada = date.fromisoformat(data_chegada_raw) if data_chegada_raw else date.today()
        if not tipo:
            msg = '❌ Ops! O campo Tipo do produto é obrigatório. Selecione uma opção.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return render_template('produtos/formulario.html', produto=None)
        if quantidade_entrada <= 0:
            msg = '❌ Ops! A quantidade de entrada deve ser maior que zero.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return render_template('produtos/formulario.html', produto=None)
        if tipo_upper == 'BACALHAU':
            if not marca:
                marca = 'NORGY'
            if not fornecedor:
                fornecedor = 'ARMAZEM LACERDA'
            if tamanho_bacalhau not in tamanhos_bacalhau_validos:
                msg = '❌ Ops! Selecione um tamanho válido para BACALHAU (7/9, 10/12, 13/15, 16/20 ou DESFIADO).'
                if _is_ajax():
                    return jsonify(ok=False, mensagem=msg), 400
                flash(msg, 'error')
                return render_template('produtos/formulario.html', produto=None)
            tamanho = tamanho_bacalhau
        try:
            nacionalidade, marca, tamanho = _validar_sacola(tipo, nacionalidade, marca, tamanho)
        except ValueError as e:
            if _is_ajax():
                return jsonify(ok=False, mensagem=str(e)), 400
            flash(str(e), 'error')
            return render_template('produtos/formulario.html', produto=None)

        if tipo_upper == 'BACALHAU':
            nome_produto = _montar_nome_produto(tipo_upper, (marca or 'NORGY').strip().upper(), tamanho)
        else:
            nome_produto = gerar_nome_produto(tipo_upper, nacionalidade, marca, data_chegada, tamanho)

        # --- Validação defensiva de overflow numérico ---
        preco_custo_decimal = Decimal(str(_limpar_valor_moeda(preco_custo)))
        if preco_custo_decimal > LIMITE_VALOR_MAX:
            msg = 'O preço informado excede o limite máximo permitido (R$ 99.999.999,99).'
            if _is_ajax():
                return jsonify(success=False, ok=False, error=msg), 400
            flash(msg, 'warning')
            return render_template('produtos/formulario.html', produto=None)
        if quantidade_entrada > LIMITE_QTD_MAX:
            msg = 'A quantidade informada excede o limite máximo permitido pelo sistema.'
            if _is_ajax():
                return jsonify(success=False, ok=False, error=msg), 400
            flash(msg, 'warning')
            return render_template('produtos/formulario.html', produto=None)
        # ------------------------------------------------

        produto = Produto(
            tipo=tipo_upper,
            nacionalidade=nacionalidade,
            marca=marca,
            tamanho=tamanho,
            fornecedor=fornecedor,
            caminhoneiro=caminhoneiro,
            preco_custo=preco_custo_decimal,
            preco_venda_alvo=None,
            quantidade_entrada=quantidade_entrada,  # Quantidade original que entrou
            estoque_atual=quantidade_entrada,
            data_chegada=data_chegada,
            nome_produto=nome_produto,
            empresa_id=empresa_id_atual()
        )
        db.session.add(produto)
        ok, err = _safe_db_commit()
        if not ok:
            msg = err or "Erro ao cadastrar produto. Tente novamente."
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 500
            flash(msg, "error")
            return render_template("produtos/formulario.html", produto=None)

        # Upload de fotos para Cloudinary (até 5)
        if os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL') or (current_app.config.get('CLOUDINARY_CLOUD_NAME') and current_app.config.get('CLOUDINARY_API_KEY')):
            fotos = request.files.getlist('fotos')
            for foto in fotos[:5]:
                if foto and foto.filename:
                    if not _arquivo_imagem_permitido(foto.filename):
                        current_app.logger.info(f"Upload de foto ignorado (extensão inválida): {foto.filename}")
                        continue
                    try:
                        upload_result = cloudinary.uploader.upload(foto, folder="menino_do_alho/produtos", timeout=_EXTERNAL_TIMEOUT)
                        url_segura = upload_result.get('secure_url')
                        public_id_foto = upload_result.get('public_id')
                        if url_segura:
                            nova_foto = ProdutoFoto(produto_id=produto.id, arquivo=url_segura, public_id=public_id_foto)
                            db.session.add(nova_foto)
                    except Exception as e:
                        current_app.logger.error(f"Erro ao fazer upload para o Cloudinary (produto {produto.id}): {e}")
        ok2, err2 = _safe_db_commit()
        if not ok2:
            msg = err2 or "Produto criado, mas falha ao salvar fotos. Edite o produto para adicionar fotos."
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 500
            flash(msg, "warning")
            return redirect(url_for("produtos.listar_produtos"))

        limpar_cache_dashboard()
        registrar_log('CRIAR', 'PRODUTOS', f"Produto #{produto.id} — {nome_produto} criado ({quantidade_entrada} un., custo R$ {produto.preco_custo}).")
        msg_sucesso = f'✅ Que maravilha! A entrada de {nome_produto} ({quantidade_entrada} un.) foi registrada no estoque com sucesso.'
        if _is_ajax():
            return jsonify(ok=True, mensagem=msg_sucesso)
        flash(msg_sucesso, 'success')
        return redirect(url_for('produtos.listar_produtos'))

    return render_template('produtos/formulario.html', produto=None)


@produtos_bp.route('/produtos/editar/<int:id>', methods=['GET', 'POST'])
def editar_produto(id):
    """Edita produto (GET formulário/JSON; POST salva alterações).

    Blindagem: qualquer falha inesperada faz rollback, responde JSON em
    XHR e redireciona com flash em navegação normal — evita derrubar o
    worker / cortar a conexão no Safari.
    """
    def _ajax():
        return bool(_is_ajax() or request.is_json)

    try:
        produto = query_tenant(Produto).filter_by(id=id).first()
        if not produto:
            msg = 'Produto não encontrado.'
            if _ajax():
                return jsonify({'ok': False, 'success': False, 'error': msg}), 404
            flash(msg, 'error')
            return redirect(url_for('produtos.listar_produtos'))

        if request.method == 'POST':
            tamanhos_bacalhau_validos = {'7/9', '10/12', '13/15', '16/20', 'DESFIADO'}
            fornecedor = request.form.get('fornecedor', '').strip()
            preco_custo = request.form.get('preco_custo', '').strip()
            caminhoneiro = request.form.get('caminhoneiro', '').strip()

            def _erro_validacao(msg, status=400):
                if _ajax():
                    return jsonify({'ok': False, 'success': False, 'error': msg}), status
                flash(msg, 'error')
                return redirect(url_for('produtos.listar_produtos'))

            if not fornecedor:
                return _erro_validacao('❌ Ops! O campo Fornecedor é obrigatório. Preencha e tente novamente.')
            if not preco_custo:
                return _erro_validacao('❌ Ops! O campo Preço de Custo é obrigatório. Preencha e tente novamente.')
            if not caminhoneiro:
                return _erro_validacao('❌ Ops! O campo Caminhoneiro é obrigatório. Preencha e tente novamente.')

            tipo = (request.form.get('tipo') or '').strip()
            tipo_upper = tipo.upper()
            nacionalidade = request.form.get('nacionalidade', '').strip()
            marca = request.form.get('marca', '').strip()
            tamanho = request.form.get('tamanho', '').strip()
            tamanho_bacalhau = (request.form.get('tamanho', '') or '').strip().upper()
            try:
                quantidade_entrada = int(request.form.get('quantidade_entrada', 0))
            except (ValueError, TypeError):
                quantidade_entrada = 0
            try:
                nacionalidade, marca, tamanho = _validar_sacola(tipo, nacionalidade, marca, tamanho)
            except ValueError as e:
                return _erro_validacao(str(e))
            if tipo_upper == 'BACALHAU':
                if not marca:
                    marca = 'NORGY'
                if not fornecedor:
                    fornecedor = 'ARMAZEM LACERDA'
                if tamanho_bacalhau not in tamanhos_bacalhau_validos:
                    return _erro_validacao(
                        'Selecione um tamanho válido para BACALHAU (7/9, 10/12, 13/15, 16/20 ou DESFIADO).'
                    )
                tamanho = tamanho_bacalhau

            data_chegada_raw = request.form.get('data_chegada')
            if data_chegada_raw:
                data_chegada = date.fromisoformat(data_chegada_raw)
            else:
                data_chegada = produto.data_chegada

            if tipo_upper == 'BACALHAU':
                nome_produto = _montar_nome_produto(tipo_upper, (marca or 'NORGY').strip().upper(), tamanho)
            else:
                nome_produto = gerar_nome_produto(tipo_upper, nacionalidade, marca, data_chegada, tamanho)

            # --- Validação defensiva de overflow numérico ---
            preco_custo_decimal = Decimal(str(_limpar_valor_moeda(preco_custo)))
            if preco_custo_decimal > LIMITE_VALOR_MAX:
                return _erro_validacao(
                    'O preço informado excede o limite máximo permitido (R$ 99.999.999,99).'
                )
            if quantidade_entrada > LIMITE_QTD_MAX:
                return _erro_validacao(
                    'A quantidade informada excede o limite máximo permitido pelo sistema.'
                )
            # ------------------------------------------------

            # "quantidade_entrada" no formulário de edição = quantidade ADICIONAL
            # (não o total histórico). Precisa somar em estoque_atual E no
            # acumulado quantidade_entrada para manter a identidade:
            # entrada ≈ estoque + vendido + devolvido.
            qtd_adicional = quantidade_entrada
            if qtd_adicional > 0:
                produto = _produto_com_lock(produto.id)
                if produto is None:
                    return _erro_validacao('Não foi possível localizar o produto para atualizar o estoque.', 404)
                produto.estoque_atual = int(produto.estoque_atual or 0) + qtd_adicional
                produto.quantidade_entrada = int(produto.quantidade_entrada or 0) + qtd_adicional

            produto.tipo = tipo_upper
            produto.nacionalidade = nacionalidade
            produto.marca = marca
            produto.tamanho = tamanho
            produto.fornecedor = fornecedor
            produto.caminhoneiro = caminhoneiro
            produto.preco_custo = preco_custo_decimal
            produto.data_chegada = data_chegada
            produto.nome_produto = nome_produto

            fotos_existentes = ProdutoFoto.query.filter_by(produto_id=produto.id).count()
            slots_disponiveis = max(0, 5 - fotos_existentes)
            if slots_disponiveis > 0 and (
                os.environ.get('CLOUDINARY_URL')
                or current_app.config.get('CLOUDINARY_URL')
                or (
                    current_app.config.get('CLOUDINARY_CLOUD_NAME')
                    and current_app.config.get('CLOUDINARY_API_KEY')
                )
            ):
                fotos = request.files.getlist('fotos')
                for foto in fotos[:slots_disponiveis]:
                    if foto and foto.filename:
                        if not _arquivo_imagem_permitido(foto.filename):
                            current_app.logger.info(
                                f"Upload de foto ignorado (extensão inválida): {foto.filename}"
                            )
                            continue
                        try:
                            upload_result = cloudinary.uploader.upload(
                                foto,
                                folder="menino_do_alho/produtos",
                                timeout=_EXTERNAL_TIMEOUT,
                            )
                            url_segura = upload_result.get('secure_url')
                            public_id_foto = upload_result.get('public_id')
                            if url_segura:
                                nova_foto = ProdutoFoto(
                                    produto_id=produto.id,
                                    arquivo=url_segura,
                                    public_id=public_id_foto,
                                )
                                db.session.add(nova_foto)
                        except Exception as e:
                            current_app.logger.error(
                                f"Erro ao fazer upload para o Cloudinary (produto {produto.id}): {e}"
                            )

            ok, err = _safe_db_commit()
            if not ok:
                msg = err or 'Erro ao atualizar produto. Tente novamente.'
                if _ajax():
                    return jsonify({'ok': False, 'success': False, 'error': msg}), 500
                flash(msg, 'error')
                return redirect(url_for('produtos.listar_produtos'))

            limpar_cache_dashboard()
            registrar_log('EDITAR', 'PRODUTOS', f"Produto #{produto.id} — {nome_produto} editado.")
            msg_ok = f'Produto {nome_produto} atualizado com sucesso!'
            if _ajax():
                return jsonify({
                    'ok': True,
                    'success': True,
                    'message': msg_ok,
                    'mensagem': msg_ok,
                    'produto_id': produto.id,
                })
            flash(f'✅ {msg_ok}', 'success')
            return redirect(url_for('produtos.listar_produtos'))

        # GET — XHR: JSON para o modal; navegação: formulário completo
        if _ajax():
            data_chegada = produto.data_chegada
            return jsonify({
                'ok': True,
                'success': True,
                'produto': {
                    'id': produto.id,
                    'nome_produto': produto.nome_produto or '',
                    'preco_custo': float(produto.preco_custo or 0),
                    'estoque_atual': int(produto.estoque_atual or 0),
                    'quantidade_entrada': 0,
                    'data_chegada': data_chegada.strftime('%Y-%m-%d') if data_chegada else '',
                    'tipo': (produto.tipo or '').strip(),
                    'fornecedor': (produto.fornecedor or '').strip(),
                    'nacionalidade': (produto.nacionalidade or '').strip(),
                    'tamanho': (produto.tamanho or '').strip(),
                    'marca': (produto.marca or '').strip(),
                    'caminhoneiro': (produto.caminhoneiro or '').strip(),
                },
            })
        return render_template('produtos/formulario.html', produto=produto)

    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.exception(
            'Falha em editar_produto id=%s method=%s: %s', id, request.method, e
        )
        msg = 'Ocorreu uma instabilidade ao processar o produto. Tente novamente.'
        if _ajax():
            return jsonify({
                'ok': False,
                'success': False,
                'error': f'Falha ao processar operação: {str(e)}',
            }), 500
        flash(msg, 'error')
        return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/produtos/excluir/<int:id>', methods=['POST'])
def excluir_produto(id):
    produto = query_tenant(Produto).filter_by(id=id).first_or_404()
    try:
        nome = produto.nome_produto or f'#{produto.id}'
        for foto in list(getattr(produto, 'fotos', []) or []):
            _deletar_cloudinary_seguro(
                public_id=getattr(foto, 'public_id', None),
                url=getattr(foto, 'arquivo', None),
                resource_type='image'
            )
        db.session.delete(produto)
        db.session.commit()
        limpar_cache_dashboard()
        registrar_log('EXCLUIR', 'PRODUTOS', f"Produto #{id} — {nome} excluído.")
        flash(f'🗑️ Produto {nome} excluído com sucesso.', 'success')
    except IntegrityError:
        db.session.rollback()
        flash('❌ Ops! Esse produto não pode ser excluído porque já existem vendas registradas nele.', 'error')

    return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/produto/<int:id>/devolver', methods=['POST'])
def devolver_produto(id):
    """
    Registra devolução de mercadorias ao fornecedor.

    Regras:
        * Valida tenant: produto precisa pertencer à empresa do usuário (query_tenant).
        * Lock pessimista no produto antes de alterar o estoque (evita race condition).
        * Quantidade deve ser >= 1 e <= estoque_atual.
        * Subtrai a quantidade do estoque_atual do produto.
        * Audita a ação no LogAtividade com tipo "DEVOLUCAO" e o motivo informado.
    """
    produto = query_tenant(Produto).filter_by(id=id).first_or_404()
    nome_produto = produto.nome_produto or f'#{produto.id}'
    fornecedor_nome = produto.fornecedor or '—'

    try:
        quantidade = int((request.form.get('quantidade') or '0').strip())
    except (ValueError, TypeError):
        quantidade = 0
    motivo = (request.form.get('motivo') or '').strip()

    if quantidade < 1:
        flash('❌ Ops! Informe uma quantidade válida (mínimo 1) para devolver.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    produto_lock = _produto_com_lock(produto.id)
    if produto_lock is None:
        db.session.rollback()
        flash('❌ Não foi possível localizar o produto para devolução.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    estoque_antes = int(produto_lock.estoque_atual or 0)
    if quantidade > estoque_antes:
        db.session.rollback()
        flash(
            f'❌ Quantidade a devolver ({quantidade}) é maior que o estoque atual '
            f'({estoque_antes}) do produto {nome_produto}.',
            'error',
        )
        return redirect(url_for('produtos.listar_produtos'))

    produto_lock.estoque_atual = estoque_antes - quantidade
    devolvido_antes = int(produto_lock.quantidade_devolvida or 0)
    produto_lock.quantidade_devolvida = devolvido_antes + quantidade
    estoque_depois = produto_lock.estoque_atual
    devolvido_total = produto_lock.quantidade_devolvida

    ok, err = _safe_db_commit()
    if not ok:
        flash(err or '❌ Erro ao registrar a devolução. Tente novamente.', 'error')
        return redirect(url_for('produtos.listar_produtos'))

    limpar_cache_dashboard()

    motivo_log = motivo if motivo else 'sem motivo informado'
    descricao_log = (
        f"DEVOLUCAO — Produto #{produto.id} ({nome_produto}) | "
        f"Fornecedor: {fornecedor_nome} | "
        f"Qtd devolvida: {quantidade} | "
        f"Estoque {estoque_antes} → {estoque_depois} | "
        f"Total devolvido acumulado: {devolvido_total} | "
        f"Motivo: {motivo_log}"
    )
    registrar_log('DEVOLUCAO', 'PRODUTOS', descricao_log)

    flash(
        f'✅ Devolução registrada: {quantidade} un de "{nome_produto}" '
        f'devolvidas ao fornecedor {fornecedor_nome}. '
        f'Estoque atualizado para {estoque_depois} un.',
        'success',
    )
    return redirect(url_for('produtos.listar_produtos'))


@produtos_bp.route('/bulk_delete_produtos', methods=['POST'])
def bulk_delete_produtos():
    data = request.get_json(silent=True) or {}
    ids = data.get('ids', [])
    if not ids:
        return jsonify({'ok': False, 'mensagem': '❌ Nenhum produto selecionado para exclusão.'}), 400

    # 1 query: busca todos os produtos do tenant de uma vez
    produtos = query_tenant(Produto).filter(Produto.id.in_(ids)).all()
    produtos_por_id = {p.id: p for p in produtos}

    # 1 query: identifica quais IDs têm vendas vinculadas (FK constraint)
    ids_com_venda = {
        pid for (pid,) in
        query_tenant(Venda)
        .filter(Venda.produto_id.in_(ids))
        .with_entities(Venda.produto_id)
        .distinct()
        .all()
    }

    ids_erro = [id_ for id_ in ids if id_ in ids_com_venda]
    ids_para_excluir = [
        id_ for id_ in ids
        if id_ in produtos_por_id and id_ not in ids_com_venda
    ]

    # Limpeza Cloudinary + enfileiramento para deleção em lote
    for id_ in ids_para_excluir:
        produto = produtos_por_id[id_]
        for foto in list(getattr(produto, 'fotos', []) or []):
            _deletar_cloudinary_seguro(
                public_id=getattr(foto, 'public_id', None),
                url=getattr(foto, 'arquivo', None),
                resource_type='image',
            )
        db.session.delete(produto)

    excluidos = 0
    if ids_para_excluir:
        try:
            db.session.commit()           # 1 único commit para todos
            excluidos = len(ids_para_excluir)
            limpar_cache_dashboard()
        except IntegrityError:
            # Fallback raro: algum produto ganhou venda entre a checagem e o commit.
            # Tenta individualmente para mapear quais falharam.
            db.session.rollback()
            for id_ in ids_para_excluir:
                produto = produtos_por_id.get(id_)
                if not produto:
                    continue
                try:
                    db.session.delete(produto)
                    db.session.commit()
                    excluidos += 1
                except IntegrityError:
                    db.session.rollback()
                    ids_erro.append(id_)
            if excluidos > 0:
                limpar_cache_dashboard()

    if ids_erro and not excluidos:
        return jsonify({
            'ok': False,
            'mensagem': f'❌ Nenhum produto excluído. Os IDs {ids_erro} possuem vendas vinculadas e não podem ser removidos.',
            'excluidos': 0,
            'ids_erro': ids_erro,
        })
    if ids_erro:
        return jsonify({
            'ok': True,
            'mensagem': f'⚠️ {excluidos} produto(s) excluído(s), mas os IDs {ids_erro} não puderam ser removidos (vendas vinculadas).',
            'excluidos': excluidos,
            'ids_erro': ids_erro,
        })
    return jsonify({'ok': True, 'mensagem': f'🗑️ {excluidos} produto(s) excluído(s) com sucesso!', 'excluidos': excluidos})


@produtos_bp.route('/produtos/atualizar_tipo_batch', methods=['POST'])
def produtos_atualizar_tipo_batch():
    """Atualiza o campo tipo de vários produtos (usado em 'Corrigir Categoria' para OUTROS)."""
    data = request.get_json(silent=True) or {}
    updates = data.get('updates', [])
    if not updates:
        return jsonify({'ok': False, 'mensagem': 'Nenhuma alteração informada.'}), 400
    permitidos = {'ALHO', 'SACOLA', 'CAFE', 'BACALHAU'}
    ok_count = 0
    for u in updates:
        pid = u.get('id')
        novoTipo = (u.get('tipo') or '').strip().upper()
        if pid is None or novoTipo not in permitidos:
            continue
        p = query_tenant(Produto).filter_by(id=pid).first()
        if not p or p.tipo != 'OUTROS':
            continue
        p.tipo = novoTipo
        ok_count += 1
    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Falha ao atualizar tipo dos produtos.',
            extras={'ok': False},
            chave_mensagem='mensagem',
            contexto='alterar_tipo_produtos_em_massa',
        )
    return jsonify({'ok': True, 'mensagem': f'{ok_count} produto(s) atualizado(s).', 'atualizados': ok_count})


@produtos_bp.route('/produtos/importar', methods=['GET', 'POST'])
def importar_produtos():
    """Importação em lote de produtos. Exige admin além do tenant guard."""
    @admin_required
    def _importar():
        if request.method == 'POST':
            if 'arquivo' not in request.files:
                return render_template('produtos/importar.html', erros_detalhados=['Nenhum arquivo selecionado. Escolha um arquivo e tente novamente.'], sucesso=0, erros=1)
            arquivo = request.files['arquivo']
            if arquivo.filename == '':
                return render_template('produtos/importar.html', erros_detalhados=['Nenhum arquivo selecionado. Escolha um arquivo e tente novamente.'], sucesso=0, erros=1)
            filepath = None
            try:
                filename = secure_filename(arquivo.filename)
                filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                arquivo.save(filepath)
                is_raw = False
                if filename.endswith('.csv'):
                    df, is_raw = _load_csv_produtos_flexible(filepath)
                    if df is None:
                        return render_template('produtos/importar.html', erros_detalhados=['O arquivo CSV está vazio ou não pôde ser lido.'], sucesso=0, erros=1)
                else:
                    df = pd.read_excel(filepath)
                if not is_raw:
                    rename_dict = {}
                    seen_canonical = set()
                    for col in list(df.columns):
                        n = _normalizar_nome_coluna(col)
                        can = COLUNA_ARQUIVO_PARA_BANCO.get(n)
                        if can and can not in seen_canonical:
                            rename_dict[col] = can
                            seen_canonical.add(can)
                    df = df.rename(columns=rename_dict)
                sucesso = 0
                erros = 0
                ignorados = 0
                erros_detalhados = []
                outros_nomes = []
                tipos_cadastrados_set_import = _carregar_tipos_cadastrados_set()
                for idx, row in df.iterrows():
                    linha_num = (idx + 1) if is_raw else (idx + 2)
                    v = _row_get(row, 'nome_produto', 'produto', 'nome')
                    nome_produto_arquivo = _strip_quotes(v) if v is not None else None
                    if nome_produto_arquivo == '':
                        nome_produto_arquivo = None
                    try:
                        tipo_raw = _strip_quotes(_row_get(row, 'tipo', 'categoria') or '').upper()
                        tipo = _normalizar_tipo_ui(tipo_raw, tipos_cadastrados_set_import)
                        nacionalidade = _strip_quotes(_row_get(row, 'nacionalidade', 'origem') or '')
                        marca = _strip_quotes(_row_get(row, 'marca') or '')
                        tamanho_raw = _row_get(row, 'tamanho', 'classificacao')
                        tamanho = _strip_quotes(tamanho_raw or '').upper() if tamanho_raw is not None else ''
                        tamanho = (tamanho or '').strip()
                        contexto = nome_produto_arquivo or f'{tipo} {marca} {tamanho}'.strip() or 'linha'
                        contexto = (contexto[:45] + '...') if len(contexto) > 45 else contexto

                        if tipo == 'SACOLA':
                            nacionalidade = 'N/A'
                            marca = 'SOPACK'
                            t_norm = tamanho.replace(' ', '')
                            if t_norm not in ('P', 'M', 'G', 'S/N'):
                                erros_detalhados.append(_msg_linha(linha_num, contexto, "Para SACOLA, o tamanho deve ser P, M, G ou S/N. Valor informado inválido ou vazio", True))
                                erros += 1
                                continue
                            tamanho = t_norm
                        else:
                            nacionalidade = nacionalidade or ''
                            tamanho = tamanho or ''
                            if not marca:
                                erros_detalhados.append(_msg_linha(linha_num, contexto, "O campo 'marca' está vazio. Preencha com o nome da marca (ex: IMPORFOZ)", True))
                                erros += 1
                                continue

                        quantidade = _parse_quantidade(_row_get(row, 'quantidade_entrada', 'quantidade', 'qtd'))
                        if quantidade is None or quantidade < 0:
                            qraw = _row_get(row, 'quantidade_entrada', 'quantidade', 'qtd')
                            erros_detalhados.append(_msg_linha(linha_num, contexto, f"A quantidade está vazia ou inválida ({qraw}). Use um número inteiro (ex: 10)", True))
                            erros += 1
                            continue
                        fornecedor_valor = _strip_quotes(_row_get(row, 'fornecedor') or '')
                        preco_raw = _row_get(row, 'preco_custo', 'preco', 'preço')
                        preco_custo_valor = _parse_preco(preco_raw)
                        caminhoneiro_valor = _strip_quotes(_row_get(row, 'caminhoneiro') or '')
                        if not fornecedor_valor:
                            erros_detalhados.append(_msg_linha(linha_num, contexto, "O campo 'fornecedor' está vazio. Use DESTAK ou PATY", True))
                            erros += 1
                            continue
                        if preco_custo_valor is None:
                            txt = f"O preço '{preco_raw}' não pôde ser convertido. Use formato brasileiro (ex: 143,00 ou -120,00 para ajustes) ou use ponto como decimal" if preco_raw else "O campo 'preco_custo' (ou 'preco') está vazio"
                            erros_detalhados.append(_msg_linha(linha_num, contexto, txt, True))
                            erros += 1
                            continue
                        if not caminhoneiro_valor:
                            erros_detalhados.append(_msg_linha(linha_num, contexto, "O campo 'caminhoneiro' está vazio. Informe o nome do caminhoneiro", True))
                            erros += 1
                            continue
                        fornecedor_valor = fornecedor_valor.upper()
                        data_chegada_valor = _row_get(row, 'data_chegada', 'data')
                        if data_chegada_valor is not None and pd.notna(data_chegada_valor):
                            data_parsed, _ = _parse_data_flex(data_chegada_valor)
                            data_chegada = data_parsed if data_parsed else date.today()
                        else:
                            data_chegada = date.today()
                        if nome_produto_arquivo:
                            nome_produto = nome_produto_arquivo
                        else:
                            nome_produto = gerar_nome_produto(tipo, nacionalidade, marca, data_chegada, tamanho)
                        dup = query_tenant(Produto).filter(
                            Produto.nome_produto == nome_produto,
                            Produto.data_chegada == data_chegada,
                            Produto.quantidade_entrada == quantidade,
                            Produto.fornecedor == fornecedor_valor
                        ).first()
                        if dup:
                            ignorados += 1
                            continue
                        produto_existente = query_tenant(Produto).filter_by(nome_produto=nome_produto).first()
                        if produto_existente:
                            # Reimportação do mesmo nome: soma saldo e rastreia
                            # a entrada acumulada (evita estoque > entrada - baixas).
                            produto_existente.estoque_atual = (
                                int(produto_existente.estoque_atual or 0) + quantidade
                            )
                            produto_existente.quantidade_entrada = (
                                int(produto_existente.quantidade_entrada or 0) + quantidade
                            )
                            produto_existente.preco_custo = Decimal(str(preco_custo_valor))
                            produto_existente.fornecedor = fornecedor_valor
                            produto_existente.caminhoneiro = caminhoneiro_valor
                            db.session.commit()
                            sucesso += 1
                        else:
                            produto = Produto(
                                tipo=tipo,
                                nacionalidade=nacionalidade,
                                marca=marca,
                                tamanho=tamanho,
                                fornecedor=fornecedor_valor,
                                caminhoneiro=caminhoneiro_valor,
                                preco_custo=Decimal(str(preco_custo_valor)),
                                quantidade_entrada=quantidade,
                                estoque_atual=quantidade,
                                data_chegada=data_chegada,
                                nome_produto=nome_produto,
                                empresa_id=empresa_id_atual()
                            )
                            db.session.add(produto)
                            db.session.commit()
                            sucesso += 1
                            if tipo == 'OUTROS':
                                outros_nomes.append(nome_produto)
                    except Exception as e:
                        db.session.rollback()
                        ctx = (nome_produto_arquivo or f'linha {linha_num}')
                        ctx = (ctx[:45] + '...') if len(ctx) > 45 else ctx
                        erros_detalhados.append(_msg_linha(linha_num, ctx, str(e), True))
                        erros += 1
                if filepath and os.path.exists(filepath):
                    os.remove(filepath)
                if erros > 0:
                    return render_template('produtos/importar.html', erros_detalhados=erros_detalhados, sucesso=sucesso, erros=erros, ignorados=ignorados)
                msg = f'Importação concluída: {sucesso} novo(s).'
                if ignorados > 0:
                    msg += f' {ignorados} ignorado(s) por já existirem.'
                flash(msg, 'success')
                if outros_nomes:
                    nomes_lista = ', '.join(outros_nomes[:20])
                    if len(outros_nomes) > 20:
                        nomes_lista += f' e mais {len(outros_nomes) - 20}.'
                    flash(f'Atenção: {len(outros_nomes)} produto(s) foram movidos para "OUTROS" por falta de categoria: {nomes_lista}', 'warning')
                return redirect(url_for('produtos.listar_produtos'))
            except Exception as e:
                db.session.rollback()
                if filepath and os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass
                return render_template('produtos/importar.html', erros_detalhados=[f'Erro ao processar o arquivo: {str(e)}'], sucesso=0, erros=1)
        return render_template('produtos/importar.html')

    return _importar()


# ============================================================
# API endpoints
# ============================================================

@produtos_bp.route('/api/produtos/<int:produto_id>/fotos')
def get_fotos_produto(produto_id):
    """Retorna lista de fotos do produto.

    Cada item tem ``thumb`` (versão leve para a grade do modal) e ``full``
    (versão original para abrir em nova aba/lightbox). Em Cloudinary, o
    ``thumb`` aplica ``w_300,h_300,c_fill,q_auto,f_auto`` para reduzir
    drasticamente o peso de transferência na listagem.

    Mantém retrocompatibilidade: clientes antigos podem iterar como string
    via ``arr.map(o => o.full)``.
    """
    # Multi-tenant: valida que o produto pertence ao tenant do usuário antes de
    # expor suas fotos (ProdutoFoto não tem empresa_id, herda via produto).
    produto = query_tenant(Produto).filter_by(id=produto_id).first_or_404()
    fotos = ProdutoFoto.query.filter_by(produto_id=produto.id).all()
    items = []
    for f in fotos:
        if f.arquivo and (f.arquivo.startswith('http://') or f.arquivo.startswith('https://')):
            full = f.arquivo
        elif f.arquivo:
            full = url_for('static', filename=f'uploads/{f.arquivo}')
        else:
            continue
        items.append({
            'thumb': _cloudinary_thumb_url(full, w=300, h=300),
            'full': full,
        })
    return jsonify(items)


@produtos_bp.route('/api/produto/<int:id>')
def api_produto(id):
    produto = query_tenant(Produto).filter_by(id=id).first_or_404()
    return jsonify({
        'nome': produto.nome_produto,
        'estoque': produto.estoque_atual,
        'preco_custo': float(produto.preco_custo)
    })


@produtos_bp.route('/api/produtos/disponiveis')
def api_produtos_disponiveis():
    """Lotes do tenant com estoque > 0 para troca de mercadoria e busca.

    Resposta: ``{ success, produtos: [{ id, nome, estoque, preco_venda,
    preco_custo, ... }] }``. Aliases ``estoque_atual`` / ``preco_venda_sugerido``
    são mantidos por compatibilidade com o frontend legado.
    """
    produtos = (
        query_tenant(Produto)
        .filter(Produto.estoque_atual > 0)
        .order_by(Produto.nome_produto.asc(), Produto.id.asc())
        .all()
    )
    itens = []
    for p in produtos:
        estoque = int(p.estoque_atual or 0)
        preco_venda = float(p.preco_venda_alvo_ou_default())
        preco_custo = float(p.preco_custo or 0)
        itens.append({
            'id': p.id,
            'nome': p.nome_produto,
            'lote': p.nome_produto,
            'estoque': estoque,
            'estoque_atual': estoque,
            'preco_venda': preco_venda,
            'preco_venda_sugerido': preco_venda,
            'preco_custo': preco_custo,
        })
    return jsonify(ok=True, success=True, produtos=itens, total=len(itens))
