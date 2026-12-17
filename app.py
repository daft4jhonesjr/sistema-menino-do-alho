from flask import Flask, g, render_template, request, redirect, url_for, flash, jsonify, session, send_file, send_from_directory, Response, current_app
from flask_login import login_user, logout_user, login_required, current_user
from flask_wtf.csrf import generate_csrf, CSRFError
from flask_compress import Compress
# Singletons (db, login_manager, csrf, limiter, cache) vivem em extensions.py
# desde a Fase 4. Re-exportamos no namespace de app.py para preservar
# compatibilidade com blueprints e scripts legados que fazem
# ``from app import db, csrf, limiter, cache, login_manager``.
from extensions import (
    db,
    login_manager,
    csrf,
    cache,
    limiter,
    init_extensions,
)
from models import (
    Cliente,
    Produto,
    ProdutoFoto,
    Venda,
    Usuario,
    Configuracao,
    Documento,
    LancamentoCaixa,
    ContagemGaveta,
    ItemOrcamento,
    PagamentoOrcamento,
    Fornecedor,
    TipoProduto,
    PushSubscription,
    LogAtividade,
    HistoricoLogin,
    DispositivoConfiavel,
    Empresa,
    Lembrete,
    VotoFrase,
    PERFIL_MASTER,
    PERFIL_DONO,
    PERFIL_FUNCIONARIO,
)
from quotes import frase_do_dia
from config import Config
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from sqlalchemy import event
from sqlalchemy.engine import Engine
import pytz
from functools import wraps
import hmac
from sqlalchemy import func, desc, asc, text, or_, and_, extract, case, cast, inspect
from sqlalchemy.orm import joinedload, contains_eager, selectinload
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError, DataError, DatabaseError
import pandas as pd
import os
import re
import urllib.parse
import json
import csv
import io
import html
import shutil
import hashlib
import traceback
import urllib.request
import logging
import threading
import time
from logging.handlers import RotatingFileHandler
from werkzeug.utils import secure_filename
from werkzeug.exceptions import HTTPException
from redis import Redis
from rq import Queue
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.memory import MemoryJobStore
try:
    from apscheduler.jobstores.redis import RedisJobStore as _RedisJobStore
    _HAS_REDIS_JOBSTORE = True
except ImportError:
    _HAS_REDIS_JOBSTORE = False
from werkzeug.security import generate_password_hash, check_password_hash
import pdfplumber
import cloudinary
import cloudinary.uploader
from services.faturadora import (
    cnpj_documento_compativel_com_venda,
    identificar_faturadora_documento,
    normalizar_empresa_faturadora,
    obter_raiz_cnpj_cliente,
    resolver_candidatas_por_cnpj_documento,
    resolver_candidatas_por_faturadora,
)
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders


def get_hoje_brasil():
    """Retorna a data de hoje no fuso horário do Brasil (Recife/São Paulo)."""
    try:
        fuso = pytz.timezone('America/Recife')
        return datetime.now(fuso).date()
    except Exception:
        return date.today()


def get_agora_brasil():
    """Retorna ``datetime`` aware no fuso America/Recife."""
    try:
        fuso = pytz.timezone('America/Recife')
        return datetime.now(fuso)
    except Exception:
        return datetime.now()


def get_hora_brasil_hhmm():
    """Hora atual no Brasil como string ``HH:MM`` (para matching de cron)."""
    return get_agora_brasil().strftime('%H:%M')


# Extensões aceitas para upload de imagens (perfil, produto, cheque)
_ALLOWED_IMAGE_EXT = {'png', 'jpg', 'jpeg', 'gif', 'webp'}

_BASE_APP_DIR = os.path.abspath(os.path.dirname(__file__))
LOG_DETALHADO_PATH = os.path.join(_BASE_APP_DIR, 'logs', 'detalhado.log')
try:
    os.makedirs(os.path.dirname(LOG_DETALHADO_PATH), exist_ok=True)
except OSError:
    pass

def _arquivo_imagem_permitido(filename: str) -> bool:
    """Retorna True se a extensão do arquivo é uma imagem permitida."""
    return (
        bool(filename)
        and '.' in filename
        and filename.rsplit('.', 1)[1].lower() in _ALLOWED_IMAGE_EXT
    )


def _is_ajax():
    """Retorna True se a requisição atual veio via XMLHttpRequest (fetch/jQuery).

    Promovido para utility module-level (originalmente nasceu dentro do bloco
    de clientes) porque é consumido por blueprints de clientes, produtos e
    vendas — todos importam via ``from app import _is_ajax``.
    """
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def registrar_log(acao: str, modulo: str, descricao: str, arquivo_anexo: str | None = None) -> int | None:
    """
    Persiste uma entrada no log de auditoria do sistema.

    Deve ser chamada APÓS o db.session.commit() da operação principal,
    dentro de um bloco try/except próprio para não bloquear a operação
    original caso o log falhe.

    Args:
        acao: Verbo da ação ('CRIAR', 'EDITAR', 'EXCLUIR', 'INATIVAR', 'ATIVAR', 'PAGAR', 'BACKUP', 'WHATSAPP').
        modulo: Módulo do sistema ('VENDAS', 'CLIENTES', 'PRODUTOS', 'USUARIOS', 'BACKUP').
        descricao: Texto livre detalhando o que foi feito.
        arquivo_anexo: Caminho relativo ou URL de arquivo persistente (opcional).

    Returns:
        ID do ``LogAtividade`` criado, ou ``None`` se o registro falhou.
    """
    try:
        usuario_id = current_user.id if current_user and current_user.is_authenticated else None
        ip = request.remote_addr if request else None
        log = LogAtividade(
            usuario_id=usuario_id,
            acao=acao,
            modulo=modulo,
            descricao=descricao,
            ip_address=ip,
            arquivo_anexo=(arquivo_anexo or None),
        )
        db.session.add(log)
        db.session.commit()
        try:
            g.log_atividade_registrado = True
        except RuntimeError:
            pass
        return log.id
    except Exception as exc:
        db.session.rollback()
        current_app.logger.warning(f"Falha ao registrar log [{acao}/{modulo}]: {exc}")
        return None


def texto_exclusao_massa(rotulo, itens):
    """Uma linha de histórico para exclusão em massa, com os itens que couberem."""
    linhas = [str(item).strip() for item in (itens or []) if str(item or '').strip()]
    if not linhas:
        return ''
    amostra = linhas[:12]
    sufixo = f' e mais {len(linhas) - len(amostra)}' if len(linhas) > len(amostra) else ''
    return (
        f"Exclusão em massa ({len(linhas)} {rotulo}): "
        + ', '.join(amostra)
        + sufixo
        + '.'
    )


def _auditoria_ignorar_path(path):
    """Rotas de sessão, busca e arquivo estático: não alteram dado de negócio."""
    caminho = path or ''
    prefixos = (
        '/alterar_ano/',
        '/api/clientes/buscar',
        '/api/produtos/disponiveis',
        '/login',
        '/logout',
        '/sw.js',
        '/static/',
        '/favicon.ico',
    )
    for prefixo in prefixos:
        if caminho == prefixo.rstrip('/') or caminho.startswith(prefixo):
            return True
    return False


def _modulo_auditoria(path):
    """Módulo do histórico a partir do caminho da requisição."""
    p = (path or '').lower()
    regras = (
        (('caixa',), 'CAIXA'),
        (('logistica',), 'LOGISTICA'),
        (('produto', 'fornecedor'), 'PRODUTOS'),
        (('cliente',), 'CLIENTES'),
        (('usuario',), 'USUARIOS'),
        (('documento', 'arquivo'), 'DOCUMENTOS'),
        (('venda',), 'VENDAS'),
        (('config',), 'CONFIGURACOES'),
    )
    for trechos, modulo in regras:
        if any(trecho in p for trecho in trechos):
            return modulo
    return 'SISTEMA'


def _acao_auditoria(method, path):
    """EXCLUIR, CRIAR ou EDITAR a partir do método e do caminho."""
    metodo = (method or '').upper()
    blob = (path or '').lower()
    if metodo == 'DELETE' or any(w in blob for w in ('excluir', 'deletar', 'remover', 'limpar')):
        return 'EXCLUIR'
    if any(w in blob for w in ('novo', 'criar', 'add', 'adicionar', 'importar')):
        return 'CRIAR'
    return 'EDITAR'


def _chave_auditoria_secreta(chave):
    texto = str(chave or '').lower()
    return any(selo in texto for selo in ('senha', 'password', 'token', 'csrf', 'secret'))


def _encurtar_auditoria(valor, profundidade=0):
    if profundidade > 2:
        return '…'
    if isinstance(valor, dict):
        saida = {}
        for chave, item in list(valor.items())[:8]:
            if _chave_auditoria_secreta(chave):
                continue
            saida[str(chave)] = _encurtar_auditoria(item, profundidade + 1)
        return saida
    if isinstance(valor, (list, tuple)):
        return [_encurtar_auditoria(item, profundidade + 1) for item in list(valor)[:8]]
    texto = str(valor)
    return texto if len(texto) <= 80 else texto[:77] + '...'


def _resumo_payload_auditoria():
    """Campos do form/JSON, sem senha, token, csrf ou secret. No máximo 250 caracteres."""
    dados = {}
    try:
        for chave in request.form.keys():
            if _chave_auditoria_secreta(chave):
                continue
            valores = request.form.getlist(chave)
            bruto = valores if len(valores) > 1 else (valores[0] if valores else '')
            dados[str(chave)] = _encurtar_auditoria(bruto)
    except Exception:
        dados = {}
    try:
        if request.is_json:
            corpo = request.get_json(silent=True)
            if isinstance(corpo, dict):
                for chave, valor in corpo.items():
                    if _chave_auditoria_secreta(chave):
                        continue
                    dados[str(chave)] = _encurtar_auditoria(valor)
    except Exception:
        pass
    try:
        for chave, arquivo in request.files.items():
            if _chave_auditoria_secreta(chave):
                continue
            nome = (getattr(arquivo, 'filename', None) or '').strip()
            if nome:
                dados[str(chave)] = nome[:80]
    except Exception:
        pass
    if not dados:
        return ''
    texto = json.dumps(dados, ensure_ascii=False, default=str)
    if len(texto) > 250:
        return texto[:247] + '...'
    return texto


def _ids_auditoria_requisicao():
    fontes = []
    chaves = ('ids', 'ids[]', 'pedido_ids', 'documento_ids', 'lancamento_ids')
    try:
        for chave in chaves:
            fontes.extend(request.form.getlist(chave))
    except Exception:
        pass
    try:
        if request.is_json:
            corpo = request.get_json(silent=True)
            if isinstance(corpo, dict):
                for chave in chaves:
                    valor = corpo.get(chave)
                    if isinstance(valor, (list, tuple)):
                        fontes.extend(valor)
                    elif valor not in (None, ''):
                        fontes.append(valor)
    except Exception:
        pass
    vistos = []
    for item in fontes:
        texto = str(item).strip()
        if texto and texto not in vistos:
            vistos.append(texto)
        if len(vistos) >= 15:
            break
    return vistos


def _valor_requisicao_auditoria(*chaves):
    corpo = {}
    try:
        if request.is_json:
            bruto = request.get_json(silent=True)
            if isinstance(bruto, dict):
                corpo = bruto
    except Exception:
        corpo = {}
    for chave in chaves:
        try:
            valor = request.form.get(chave)
        except Exception:
            valor = None
        if valor not in (None, ''):
            return valor
        valor = corpo.get(chave)
        if valor not in (None, ''):
            return valor
    return None


def _montar_descricao_auditoria():
    """Frase em português com a rota, o cliente ou a venda e um resumo seguro dos campos."""
    partes = [f"Ação em [{request.method} {request.path}]"]
    cliente_id = _valor_requisicao_auditoria('cliente_id')
    venda_id = _valor_requisicao_auditoria('venda_id')
    m_cliente = re.search(r'/clientes?/(\d+)', request.path or '')
    m_venda = re.search(r'/vendas?/(\d+)', request.path or '')
    if cliente_id in (None, '') and m_cliente:
        cliente_id = m_cliente.group(1)
    if venda_id in (None, '') and m_venda:
        venda_id = m_venda.group(1)

    nome_cliente = ''
    if cliente_id not in (None, ''):
        try:
            cli = query_tenant(Cliente).filter_by(id=int(cliente_id)).first()
            if cli and (cli.nome_cliente or '').strip():
                nome_cliente = cli.nome_cliente.strip()
        except Exception:
            db.session.rollback()
    if not nome_cliente and venda_id not in (None, ''):
        try:
            venda = query_tenant(Venda).options(joinedload(Venda.cliente)).filter_by(id=int(venda_id)).first()
            if venda is not None:
                partes.append(f"Venda #{venda.id}")
                if venda.cliente and (venda.cliente.nome_cliente or '').strip():
                    nome_cliente = venda.cliente.nome_cliente.strip()
        except Exception:
            db.session.rollback()
    elif venda_id not in (None, ''):
        partes.append(f"Venda #{venda_id}")
    if nome_cliente:
        if cliente_id not in (None, ''):
            partes.append(f"Cliente: {nome_cliente} (#{cliente_id})")
        else:
            partes.append(f"Cliente: {nome_cliente}")
    elif cliente_id not in (None, ''):
        partes.append(f"Cliente #{cliente_id}")

    ids = _ids_auditoria_requisicao()
    if ids:
        partes.append('IDs: ' + ', '.join(ids))
    resumo = _resumo_payload_auditoria()
    if resumo:
        partes.append('Dados: ' + resumo)
    return '. '.join(partes)


def _safe_db_commit() -> tuple[bool, str | None]:
    """
    Executa db.session.commit() com tratamento robusto de erros.

    Returns:
        (sucesso: bool, mensagem_erro: str | None)
    """
    try:
        db.session.commit()
        return True, None
    except (DataError, DatabaseError) as e:
        db.session.rollback()
        logging.error("Erro de dados ao commitar (possível overflow): %s", str(e), exc_info=True)
        return False, str(e)
    except (IntegrityError, OperationalError) as e:
        db.session.rollback()
        logging.error("Erro de banco ao commitar: %s", str(e), exc_info=True)
        return False, str(e)
    except Exception as e:
        db.session.rollback()
        logging.error("Erro inesperado ao commitar: %s", str(e), exc_info=True)
        return False, str(e)


# Timeout padrão para chamadas externas (Cloudinary, SMTP, urllib) — evita travar workers
_EXTERNAL_TIMEOUT = 15


def pad_base64(data: str | None) -> str | None:
    """Normaliza Base64/Base64URL adicionando padding '=' quando necessário.

    Alguns geradores de chave VAPID retornam formato Base64URL sem padding.
    A biblioteca cryptography pode falhar ao desserializar sem esse ajuste.
    """
    if not data:
        return data
    # Se vier em PEM (BEGIN/END), não alterar.
    if '-----BEGIN' in data and '-----END' in data:
        return data
    missing_padding = len(data) % 4
    if missing_padding:
        data += '=' * (4 - missing_padding)
    return data


# Mapeamento flexível: nomes possíveis no arquivo -> nomes do banco (models.Produto)
COLUNA_ARQUIVO_PARA_BANCO = {
    'produto': 'nome_produto',
    'nome_produto': 'nome_produto',
    'nome': 'nome_produto',
    'preço': 'preco_custo',
    'preco': 'preco_custo',
    'preco_custo': 'preco_custo',
    'quantidade': 'quantidade_entrada',
    'qtd': 'quantidade_entrada',
    'quantidade_entrada': 'quantidade_entrada',
    'data': 'data_chegada',
    'data_chegada': 'data_chegada',
    'caminhoneiro': 'caminhoneiro',
    'fornecedor': 'fornecedor',
    'tipo': 'tipo',
    'categoria': 'tipo',
    'nacionalidade': 'nacionalidade',
    'origem': 'nacionalidade',
    'tamanho': 'tamanho',
    'classificacao': 'tamanho',
    'marca': 'marca',
}


def _normalizar_nome_coluna(s):
    """Normaliza nome de coluna: strip, lowercase, espaços -> underscore."""
    if pd.isna(s) or s is None:
        return ''
    s = str(s).strip().lower()
    s = re.sub(r'\s+', '_', s)
    # Remove acentos comuns para mapeamento
    s = s.replace('ç', 'c').replace('ã', 'a').replace('á', 'a').replace('à', 'a')
    return s


def _parse_preco(val):
    """Converte valor de preço para float. Remove R$, espaços, aspas; troca vírgula por ponto (formato BR).
    Preserva o sinal de menos para valores negativos (perdas, prejuízos, ajustes).
    Ex: '-R$ 120,00' → -120.0"""
    if pd.isna(val) and val != 0:
        return None
    if val is None:
        return None
    s = str(val).strip().strip('"').strip("'").strip()
    if not s:
        return None
    # Remover R$, espaços; depois detectar e preservar sinal de menos
    s = re.sub(r'R\$\s*', '', s, flags=re.IGNORECASE)
    s = s.replace(' ', '')
    negativo = s.lstrip().startswith('-')
    s = s.lstrip('-').strip()  # Remove o menos para processar; reinstituímos no final
    # Formato BR: 1.234,56 → remover pontos (milhar), vírgula → ponto
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    try:
        n = float(s)
        return -n if negativo else n
    except (ValueError, TypeError):
        return None


def _parse_quantidade(val):
    """Converte valor para inteiro (quantidade)."""
    if pd.isna(val) and val != 0:
        return None
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def _strip_quotes(s):
    """Remove aspas duplas/simples e espaços nas bordas. Retorna str. Usado nos valores lidos de CSV/Excel."""
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ''
    return str(s).strip().strip('"').strip("'").strip()


def _normalizar_nome_busca(s):
    """Normaliza nome para busca tolerante a espaços: strip, colapsa múltiplos espaços, uppercase.
    Usado para encontrar produto/cliente na importação mesmo com espaços duplos ou invisíveis."""
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ''
    return ' '.join(str(s).strip().split()).upper()


def _msg_linha(linha_num, contexto, mensagem, fechar=True):
    """Mensagem amigável de erro por linha. contexto pode ser nome do cliente/produto ou vazio."""
    ctx = f" ({contexto})" if contexto else ""
    fim = " Pode conferir na sua planilha?" if fechar else ""
    return f"Ops! Linha {linha_num}{ctx}: {mensagem}.{fim}"


def _parse_data_flex(s):
    """Converte string/data para date. Aceita dd/mm/yyyy, dd/mm/yy (→ 20XX), ISO, etc. Retorna (date ou None, raw)."""
    if s is None or pd.isna(s):
        return None, '' if s is None else str(s)
    raw = str(s).strip().strip('"').strip("'").strip()
    if not raw or raw.lower() in ('nan', 'nat', ''):
        return None, raw
    m = re.match(r'^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})$', raw)
    if m:
        d, mo, y = m.groups()
        if len(y) == 2:
            y = '20' + y
        try:
            return date(int(y), int(mo), int(d)), raw
        except ValueError:
            pass
    parsed = pd.to_datetime(raw, dayfirst=True, errors='coerce')
    if pd.isna(parsed):
        return None, raw
    return parsed.date(), raw


# ============================================================================
# FUNÇÕES DE EXTRAÇÃO DE DADOS DE PDF (BOLETOS E NOTAS FISCAIS)
# ============================================================================

# CNPJs de beneficiários/emissores — ignorar ao capturar CNPJ do pagador
CNPJ_PATY = '03.553.665/0002-00'
CNPJ_DESTAK = '30.820.528/0001-78'
CNPJ_EMISSOR_SERVICO = '14.187.040/0001-07'  # CNPJ de serviço/emissor comum
CNPJ_COMERCIAL_MF = '26.132.106/0001-32'
RAZAO_COMERCIAL_MF = 'COMERCIAL MF CONDIMENTOS E EMBALAGENS LTDA'
CNPJ_ARMAZEM_LACERDA = '10.018.117/0001-56'
CNPJ_ARMAZEM_LACERDA_DIGITS = '10018117000156'
RAZAO_ARMAZEM_LACERDA = 'ARMAZEM LACERDA LTDA'
# OCR/Bradesco às vezes grava com zero à esquerda (010.018.117/0001-56).
CNPJ_ARMAZEM_LACERDA_OCR = '010.018.117/0001-56'
CNPJS_EMISSORES = frozenset({
    CNPJ_PATY,
    CNPJ_DESTAK,
    CNPJ_EMISSOR_SERVICO,
    '14.187.040/0001-07',  # Formato alternativo
    CNPJ_COMERCIAL_MF,
    CNPJ_ARMAZEM_LACERDA,
    CNPJ_ARMAZEM_LACERDA_OCR,
})


def _extrair_linha_danfe_nome_cnpj_data(texto):
    """DANFE: linha 'NOME/RAZÃO SOCIAL + CNPJ + DATA DA EMISSÃO' do destinatário.

    Ignora o emitente (Comercial MF e demais CNPJs de emissor) quando a mesma
    máscara aparece no cabeçalho.
    """
    if not texto:
        return None, None
    for m in re.finditer(
        r'^([A-Z0-9\s\&\.\-\*]+?)\s+(\d{2}\.\d{3}\.\d{3}/\d{4}\-\d{2})\s+\d{2}/\d{2}/\d{4}',
        texto,
        re.MULTILINE,
    ):
        nome = (m.group(1) or '').strip()
        cnpj = (m.group(2) or '').strip()
        if not nome or not cnpj or cnpj in CNPJS_EMISSORES:
            continue
        if 'COMERCIAL MF' in nome.upper():
            continue
        return nome, cnpj
    return None, None


def _extrair_cnpj(texto, nome_arquivo=None):
    """Extrai CNPJ do PAGADOR/DESTINATÁRIO. Padrão \\d{2}\\.\\d{3}\\.\\d{3}/\\d{4}-\\d{2}.
    Ignora PATY, DESTAK e emissores conhecidos. Prioriza CNPJ próximo a 'Pagador', 'Destinatário', 'Razão Social'."""
    padrao = r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}'
    todos = re.findall(padrao, texto)
    emissores_encontrados = [c for c in todos if c in CNPJS_EMISSORES]
    candidatos = [c for c in todos if c not in CNPJS_EMISSORES]
    
    # Debug: mostrar todos os CNPJs encontrados
    if nome_arquivo:
        app.logger.debug(f"DEBUG: CNPJs localizados no arquivo {nome_arquivo}: {todos}")
        if emissores_encontrados:
            app.logger.debug(f"DEBUG: CNPJs de emissores ignorados: {emissores_encontrados}")
        if candidatos:
            app.logger.debug(f"DEBUG: CNPJs candidatos (pagador): {candidatos}")
        elif todos:
            app.logger.warning("DEBUG: AVISO - Apenas CNPJs de emissores encontrados. CNPJ do pagador não identificado.")
    
    if not candidatos:
        if todos and nome_arquivo:
            app.logger.error(f"DEBUG: Erro - Apenas CNPJ(s) do emissor localizado(s) em {nome_arquivo}: {emissores_encontrados}")
        return None

    # Prioridade 0 (DANFE): linha "NOME / RAZÃO SOCIAL CNPJ / CPF DATA DA EMISSÃO"
    _, cnpj_danfe = _extrair_linha_danfe_nome_cnpj_data(texto)
    if cnpj_danfe and cnpj_danfe not in CNPJS_EMISSORES:
        return cnpj_danfe

    # Prioridade 0.1: bloco Destinatário/Remetente (layout Comercial MF e similares)
    _, cnpj_dest = _extrair_destinatario_danfe(texto)
    if cnpj_dest and cnpj_dest not in CNPJS_EMISSORES:
        return cnpj_dest
    
    # Prioridade 1: CNPJ após "CNPJ/CPF:" próximo ao Pagador (Itaú/DESTAK)
    m = re.search(r'Pagador[:\s]*[\s\S]{0,200}?CNPJ\s*/\s*CPF\s*[:\s]*(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})', texto, re.IGNORECASE | re.DOTALL)
    if m:
        cnpj = m.group(1)
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Prioridade 2: CNPJ após "Destinatário" (NF-e)
    m = re.search(r'Destinat[áa]rio[:\s]*[\s\S]{0,300}?CNPJ\s*[:\s]*(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})', texto, re.IGNORECASE | re.DOTALL)
    if m:
        cnpj = m.group(1)
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Prioridade 3: CNPJ após "Razão Social" seguido de CNPJ (NF-e)
    m = re.search(r'Raz[ãa]o\s+Social[:\s]*[\s\S]{0,200}?(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})', texto, re.IGNORECASE | re.DOTALL)
    if m:
        cnpj = m.group(1)
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Prioridade 4: CNPJ após "CPF/CNPJ" (Bradesco)
    m = re.search(r'CPF/CNPJ\s*([\d\.\-\/]{14,18})', texto, re.IGNORECASE)
    if m:
        cnpj = (m.group(1) or '').strip()
        if cnpj and cnpj not in CNPJS_EMISSORES:
            return cnpj

    # Prioridade 4.1: CNPJ após "CPF / CNPJ" com separação por barra e espaços
    m = re.search(r'CPF\s*/\s*CNPJ\s*[\s:]*(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})', texto, re.IGNORECASE)
    if m:
        cnpj = (m.group(1) or '').strip()
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Prioridade 5: CNPJ após "Nome/Razão Social" (NF-e)
    m = re.search(r'Nome\s*/\s*Raz[ãa]o\s+Social[:\s]*[\s\S]{0,200}?(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})', texto, re.IGNORECASE | re.DOTALL)
    if m:
        cnpj = m.group(1)
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Fallback: usar o último CNPJ válido (geralmente o do pagador vem depois do emissor)
    # Se houver múltiplos, preferir o que não está nos emissores conhecidos
    for cnpj in reversed(candidatos):
        if cnpj not in CNPJS_EMISSORES:
            return cnpj
    
    # Último recurso: primeiro candidato válido
    return candidatos[0] if candidatos else None


BLACKLIST_NF = frozenset({
    '40901685',
    '08007701685',
    '08007280728',
    '08005700011',
})


def _normalizar_nf(s):
    """Normaliza NF para comparação: remove prefixos (NF-, NF , NF), só dígitos, remove zeros à esquerda.
    Ex.: '000042234' -> '42234', 'NF-00042234' -> '42234'. Retorna '' se vazio."""
    if not s:
        return ''
    t = str(s).strip()
    for prefix in ('NF-', 'NF ', 'NF:'):
        if t.upper().startswith(prefix.upper()):
            t = t[len(prefix):].strip()
            break
    if t.upper().startswith('NF'):
        t = re.sub(r'^NF\s*', '', t, flags=re.IGNORECASE).strip()
    digs = re.sub(r'\D', '', t)
    if not digs:
        return ''
    return digs.lstrip('0') or '0'


def _faturadora_para_vinculo(dados=None, nome_arquivo=None, documento=None):
    """Nome curto da faturadora do documento, ou '' se não for seguro cravar.

    Prefere o valor já resolvido no OCR (``empresa_faturadora``). Sem isso,
    usa razão/emitente, nome do arquivo, CNPJ e a flag ``empresa_destak``.
    """
    dados = dados or {}
    # Chave presente (mesmo vazia) significa que o OCR já olhou texto,
    # arquivo e CNPJ. '' é "não identificado com segurança" — não reler
    # só o nome do arquivo, senão um PDF ambíguo voltaria a cravar PATY.
    if 'empresa_faturadora' in dados and dados.get('empresa_faturadora') is not None:
        return normalizar_empresa_faturadora(dados.get('empresa_faturadora'))
    razao = dados.get('razao_social')
    cnpj = dados.get('cnpj')
    if documento is not None:
        if not razao:
            razao = getattr(documento, 'razao_social', None)
        if not cnpj:
            cnpj = getattr(documento, 'cnpj', None)
        if not nome_arquivo:
            nome_arquivo = (
                getattr(documento, 'caminho_arquivo', None)
                or getattr(documento, 'url_arquivo', None)
            )
    return identificar_faturadora_documento(
        razao_social=razao,
        nome_arquivo=nome_arquivo,
        cnpj=cnpj,
        empresa_destak=dados.get('empresa_destak'),
        texto=dados.get('texto'),
    )


def _nf_match(doc_norm, venda_norm):
    """True se as NFs normalizadas são iguais ou uma é base + sufixo numérico (ex.: 12263 vs 12263-01 → 1226301).
    Sufixo permitido: 2–4 dígitos, para evitar falsos positivos (ex.: 1226 vs 12263)."""
    if doc_norm == venda_norm:
        return True
    if not doc_norm or not venda_norm:
        return False

    def ok_suffix(shorter, longer):
        if not longer.startswith(shorter) or longer == shorter:
            return False
        suf = longer[len(shorter):]
        return suf.isdigit() and 2 <= len(suf) <= 4

    return ok_suffix(doc_norm, venda_norm) or ok_suffix(venda_norm, doc_norm)


def _normalizar_cnpj(s):
    """Retorna só dígitos do CNPJ para comparação. Remove espaços invisíveis, pontos, barras e traços.
    Ex.: '12.345.678/0001-90' -> '12345678000190', ' 14.187.040/0001-07 ' -> '1418704000107'.
    A comparação deve ser feita SEMPRE com ambos no formato 'apenas números'."""
    if not s:
        return ''
    # Remove espaços invisíveis (strip) e todos os não-dígitos
    return re.sub(r'\D', '', str(s).strip())


def _sanitizar_cnpj_importacao(raw):
    """Limpeza pesada de CNPJ na importação: strip, aspas, quebras de linha, só dígitos.
    Retorna string de 14 dígitos ou None se vazio/inválido."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return None
    s = str(raw).strip().replace('"', '').replace("'", '').replace('\n', '').replace('\r', '')
    digits = re.sub(r'\D', '', s)
    return digits if len(digits) == 14 else (None if not digits else None)


def _parse_clientes_raw_tsv(text):
    """Parse texto bruto TSV (uma linha por cliente, campos separados por TAB).
    Mapeamento: 0=Apelido (nome_cliente), 1=Razão Social (se vazio usa Apelido), 2=CNPJ, 3=Cidade.
    Retorna lista de dicts com chaves nome_cliente, razao_social, cnpj, cidade (valores já sanitizados)."""
    if not text or not str(text).strip():
        return []
    out = []
    for line in str(text).strip().splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split('\t')
        apelido = (parts[0] if len(parts) > 0 else '').strip()
        razao = (parts[1] if len(parts) > 1 else '').strip()
        cnpj_raw = (parts[2] if len(parts) > 2 else '').strip()
        cidade = (parts[3] if len(parts) > 3 else '').strip()
        endereco = (parts[4] if len(parts) > 4 else '').strip() or None
        if not apelido:
            continue
        razao_social = razao if razao else apelido
        cnpj_clean = _sanitizar_cnpj_importacao(cnpj_raw)
        out.append({
            'nome_cliente': apelido,
            'razao_social': razao_social,
            'cnpj': cnpj_clean,
            'cidade': cidade,
            'endereco': endereco,
        })
    return out


def _limpar_digitos_nf(raw):
    """Remove não-dígitos e zeros à esquerda. '000.000.244' → '244'; '000' → None."""
    if raw is None:
        return None
    apenas_digitos = re.sub(r'\D', '', str(raw))
    if not apenas_digitos:
        return None
    num_limpo = apenas_digitos.lstrip('0')
    if not num_limpo:
        return None
    if num_limpo in BLACKLIST_NF:
        return None
    return num_limpo


def _normalizar_numero_nf_capturado(raw):
    """Compat DANFE/Comercial MF: mesma limpeza de `_limpar_digitos_nf`."""
    return _limpar_digitos_nf(raw)


def _extrair_chave_nfe(texto):
    """Chave de acesso da NF-e (44 dígitos, modelo 55).

    Aceita o miolo espaçado da DANFE (11 grupos de 4) e, se houver o rótulo
    'CHAVE DE ACESSO', também a sequência colada. Não trata código de barras
    de boleto (44 dígitos sem esse rótulo) como chave.
    """
    if not texto:
        return None
    # Exige separador entre os grupos. 44 dígitos colados são código de barras de boleto.
    for m in re.finditer(r'(?:\d{4}[\s.\u00a0]+){10}\d{4}', texto):
        digs = re.sub(r'\D', '', m.group(0))
        if len(digs) == 44 and digs[20:22] == '55':
            return digs
    if re.search(r'CHAVE\s+DE\s+ACESSO', texto, re.IGNORECASE):
        compact = re.sub(r'\s+', '', texto)
        for m in re.finditer(r'\d{44}', compact):
            digs = m.group(0)
            if digs[20:22] == '55':
                return digs
    return None


def _nf_da_chave_nfe(texto):
    """nNF (9 posições) dentro da chave de acesso, sem zeros à esquerda."""
    chave = _extrair_chave_nfe(texto)
    if not chave:
        return None
    return _normalizar_numero_nf_capturado(chave[25:34])


def _texto_parece_danfe(texto):
    u = (texto or '').upper()
    if not u:
        return False
    if (
        'DANFE' in u
        or 'NOTA FISCAL' in u
        or 'COMERCIAL MF' in u
        or 'DOCUMENTO AUXILIAR' in u
        or 'CHAVE DE ACESSO' in u
    ):
        return True
    return _extrair_chave_nfe(texto) is not None


def _extrair_numero_nf_rotulo_danfe(texto):
    """Nº 000.000.244, N° 000244 ou o número na linha seguinte ao rótulo."""
    if not texto:
        return None
    candidatos = []
    padrao = re.compile(
        r'N[º°o]\.?[\s:.\-]{0,25}(\d{1,3}(?:\.\d{3})+|\d{3,12})',
        re.IGNORECASE,
    )
    for m in padrao.finditer(texto):
        raw = m.group(1) or ''
        norm = _normalizar_numero_nf_capturado(raw)
        if not norm:
            continue
        candidatos.append((m.start(), norm, '.' in raw))
    if not candidatos:
        return None
    pontuados = [c for c in candidatos if c[2]]
    if pontuados:
        return pontuados[0][1]
    return candidatos[0][1]


def _extrair_nf_da_chave_acesso(chave_acesso):
    """Extrai o nNF da chave de acesso (44 dígitos): posições 26–34 (índice 25:34)."""
    if not chave_acesso:
        return None
    chave_limpa = re.sub(r'\D', '', str(chave_acesso))
    if len(chave_limpa) != 44:
        return None
    return _limpar_digitos_nf(chave_limpa[25:34])


def _normalizar_numero_nf(texto_bruto, chave_acesso=None):
    """Normaliza número da NF a partir do texto OCR/PDF (e opcionalmente da chave).

    Trata formatos pontuados com zeros à esquerda, ex.:
      'N° 000.000.244' / 'Nº 000.000.244' → '244'
    Nunca retorna '000' nem '0'. Fallback: chave de acesso (44 dígitos).
    """
    if texto_bruto:
        # 1) Captura explícita N° / Nº / Número com pontos ou espaços
        match_nf = re.search(
            r'(?:N[º°\.]*|N[uú]mero)\s*([0-9\.\s]{3,15})',
            texto_bruto,
            re.IGNORECASE,
        )
        if match_nf:
            num_limpo = _limpar_digitos_nf(match_nf.group(1))
            if num_limpo:
                return num_limpo

        # 2) DANFE: blocos explícitos (prioriza captura com pontos)
        padroes_danfe = [
            r'NF-?e?\s*N[º°\.]*\s*([0-9\.\s]{3,15})',
            r'N[º°o]\s*([0-9\.\s]{3,15})',
            r'NFe?\s*N[º°]\s*S[ée]rie[\s\S]{0,40}?([0-9\.\s]{3,15})',
        ]
        for p in padroes_danfe:
            m = re.search(p, texto_bruto, re.IGNORECASE)
            if not m:
                continue
            num_limpo = _limpar_digitos_nf(m.group(1))
            if num_limpo:
                return num_limpo

        # 3) Chave de acesso embutida no texto do DANFE
        m_chave = re.search(
            r'(?:chave\s*de\s*acesso|acesso)[^\d]{0,40}((?:\d[\s\.]*){44})',
            texto_bruto,
            re.IGNORECASE,
        )
        if m_chave:
            num_chave = _extrair_nf_da_chave_acesso(m_chave.group(1))
            if num_chave:
                return num_chave

        # 4) Padrões de boleto / "Núm. do documento"
        padroes = [
            (r'N[úu]m\.?\s*do\s*documento\s*[:\s]*(?:NF[-]?)?\s*(\d+)', False),
            (r'N[úu]mero\s*do\s*documento\s*[:\s]*(?:NF[-]?)?\s*(\d+)', False),
            (r'N[úu]mero\s+Documento\s*[:\s]*(?:NF[-]?)?\s*(\d+)', False),
            (r'(?:Numero Documento|N[úu]mero do Documento)\s*(?:.*?\s+)?(\d+)(?:/\d+)?', False),
            (r'NF-(\d+)', True),
            (r'NF\s+(\d+)', True),
            (r'NF:\s*(\d+)', True),
            (r'NF(\d+)', True),
            (r'(\d+)/\d+\s+DM', False),
        ]
        for p, exige_nf in padroes:
            m = re.search(p, texto_bruto, re.IGNORECASE)
            if not m:
                continue
            n_raw = m.group(1)
            n = _limpar_digitos_nf(n_raw)
            if not n:
                continue
            # Rejeita telefones de 8 dígitos quando o padrão não exige prefixo NF
            if len(re.sub(r'\D', '', n_raw)) == 8 and not exige_nf:
                continue
            if len(n) < 1 or len(n) > 12:
                continue
            return n

    # 5) Fallback explícito via chave de acesso passada pelo caller
    num_chave = _extrair_nf_da_chave_acesso(chave_acesso)
    if num_chave:
        return num_chave
    return None


def _extrair_numero_nf(texto, chave_acesso=None):
    """Extrai número da NF do texto OCR/PDF (DANFE, boleto ou chave de acesso).

    Ignora últimos 25%% da página (feito em _processar_pdf).
    Formatos pontuados com zeros à esquerda viram o número significativo
    (ex.: 'N° 000.000.244' → '244').
    """
    return _normalizar_numero_nf(texto, chave_acesso=chave_acesso)


NF_BOLETO_MIN_DIGITOS = 3

_RE_NF_INSTRUCAO_BOLETO = re.compile(
    r'(?<![A-Za-z])(?:NF|NOTA\s*FISCAL)[\s:._\-]*([0-9]{3,7})(?![0-9])',
    re.IGNORECASE,
)
_RE_ROTULO_NUMERO_DOCUMENTO = re.compile(
    r'(?:N[úu]mero|N[úu]m\.?|N[º°o]\.?|Nr\.?)\s*(?:do\s*)?Documento\b',
    re.IGNORECASE,
)
_RE_TOKEN_NUMERO_DOCUMENTO = re.compile(
    r'(?<![\d/.,\-])(\d{3,12})(?:\s*[/\-]\s*\d{1,3})?(?![\d/.,])'
)


def _nf_boleto_valida(raw):
    """Normaliza candidato a NF de boleto: tira parcela (``13084/1``), zeros à esquerda
    e rejeita números curtos demais (ex.: dia '03' de uma data) ou na blacklist."""
    if raw is None:
        return None
    base = re.split(r'[/\-]', str(raw).strip(), maxsplit=1)[0].strip()
    nf = _limpar_digitos_nf(base)
    if not nf or len(nf) < NF_BOLETO_MIN_DIGITOS:
        return None
    return nf


def _extrair_nf_boleto(texto):
    """Extrai a NF de um boleto, na ordem:

    1. Instrução explícita ``NF: 13084`` / ``Nota Fiscal 13084``.
    2. Campo "Número do Documento" (``13084/1`` → ``13084``), ignorando datas.
    3. Parser genérico, descartando resultados com menos de 3 dígitos.
    """
    if not texto:
        return None

    for m in _RE_NF_INSTRUCAO_BOLETO.finditer(texto):
        nf = _nf_boleto_valida(m.group(1))
        if nf:
            return nf

    for rotulo in _RE_ROTULO_NUMERO_DOCUMENTO.finditer(texto):
        janela = texto[rotulo.end():rotulo.end() + 160]
        linhas = janela.split('\n')
        janela = '\n'.join(linhas[:3])
        for tok in _RE_TOKEN_NUMERO_DOCUMENTO.finditer(janela):
            nf = _nf_boleto_valida(tok.group(1))
            if nf:
                return nf

    return _nf_boleto_valida(_extrair_numero_nf(texto))


_RE_PREFIXO_DATA_ARQUIVO = re.compile(r'^\d{4}-\d{2}-\d{2}[_\-]')
_RE_NF_EXPLICITA_NO_NOME = re.compile(r'NF[\s_\-]*0*(\d+)', re.IGNORECASE)


def _nf_parece_ano_calendario(nf):
    """True se o candidato a NF é só um ano 2020–2029 (ex.: prefixo ``2027-01-07_``)."""
    s = str(nf or '').strip()
    return bool(re.fullmatch(r'202\d', s))


def _nome_arquivo_sem_prefixo_data(nome_arquivo):
    """Remove ``YYYY-MM-DD_`` / ``YYYY-MM-DD-`` do início do basename."""
    nome = os.path.basename(str(nome_arquivo or ''))
    return _RE_PREFIXO_DATA_ARQUIVO.sub('', nome, count=1)


def _extrair_nf_do_nome_arquivo(nome_arquivo):
    """Extrai número da NF diretamente do nome do arquivo.

    Prioriza o prefixo explícito ``NF`` (ex.: ``..._NF28416.pdf`` → ``28416``).
    Ignora prefixo de vencimento ``YYYY-MM-DD_`` para não capturar o ano
    (``2027``) como se fosse a NF.
    Também cobre padrões legados: CB/BONIF e sequências entre hífens.
    """
    if not nome_arquivo:
        return None

    nome = _nome_arquivo_sem_prefixo_data(nome_arquivo)

    # 1) Prefixo explícito NF / NF_ / NF- (bot-boletos padroniza assim)
    m_nf = _RE_NF_EXPLICITA_NO_NOME.search(nome)
    if m_nf:
        nf = _limpar_digitos_nf(m_nf.group(1))
        if (
            nf
            and nf not in BLACKLIST_NF
            and not _nf_parece_ano_calendario(nf)
            and 3 <= len(nf) <= 12
        ):
            return nf

    # 2) Padrões legados: NF - CB - 12244, NF-BONIF-12345, NF - 12244, etc.
    padroes = [
        r'(?:NF\s*[-–—]?\s*)?(?:CB|BONIF)\s*[-–—]\s*(\d{4,6})',
        r'NF\s*[-–—]\s*(\d{4,6})',
        r'NF\s*[-–—]\s*\d+\s*[-–—]\s*(\d{4,6})',
        r'[-–—]\s*(\d{4,6})\s*[-–—]',
    ]

    for padrao in padroes:
        m = re.search(padrao, nome, re.IGNORECASE)
        if m:
            nf = m.group(1)
            if (
                nf not in BLACKLIST_NF
                and not _nf_parece_ano_calendario(nf)
                and 4 <= len(nf) <= 6
            ):
                return nf

    # 3) Fallback: primeira sequência numérica (já sem prefixo de data)
    nf_fallback = _extrair_numero_da_nf(nome)
    if (
        nf_fallback
        and nf_fallback not in BLACKLIST_NF
        and not _nf_parece_ano_calendario(nf_fallback)
        and 4 <= len(nf_fallback) <= 6
    ):
        return nf_fallback
    return None


def _extrair_numero_da_nf(nome_arquivo):
    """Extrai sequência de dígitos do nome do arquivo (sem prefixo de data).

    Prefere dígitos após ``NF``. Nunca devolve um ano ``202x`` solto.
    Ex: ``NF3439.pdf`` → ``3439``; ``2027-01-07_..._NF28416.pdf`` → ``28416``.
    """
    if not nome_arquivo:
        return None
    try:
        nome_limpo = _nome_arquivo_sem_prefixo_data(nome_arquivo).lower()
        if nome_limpo.endswith('.pdf'):
            nome_limpo = nome_limpo[:-4]
        m = re.search(r'nf[\s_\-]*0*(\d+)', nome_limpo)
        if m:
            digs = (m.group(1) or '').lstrip('0')
            return digs or None
        m = re.search(r'(\d+)', nome_limpo)
        if not m:
            return None
        digs = m.group(1)
        if _nf_parece_ano_calendario(digs):
            return None
        return digs
    except Exception:
        return None


def _eh_linha_cabecalho_pagador(s):
    """Retorna True se s for linha de cabeçalho (Numero Documento, Vencimento, etc.)."""
    if not s or len(s) < 3:
        return True
    u = s.upper()
    if 'NUMERO' in u and 'DOCUMENTO' in u:
        return True
    if u.strip() in ('VENCIMENTO', 'CPF', 'CNPJ', 'PAGADOR', 'NOME', 'RAZÃO SOCIAL'):
        return True
    return False


def _limpar_razao_ate_cnpj_ou_data(linha):
    """Remove sufixo tipo '12341/1 26/02/2026' ou 'CNPJ 24.333.585/0001-20 27/01/2026'."""
    # Remove trecho final " NNN/N DD/MM/YYYY" ou " DD/MM/YYYY"
    linha = re.sub(r'\s+\d{1,5}/\d+\s+\d{1,2}/\d{1,2}/\d{2,4}\s*$', '', linha)
    linha = re.sub(r'\s+\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\s+\d{1,2}/\d{1,2}/\d{2,4}\s*$', '', linha)
    linha = re.sub(r'\s+\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\s*$', '', linha)
    return linha.strip()


def _limpar_rotulos_nome_danfe(nome):
    """Tira rótulos do cabeçalho quando o pdfplumber cola 'CPF DATA DA EMISSÃO' no nome."""
    if not nome:
        return None
    nome = _limpar_razao_ate_cnpj_ou_data(str(nome))
    anterior = None
    while nome and nome != anterior:
        anterior = nome
        nome = re.sub(
            r'^(?:NOME\s*/\s*RAZ[AÃ]O\s+SOCIAL|CNPJ\s*/\s*CPF|CPF\s*/\s*CNPJ|DATA\s+DA\s+EMISS[AÃ]O|CNPJ|CPF)\s*',
            '',
            nome,
            flags=re.IGNORECASE,
        ).strip(' /-|')
    return nome.strip() or None


def _nome_fornecedor_comercial_mf():
    """Nome fantasia cadastrado para o CNPJ da Comercial MF, ou a razão social oficial."""
    try:
        alvo = _normalizar_cnpj(CNPJ_COMERCIAL_MF)
        for fornecedor in Fornecedor.query.filter(Fornecedor.cnpj.isnot(None)).all():
            if _normalizar_cnpj(fornecedor.cnpj) == alvo:
                fantasia = (fornecedor.nome or '').strip() or (fornecedor.razao_social or '').strip()
                if fantasia:
                    return fantasia[:200]
    except Exception:
        pass
    return RAZAO_COMERCIAL_MF


def _eh_nome_emitente_comercial_mf(nome):
    if not nome:
        return False
    u = str(nome).upper()
    if 'COMERCIAL MF' in u:
        return True
    return _normalizar_cnpj(CNPJ_COMERCIAL_MF) in _normalizar_cnpj(nome)


def _cnpj_eh_armazem_lacerda(cnpj):
    """True para ``10.018.117/0001-56`` e variante OCR ``010.018.117/0001-56``."""
    digs = _normalizar_cnpj(cnpj)
    if not digs:
        return False
    if digs == CNPJ_ARMAZEM_LACERDA_DIGITS:
        return True
    # Zero à esquerda ou dígitos extras grudados no OCR
    if digs.lstrip('0') == CNPJ_ARMAZEM_LACERDA_DIGITS.lstrip('0'):
        return True
    return digs.endswith(CNPJ_ARMAZEM_LACERDA_DIGITS)


def _detectar_armazem_lacerda(texto=None, nome_arquivo=None, razao=None, cnpj=None):
    """Beneficiário/emitente Armazém Lacerda (ou COREL COM REPRESENTACOES).

    Não conflita com PATY/DESTAK: só identifica este fornecedor; não vira
    faturadora automática no vínculo cruzado.
    """
    if _cnpj_eh_armazem_lacerda(cnpj):
        return True
    partes = [p for p in (texto, nome_arquivo, razao) if p]
    blob = ' '.join(str(p) for p in partes).upper()
    if not blob:
        return False
    if 'ARMAZEM' in blob and 'LACERDA' in blob:
        return True
    if 'COREL' in blob and 'REPRESENTACOES' in blob:
        return True
    if CNPJ_ARMAZEM_LACERDA_DIGITS in _normalizar_cnpj(blob):
        return True
    return False


def _aplicar_perfil_armazem_lacerda(texto, cnpj, razao, nome_arquivo=None):
    """Preserva emitente Armazém Lacerda quando o PDF é rasterizado / sem texto.

    ``documentos.cnpj`` continua sendo o pagador (não o beneficiário). Se o
    OCR grudar o CNPJ do emitente, zera para não confundir com o cliente.
    A razão social vazia recebe ``ARMAZEM LACERDA LTDA`` a partir do nome do
    arquivo/bot, sem mapear para PATY ou DESTAK.
    """
    if not _detectar_armazem_lacerda(texto, nome_arquivo, razao, cnpj):
        return cnpj, razao
    if _cnpj_eh_armazem_lacerda(cnpj):
        cnpj = None
    razao_atual = (razao or '').strip()
    if not razao_atual:
        razao = RAZAO_ARMAZEM_LACERDA
    elif 'COREL' in razao_atual.upper() and 'REPRESENTACOES' in razao_atual.upper():
        razao = RAZAO_ARMAZEM_LACERDA
    return cnpj, razao


def _nf_bot_utilizavel(nf):
    """NF enviada pelo bot/cache que pode ser mantida (não vazia, não ano 202x)."""
    s = str(nf or '').strip()
    if not s or _nf_parece_ano_calendario(s):
        return None
    return s


def _preservar_metadados_documento_existente(documento, dados_extraidos):
    """Mantém NF/valor/vencimento/razão válidos já gravados quando o OCR local falha.

    PDFs rasterizados (ex.: boleto Bradesco Armazém Lacerda) fazem o
    pdfplumber retornar vazio; o fallback pelo nome do arquivo não pode
    apagar ``28416``/``65850.00`` enviados pelo bot nem substituir a NF por
    um ano ``2027``.
    """
    if documento is None:
        return dados_extraidos or {}
    out = dict(dados_extraidos or {})

    nf_existente = _nf_bot_utilizavel(
        getattr(documento, 'numero_nf', None) or getattr(documento, 'nf_extraida', None)
    )
    nf_nova_raw = (out.get('numero_nf') or '').strip() or None
    if nf_existente:
        if not nf_nova_raw or _nf_parece_ano_calendario(nf_nova_raw):
            out['numero_nf'] = nf_existente
    elif nf_nova_raw and _nf_parece_ano_calendario(nf_nova_raw):
        out['numero_nf'] = None

    valor_existente = getattr(documento, 'valor', None)
    if out.get('valor_boleto') is None and valor_existente is not None:
        out['valor_boleto'] = valor_existente

    venc_existente = getattr(documento, 'data_vencimento', None)
    if not out.get('data_vencimento') and venc_existente is not None:
        out['data_vencimento'] = venc_existente

    razao_existente = (getattr(documento, 'razao_social', None) or '').strip() or None
    if not (out.get('razao_social') or '').strip() and razao_existente:
        out['razao_social'] = razao_existente

    cnpj_existente = (getattr(documento, 'cnpj', None) or '').strip() or None
    if not (out.get('cnpj') or '').strip() and cnpj_existente:
        out['cnpj'] = cnpj_existente

    return out


def _extrair_destinatario_danfe(texto):
    """Nome e CNPJ do destinatário da DANFE, sem o emitente.

    No layout da Comercial MF o cabeçalho 'NOME / RAZÃO SOCIAL CNPJ / CPF'
    vem na mesma faixa e o nome real está na linha seguinte, colado ao CNPJ
    31.022.721/0001-26. O recorte antigo parava nesse rótulo e perdia o nome.
    """
    if not texto:
        return None, None
    bloco = re.search(
        r'Destinat[áa]rio\s*/\s*Remetente([\s\S]{0,1800}?)(?:C[aá]lculo\s+do\s+Imposto|Fatura\s*/\s*Duplicata|Transportador\s*/\s*Volumes)',
        texto,
        re.IGNORECASE,
    )
    if not bloco:
        bloco = re.search(
            r'Destinat[áa]rio\s*/\s*Remetente([\s\S]{0,1200}?)(?:Endere[cç]o|CNPJ\s*/\s*CPF)',
            texto,
            re.IGNORECASE,
        )
    trecho = bloco.group(1) if bloco else ''
    if not trecho:
        return None, None

    cnpj = None
    for encontrado in re.findall(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}', trecho):
        if encontrado not in CNPJS_EMISSORES:
            cnpj = encontrado
            break

    nome = None
    linhas = [re.sub(r'\s+', ' ', linha).strip() for linha in re.split(r'[\r\n]+', trecho) if linha and linha.strip()]
    for i, linha in enumerate(linhas):
        if not re.search(r'Nome\s*/\s*Raz[ãa]o\s+Social', linha, re.IGNORECASE):
            continue
        if re.search(r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}', linha):
            cand = _limpar_rotulos_nome_danfe(linha)
        elif i + 1 < len(linhas):
            cand = _limpar_rotulos_nome_danfe(linhas[i + 1])
        else:
            cand = None
        if cand and len(cand) > 3 and not _eh_linha_cabecalho_pagador(cand) and not _eh_nome_emitente_comercial_mf(cand):
            nome = cand
            break
    if not nome:
        mnome = re.search(
            r'([A-ZÁÉÍÓÚÂÊÔÃÕÇ][A-ZÁÉÍÓÚÂÊÔÃÕÇ0-9\s&\.\-]{4,}?)\s+(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})',
            trecho,
            re.IGNORECASE,
        )
        if mnome and mnome.group(2) not in CNPJS_EMISSORES:
            cand = _limpar_rotulos_nome_danfe(mnome.group(1))
            if cand and len(cand) > 3 and not _eh_linha_cabecalho_pagador(cand) and not _eh_nome_emitente_comercial_mf(cand):
                nome = cand
    if nome:
        nome = nome[:200]
    return nome, cnpj


def _aplicar_perfil_comercial_mf(texto, cnpj, razao):
    """Preenche pagador (destinatário) e, se o nome lido for o emitente, normaliza.

    `documentos.razao_social` e `documentos.cnpj` são o pagador usado na fila e
    no vínculo com o cliente. Na NF da Comercial MF o pagador é o destinatário
    (ex.: Supermercado Estrela, CNPJ 31.022.721/0001-26). Se a leitura grudar
    no emitente, a razão cai no nome fantasia cadastrado ou na razão oficial.
    """
    if not texto or ('COMERCIAL MF' not in texto.upper() and CNPJ_COMERCIAL_MF not in texto):
        return cnpj, razao
    nome_dest, cnpj_dest = _extrair_destinatario_danfe(texto)
    if cnpj_dest:
        cnpj = cnpj_dest
    elif cnpj in CNPJS_EMISSORES:
        cnpj = None
    if nome_dest:
        razao = nome_dest
    elif _eh_nome_emitente_comercial_mf(razao) or not (razao or '').strip():
        razao = _nome_fornecedor_comercial_mf()
    return cnpj, razao


def _extrair_razao_social(texto):
    """Extrai razão social do PAGADOR (boletos) ou DESTINATÁRIO (NF-e)."""
    nome_dest, _ = _extrair_destinatario_danfe(texto)
    if nome_dest:
        return nome_dest

    # DANFE: priorizar bloco do destinatário para evitar capturar "Transportador / Volumes Transportados"
    bloco_dest = re.search(
        r'Destinat[áa]rio\s*/\s*Remetente([\s\S]{0,1800}?)(?:C[aá]lculo\s+do\s+Imposto|Fatura\s*/\s*Duplicata|Transportador\s*/\s*Volumes|Endere[cç]o|CNPJ\s*/\s*CPF)',
        texto,
        re.IGNORECASE,
    )
    if bloco_dest:
        trecho = bloco_dest.group(1)
        linhas = [re.sub(r'\s+', ' ', linha).strip() for linha in re.split(r'[\r\n]+', trecho) if linha and linha.strip()]
        # Se houver cabeçalho "Nome/Razão Social", capturar a linha imediatamente abaixo
        for i, linha in enumerate(linhas):
            if re.search(r'Nome\s*/\s*Raz[ãa]o\s+Social', linha, re.IGNORECASE):
                if i + 1 < len(linhas):
                    cand = _limpar_razao_ate_cnpj_ou_data(linhas[i + 1])
                    if cand and len(cand) > 3 and not _eh_linha_cabecalho_pagador(cand):
                        return cand[:200]
        # Fallback no mesmo bloco: primeira linha textual plausível que não seja cabeçalho
        for linha in linhas:
            if re.search(r'Nome\s*/\s*Raz[ãa]o\s+Social|CNPJ|CPF|Insc', linha, re.IGNORECASE):
                continue
            cand = _limpar_razao_ate_cnpj_ou_data(linha)
            if cand and len(cand) > 3 and not _eh_linha_cabecalho_pagador(cand):
                return cand[:200]

    # DANFE (fallback do plano B): Nome + CNPJ + Data na mesma linha
    nome_danfe, _ = _extrair_linha_danfe_nome_cnpj_data(texto)
    if nome_danfe:
        razao = _limpar_razao_ate_cnpj_ou_data(nome_danfe)
        if razao and len(razao) > 2 and not _eh_linha_cabecalho_pagador(razao):
            return razao[:200]

    # Itaú/DESTAK: "Pagador: CAPIM FRIOS EIRELI" (mesma linha ou próxima)
    m = re.search(r'Pagador\s*:\s*([A-ZÁÉÍÓÚÇa-z0-9][A-ZÁÉÍÓÚÇa-z0-9\s&\.\-(),]+?)(?:\s*[\r\n]|CNPJ|CPF|$)', texto, re.IGNORECASE)
    if m:
        razao = _limpar_razao_ate_cnpj_ou_data(m.group(1))
        if razao and len(razao) > 2 and not _eh_linha_cabecalho_pagador(razao):
            return razao[:200]
    # Bradesco/PDF com texto colado: "PagadorS N SOARES... CPF/CNPJ ..."
    m = re.search(r'Pagador\s*([A-Za-z0-9\s\&\.\-\*]+?)\s*CPF/CNPJ', texto, re.IGNORECASE)
    if m:
        razao = _limpar_razao_ate_cnpj_ou_data((m.group(1) or '').strip())
        if razao and len(razao) > 2 and not _eh_linha_cabecalho_pagador(razao):
            return razao[:200]
    # NF-e: "NOME / RAZÃO SOCIAL ..." na linha seguinte "JNS COMERCIO ... LTDA 24.333.585/..."
    m = re.search(r'NOME\s*/\s*RAZ[ÃA]O\s+SOCIAL[\s\S]*?[\r\n]+\s*([A-ZÁÉÍÓÚÇa-z0-9][A-ZÁÉÍÓÚÇa-z0-9\s&\.\-(),]+?)\s+\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}', texto, re.IGNORECASE)
    if m:
        razao = _limpar_razao_ate_cnpj_ou_data(m.group(1))
        if razao and len(razao) > 3:
            return razao[:200]
    # Boletos: Pagador + linhas; pular "Numero Documento Vencimento" e pegar a seguinte
    pos = 0
    while True:
        m = re.search(r'Pagador\s*[\r\n]+', texto[pos:], re.IGNORECASE)
        if not m:
            break
        pos += m.end()
        resto = texto[pos:]
        linhas = re.split(r'[\r\n]+', resto)
        for linha in linhas:
            linha = re.sub(r'\s+', ' ', linha).strip()
            if not linha or _eh_linha_cabecalho_pagador(linha):
                continue
            if len(linha) > 3 and not re.match(r'^\d{2}\.\d{3}\.\d{3}', linha):
                return _limpar_razao_ate_cnpj_ou_data(linha)[:200]
        break
    m = re.search(r'Pagador\s+([A-ZÁÉÍÓÚÇa-z0-9][A-ZÁÉÍÓÚÇa-z0-9\s&\.\-(),]+?)(?:\s{2,}|\d{2}\.\d{3}\.\d{3}|[\r\n]|$)', texto, re.IGNORECASE)
    if m:
        razao = _limpar_razao_ate_cnpj_ou_data(m.group(1))
        if razao and len(razao) > 2 and not _eh_linha_cabecalho_pagador(razao):
            return razao[:200]
    for p in [
        r'Raz[ãa]o\s+Social[:\s]+([A-ZÁÉÍÓÚÇ][A-ZÁÉÍÓÚÇ\s&\.\-]+)',
        r'Nome\s+Empresarial[:\s]+([A-ZÁÉÍÓÚÇ][A-ZÁÉÍÓÚÇ\s&\.\-]+)',
        r'Empresa[:\s]+([A-ZÁÉÍÓÚÇ][A-ZÁÉÍÓÚÇ\s&\.\-]+)',
    ]:
        m = re.search(p, texto, re.IGNORECASE)
        if m:
            razao = m.group(1).strip()
            return razao[:200] if len(razao) > 200 else razao
    return None


def _extrair_data_vencimento(texto, debug_paty=False):
    """Extrai data de vencimento: ao lado de 'Vencimento' ou em PARCELAS (001 DD/MM/YYYY).
    Prioriza padrão dd/mm/aaaa após 'Vencimento' (ex: 05/02/2026, 08/02/2026).
    
    Args:
        texto: Texto extraído do PDF
        debug_paty: Se True, imprime debug detalhado no console (para boletos PATY/Bradesco)
    """
    if debug_paty:
        app.logger.info("\n" + "="*80)
        app.logger.debug("DEBUG EXTRAÇÃO DE VENCIMENTO - BOLETO PATY/BRADESCO")
        app.logger.info("="*80)
        app.logger.info("TEXTO COMPLETO DO PDF (primeiros 2000 caracteres):")
        app.logger.info(texto[:2000])
        app.logger.info("\n" + "-"*80)
    
    # Padrões mais flexíveis e abrangentes
    padroes = [
        # Padrão flexível: aceita "Vencimento", "Data de Vencimento" com separadores variados
        r'(?:Vencimento|Data\s+de\s+Vencimento)[\s\n]*[:\-]?[\s\n]*(\d{2}/\d{2}/\d{4})',
        
        # Padrões específicos mantidos para compatibilidade
        r'Vencimento[\s\n]*(\d{2}/\d{2}/\d{4})',  # ex: Vencimento 05/02/2026 ou Vencimento\n05/02/2026
        r'Vencimento\s*[:\s]+\s*(\d{1,2}/\d{1,2}/\d{2,4})',  # Itaú: Vencimento: 08/02/2026
        r'Vencimento[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})',
        r'Vencimento\s*[\r\n]+\s*(\d{1,2}/\d{1,2}/\d{2,4})',
        r'Venc\.?[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})',
        r'Data\s+de\s+Vencimento[:\s]+(\d{1,2}/\d{1,2}/\d{2,4})',
        
        # Bradesco: data pode aparecer isolada após "Vencimento" em linhas separadas
        r'Vencimento[\s\S]{0,50}?(\d{2}/\d{2}/\d{4})',  # Busca data até 50 chars após "Vencimento"
        
        # PARCELAS (formato de recibo com parcelas)
        r'PARCELAS\s*[\r\n]+\s*\d+\s+(\d{1,2}/\d{1,2}/\d{2,4})\s',  # 001 26/02/2026 R$
        
        # Busca genérica: qualquer data dd/mm/yyyy precedida por "Vencimento" em até 100 caracteres
        r'Vencimento[\s\S]{0,100}?(\d{2}/\d{2}/\d{4})',
    ]
    
    for idx, p in enumerate(padroes):
        m = re.search(p, texto, re.IGNORECASE | re.DOTALL)
        if m:
            data_str = m.group(1)
            if debug_paty:
                app.logger.info(f"\n✓ Match encontrado com padrão {idx}: {p}")
                app.logger.info(f"  Data capturada: {data_str}")
                app.logger.info(f"  Contexto: ...{texto[max(0, m.start()-50):m.end()+50]}...")
            
            data_parsed, _ = _parse_data_flex(data_str)
            if data_parsed:
                if debug_paty:
                    app.logger.info(f"  ✓ Data parseada com sucesso: {data_parsed.strftime('%d/%m/%Y')}")
                    app.logger.info("="*80 + "\n")
                return data_parsed
            elif debug_paty:
                app.logger.error(f"  ✗ Falha ao parsear data: {data_str}")
    
    if debug_paty:
        app.logger.error("\n✗ NENHUMA DATA DE VENCIMENTO ENCONTRADA")
        app.logger.info("="*80 + "\n")
    
    return None


def _detectar_empresa_destak(texto):
    """Detecta se o beneficiário é DESTAK. Retorna True se encontrar 'DESTAK EMBALAGEM LTDA' ou CNPJ 30.820.528/0001-78."""
    if 'DESTAK EMBALAGEM LTDA' in texto.upper() or CNPJ_DESTAK in texto:
        return True
    return False


def _parse_valor_monetario(s):
    """Converte 'R$ 1.234,56', '1.800,00' ou '1.800.00' para float.

    DANFE da Comercial MF mistura ponto de milhar com ponto no lugar da
    vírgula decimal (1.800.00). Vários pontos: o último grupo de 2 dígitos
    é o centavo. Preserva sinal negativo.
    """
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        return float(s)
    if not isinstance(s, str):
        s = str(s)
    s = str(s).strip()
    if not s:
        return None
    negativo = bool(re.match(r'^\s*-', s))
    s = re.sub(r'R\$\s*', '', s, flags=re.IGNORECASE).replace(' ', '')
    s = s.lstrip('-').strip()
    if not re.search(r'\d', s):
        return None
    if ',' in s and '.' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    elif ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif s.count('.') > 1:
        partes = s.split('.')
        if all(p.isdigit() for p in partes) and len(partes[-1]) == 2:
            s = ''.join(partes[:-1]) + '.' + partes[-1]
        elif all(p.isdigit() for p in partes):
            s = ''.join(partes)
    try:
        n = float(s)
        return -n if negativo else n
    except (ValueError, TypeError):
        return None


_RE_VALOR_ROTULO_DOCUMENTO = re.compile(
    r'(?:\(\s*=\s*\)\s*)?Valor\s*do\s*Documento[\s:$R]*([0-9][0-9.,]*)',
    re.IGNORECASE,
)
_RE_LINHA_DIGITAVEL = re.compile(
    r'(?<!\d)(\d{5}[.\s]?\d{5}\s+\d{5}[.\s]?\d{6}\s+\d{5}[.\s]?\d{6}\s+\d\s+\d{14})(?!\d)'
)
_RE_CODIGO_BARRAS = re.compile(r'(?<!\d)(\d{44})(?!\d)')
_RE_VALOR_ACESSORIO = re.compile(
    r'(?:juros|mora|multa|desconto|abatimento|encargos?)[^\n]{0,80}?'
    r'(?:R\$\s*)?\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?',
    re.IGNORECASE,
)
_RE_MOEDA_DANFE = re.compile(
    r'(?<!\d)(\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,3}(?:\.\d{3})+\.\d{2}|\d{1,3}(?:\.\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2})(?!\d)'
)


def _parse_valor_boleto_seguro(raw):
    """Converte '1.900,00', '1900,00', '1900.00' ou '1.900' em float; None se inválido."""
    if raw is None:
        return None
    s = re.sub(r'[^0-9.,]', '', str(raw)).strip('.,')
    if not s:
        return None
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    elif '.' in s:
        if re.fullmatch(r'\d{1,3}(?:\.\d{3})+', s):
            s = s.replace('.', '')
        elif s.count('.') > 1:
            return None
    try:
        return float(s)
    except (ValueError, TypeError):
        return None


def _valor_da_linha_digitavel(texto):
    """Valor nominal embutido na linha digitável (47 díg.: últimos 10) ou no
    código de barras (44 díg.: posições 10–19). Ex.: ``...1649 0000190000`` → 1900.0."""
    if not texto:
        return None
    m = _RE_LINHA_DIGITAVEL.search(texto)
    if m:
        digitos = re.sub(r'\D', '', m.group(1))
        valor_cent = digitos[37:47]
    else:
        m = _RE_CODIGO_BARRAS.search(texto)
        if not m:
            return None
        valor_cent = m.group(1)[9:19]
    if not valor_cent.isdigit():
        return None
    v = int(valor_cent) / 100
    return v if v > 0 else None


def _maior_valor_monetario(trecho):
    """Maior valor positivo do trecho, inclusive máscara 1.800.00."""
    if not trecho:
        return None
    melhor = None
    for raw in _RE_MOEDA_DANFE.findall(trecho):
        v = _parse_valor_monetario(raw)
        if v is not None and v > 0 and (melhor is None or v > melhor):
            melhor = v
    return melhor


def _extrair_valor_boleto(texto):
    """Extrai o valor nominal do boleto (ex.: R$ 2.400,00) e, para DANFE, o Valor Total da Nota.

    Ordem para boletos: rótulo "Valor do Documento" → linha digitável/código de barras →
    padrões genéricos, ignorando valores de juros/mora/multa/desconto (ex.: "juros de R$ 0,63").
    DANFE/Comercial MF: ancora em "Valor Total da Nota" (máscara 1.800.00).
    """
    if not texto:
        return None
    # DANFE: ancorar no rótulo "Valor Total da Nota" para não capturar zeros de impostos
    bloco_total_nota = re.search(
        r'([\s\S]{0,180})Valor\s+Total\s+da\s+Nota([\s\S]{0,280})',
        texto,
        re.IGNORECASE
    )
    if bloco_total_nota:
        depois = _maior_valor_monetario(bloco_total_nota.group(2))
        if depois is not None:
            return depois
        antes = _maior_valor_monetario(bloco_total_nota.group(1))
        if antes is not None:
            return antes

    for m in _RE_VALOR_ROTULO_DOCUMENTO.finditer(texto):
        v = _parse_valor_boleto_seguro(m.group(1))
        if v is not None and v > 0:
            return v

    v_barras = _valor_da_linha_digitavel(texto)
    if v_barras is not None:
        return v_barras

    texto_sem_acessorios = _RE_VALOR_ACESSORIO.sub(' ', texto)
    padroes = [
        r'Valor\s*(?:do\s*Documento)?\s*[:\s]*R\$\s*([\d\.]+,\d{2})',
        r'Valor\s*[:\s]*R\$\s*([\d\.]+,\d{2})',
        r'Total\s*[:\s]*R\$\s*([\d\.]+,\d{2})',
        r'(?:Valor|Total)\s+([\d\.]+,\d{2})\b',
    ]
    for p in padroes:
        m = re.search(p, texto_sem_acessorios, re.IGNORECASE)
        if m:
            raw = m.group(1)
            v = _parse_valor_monetario(raw)
            if v is not None and v > 0:
                return v
    for m in re.finditer(r'R\$\s*([\d\.]+,\d{2})', texto_sem_acessorios):
        v = _parse_valor_monetario(m.group(1))
        if v is not None and v > 0:
            return v
    return None


def _extrair_texto_primeira_pagina(caminho_arquivo):
    """Extrai o texto apenas da primeira página do PDF. Retorna str (vazia se erro ou sem páginas)."""
    if not caminho_arquivo or not os.path.isfile(caminho_arquivo):
        return ""
    try:
        with pdfplumber.open(caminho_arquivo) as pdf:
            if not pdf.pages:
                return ""
            t = pdf.pages[0].extract_text()
            return (t or "").strip()
    except FileNotFoundError:
        app.logger.warning(f"PDF não encontrado ao extrair texto: {caminho_arquivo}")
        return ""
    except Exception:
        return ""


def _texto_classificacao_upper(texto):
    """Maiúsculas sem acento, para comparar rótulos de boleto e DANFE."""
    u = (texto or '').upper()
    return u.translate(str.maketrans(
        'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ',
        'AAAAAEEEEIIIIOOOOOUUUUC',
    ))


# Linha digitável FEBRABAN para classificação. Não reutiliza
# ``_RE_LINHA_DIGITAVEL``, que já extrai o valor nominal (grupo 1).
_RE_LINHA_DIGITAVEL_CLASSIFICACAO = re.compile(
    r'(?<!\d)\d{5}\.?\d{5}\s+\d{5}\.?\d{6}\s+\d{5}\.?\d{6}\s+\d\s+\d{14}(?!\d)'
)
_RE_LINHA_DIGITAVEL_COMPACTA = re.compile(r'(?<!\d)\d{47}(?!\d)')
_RE_BLOCO_44_DIGITOS = re.compile(r'(?<!\d)(\d{44})(?!\d)')

# Cada grupo conta uma vez. "Vencimento" sozinho não basta: a DANFE também
# tem esse rótulo na duplicata. A combinação de dois ou mais grupos é boleto.
_GRUPOS_TERMOS_BANCARIOS = (
    ('Valor do Documento', ('VALOR DO DOCUMENTO',)),
    ('Nosso Número', ('NOSSO NUMERO',)),
    ('Cedente', ('CEDENTE',)),
    ('Beneficiário', ('BENEFICIARIO',)),
    ('Pagador', ('PAGADOR',)),
    ('Sacado', ('SACADO',)),
    ('Vencimento', ('VENCIMENTO',)),
    ('banco', (
        'ITAU',
        'BRADESCO',
        'SANTANDER',
        'BANCO DO BRASIL',
        'CAIXA ECONOMICA',
        'SICREDI',
        'SICOOB',
        'UNICRED',
        'BANRISUL',
        'BANCO INTER',
    )),
)


def _tem_linha_digitavel(texto):
    bruto = texto or ''
    if _RE_LINHA_DIGITAVEL_CLASSIFICACAO.search(bruto) or _RE_LINHA_DIGITAVEL_COMPACTA.search(bruto):
        return True
    return 'LINHA DIGITAVEL' in _texto_classificacao_upper(bruto)


def _tem_codigo_barras_boleto(texto):
    """44 dígitos colados que não são a chave de acesso da NF-e (modelo 55)."""
    bruto = texto or ''
    if 'CODIGO DE BARRAS' in _texto_classificacao_upper(bruto):
        return True
    chave = _extrair_chave_nfe(bruto) or ''
    for match in _RE_BLOCO_44_DIGITOS.finditer(bruto):
        seq = match.group(1)
        if chave and seq == chave:
            continue
        # Posições 21-22 da chave NF-e são o modelo 55. Código de barras
        # de boleto não usa esse recorte como modelo fiscal.
        if seq[20:22] == '55':
            continue
        return True
    return False


def _termos_bancarios_presentes(texto_normalizado):
    encontrados = []
    for rotulo, variantes in _GRUPOS_TERMOS_BANCARIOS:
        if any(variante in texto_normalizado for variante in variantes):
            encontrados.append(rotulo)
    return encontrados


def _marcadores_danfe(texto, texto_normalizado):
    """Marcadores estruturais de DANFE. Menção solta a 'NF:' não entra aqui."""
    motivos = []
    if 'DANFE' in texto_normalizado:
        motivos.append('contém DANFE')
    if 'DOCUMENTO AUXILIAR' in texto_normalizado and 'NOTA FISCAL' in texto_normalizado:
        motivos.append('contém Documento Auxiliar da Nota Fiscal Eletrônica')
    if 'PROTOCOLO DE AUTORIZACAO' in texto_normalizado:
        motivos.append('contém Protocolo de Autorização de Uso')
    if 'NATUREZA DA OPERACAO' in texto_normalizado:
        motivos.append('contém Natureza da Operação')
    if _extrair_chave_nfe(texto):
        motivos.append('chave de acesso com 44 dígitos')
    return motivos


def _classificar_pdf_com_motivo(texto):
    """Classifica o PDF e explica o motivo.

    Boleto é avaliado antes da nota fiscal. Retorna
    ``(tipo, motivo, evidencia_forte)``. ``evidencia_forte`` é False no
    fallback conservador (texto longo sem marcador), que não deve
    sobrescrever um tipo já declarado como nota fiscal.
    """
    bruto = texto or ''
    normalizado = _texto_classificacao_upper(bruto)
    if not normalizado.strip():
        return 'NAO_IDENTIFICADO', 'PDF sem texto extraível', False

    if _tem_linha_digitavel(bruto):
        return 'BOLETO', 'linha digitável de boleto bancário', True
    if _tem_codigo_barras_boleto(bruto):
        return 'BOLETO', 'código de barras numérico longo de boleto', True

    termos = _termos_bancarios_presentes(normalizado)
    if len(termos) >= 2:
        return (
            'BOLETO',
            'combinação de termos bancários: ' + ', '.join(termos),
            True,
        )

    motivos_nf = _marcadores_danfe(bruto, normalizado)
    if motivos_nf:
        return 'NOTA_FISCAL', '; '.join(motivos_nf), True

    if len(bruto.strip()) > 50:
        return (
            'BOLETO',
            'sem linha digitável, código de barras ou marcador estrutural de DANFE; '
            'menção solta a NF: não classifica como nota fiscal',
            False,
        )
    return 'NAO_IDENTIFICADO', 'texto curto sem marcadores de boleto ou DANFE', False


def _classificar_pdf(texto):
    """Classifica um PDF pelo texto da primeira página.
    Retorna 'NOTA_FISCAL', 'BOLETO' ou 'NAO_IDENTIFICADO'.

    Boleto vem antes da nota fiscal: instrução de cobrança com "NF: 7805"
    ou "Nota Fiscal" não pode vencer linha digitável, código de barras ou
    a combinação de termos bancários. Nota fiscal exige marcador estrutural
    de DANFE (DANFE, documento auxiliar, chave de 44 dígitos, protocolo de
    autorização ou natureza da operação).
    """
    tipo, motivo, forte = _classificar_pdf_com_motivo(texto)
    if tipo == 'BOLETO' and not forte and (texto or '').strip():
        app.logger.warning(
            "[_classificar_pdf] Texto extraído (%d chars) sem evidência forte de boleto "
            "nem marcador de DANFE. Tratando como BOLETO (fallback conservador) para "
            "evitar perda silenciosa. Motivo: %s",
            len((texto or '').strip()),
            motivo,
        )
    return tipo


def _normalizar_tipo_declarado(tipo):
    t = (tipo or '').strip().upper().replace('-', '_').replace(' ', '_')
    if t in ('BOLETO', 'BOLETOS'):
        return 'BOLETO'
    if t in ('NOTA_FISCAL', 'NOTA', 'NFE', 'NF'):
        return 'NOTA_FISCAL'
    return ''


def _caminho_pdf_local(caminho):
    """Caminho absoluto de um PDF local. URL remota devolve None."""
    bruto = (caminho or '').strip()
    if not bruto or bruto.lower().startswith(('http://', 'https://')):
        return None
    candidatos = [bruto]
    if not os.path.isabs(bruto):
        candidatos.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), bruto))
    for candidato in candidatos:
        if os.path.isfile(candidato) and candidato.lower().endswith('.pdf'):
            return candidato
    return None


def _resolver_tipo_vinculo(
    texto=None,
    caminho=None,
    tipo_declarado=None,
    nome_arquivo=None,
    origem='vinculo',
    logar=True,
):
    """Define BOLETO ou NOTA_FISCAL antes de gravar o caminho na venda.

    Evidência forte do PDF vence o tipo declarado (pasta, bot ou botão).
    Sem evidência forte, mantém o tipo declarado para não rebaixar uma
    DANFE de layout não reconhecido.
    """
    tipo_decl = _normalizar_tipo_declarado(tipo_declarado)
    if texto is None:
        local = _caminho_pdf_local(caminho)
        texto = _extrair_texto_primeira_pagina(local) if local else ''
    if (texto or '').strip():
        tipo, motivo, forte = _classificar_pdf_com_motivo(texto)
    else:
        tipo, motivo, forte = 'NAO_IDENTIFICADO', 'sem texto extraível do PDF', False

    if forte and tipo in ('BOLETO', 'NOTA_FISCAL'):
        tipo_final = tipo
        if tipo_decl and tipo_decl != tipo:
            motivo = (
                f'{motivo}. Tipo declarado ({tipo_decl}) ignorado para gravar '
                f'o arquivo na coluna correta.'
            )
    elif tipo_decl in ('BOLETO', 'NOTA_FISCAL'):
        tipo_final = tipo_decl
        motivo = f'{motivo}. Mantido o tipo declarado {tipo_decl}.'
    elif tipo in ('BOLETO', 'NOTA_FISCAL'):
        tipo_final = tipo
    else:
        tipo_final = 'NAO_IDENTIFICADO'

    if logar:
        app.logger.info(
            "[classificacao-pdf] Arquivo '%s' classificado como %s antes do vínculo (%s). Motivo: %s",
            nome_arquivo or caminho or 'sem-nome',
            tipo_final,
            origem,
            motivo,
        )
    return tipo_final, motivo


def _vencimento_lido_do_pdf(caminho):
    """Lê ``data_vencimento`` de um boleto local. URL ou falha devolve None."""
    local = _caminho_pdf_local(caminho)
    if not local:
        return None
    try:
        dados = _processar_pdf(local, 'BOLETO')
    except Exception:
        app.logger.warning(
            "[classificacao-pdf] Falha ao ler vencimento de '%s'.",
            caminho,
            exc_info=True,
        )
        return None
    return (dados or {}).get('data_vencimento')


def _gravar_caminhos_documento(
    vendas,
    tipo,
    path,
    data_vencimento=None,
    somente_se_vazio=False,
    ler_vencimento=False,
):
    """Grava o PDF só na coluna do tipo confirmado.

    BOLETO atualiza ``caminho_boleto`` e, quando há data, ``data_vencimento``
    e ``prazo_dias``. NOTA_FISCAL atualiza só ``caminho_nf``.
    ``ler_vencimento`` lê a data no PDF se o chamador ainda não a tiver.
    """
    tipo_norm = _normalizar_tipo_declarado(tipo)
    path = (path or '').strip()
    if not path or tipo_norm not in ('BOLETO', 'NOTA_FISCAL'):
        return 0
    vendas = [vv for vv in (vendas or []) if vv is not None]
    if tipo_norm == 'BOLETO' and data_vencimento is None and ler_vencimento:
        data_vencimento = _vencimento_lido_do_pdf(path)
    from services.transferencia_documentos import limpar_bloqueio_heranca

    gravados = 0
    for vv in vendas:
        if tipo_norm == 'BOLETO':
            if somente_se_vazio and (vv.caminho_boleto or '').strip():
                continue
            vv.caminho_boleto = path
            limpar_bloqueio_heranca(vv, 'BOLETO')
            if data_vencimento is not None:
                vv.aplicar_vencimento_e_prazo(data_vencimento)
        else:
            if somente_se_vazio and (vv.caminho_nf or '').strip():
                continue
            vv.caminho_nf = path
            limpar_bloqueio_heranca(vv, 'NOTA_FISCAL')
        gravados += 1
    if gravados:
        coluna = 'caminho_boleto' if tipo_norm == 'BOLETO' else 'caminho_nf'
        app.logger.info(
            "[vinculo-tipo] Arquivo gravado em %s para %d venda(s).",
            coluna,
            gravados,
        )
    return gravados


def organizar_arquivos():
    """Organiza PDFs na raiz de documentos_entrada/ movendo para subpastas por tipo.
    
    - NOTA_FISCAL (DANFE / NOTA FISCAL) -> documentos_entrada/notas_fiscais/
    - BOLETO (BOLETO / LINHA DIGITÁVEL / Itaú / Bradesco) -> documentos_entrada/boletos/
    - Resto -> documentos_entrada/nao_identificados/
    
    Usa apenas a primeira página para classificação. shutil.move para mover no Mac.
    Suporta 50+ arquivos em lote sem travar.
    
    Returns:
        dict: {'notas_fiscais': int, 'boletos': int, 'nao_identificados': int, 'erros': int}
    """
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "documentos_entrada")
    root_pdf = [f for f in os.listdir(base) if f.lower().endswith(".pdf")]
    
    notas = os.path.join(base, "notas_fiscais")
    boletos = os.path.join(base, "boletos")
    outros = os.path.join(base, "nao_identificados")
    for d in (notas, boletos, outros):
        os.makedirs(d, exist_ok=True)
    
    bonificacoes = os.path.join(base, "bonificacoes")
    os.makedirs(bonificacoes, exist_ok=True)
    
    out = {"notas_fiscais": 0, "boletos": 0, "nao_identificados": 0, "bonificacoes": 0, "erros": 0}
    
    for nome in root_pdf:
        src = os.path.join(base, nome)
        if not os.path.isfile(src):
            continue
        texto = _extrair_texto_primeira_pagina(src)
        
        # Verificar se é bonificação ANTES de classificar
        if _detectar_bonificacao(texto):
            dst = os.path.join(bonificacoes, nome)
            try:
                shutil.move(src, dst)
                out["bonificacoes"] += 1
                app.logger.info(f"[ORGANIZAR] Bonificação movida: {nome}")
                continue
            except Exception as e:
                app.logger.error(f"[ORGANIZAR] Erro ao mover bonificação {nome}: {e}")
                out["erros"] += 1
                continue
        
        tipo = _classificar_pdf(texto)
        if tipo == "NOTA_FISCAL":
            dst_dir = notas
        elif tipo == "BOLETO":
            dst_dir = boletos
        else:
            dst_dir = outros
        dst = os.path.join(dst_dir, nome)
        try:
            shutil.move(src, dst)
            if tipo == "NOTA_FISCAL":
                out["notas_fiscais"] += 1
            elif tipo == "BOLETO":
                out["boletos"] += 1
            else:
                out["nao_identificados"] += 1
        except Exception:
            out["erros"] += 1
    
    return out


def _detectar_bonificacao(texto):
    """
    Detecta se um documento é uma nota de bonificação/brinde.
    
    Lê o conteúdo do PDF e verifica a "Natureza da Operação" procurando por frases exatas
    que indicam bonificação (baseado nas notas da Paty e Destak).
    
    Args:
        texto: Texto extraído do PDF (primeira página ou completo)
    
    Returns:
        bool: True se for bonificação, False caso contrário
    """
    if not texto:
        return False
    
    # Normalizar texto: remover acentos e converter para maiúsculas
    texto_normalizado = texto.upper()
    
    # Remover acentos básicos
    substituicoes = {
        'Á': 'A', 'À': 'A', 'Â': 'A', 'Ã': 'A',
        'É': 'E', 'Ê': 'E',
        'Í': 'I',
        'Ó': 'O', 'Ô': 'O', 'Õ': 'O',
        'Ú': 'U', 'Ü': 'U',
        'Ç': 'C'
    }
    for acento, sem_acento in substituicoes.items():
        texto_normalizado = texto_normalizado.replace(acento, sem_acento)
    
    # Frases exatas que indicam bonificação (baseado nas notas da Paty e Destak)
    frases_bonificacao = [
        'REMESSA EM BONIFICACAO',
        'REMESSA DE BONIFICACAO',
        'DOACAO',
        'BRINDE'
    ]
    
    # PRIORIDADE 1: Procurar por "Natureza da Operação" seguido de bonificação
    # Padrão flexível para capturar variações: "Natureza da Operação:", "Natureza da Operação", etc.
    padrao_natureza = re.compile(
        r'NATUREZA\s+DA\s+OPERACAO[:\s]*([^\n]{0,300})',
        re.IGNORECASE | re.MULTILINE
    )
    match_natureza = padrao_natureza.search(texto_normalizado)
    
    if match_natureza:
        natureza_texto = match_natureza.group(1).upper()
        # Remover acentos do texto da natureza
        for acento, sem_acento in substituicoes.items():
            natureza_texto = natureza_texto.replace(acento, sem_acento)
        
        # Verificar se contém alguma das frases exatas de bonificação
        for frase in frases_bonificacao:
            if frase in natureza_texto:
                return True
    
    # PRIORIDADE 2: Verificar no texto completo se alguma frase aparece próxima de "Natureza" ou "Operação"
    # Isso captura casos onde a estrutura do PDF pode ter quebrado a linha
    for frase in frases_bonificacao:
        # Procurar a frase no texto
        if frase in texto_normalizado:
            # Verificar se está próxima (até 150 caracteres) de "Natureza" ou "Operação"
            padrao_proximo = re.compile(
                r'(NATUREZA|OPERACAO).{0,150}?' + re.escape(frase),
                re.IGNORECASE | re.DOTALL
            )
            if padrao_proximo.search(texto_normalizado):
                return True
    
    return False


def _mover_para_bonificacoes(caminho_arquivo):
    """
    Move um arquivo PDF (e XML se existir) para a pasta bonificacoes.
    
    Args:
        caminho_arquivo: Caminho completo do arquivo PDF
    
    Returns:
        tuple: (sucesso: bool, caminho_destino: str ou None, mensagem: str)
    """
    try:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        pasta_bonificacoes = os.path.join(base_dir, 'documentos_entrada', 'bonificacoes')
        os.makedirs(pasta_bonificacoes, exist_ok=True)
        
        nome_arquivo = os.path.basename(caminho_arquivo)
        caminho_destino = os.path.join(pasta_bonificacoes, nome_arquivo)
        
        # Mover PDF
        shutil.move(caminho_arquivo, caminho_destino)
        
        # Tentar mover XML correspondente se existir
        nome_base, _ = os.path.splitext(caminho_arquivo)
        caminho_xml = nome_base + '.xml'
        if os.path.exists(caminho_xml):
            nome_xml = os.path.basename(caminho_xml)
            caminho_xml_destino = os.path.join(pasta_bonificacoes, nome_xml)
            shutil.move(caminho_xml, caminho_xml_destino)
        
        return True, caminho_destino, f"Arquivo movido para bonificacoes: {nome_arquivo}"
    except Exception as e:
        return False, None, f"Erro ao mover arquivo para bonificacoes: {str(e)}"


def _parse_linha_item_danfe(linha):
    """Uma linha da tabela DADOS DOS PRODUTOS.

    Separador: pipe ou espaços. A âncora é o NCM de 8 dígitos (ex.: 07032090),
    com o código à esquerda e quantidade / valor total à direita.
    """
    if not linha:
        return None
    linha_norm = re.sub(r'\s*\|\s*', ' ', str(linha))
    linha_norm = re.sub(r'\s+', ' ', linha_norm).strip()
    m = re.search(
        r'^(\d{1,10})\s+(.+?)\s+(\d{8})\b\s*(.*)$',
        linha_norm,
        re.IGNORECASE,
    )
    if not m:
        return None
    codigo, descricao, ncm, resto = m.group(1), m.group(2), m.group(3), m.group(4) or ''
    descricao = re.sub(r'\s+', ' ', descricao).strip(' -')
    if len(descricao) < 3 or not re.search(r'[A-ZÁÉÍÓÚÃÕÇ]{3,}', descricao, re.IGNORECASE):
        return None
    if re.search(r'DESCRI|NCM/SH|C[OÓ]DIGO\s+PRODUTO', descricao, re.IGNORECASE):
        return None
    qtd_m = re.search(r'(\d{1,6}[.,]\d{2,4})', resto)
    if not qtd_m:
        return None
    qtd = _parse_valor_monetario(qtd_m.group(1))
    if qtd is None:
        return None
    valores = []
    for raw in _RE_MOEDA_DANFE.findall(resto):
        v = _parse_valor_monetario(raw)
        if v is not None and v > 0:
            valores.append(v)
    if not valores:
        return None
    return {
        'codigo': codigo.lstrip('0') or codigo,
        'descricao': descricao[:200],
        'ncm': ncm,
        'quantidade': qtd,
        'valor_total': max(valores),
    }


def _extrair_itens_danfe(texto):
    """Itens de DADOS DOS PRODUTOS/SERVIÇOS. Lista vazia se o bloco não existir."""
    if not texto:
        return []
    bloco = re.search(
        r'DADOS\s+DOS\s+PRODUTOS(?:\s*/\s*SERVI[CÇ]OS)?([\s\S]+?)(?:DADOS\s+ADICIONAIS|C[AÁ]LCULO\s+DO\s+ISSQN|TRANSPORTADOR|RESERVADO\s+AO\s+FISCO|INFORMA[CÇ][OÕ]ES\s+COMPLEMENTARES)',
        texto,
        re.IGNORECASE,
    )
    trecho = bloco.group(1) if bloco else ''
    if not trecho:
        return []
    linhas = [ln.strip() for ln in re.split(r'[\r\n]+', trecho) if ln and ln.strip()]
    fundidas = []
    i = 0
    while i < len(linhas):
        atual = linhas[i]
        j = i
        # pdfplumber quebra "ALHO CHINES ... CX" / "C/10KG 07032090 ... 1.800,00"
        while (
            j + 1 < len(linhas)
            and j - i < 2
            and re.match(r'^\d{1,10}\b', atual)
            and not re.search(r'\b\d{8}\b', atual)
        ):
            proxima = linhas[j + 1]
            if not re.search(r'\b\d{8}\b', proxima):
                break
            if re.match(r'^\d{1,6}\s+[A-Za-zÀ-ÿ]', proxima):
                break
            atual = atual + ' ' + proxima
            j += 1
        fundidas.append(atual)
        i = j + 1
    itens = []
    vistos = set()
    for linha in fundidas:
        item = _parse_linha_item_danfe(linha)
        if not item:
            continue
        chave = (item['codigo'], item['ncm'], item['descricao'])
        if chave in vistos:
            continue
        vistos.add(chave)
        itens.append(item)
    return itens


def _processar_pdf(caminho_arquivo, tipo_documento):
    """Processa um arquivo PDF e extrai informações relevantes.
    
    Args:
        caminho_arquivo: Caminho completo do arquivo PDF
        tipo_documento: 'BOLETO' ou 'NOTA_FISCAL'
    
    Returns:
        dict com campos: cnpj, numero_nf, razao_social, data_vencimento, empresa_destak, apenas_emissor (ou None se erro)
    """
    if not caminho_arquivo or not os.path.isfile(caminho_arquivo):
        app.logger.warning(f"PDF não encontrado para processamento: {caminho_arquivo}")
        return None
    try:
        nome_arquivo = os.path.basename(caminho_arquivo)
        eh_nota = (tipo_documento or '').upper() == 'NOTA_FISCAL'
        with pdfplumber.open(caminho_arquivo) as pdf:
            texto_completo = ""
            texto_pagina_inteira = ""
            eh_boleto = (tipo_documento or '').upper() == 'BOLETO'
            for pagina in pdf.pages:
                # DANFE: a tabela de produtos e o total ficam abaixo dos 75% usados no boleto.
                if eh_nota:
                    texto_pagina = pagina.extract_text()
                else:
                    h = float(pagina.height) or 842
                    w = float(pagina.width) or 595
                    crop_bottom = max(0, h * 0.75)
                    if crop_bottom <= 0:
                        cropped = pagina
                    else:
                        cropped = pagina.crop((0, 0, w, crop_bottom))
                    texto_pagina = cropped.extract_text()
                if texto_pagina:
                    texto_completo += texto_pagina + "\n"
                if eh_boleto:
                    # Instruções, valor do documento e linha digitável da ficha de
                    # compensação ficam abaixo dos 75% da página.
                    texto_inteiro = pagina.extract_text()
                    if texto_inteiro:
                        texto_pagina_inteira += texto_inteiro + "\n"
        texto_boleto = texto_pagina_inteira if (eh_boleto and texto_pagina_inteira.strip()) else texto_completo
        
        # Extrai NF, vencimento, valor do boleto, etc.
        padrao_cnpj = r'\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}'
        todos_cnpjs = re.findall(padrao_cnpj, texto_completo)
        apenas_emissor = len(todos_cnpjs) > 0 and len([c for c in todos_cnpjs if c not in CNPJS_EMISSORES]) == 0
        
        # Tentar extrair NF do PDF primeiro
        if eh_boleto:
            numero_nf = _extrair_nf_boleto(texto_boleto)
        else:
            numero_nf = _extrair_numero_nf(texto_completo)
        
        # Se não encontrou no PDF, tentar extrair do nome do arquivo (fallback para arquivos CB/BONIF)
        if not numero_nf:
            numero_nf = _extrair_nf_do_nome_arquivo(nome_arquivo)
            if numero_nf:
                app.logger.debug(f"DEBUG: NF extraída do nome do arquivo: {numero_nf} (arquivo: {nome_arquivo})")
        
        # Detectar se é boleto PATY/Bradesco para ativar debug
        eh_paty_bradesco = (
            'BRADESCO' in texto_completo.upper() or 
            'PATY' in texto_completo.upper() or
            'CNPJ_PATY' in texto_completo.upper() or
            not _detectar_empresa_destak(texto_completo)  # Se não é DESTAK, provavelmente é PATY
        )
        
        debug_vencimento = eh_paty_bradesco and tipo_documento == 'BOLETO'

        cnpj = _extrair_cnpj(texto_completo, nome_arquivo=nome_arquivo)
        razao = _extrair_razao_social(texto_completo)
        cnpj, razao = _aplicar_perfil_comercial_mf(texto_completo, cnpj, razao)
        cnpj, razao = _aplicar_perfil_armazem_lacerda(
            texto_completo, cnpj, razao, nome_arquivo=nome_arquivo,
        )
        # PDF sem camada de texto: se a NF ainda parece ano, tenta de novo o nome
        if (not numero_nf or _nf_parece_ano_calendario(numero_nf)) and nome_arquivo:
            nf_nome = _extrair_nf_do_nome_arquivo(nome_arquivo)
            if nf_nome and not _nf_parece_ano_calendario(nf_nome):
                numero_nf = nf_nome
        itens = _extrair_itens_danfe(texto_completo) if eh_nota else []
        valor = _extrair_valor_boleto(texto_boleto if eh_boleto else texto_completo)
        if valor is None and itens:
            soma_itens = sum((it.get('valor_total') or 0) for it in itens)
            if soma_itens > 0:
                valor = soma_itens
        if itens:
            app.logger.info(
                "DANFE itens extraídos (%s): %s",
                nome_arquivo,
                "; ".join(
                    f"{it['codigo']} {it['descricao'][:48]} NCM {it['ncm']} "
                    f"qtd={it['quantidade']} total={it['valor_total']}"
                    for it in itens
                ),
            )

        empresa_destak = _detectar_empresa_destak(texto_completo)
        resultado = {
            'cnpj': cnpj,
            'numero_nf': numero_nf,
            'razao_social': razao,
            'data_vencimento': _extrair_data_vencimento(texto_completo, debug_paty=debug_vencimento),
            'empresa_destak': empresa_destak,
            'empresa_faturadora': identificar_faturadora_documento(
                texto=texto_completo,
                razao_social=razao,
                nome_arquivo=nome_arquivo,
                cnpj=cnpj,
                empresa_destak=empresa_destak,
            ),
            'valor_boleto': valor,
            'apenas_emissor': apenas_emissor,
            'itens': itens,
        }
        return resultado
    except FileNotFoundError:
        app.logger.warning(f"PDF removido durante processamento: {caminho_arquivo}")
        return None
    except Exception as e:
        app.logger.error(f"Erro ao processar PDF {caminho_arquivo}: {str(e)}")
        return None


def _upload_cloudinary_documento_local(caminho_absoluto):
    """Envia PDF local ao Cloudinary; tolera arquivo ausente (deploy/restart efêmero)."""
    if not caminho_absoluto or not os.path.isfile(caminho_absoluto):
        app.logger.warning(f"Arquivo não encontrado para upload Cloudinary: {caminho_absoluto}")
        return None, None
    if not (os.environ.get('CLOUDINARY_URL') or app.config.get('CLOUDINARY_URL')):
        return None, None
    try:
        resultado_nuvem = cloudinary.uploader.upload(
            caminho_absoluto, resource_type='raw', timeout=_EXTERNAL_TIMEOUT
        )
        url = resultado_nuvem.get('secure_url')
        pid = resultado_nuvem.get('public_id')
        if url:
            app.logger.info(f"✅ Sucesso Nuvem: {url}")
        return url, pid
    except FileNotFoundError:
        app.logger.warning(f"Arquivo removido antes do upload Cloudinary: {caminho_absoluto}")
        return None, None
    except Exception as ex:
        app.logger.error(f"Erro Cloudinary ({caminho_absoluto}): {ex}")
        return None, None


def _processar_documento(caminho_arquivo, user_id_forcado=None):
    """Processa um único documento: move para documentos_entrada, organiza e processa."""
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "documentos_entrada")
    os.makedirs(base, exist_ok=True)
    nome = os.path.basename(caminho_arquivo)
    destino = os.path.join(base, nome)
    shutil.move(caminho_arquivo, destino)
    organizar_arquivos()
    _processar_documentos_pendentes(user_id_forcado=user_id_forcado)


def _empresa_escopo_vinculo(documento=None, user_id_forcado=None):
    """Tenant ao qual o vínculo automático por NF deve se restringir.

    Retorna None quando nenhum tenant pode ser inferido (ex.: cron global
    sem usuário); nesse caso o chamador NÃO deve vincular automaticamente.
    Não usa o fallback "primeira Empresa ativa" de
    ``_empresa_id_para_documento``: escopar pelo tenant errado faria o
    documento ser vinculado a uma venda de outra empresa.
    """
    if documento is not None and getattr(documento, 'empresa_id', None):
        return int(documento.empresa_id)
    try:
        if getattr(current_user, 'is_authenticated', False) and getattr(current_user, 'empresa_id', None):
            return int(current_user.empresa_id)
    except Exception:
        pass
    if user_id_forcado:
        try:
            u = Usuario.query.with_entities(Usuario.empresa_id).filter_by(id=int(user_id_forcado)).first()
            if u and u.empresa_id:
                return int(u.empresa_id)
        except Exception:
            db.session.rollback()
    return None


def _vendas_da_empresa(vendas, empresa_id):
    """Mantém só as vendas da empresa informada; ``None`` → nenhuma venda."""
    if empresa_id is None:
        return []
    return [v for v in vendas if v.empresa_id == empresa_id]


def _documento_precisa_reextrair(doc, tipo):
    """Relê o PDF se a NF gravada ainda tem máscara ou se faltam campos da fila.

    Cobre o documento 1179 e reenvios do modelo Comercial MF: `000.000.244`
    ou `000000244` voltam a ser lidos como 244, e valor/CNPJ/razão vazios
    (ou CNPJ do emitente) não ficam presos no cache do OCR.
    Também força releitura quando a NF gravada é só um ano ``202x`` (bug do
    fallback que lia o prefixo de vencimento no nome do arquivo).
    """
    if doc is None:
        return True
    nf = (doc.numero_nf or getattr(doc, 'nf_extraida', None) or '').strip()
    if not nf or re.search(r'\D', nf) or nf != (nf.lstrip('0') or '0'):
        return True
    if _nf_parece_ano_calendario(nf):
        return True
    if getattr(doc, 'valor', None) is None:
        return True
    if (tipo or '').upper() != 'NOTA_FISCAL':
        return False
    if not (doc.cnpj or '').strip() or not (doc.razao_social or '').strip():
        return True
    if _normalizar_cnpj(doc.cnpj) == _normalizar_cnpj(CNPJ_COMERCIAL_MF):
        return True
    return False


# ---------------------------------------------------------------------------
# Trava de concorrência — importada de services.concorrencia para evitar
# ImportError circular: services/documentos_services.py → app.py → lock
# (o lock precisa existir antes de app.py terminar de carregar no Render).
# ---------------------------------------------------------------------------
from services.concorrencia import _doc_processing_lock  # noqa: E402


def _registrar_log_auto_vinculo(documento, venda) -> None:
    """Grava AUTO_VINCULO no Histórico, atribuído ao DONO do tenant da venda.

    ``/historico`` só lista logs cujo ``usuario_id`` pertence à empresa da
    sessão. O bot não tem login, então o registro usa o DONO daquele
    ``empresa_id``. Falha de log não desfaz o vínculo já commitado.
    """
    try:
        empresa_id = getattr(venda, 'empresa_id', None) or getattr(documento, 'empresa_id', None)
        if not empresa_id:
            app.logger.warning(
                "[auto-vinculo] Documento #%s sem empresa_id — log não gravado.",
                getattr(documento, 'id', None),
            )
            return
        dono = (
            Usuario.query.filter(
                Usuario.empresa_id == empresa_id,
                Usuario.perfil == PERFIL_DONO,
            )
            .order_by(Usuario.id.asc())
            .first()
        )
        if dono is None:
            app.logger.warning(
                "[auto-vinculo] Empresa %s sem usuário DONO — log do documento #%s não gravado.",
                empresa_id,
                getattr(documento, 'id', None),
            )
            return
        cliente = getattr(venda, 'cliente', None)
        nome_cliente = (getattr(cliente, 'nome_cliente', None) or '').strip() or '—'
        nf = (getattr(documento, 'numero_nf', None) or '').strip() or 'S/N'
        log = LogAtividade(
            usuario_id=dono.id,
            acao='AUTO_VINCULO',
            modulo='DOCUMENTOS',
            descricao=(
                f"Auto-vínculo (Bot): Documento #{documento.id} (NF: {nf}) "
                f"vinculado à Venda #{venda.id} (Cliente: {nome_cliente})."
            ),
        )
        db.session.add(log)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        app.logger.warning("[auto-vinculo] Falha ao gravar log_atividades: %s", exc)


def _processar_documentos_pendentes(capturar_logs_memoria=False, user_id_forcado=None):
    """Verifica as pastas de documentos e processa novos arquivos PDF que ainda não foram registrados.
    
    Args:
        capturar_logs_memoria: Se True, captura logs em uma lista para retorno (usado pelo endpoint de debug)
        user_id_forcado: Se informado, usa este ID como usuario_id ao criar Documento (ex: da thread background)
    
    Returns:
        dict com: {'processados': int, 'erros': int, 'mensagens': list, 'logs': list (se capturar_logs_memoria=True)}
    """
    # Controle de concorrência: impede execuções simultâneas por múltiplas
    # threads do OCR/bot que causariam deadlock na tabela `documentos`.
    if not _doc_processing_lock.acquire(blocking=False):
        app.logger.info(
            "[OCR-BG] Processamento já em andamento por outra thread. "
            "Pulando execução redundante."
        )
        return {'processados': 0, 'erros': 0, 'vinculos_novos': 0, 'mensagens': [
            'Skipped: another processing thread is already running.'
        ]}

    try:
        return _processar_documentos_pendentes_impl(
            capturar_logs_memoria=capturar_logs_memoria,
            user_id_forcado=user_id_forcado,
        )
    finally:
        _doc_processing_lock.release()


def _processar_documentos_pendentes_impl(capturar_logs_memoria=False, user_id_forcado=None):
    """Implementação interna — chamada apenas quando o lock foi adquirido."""
    # Lista para capturar logs em memória (usado pelo endpoint de debug)
    logs_memoria = []
    
    def _log_detalhado(msg):
        """Imprime no console e captura em memória quando solicitado; sem I/O de arquivo."""
        app.logger.info(msg)
        if capturar_logs_memoria:
            logs_memoria.append(msg)
    
    # Log inicial para confirmar execução
    try:
        _log_detalhado(f"\n{'='*80}")
        _log_detalhado("=== PROCESSAMENTO DE DOCUMENTOS PENDENTES INICIADO ===")
        _log_detalhado(f"Arquivo de log: {LOG_DETALHADO_PATH}")
        _log_detalhado(f"Arquivo existe: {os.path.exists(LOG_DETALHADO_PATH)}")
        _log_detalhado(f"{'='*80}\n")
    except Exception as e:
        app.logger.error(f"ERRO no log inicial: {e}")
        traceback.print_exc()
    
    base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'documentos_entrada')
    pastas = {
        'BOLETO': os.path.join(base_dir, 'boletos'),
        'NOTA_FISCAL': os.path.join(base_dir, 'notas_fiscais'),
    }
    
    resultado = {'processados': 0, 'erros': 0, 'vinculos_novos': 0, 'mensagens': []}
    
    
    for tipo, pasta in pastas.items():
        if not os.path.exists(pasta):
            os.makedirs(pasta, exist_ok=True)
            continue
        
        # Lista todos os PDFs na pasta
        arquivos_pdf = [f for f in os.listdir(pasta) if f.lower().endswith('.pdf')]
        tipo_da_pasta = tipo
        app.logger.debug(f"DEBUG: Processando {len(arquivos_pdf)} arquivo(s) do tipo {tipo_da_pasta}")
        
        for arquivo in arquivos_pdf:
            # Cada arquivo volta ao tipo da pasta. A reclassificação abaixo
            # não pode vazar para o PDF seguinte.
            tipo = tipo_da_pasta
            motivo_classificacao = 'tipo da pasta de entrada'
            caminho_completo = os.path.join(pasta, arquivo)
            caminho_relativo = os.path.join('documentos_entrada', 'boletos' if tipo == 'BOLETO' else 'notas_fiscais', arquivo)

            if not os.path.isfile(caminho_completo):
                msg_ausente = (
                    f"Arquivo não encontrado no disco (pode ter sido removido após deploy/restart): "
                    f"{caminho_completo}"
                )
                app.logger.warning(msg_ausente)
                _log_detalhado(f"⚠️ {msg_ausente}")
                resultado['erros'] += 1
                resultado['mensagens'].append(f"⚠️ {arquivo}: arquivo ausente no servidor.")
                continue
            
            # Verificar se é bonificação ANTES de processar (apenas para notas fiscais)
            if tipo == 'NOTA_FISCAL':
                texto_primeira_pagina = _extrair_texto_primeira_pagina(caminho_completo)
                if _detectar_bonificacao(texto_primeira_pagina):
                    # Mover arquivo para pasta bonificacoes
                    sucesso, caminho_destino, mensagem = _mover_para_bonificacoes(caminho_completo)
                    if sucesso:
                        app.logger.info(f"[BONIFICACAO] {mensagem}")
                        # Se havia documento no banco, removê-lo
                        doc_existente = Documento.query.filter_by(caminho_arquivo=caminho_relativo).first()
                        if doc_existente:
                            _deletar_cloudinary_seguro(
                                public_id=getattr(doc_existente, 'public_id', None),
                                url=getattr(doc_existente, 'url_arquivo', None),
                                resource_type='raw'
                            )
                            db.session.delete(doc_existente)
                            db.session.commit()
                        resultado['mensagens'].append(f"Bonificação movida: {arquivo}")
                    else:
                        app.logger.error(f"[BONIFICACAO] ERRO: {mensagem}")
                        resultado['erros'] += 1
                    continue  # Pular processamento deste arquivo
            
            # Inicializar variáveis
            documento = None
            dados_extraidos = None
            
            # Verifica se já foi processado E vinculado (permite re-processar documentos não vinculados)
            doc_existente = Documento.query.filter_by(caminho_arquivo=caminho_relativo).first()
            # CORREÇÃO: Só pular se documento existe E está vinculado. Permite re-processar documentos não vinculados.
            if doc_existente and doc_existente.venda_id is not None:
                app.logger.debug(f"DEBUG: Arquivo {arquivo} já processado e vinculado (Venda ID {doc_existente.venda_id}), pulando")
                continue

            try:
                texto_triagem = _extrair_texto_primeira_pagina(caminho_completo)
                tipo_lido, motivo_classificacao = _resolver_tipo_vinculo(
                    texto=texto_triagem,
                    tipo_declarado=tipo_da_pasta,
                    nome_arquivo=arquivo,
                    origem='processar_documentos_pendentes',
                    logar=False,
                )
                if tipo_lido in ('BOLETO', 'NOTA_FISCAL'):
                    tipo = tipo_lido
            except Exception:
                app.logger.warning(
                    "[classificacao-pdf] Falha ao classificar '%s'; mantendo a pasta %s.",
                    arquivo,
                    tipo_da_pasta,
                    exc_info=True,
                )
                tipo = tipo_da_pasta
                motivo_classificacao = 'falha na leitura; mantido o tipo da pasta'
            if tipo != tipo_da_pasta:
                app.logger.info(
                    "[classificacao-pdf] '%s' estava na pasta %s e foi classificado como %s. Motivo: %s",
                    arquivo,
                    tipo_da_pasta,
                    tipo,
                    motivo_classificacao,
                )
            if doc_existente is not None and (doc_existente.tipo or '').upper() != tipo:
                doc_existente.tipo = tipo

            if doc_existente and doc_existente.venda_id is None:
                app.logger.debug(f"DEBUG: Documento ID {doc_existente.id} existe mas não está vinculado. Re-processando para tentar vincular.")
                documento = doc_existente
                if not documento.url_arquivo and (os.environ.get('CLOUDINARY_URL') or app.config.get('CLOUDINARY_URL')):
                    url_arquivo, public_id = _upload_cloudinary_documento_local(caminho_completo)
                    if url_arquivo:
                        documento.url_arquivo = url_arquivo
                        documento.public_id = public_id
                        db.session.flush()
                nf_cached = (getattr(doc_existente, 'nf_extraida', None) or doc_existente.numero_nf)
                nf_cached = (nf_cached or '').strip() or None
                if nf_cached and not _documento_precisa_reextrair(doc_existente, tipo):
                    # Cache OCR: usar nf_extraida/numero_nf armazenado, não rodar OCR de novo
                    dados_extraidos = {
                        'numero_nf': nf_cached,
                        'cnpj': doc_existente.cnpj,
                        'razao_social': doc_existente.razao_social,
                        'data_vencimento': doc_existente.data_vencimento,
                        'valor_boleto': getattr(doc_existente, 'valor', None),
                    }
                    # NF veio de cache (ex.: informada pelo bot): completa valor e
                    # vencimento a partir do PDF quando ainda não persistidos.
                    falta_valor = dados_extraidos.get('valor_boleto') is None
                    falta_venc = tipo == 'BOLETO' and dados_extraidos.get('data_vencimento') is None
                    if (falta_valor or falta_venc) and os.path.isfile(caminho_completo):
                        try:
                            dados_pdf = _processar_pdf(caminho_completo, tipo) or {}
                            if falta_valor and dados_pdf.get('valor_boleto') is not None:
                                documento.valor = dados_pdf.get('valor_boleto')
                                dados_extraidos['valor_boleto'] = documento.valor
                            if falta_venc and dados_pdf.get('data_vencimento'):
                                documento.data_vencimento = dados_pdf.get('data_vencimento')
                                dados_extraidos['data_vencimento'] = documento.data_vencimento
                            for campo in ('cnpj', 'razao_social'):
                                if not getattr(documento, campo, None) and dados_pdf.get(campo):
                                    setattr(documento, campo, dados_pdf.get(campo))
                                    dados_extraidos[campo] = dados_pdf.get(campo)
                            if 'empresa_destak' in dados_pdf:
                                dados_extraidos['empresa_destak'] = dados_pdf['empresa_destak']
                            if 'empresa_faturadora' in dados_pdf:
                                dados_extraidos['empresa_faturadora'] = dados_pdf.get('empresa_faturadora') or ''
                            db.session.flush()
                        except Exception:
                            app.logger.warning(
                                f"[vinculo-nf] Falha ao completar dados do PDF {arquivo}", exc_info=True
                            )
                else:
                    dados_extraidos = _processar_pdf(caminho_completo, tipo)
                    if dados_extraidos is None:
                        resultado['erros'] += 1
                        resultado['mensagens'].append(f"Erro ao re-processar {arquivo}")
                        continue
                    # OCR vazio / rasterizado: não apagar NF/valor/vencimento do bot
                    dados_extraidos = _preservar_metadados_documento_existente(
                        documento, dados_extraidos,
                    )
                    if dados_extraidos.get('cnpj'):
                        documento.cnpj = dados_extraidos.get('cnpj')
                    nf_val = dados_extraidos.get('numero_nf')
                    if nf_val and not _nf_parece_ano_calendario(nf_val):
                        documento.numero_nf = nf_val
                        documento.nf_extraida = nf_val
                    elif not _nf_bot_utilizavel(documento.numero_nf or documento.nf_extraida):
                        # Sem NF boa no banco nem no OCR — grava None (não o ano)
                        documento.numero_nf = None if not nf_val or _nf_parece_ano_calendario(nf_val) else nf_val
                        documento.nf_extraida = documento.numero_nf
                    if dados_extraidos.get('razao_social'):
                        documento.razao_social = dados_extraidos.get('razao_social')
                    if dados_extraidos.get('data_vencimento'):
                        documento.data_vencimento = dados_extraidos.get('data_vencimento')
                    if dados_extraidos.get('valor_boleto') is not None:
                        documento.valor = dados_extraidos.get('valor_boleto')
                    documento.data_processamento = date.today()
                    db.session.flush()
                # dados_extraidos pronto; continuar com a lógica de vínculo abaixo
            else:
                # Documento não existe, processar PDF normalmente (sempre roda OCR)
                dados_extraidos = _processar_pdf(caminho_completo, tipo)
                if dados_extraidos is None:
                    resultado['erros'] += 1
                    resultado['mensagens'].append(f"Erro ao processar {arquivo}")
                    continue
                # documento será criado abaixo no bloco try
            
            # Vínculo automático por NF + empresa faturadora, dentro do tenant.
            # Sem faturadora identificada e com a mesma NF em empresas diferentes,
            # o documento fica pendente (não cruza PATY com DESTAK).
            venda_id = None
            venda_match = None
            _vendas_extras = []   # filiais extras na mesma NF e faturadora (máx. 3)
            _bloqueio_faturadora = False
            _fat_doc = ''
            _cnpj_doc = None
            nf = dados_extraidos.get('numero_nf')
            # LOG DETALHADO: Início da análise
            _log_detalhado(f"\n{'='*80}")
            _log_detalhado(f"--- Analisando Documento: {arquivo} (NF Extraída: '{nf}') ---")
            _log_detalhado(f"{'='*80}")
            _log_detalhado(f"DEBUG: Iniciando busca para NF [{nf}] do arquivo {arquivo}")
            if nf:
                nf_str = str(nf).strip()
                nf_limpa = _normalizar_nf(nf_str)
                # Exceção: NFs inválidas não vinculam automaticamente
                nfs_invalidas = ('S/N', '0', 'Falta_nota', '')
                if nf_limpa and nf_limpa not in nfs_invalidas:
                    # Buscar as vendas do tenant e normalizar suas NFs para comparação
                    # Isso garante que encontramos vendas mesmo com formatos diferentes (zeros à esquerda, prefixos, etc.)
                    eid_escopo = _empresa_escopo_vinculo(documento, user_id_forcado)
                    _log_detalhado(f"Escopo de tenant da busca por NF: empresa_id={eid_escopo}")
                    if eid_escopo is None:
                        app.logger.warning(
                            f"[vinculo-nf] {arquivo}: empresa indefinida — vínculo automático da "
                            f"NF '{nf_limpa}' ignorado para não cruzar vendas de outras empresas."
                        )
                        todas_vendas = []
                    else:
                        todas_vendas = Venda.query.filter(
                            Venda.nf.isnot(None), Venda.empresa_id == eid_escopo,
                        ).options(
                            joinedload(Venda.cliente), joinedload(Venda.produto)
                        ).all()
                    vendas_candidatas = []
                    for v in todas_vendas:
                        if v.nf:
                            nf_venda_norm = _normalizar_nf(str(v.nf))
                            if nf_venda_norm == nf_limpa:
                                vendas_candidatas.append(v)

                    _fat_doc = _faturadora_para_vinculo(
                        dados_extraidos, nome_arquivo=arquivo, documento=documento,
                    )
                    _antes_fat = len(vendas_candidatas)
                    vendas_candidatas, _amb_fat, _msg_fat = resolver_candidatas_por_faturadora(
                        vendas_candidatas, _fat_doc,
                    )
                    if _fat_doc:
                        _log_detalhado(
                            f"Faturadora do documento: '{_fat_doc}'. "
                            f"Vendas com a mesma NF e faturadora: {len(vendas_candidatas)} "
                            f"(antes do filtro: {_antes_fat})."
                        )
                    if _amb_fat or (_msg_fat and not vendas_candidatas):
                        _bloqueio_faturadora = True
                        _log_detalhado(f"⚠️ {_msg_fat}")
                        app.logger.warning("[vinculo-faturadora] %s: %s", arquivo, _msg_fat)
                        resultado['mensagens'].append(f"⚠️ {_msg_fat}")
                        vendas_candidatas = []

                    # Chave composta: NF + faturadora + raiz do CNPJ do
                    # destinatário/pagador. Impede NF 0007 da PATY (C A RIBEIRO)
                    # cair no pedido 0007 da SOBERANA (BONTEMPO), e vice-versa.
                    _cnpj_doc = (
                        (dados_extraidos.get('cnpj') if dados_extraidos else None)
                        or (getattr(documento, 'cnpj', None) if documento else None)
                    )
                    _antes_cnpj = len(vendas_candidatas)
                    vendas_candidatas, _amb_cnpj, _msg_cnpj = resolver_candidatas_por_cnpj_documento(
                        vendas_candidatas, _cnpj_doc,
                    )
                    if _msg_cnpj and not vendas_candidatas:
                        _bloqueio_faturadora = True
                        _log_detalhado(f"⚠️ {_msg_cnpj}")
                        app.logger.warning("[vinculo-cnpj] %s: %s", arquivo, _msg_cnpj)
                        resultado['mensagens'].append(f"⚠️ {_msg_cnpj}")
                        vendas_candidatas = []
                    elif _antes_cnpj != len(vendas_candidatas):
                        _log_detalhado(
                            f"Filtro CNPJ destinatário: {_antes_cnpj} → "
                            f"{len(vendas_candidatas)} venda(s) candidata(s)."
                        )

                    # Log das variantes tentadas (para debug)
                    variants = [nf_limpa, 'NF-' + nf_limpa, 'NF' + nf_limpa, 'NF ' + nf_limpa]
                    for pad in (4, 5, 6, 7, 8, 9):
                        z = nf_limpa.zfill(pad)
                        if z != nf_limpa:
                            variants.append(z)
                            variants.append('NF-' + z)
                    variants = list(dict.fromkeys(variants))
                    _log_detalhado(f"Variantes tentadas na busca: {variants[:10]}... (total: {len(variants)})")
                    # LOG DETALHADO: Quantidade de vendas encontradas
                    _log_detalhado(f"Vendas localizadas com NF '{nf_limpa}': {len(vendas_candidatas)}")
                    _log_detalhado(f"DEBUG: Vendas encontradas no banco: {[v.id for v in vendas_candidatas]} (NF normalizada: '{nf_limpa}')")
                    
                    # LOG DETALHADO: Detalhes de cada venda encontrada
                    for idx, v in enumerate(vendas_candidatas, 1):
                        caminho_boleto_atual = (v.caminho_boleto or '').strip() if tipo == 'BOLETO' else None
                        caminho_nf_atual = (v.caminho_nf or '').strip() if tipo == 'NOTA_FISCAL' else None
                        caminho_atual = caminho_boleto_atual or caminho_nf_atual or 'Nenhum'
                        doc_existe = None
                        if caminho_atual != 'Nenhum':
                            doc_existe = Documento.query.filter_by(caminho_arquivo=caminho_atual).first()
                        _log_detalhado(f"  [{idx}] ID: {v.id} | Cliente: {v.cliente.nome_cliente} | NF Banco: '{v.nf}' | Já tem doc?: {caminho_atual} | Doc existe?: {doc_existe is not None}")
                    
                    # Filtrar apenas vendas que batem na NF normalizada
                    # PERMITE vincular mesmo se já tiver outro tipo de documento (ex: já tem boleto, mas pode vincular NF)
                    # VERIFICA se o documento vinculado realmente existe no banco antes de bloquear
                    vendas_validas = []
                    _log_detalhado("\n--- Comparação Detalhada de NFs (Detecção de Espaços Invisíveis) ---")
                    for v in vendas_candidatas:
                        nf_venda_raw = v.nf or ''
                        nf_venda_norm = _normalizar_nf(str(nf_venda_raw))
                        # LOG DETALHADO: Comparação com aspas para detectar espaços invisíveis
                        _log_detalhado(f"Comparando Boleto['{nf_str}'] (normalizado: '{nf_limpa}') com Banco['{nf_venda_raw}'] (normalizado: '{nf_venda_norm}')")
                        if nf_venda_norm != nf_limpa:
                            _log_detalhado(f"  ⚠️ DIVERGÊNCIA ENCONTRADA: NF normalizada do boleto ('{nf_limpa}') != NF normalizada do banco ('{nf_venda_norm}')")
                        if nf_venda_norm == nf_limpa:
                            # Verificar se já tem o MESMO tipo de documento vinculado E se o documento existe
                            caminho_existente = None
                            if tipo == 'BOLETO':
                                caminho_existente = (v.caminho_boleto or '').strip()
                            elif tipo == 'NOTA_FISCAL':
                                caminho_existente = (v.caminho_nf or '').strip()
                            
                            # Se tem caminho preenchido, verificar se o documento realmente existe
                            documento_existe = False
                            if caminho_existente:
                                doc_existente = Documento.query.filter_by(caminho_arquivo=caminho_existente).first()
                                documento_existe = (doc_existente is not None)
                                
                                # Se o documento não existe mais, limpar o campo (vínculo fantasma)
                                if not documento_existe:
                                    app.logger.debug(f"DEBUG: Limpando vínculo fantasma: {tipo} '{caminho_existente}' não existe mais no banco")
                                    if tipo == 'BOLETO':
                                        v.caminho_boleto = None
                                    elif tipo == 'NOTA_FISCAL':
                                        v.caminho_nf = None
                                    db.session.flush()
                            
                            # FORÇAR SOBRESCRITA: Se encontrou NF idêntica, sempre permite vincular (substitui o antigo)
                            # Isso resolve o problema de vínculos órfãos e permite atualização automática
                            vendas_validas.append(v)
                            if caminho_existente and documento_existe:
                                app.logger.debug(f"DEBUG: NF idêntica encontrada. Substituindo vínculo antigo: {caminho_existente} → {caminho_relativo}")
                            elif caminho_existente and not documento_existe:
                                app.logger.debug(f"DEBUG: Limpando vínculo órfão e vinculando novo documento: {caminho_relativo}")

                    # Deduplicação defensiva:
                    # 1) por ID da venda (joins podem repetir a mesma linha)
                    # 2) por pedido lógico (cliente + NF), evitando "visão dupla"
                    #    em pedidos com múltiplos itens.
                    vendas_validas = _deduplicar_vendas_por_pedido(vendas_validas)

                    # Blindagem de data: NFs podem se repetir em datas distintas.
                    # Usa apenas as vendas da data_venda mais recente para não
                    # vincular um boleto de julho a um pedido de junho homônimo.
                    if vendas_validas:
                        _data_max = max(
                            (v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda)
                            for v in vendas_validas
                            if v.data_venda
                        )
                        _antes = len(vendas_validas)
                        vendas_validas = [
                            v for v in vendas_validas
                            if (v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda) == _data_max
                        ]
                        if len(vendas_validas) < _antes:
                            _log_detalhado(
                                f"DEBUG: Blindagem de data — descartadas {_antes - len(vendas_validas)} "
                                f"venda(s) com data diferente de {_data_max} para NF '{nf_limpa}'"
                            )
                    
                    # REGRA ÚNICA: Se houver EXATAMENTE UMA venda válida, vincular IMEDIATAMENTE (SOBRESCRITA AUTOMÁTICA)
                    _log_detalhado(f"\n--- Resultado da Filtragem: {len(vendas_validas)} venda(s) válida(s) encontrada(s) ---")
                    if len(vendas_validas) == 1:
                        venda_match = vendas_validas[0]
                        cliente_nome = venda_match.cliente.nome_cliente
                        fat_venda = normalizar_empresa_faturadora(venda_match.empresa_faturadora)
                        _ok_cnpj, _msg_cnpj_unica = cnpj_documento_compativel_com_venda(
                            _cnpj_doc, venda_match,
                        )
                        if _fat_doc and fat_venda != _fat_doc:
                            _bloqueio_faturadora = True
                            venda_match = None
                            venda_id = None
                            mensagem_conflito = (
                                f"NF {nf_str} encontrada na venda {vendas_validas[0].id} "
                                f"(faturadora {fat_venda or 'SEM FATURADORA'}), mas o documento "
                                f"é da faturadora {_fat_doc}. Vínculo automático recusado."
                            )
                            _log_detalhado(f"⚠️ {mensagem_conflito}")
                            app.logger.warning("[vinculo-faturadora] %s", mensagem_conflito)
                            resultado['mensagens'].append(f"⚠️ {mensagem_conflito}")
                        elif not _ok_cnpj:
                            _bloqueio_faturadora = True
                            venda_match = None
                            venda_id = None
                            mensagem_conflito = (
                                f"NF {nf_str} encontrada na venda {vendas_validas[0].id} "
                                f"(Cliente: {cliente_nome}), mas {_msg_cnpj_unica} "
                                f"Vínculo automático recusado."
                            )
                            _log_detalhado(f"⚠️ {mensagem_conflito}")
                            app.logger.warning("[vinculo-cnpj] %s", mensagem_conflito)
                            resultado['mensagens'].append(f"⚠️ {mensagem_conflito}")
                        else:
                            venda_id = venda_match.id
                            _log_detalhado(
                                f"✅ VENDA ÚNICA ENCONTRADA: ID={venda_id}, Cliente='{cliente_nome}', "
                                f"NF='{venda_match.nf}', faturadora='{fat_venda or 'SEM FATURADORA'}'"
                            )
                            app.logger.debug(
                                f"DEBUG: ✅ VÍNCULO AUTOMÁTICO: NF '{nf_limpa}' faturadora "
                                f"'{fat_venda or 'SEM FATURADORA'}' → Venda {venda_id} (Cliente: {cliente_nome})"
                            )
                    elif 2 <= len(vendas_validas) <= 3:
                        # TRANSFERÊNCIA: mesma NF, mesma faturadora e mesma raiz
                        # de CNPJ do cliente, até 3 pedidos. Empresas diferentes
                        # (JNS x outra) não recebem o documento uma da outra.
                        _fats_grupo = {
                            normalizar_empresa_faturadora(v.empresa_faturadora)
                            for v in vendas_validas
                        }
                        _raizes_grupo = {obter_raiz_cnpj_cliente(v) for v in vendas_validas}
                        if len(_fats_grupo) != 1 or len(_raizes_grupo) != 1:
                            _bloqueio_faturadora = True
                            venda_match = None
                            venda_id = None
                            if len(_raizes_grupo) != 1:
                                _msg_grupo = (
                                    f"NF {nf_str} aparece em {len(_raizes_grupo)} raízes de CNPJ "
                                    f"diferentes. Não é transferência entre matriz e filial. "
                                    f"Vínculo automático não realizado."
                                )
                            else:
                                _msg_grupo = (
                                    f"NF {nf_str} aparece em faturadoras diferentes "
                                    f"({', '.join(sorted((f or 'SEM FATURADORA') for f in _fats_grupo))}). "
                                    f"Vínculo automático não realizado."
                                )
                            _log_detalhado(f"⚠️ {_msg_grupo}")
                            _tag_log = (
                                "[vinculo-cnpj]" if len(_raizes_grupo) != 1
                                else "[vinculo-faturadora]"
                            )
                            app.logger.warning("%s %s", _tag_log, _msg_grupo)
                            resultado['mensagens'].append(f"⚠️ {_msg_grupo}")
                        else:
                            venda_match = vendas_validas[0]
                            venda_id = vendas_validas[0].id
                            _vendas_extras = vendas_validas[1:]
                            _fat_grupo = next(iter(_fats_grupo)) or 'SEM FATURADORA'
                            _raiz_grupo = next(iter(_raizes_grupo))
                            clientes_lista = [v.cliente.nome_cliente for v in vendas_validas]
                            _log_detalhado(
                                f"🔀 TRANSFERÊNCIA DETECTADA: {len(vendas_validas)} vendas com NF '{nf_limpa}' "
                                f"faturadora '{_fat_grupo}' e raiz CNPJ '{_raiz_grupo}'. "
                                f"Vinculando a todos. Clientes: {', '.join(clientes_lista)}"
                            )
                            resultado['mensagens'].append(
                                f"🔀 NF {nf_str} ({_fat_grupo}): transferência entre {len(vendas_validas)} filiais "
                                f"(raiz CNPJ {_raiz_grupo}). "
                                f"Documento vinculado a: {', '.join(clientes_lista)}."
                            )
                            app.logger.debug(
                                f"DEBUG: 🔀 TRANSFERÊNCIA NF '{nf_limpa}' faturadora '{_fat_grupo}': "
                                f"primária={venda_id}, extras={[v.id for v in _vendas_extras]}"
                            )
                    elif len(vendas_validas) > 3:
                        # Mais de 3 — ambiguidade real, exige seleção manual.
                        _log_detalhado(
                            f"⚠️ MÚLTIPLAS VENDAS ENCONTRADAS ({len(vendas_validas)}) para a NF '{nf_limpa}': requer seleção manual."
                        )
                        clientes_lista = [v.cliente.nome_cliente for v in vendas_validas[:3]]
                        mensagem_diag = (
                            f"Achei {len(vendas_validas)} vendas com a NF {nf_str}. "
                            f"Por segurança, escolha manualmente em qual delas devo vincular este {tipo.lower()}."
                        )
                        _log_detalhado(f"DEBUG: ⚠️ AMBIGUIDADE: {mensagem_diag}")
                        resultado['mensagens'].append(
                            f"⚠️ {mensagem_diag} Clientes: {', '.join(clientes_lista)}..."
                        )
                        venda_match = None
                        venda_id = None
                    else:
                        if _bloqueio_faturadora:
                            _log_detalhado(
                                "Vínculo automático suspenso pela empresa faturadora. "
                                "Documento permanece pendente para vínculo manual."
                            )
                        else:
                            _log_detalhado(f"❌ NENHUMA VENDA VÁLIDA ENCONTRADA para NF '{nf_limpa}'")
                            # Verificar se há vendas com documento já vinculado
                            vendas_com_doc = []
                            for v in vendas_candidatas:
                                nf_venda_raw = v.nf or ''
                                nf_venda_norm = _normalizar_nf(str(nf_venda_raw))
                                if nf_venda_norm == nf_limpa:
                                    vendas_com_doc.append(v)

                            if vendas_com_doc:
                                v_com_doc = vendas_com_doc[0]
                                caminho_doc = (v_com_doc.caminho_boleto if tipo == 'BOLETO' else v_com_doc.caminho_nf) or ''
                                doc_existente = Documento.query.filter_by(caminho_arquivo=caminho_doc).first() if caminho_doc else None
                                if doc_existente:
                                    mensagem_diag = f"Não vinculei a NF {nf_str} porque a venda ID {v_com_doc.id} já aponta para um documento (ID {doc_existente.id}). Se o ícone não aparece, esse vínculo pode estar órfão ou quebrado."
                                else:
                                    mensagem_diag = f"Não vinculei a NF {nf_str} porque a venda ID {v_com_doc.id} já tem um documento vinculado, mas o documento não existe mais no banco de dados (vínculo órfão)."
                                _log_detalhado(f"DEBUG: ⚠️ DOCUMENTO JÁ VINCULADO: {mensagem_diag}")
                                resultado['mensagens'].append(f"ℹ️ {mensagem_diag}")
                            else:
                                # NF foi lida mas não existe venda correspondente
                                mensagem_erro = f"Erro: NF {nf_str} lida, mas esta venda não foi importada na planilha. Verifique se você já importou a planilha de vendas deste período."
                                _log_detalhado(f"DEBUG: ⚠️ NF '{nf_limpa}' não encontrada em nenhuma venda.")
                                resultado['mensagens'].append(f"⚠️ {mensagem_erro}")
            
            # Cria ou atualiza registro no banco
            try:
                # Se documento já existe (não vinculado), foi atualizado acima. Senão, criar novo.
                if documento is None:
                    nf_val = dados_extraidos.get('numero_nf')
                    usuario_id = user_id_forcado if user_id_forcado else (current_user.id if current_user.is_authenticated else None)
                    url_arquivo = None
                    public_id = None

                    # OBRIGATÓRIO: Fazer o upload para a nuvem ANTES de salvar no banco
                    url_arquivo, public_id = _upload_cloudinary_documento_local(caminho_completo)
                    if not url_arquivo and not (os.environ.get('CLOUDINARY_URL') or app.config.get('CLOUDINARY_URL')):
                        app.logger.warning("⚠️ Cloudinary não configurado. Salvando sem URL.")
                    elif not url_arquivo and not os.path.isfile(caminho_completo):
                        app.logger.warning(
                            f"⚠️ Arquivo local ausente; documento será salvo sem URL na nuvem: {caminho_completo}"
                        )

                    documento = Documento(
                        caminho_arquivo=caminho_relativo,
                        url_arquivo=url_arquivo,
                        public_id=public_id,
                        tipo=tipo,
                        cnpj=dados_extraidos.get('cnpj'),
                        numero_nf=nf_val,
                        nf_extraida=nf_val,
                        razao_social=dados_extraidos.get('razao_social'),
                        data_vencimento=dados_extraidos.get('data_vencimento'),
                        valor=dados_extraidos.get('valor_boleto'),
                        venda_id=venda_id,
                        usuario_id=usuario_id,
                        empresa_id=_empresa_id_para_documento(
                            venda_id=venda_id, fallback_user_id=usuario_id
                        ),
                        data_processamento=date.today()
                    )
                    db.session.add(documento)
                    db.session.flush()
                _log_detalhado(f"DEBUG: Documento {'atualizado' if doc_existente else 'criado'}: ID={documento.id}, venda_id={venda_id}, venda_match={venda_match is not None}")
                
                # FORÇAR VÍNCULO: Se encontrou exatamente 1 venda válida, vincular IMEDIATAMENTE
                if venda_id and venda_match:
                    path_rel = caminho_relativo
                    cliente_nome = venda_match.cliente.nome_cliente
                    nf_doc = dados_extraidos.get('numero_nf') or 'N/A'
                    documento.venda_id = venda_id  # doc existente: garantir venda_id ao vincular
                    if not documento.empresa_id:
                        documento.empresa_id = venda_match.empresa_id
                    
                    # Log de identidade detalhado
                    doc_status = f"ID={documento.id}, tipo={tipo}, caminho={path_rel}"
                    _log_detalhado(f"VINCULANDO: NF {nf_doc} -> Venda ID {venda_id}. Status Documento: {doc_status}")
                    _log_detalhado(f"DEBUG: Iniciando vínculo automático: NF {nf_doc} → Venda {venda_id} (Cliente: {cliente_nome})")
                    
                    vendas_pedido = _vendas_do_pedido(venda_match)
                    _log_detalhado(f"DEBUG: Encontradas {len(vendas_pedido)} venda(s) no pedido")

                    if (documento.tipo or '').upper() != tipo and tipo in ('BOLETO', 'NOTA_FISCAL'):
                        documento.tipo = tipo
                    app.logger.info(
                        "[classificacao-pdf] Arquivo '%s' classificado como %s antes do vínculo na venda. Motivo: %s",
                        arquivo,
                        tipo,
                        motivo_classificacao,
                    )
                    _log_detalhado(
                        f"[classificacao-pdf] '{arquivo}' → {tipo} antes do vínculo. Motivo: {motivo_classificacao}"
                    )
                    
                    # Só a coluna do tipo confirmado. Boleto nunca grava caminho_nf.
                    dv = dados_extraidos.get('data_vencimento') if tipo == 'BOLETO' else None
                    # Preferir caminho relativo; fallback para URL Cloudinary se o path local estiver vazio.
                    path_rel = (caminho_relativo or '').strip() or (getattr(documento, 'url_arquivo', None) or '').strip() or (getattr(documento, 'caminho_arquivo', None) or '').strip()
                    for vv in vendas_pedido:
                        if tipo == 'BOLETO':
                            caminho_antigo = (vv.caminho_boleto or '').strip()
                            _gravar_caminhos_documento(
                                [vv], 'BOLETO', path_rel,
                                data_vencimento=dv, ler_vencimento=dv is None,
                            )
                            _log_detalhado(f"DEBUG: Vinculando boleto à venda {vv.id} (caminho_boleto={path_rel})")
                            if caminho_antigo and caminho_antigo != path_rel:
                                _log_detalhado(f"DEBUG: Sobrescrevendo boleto antigo: {caminho_antigo} → {path_rel}")
                        elif tipo == 'NOTA_FISCAL':
                            caminho_antigo = (vv.caminho_nf or '').strip()
                            _gravar_caminhos_documento([vv], 'NOTA_FISCAL', path_rel)
                            _log_detalhado(f"DEBUG: Vinculando NF à venda {vv.id}")
                            if caminho_antigo and caminho_antigo != path_rel:
                                _log_detalhado(f"DEBUG: Sobrescrevendo NF antiga: {caminho_antigo} → {path_rel}")
                        else:
                            _log_detalhado(
                                f"DEBUG: tipo '{tipo}' sem coluna de vínculo; '{arquivo}' não foi gravado na venda {vv.id}"
                            )

                    # TRANSFERÊNCIA: filiais extras já filtradas (mesma NF, faturadora e raiz de CNPJ, até 3).
                    for _venda_extra in _vendas_extras:
                        if tipo in ('BOLETO', 'NOTA_FISCAL'):
                            _gravar_caminhos_documento(
                                _vendas_do_pedido(_venda_extra),
                                tipo,
                                path_rel,
                                data_vencimento=dv if tipo == 'BOLETO' else None,
                                ler_vencimento=tipo == 'BOLETO' and dv is None,
                            )
                        _log_detalhado(
                            f"DEBUG: 🔀 TRANSFERÊNCIA — documento aplicado à filial extra "
                            f"ID={_venda_extra.id} ({(_venda_extra.cliente.nome_cliente if _venda_extra.cliente else '?')}) "
                            f"via coluna {'caminho_boleto' if tipo == 'BOLETO' else 'caminho_nf'}={path_rel}"
                        )

                    # Propaga o outro documento (NF ou boleto) já salvo na irmã,
                    # reutilizando a mesma URL. Não duplica arquivo.
                    try:
                        from services.transferencia_documentos import herdar_documentos_transferencia
                        _alvos_heranca = list(vendas_pedido)
                        for _extra_heranca in _vendas_extras:
                            _alvos_heranca.extend(_vendas_do_pedido(_extra_heranca) or [])
                        herdar_documentos_transferencia(_alvos_heranca)
                    except Exception:
                        app.logger.exception(
                            '[transferencia] Falha ao compartilhar referência de NF/boleto no vínculo automático'
                        )
                    
                    # Sincroniza outros Documentos órfãos (mesma NF/tipo/path)
                    # para não sobrarem na fila de Recém-Chegados.
                    _sincronizar_documentos_pendentes_apos_vinculo(
                        venda_match,
                        tipo,
                        path=path_rel,
                        numero_nf=nf_doc if nf_doc != 'N/A' else (venda_match.nf or documento.numero_nf),
                    )

                    # COMMIT IMEDIATO após vínculo (FORÇAR VÍNCULO ÚNICO)
                    _log_detalhado(f"\n--- Tentativa de Vínculo: Venda ID {venda_id} com Documento ID {documento.id} ---")
                    try:
                        _log_detalhado(f"DEBUG: Tentando gravar vínculo Venda ID {venda_id} com Documento ID {documento.id}")
                        _log_detalhado("DEBUG: Estado antes do commit:")
                        _log_detalhado(f"  - Documento.venda_id = {documento.venda_id}")
                        _log_detalhado(f"  - Venda.caminho_boleto = {venda_match.caminho_boleto if tipo == 'BOLETO' else 'N/A'}")
                        _log_detalhado(f"  - Venda.caminho_nf = {venda_match.caminho_nf if tipo == 'NOTA_FISCAL' else 'N/A'}")
                        db.session.commit()
                        _registrar_log_auto_vinculo(documento, venda_match)
                        _log_detalhado(f"DEBUG: ✅ COMMIT EXECUTADO COM SUCESSO: NF {nf_doc} vinculada à Venda {venda_id} (Cliente: {cliente_nome})")
                        if documento.url_arquivo and os.path.exists(caminho_completo):
                            try:
                                os.remove(caminho_completo)
                            except Exception as rm_err:
                                app.logger.warning(f"Aviso: não foi possível remover arquivo temporário {caminho_completo}: {rm_err}")
                        resultado['processados'] += 1
                        resultado['vinculos_novos'] += 1
                        rotulo = "Nota Fiscal" if tipo == 'NOTA_FISCAL' else "Boleto"
                        resultado['mensagens'].append(f"✅ Sucesso: {rotulo} {nf_doc} vinculada(o) automaticamente ao cliente {cliente_nome}.")
                    except Exception as commit_error:
                        db.session.rollback()
                        # LOG DETALHADO: Erro exato do banco de dados
                        erro_completo = traceback.format_exc()
                        _log_detalhado(f"\n{'='*80}")
                        _log_detalhado("❌ ERRO DE COMMIT DETECTADO (Vínculo Único)")
                        _log_detalhado(f"{'='*80}")
                        _log_detalhado(f"Tipo de Erro: {type(commit_error).__name__}")
                        _log_detalhado(f"Mensagem: {str(commit_error)}")
                        _log_detalhado("\nTraceback Completo:")
                        _log_detalhado(erro_completo)
                        _log_detalhado(f"{'='*80}\n")
                        
                        # Verificar se é erro de chave estrangeira
                        if 'foreign key' in str(commit_error).lower() or 'FOREIGN KEY' in str(commit_error):
                            _log_detalhado("⚠️ ERRO DE CHAVE ESTRANGEIRA DETECTADO:")
                            _log_detalhado(f"   Isso pode indicar que a Venda ID {venda_id} não existe mais no banco.")
                        elif 'integrity' in str(commit_error).lower() or 'INTEGRITY' in str(commit_error):
                            _log_detalhado("⚠️ ERRO DE INTEGRIDADE DETECTADO:")
                            _log_detalhado("   Isso pode indicar violação de constraint única ou chave estrangeira.")
                        elif 'operational' in str(commit_error).lower() or 'OPERATIONAL' in str(commit_error):
                            _log_detalhado("⚠️ ERRO OPERACIONAL DETECTADO:")
                            _log_detalhado("   Isso pode indicar problema de conexão ou estrutura do banco.")
                        
                        mensagem_erro = f"Falha técnica ao vincular NF {nf_doc}: {str(commit_error)}"
                        _log_detalhado(f"DEBUG: ❌ ERRO DE COMMIT: {mensagem_erro}")
                        resultado['erros'] += 1
                        resultado['mensagens'].append(f"❌ {mensagem_erro}")
                else:
                    # Sem vínculo automático (múltiplas vendas ou não encontrada)
                    app.logger.debug(f"DEBUG: Sem vínculo automático: venda_id={venda_id}, venda_match={venda_match is not None}")
                    db.session.commit()
                    if documento.url_arquivo and os.path.exists(caminho_completo):
                        try:
                            os.remove(caminho_completo)
                        except Exception as rm_err:
                            app.logger.warning(f"Aviso: não foi possível remover arquivo temporário {caminho_completo}: {rm_err}")
                    resultado['processados'] += 1
                    resultado['mensagens'].append(f"Processado: {arquivo}")
            except Exception as e:
                db.session.rollback()
                nf_doc = dados_extraidos.get('numero_nf') if dados_extraidos else 'N/A'
                mensagem_erro = f"Falha técnica ao vincular NF {nf_doc}: {str(e)}"
                app.logger.error(f"DEBUG: ❌ ERRO ao processar {arquivo}: {mensagem_erro}")
                app.logger.debug(f"DEBUG: Traceback: {traceback.format_exc()}")
                resultado['erros'] += 1
                resultado['mensagens'].append(f"❌ {mensagem_erro}")
    
    _log_detalhado(f"DEBUG: Processamento finalizado: {resultado['processados']} processados, {resultado['vinculos_novos']} vinculados, {resultado['erros']} erros")
    
    # ── PASSAGEM 2: documentos no BD sem arquivo local (URL-only / Cloudinary) ──
    # _processar_documentos_pendentes itera apenas sobre arquivos físicos em disco.
    # Documentos criados via bot com URL do Cloudinary (sem cópia local) nunca são
    # alcançados pelo loop acima. Esta segunda passagem resolve o vínculo pendente
    # usando apenas os metadados já extraídos (numero_nf, cnpj, etc.) no banco.
    try:
        # Auditoria P0 (A2): escopa Documentos e Vendas pelo tenant atual quando
        # houver request autenticada para evitar cross-match entre empresas.
        # Em jobs/scripts sem request context (ex.: cron), a varredura segue
        # global por compatibilidade — mas o seed de empresa_id em Documento
        # garante que matches dentro do mesmo número_nf/empresa permaneçam corretos.
        eid_atual = None
        try:
            if getattr(current_user, 'is_authenticated', False):
                eid_atual = getattr(current_user, 'empresa_id', None)
        except Exception:
            eid_atual = None

        docs_query = Documento.query.filter(
            Documento.venda_id.is_(None),
            Documento.numero_nf.isnot(None),
            Documento.numero_nf != '',
        )
        if eid_atual is not None:
            docs_query = docs_query.filter(
                or_(Documento.empresa_id == eid_atual, Documento.empresa_id.is_(None))
            )
        docs_sem_arquivo = docs_query.all()

        vendas_query = Venda.query.filter(
            Venda.nf.isnot(None), Venda.nf != ''
        )
        if eid_atual is not None:
            vendas_query = vendas_query.filter(Venda.empresa_id == eid_atual)
        vendas_com_nf_cache = vendas_query.options(joinedload(Venda.cliente)).limit(5000).all()

        for doc_pendente in docs_sem_arquivo:
            # Pular se existe localmente (já foi processado no loop acima)
            if doc_pendente.caminho_arquivo:
                pasta_tipo = 'boletos' if (doc_pendente.tipo or '').upper() == 'BOLETO' else 'notas_fiscais'
                caminho_abs = os.path.join(
                    os.path.dirname(os.path.abspath(__file__)),
                    'documentos_entrada', pasta_tipo,
                    os.path.basename(doc_pendente.caminho_arquivo or '')
                )
                if os.path.isfile(caminho_abs):
                    continue  # Arquivo local existe; loop principal já tratou

            nf_doc_raw = (doc_pendente.nf_extraida or doc_pendente.numero_nf or '').strip()
            nf_doc_norm = _normalizar_nf(nf_doc_raw)
            if not nf_doc_norm or nf_doc_norm in ('S/N', '0', ''):
                continue

            eid_doc = _empresa_escopo_vinculo(doc_pendente, user_id_forcado)
            if eid_doc is None:
                app.logger.warning(
                    f"[vinculo-nf] [P2] doc_id={doc_pendente.id}: empresa indefinida — vínculo ignorado."
                )
                continue
            vendas_validas_p2 = [
                v for v in _vendas_da_empresa(vendas_com_nf_cache, eid_doc)
                if _nf_match(nf_doc_norm, _normalizar_nf(str(v.nf)))
            ]
            _fat_p2 = _faturadora_para_vinculo(documento=doc_pendente)
            vendas_validas_p2, _amb_p2, _msg_p2 = resolver_candidatas_por_faturadora(
                vendas_validas_p2, _fat_p2,
            )
            if _amb_p2 or (_msg_p2 and not vendas_validas_p2):
                app.logger.warning(
                    "[vinculo-faturadora][P2] doc_id=%s: %s",
                    doc_pendente.id, _msg_p2,
                )
                _log_detalhado(f"[P2] {_msg_p2} (doc {doc_pendente.id})")
                continue
            vendas_validas_p2, _amb_cnpj_p2, _msg_cnpj_p2 = resolver_candidatas_por_cnpj_documento(
                vendas_validas_p2, getattr(doc_pendente, 'cnpj', None),
            )
            if _msg_cnpj_p2 and not vendas_validas_p2:
                app.logger.warning(
                    "[vinculo-cnpj][P2] doc_id=%s: %s",
                    doc_pendente.id, _msg_cnpj_p2,
                )
                _log_detalhado(f"[P2] {_msg_cnpj_p2} (doc {doc_pendente.id})")
                continue
            vendas_validas_p2 = _deduplicar_vendas_por_pedido(vendas_validas_p2)
            if len(vendas_validas_p2) != 1:
                continue  # Ambiguidade ou não encontrado → triagem manual

            venda_p2 = vendas_validas_p2[0]
            _ok_cnpj_p2, _msg_ok_p2 = cnpj_documento_compativel_com_venda(
                getattr(doc_pendente, 'cnpj', None), venda_p2,
            )
            if not _ok_cnpj_p2:
                app.logger.warning(
                    "[vinculo-cnpj][P2] doc_id=%s venda=%s: %s",
                    doc_pendente.id, venda_p2.id, _msg_ok_p2,
                )
                continue
            try:
                doc_pendente.venda_id = venda_p2.id
                if not doc_pendente.empresa_id:
                    doc_pendente.empresa_id = venda_p2.empresa_id
                path_rel = (
                    (doc_pendente.caminho_arquivo or '').strip()
                    or (doc_pendente.url_arquivo or '').strip()
                )
                tipo_p2, motivo_p2 = _resolver_tipo_vinculo(
                    caminho=path_rel,
                    tipo_declarado=doc_pendente.tipo,
                    nome_arquivo=os.path.basename(doc_pendente.caminho_arquivo or path_rel or ''),
                    origem='vinculo_p2',
                )
                if tipo_p2 in ('BOLETO', 'NOTA_FISCAL') and (doc_pendente.tipo or '').upper() != tipo_p2:
                    doc_pendente.tipo = tipo_p2
                if path_rel and tipo_p2 in ('BOLETO', 'NOTA_FISCAL'):
                    _gravar_caminhos_documento(
                        _vendas_do_pedido(venda_p2),
                        tipo_p2,
                        path_rel,
                        data_vencimento=doc_pendente.data_vencimento if tipo_p2 == 'BOLETO' else None,
                        ler_vencimento=tipo_p2 == 'BOLETO',
                    )
                elif path_rel:
                    app.logger.info(
                        "[classificacao-pdf] Doc %s sem tipo conclusivo antes do vínculo P2. Motivo: %s",
                        doc_pendente.id,
                        motivo_p2,
                    )
                _sincronizar_documentos_pendentes_apos_vinculo(
                    venda_p2,
                    doc_pendente.tipo,
                    path=path_rel or None,
                    numero_nf=nf_doc_raw or venda_p2.nf,
                )
                db.session.commit()
                _registrar_log_auto_vinculo(doc_pendente, venda_p2)
                resultado['vinculos_novos'] += 1
                resultado['mensagens'].append(
                    f"✅ [P2] Doc ID {doc_pendente.id} (NF {nf_doc_raw}) vinculado à venda {venda_p2.id}."
                )
                _log_detalhado(
                    f"[P2-url-only] Doc ID {doc_pendente.id} (NF {nf_doc_raw}) "
                    f"→ Venda {venda_p2.id} (Cliente: {venda_p2.cliente.nome_cliente})."
                )
            except Exception as e_p2:
                db.session.rollback()
                _log_detalhado(f"[P2-url-only] ERRO ao vincular doc ID {doc_pendente.id}: {e_p2}")
    except Exception as e_p2_outer:
        db.session.rollback()
        _log_detalhado(f"[P2-url-only] ERRO na passagem 2: {e_p2_outer}")
    # ─────────────────────────────────────────────────────────────────────────

    # Se estiver capturando logs em memória, adicionar ao resultado
    if capturar_logs_memoria:
        resultado['logs'] = logs_memoria

    # Invalida cache do dashboard quando houver mutação de documentos/vínculos.
    if resultado.get('processados', 0) > 0 or resultado.get('vinculos_novos', 0) > 0:
        limpar_cache_dashboard()
    
    return resultado


def _reprocessar_boletos_atualizar_extracao():
    """Re-lê PDFs em documentos_entrada/boletos e atualiza numero_nf, cnpj, razao_social, data_vencimento nos Documentos."""
    base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'documentos_entrada')
    pasta = os.path.join(base_dir, 'boletos')
    ok, erros = 0, 0
    if not os.path.exists(pasta):
        return {'atualizados': 0, 'erros': 0}
    for nome in os.listdir(pasta):
        if not nome.lower().endswith('.pdf'):
            continue
        path_full = os.path.join(pasta, nome)
        if not os.path.isfile(path_full):
            continue
        path_rel = os.path.join('documentos_entrada', 'boletos', nome).replace(os.sep, '/')
        doc = Documento.query.filter_by(caminho_arquivo=path_rel).first()
        if not doc:
            continue
        dados = _processar_pdf(path_full, 'BOLETO')
        if dados is None:
            erros += 1
            continue
        try:
            # PDF rasterizado: não apagar NF/valor/vencimento já gravados (bot).
            dados = _preservar_metadados_documento_existente(doc, dados)
            nf_val = dados.get('numero_nf')
            if nf_val and not _nf_parece_ano_calendario(nf_val):
                doc.numero_nf = nf_val
                doc.nf_extraida = nf_val
            if dados.get('cnpj'):
                doc.cnpj = dados.get('cnpj')
            if dados.get('razao_social'):
                doc.razao_social = dados.get('razao_social')
            if dados.get('data_vencimento'):
                doc.data_vencimento = dados.get('data_vencimento')
            if dados.get('valor_boleto') is not None:
                doc.valor = dados.get('valor_boleto')
            db.session.commit()
            ok += 1
        except Exception:
            db.session.rollback()
            erros += 1
    return {'atualizados': ok, 'erros': erros}


def _reprocessar_vencimentos_vendas():
    """Percorre vendas com boleto vinculado e extrai data_vencimento do PDF para atualizar a venda.
    Retorna dict com estatísticas: {'total': int, 'atualizados': int, 'sem_data': int, 'erros': int, 'detalhes': list}"""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    resultado = {'total': 0, 'atualizados': 0, 'sem_data': 0, 'erros': 0, 'detalhes': []}
    
    # Buscar vendas com boleto vinculado
    vendas = Venda.query.filter(Venda.caminho_boleto.isnot(None)).all()
    resultado['total'] = len(vendas)
    
    # Diretório raiz permitido para boletos (containment check).
    base_permitida = os.path.normpath(base_dir)

    for venda in vendas:
        caminho = (venda.caminho_boleto or '').strip()
        if not caminho:
            continue

        # Resolve o caminho absoluto e confirma que permanece dentro de base_dir
        # (mitiga path traversal caso um valor corrompido no banco contenha "../").
        candidato = os.path.normpath(
            caminho if os.path.isabs(caminho) else os.path.join(base_dir, caminho)
        )
        if not (candidato == base_permitida or candidato.startswith(base_permitida + os.sep)):
            app.logger.warning(
                '_reprocessar_vencimentos_vendas: caminho fora da base permitida '
                '(venda_id=%s caminho=%r) — ignorado.',
                venda.id, caminho,
            )
            resultado['erros'] += 1
            resultado['detalhes'].append(f"Venda {venda.id}: Caminho inválido bloqueado por segurança")
            continue

        path_full = candidato
        if not os.path.isfile(path_full):
            resultado['erros'] += 1
            resultado['detalhes'].append(f"Venda {venda.id}: Arquivo não encontrado: {caminho}")
            continue
        
        try:
            dados = _processar_pdf(path_full, 'BOLETO')
            if dados is None:
                resultado['erros'] += 1
                resultado['detalhes'].append(f"Venda {venda.id}: Erro ao processar PDF")
                continue
            
            dv = dados.get('data_vencimento')
            if dv:
                venda.aplicar_vencimento_e_prazo(dv)
                db.session.commit()
                resultado['atualizados'] += 1
                resultado['detalhes'].append(f"Venda {venda.id}: Vencimento atualizado para {dv.strftime('%d/%m/%Y')}")
            else:
                resultado['sem_data'] += 1
                resultado['detalhes'].append(f"Venda {venda.id}: Nenhuma data de vencimento encontrada no PDF")
        except Exception as e:
            db.session.rollback()
            resultado['erros'] += 1
            resultado['detalhes'].append(f"Venda {venda.id}: Exceção: {str(e)}")
    
    # Também atualizar vendas que têm documento vinculado mas não têm data_vencimento ainda
    vendas_sem_dv = Venda.query.filter(
        Venda.data_vencimento.is_(None),
        Venda.caminho_boleto.isnot(None)
    ).all()
    
    for venda in vendas_sem_dv:
        # Tentar obter do Documento se existir
        doc = Documento.query.filter_by(caminho_arquivo=venda.caminho_boleto).first()
        if doc and doc.data_vencimento:
            venda.aplicar_vencimento_e_prazo(doc.data_vencimento)
            try:
                db.session.commit()
                resultado['atualizados'] += 1
                resultado['detalhes'].append(f"Venda {venda.id}: Vencimento copiado do Documento: {doc.data_vencimento.strftime('%d/%m/%Y')}")
            except Exception:
                db.session.rollback()
    
    return resultado


def _deduplicar_vendas_por_id(vendas):
    """Remove duplicidades de objetos Venda mantendo IDs únicos.

    Em alguns cenários com joins, a mesma venda pode aparecer repetida na lista.
    """
    unicas = {}
    for venda in vendas or []:
        venda_id = getattr(venda, 'id', None)
        if venda_id is None:
            continue
        unicas[int(venda_id)] = venda
    return list(unicas.values())


def _deduplicar_vendas_por_pedido(vendas):
    """Deduplica vendas por pedido lógico (cliente + NF + faturadora).

    Isso evita falsa ambiguidade quando um mesmo pedido possui múltiplos itens
    e cada item vira uma linha na tabela de vendas. A faturadora entra na
    chave para PATY e DESTAK com a mesma NF não colapsarem num pedido só.
    """
    unicas = {}
    for venda in _deduplicar_vendas_por_id(vendas):
        chave_nf = _normalizar_nf(str(getattr(venda, 'nf', '') or '').strip())
        chave = (
            getattr(venda, 'cliente_id', None),
            chave_nf,
            normalizar_empresa_faturadora(getattr(venda, 'empresa_faturadora', None)),
        )
        unicas[chave] = venda
    return list(unicas.values())


def _diagnosticar_vinculo_falhou(doc, vendas_com_nf_cache=None):
    """Diagnostica por que um documento não foi vinculado automaticamente.

    Compara NF normalizada e, quando dá para identificar o emitente, a
    empresa faturadora. NF repetida em faturadoras diferentes sem emitente
    seguro cai no cenário B (fila manual, sem auto-link).
    Retorna dict com: cenario ('A', 'B', 'C' ou None), mensagem, cliente_id, cliente_nome, nf_tentada."""
    if not doc or doc.venda_id is not None:
        return None
    doc_nf = doc.numero_nf
    if not doc_nf:
        return {
            'cenario': 'C',
            'mensagem': "NF não encontrada no documento. Verifique se o PDF contém o número da nota fiscal.",
            'nf_tentada': '',
            'nf_lida': ''
        }
    nf_str = str(doc_nf).strip()
    nf_limpa = _normalizar_nf(nf_str)
    nfs_invalidas = ('S/N', '0', 'Falta_nota', '')
    if nf_limpa in nfs_invalidas:
        return {
            'cenario': None,
            'mensagem': f"NF '{nf_str}' é inválida para vínculo automático ({', '.join(nfs_invalidas[:3])}).",
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf
        }
    # Buscar vendas com NF preenchida (evita carregar tabela inteira)
    vendas_validas = []
    eid_doc = _empresa_escopo_vinculo(doc)
    vendas_com_nf = vendas_com_nf_cache
    if vendas_com_nf is None:
        vendas_com_nf = Venda.query.filter(
            Venda.nf.isnot(None), Venda.nf != '', Venda.empresa_id == eid_doc,
        ).options(joinedload(Venda.cliente)).limit(5000).all() if eid_doc is not None else []
    for v in _vendas_da_empresa(vendas_com_nf, eid_doc):
        nf_venda_norm = _normalizar_nf(str(v.nf))
        if _nf_match(nf_limpa, nf_venda_norm):
            vendas_validas.append(v)
    _fat_diag = _faturadora_para_vinculo(documento=doc)
    vendas_validas, _amb_diag, _msg_diag = resolver_candidatas_por_faturadora(
        vendas_validas, _fat_diag,
    )
    if _amb_diag or (_msg_diag and not vendas_validas):
        return {
            'cenario': 'B',
            'mensagem': _msg_diag,
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf,
        }
    vendas_validas, _amb_cnpj_diag, _msg_cnpj_diag = resolver_candidatas_por_cnpj_documento(
        vendas_validas, getattr(doc, 'cnpj', None),
    )
    if _msg_cnpj_diag and not vendas_validas:
        return {
            'cenario': 'B',
            'mensagem': _msg_cnpj_diag,
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf,
        }
    vendas_validas = _deduplicar_vendas_por_pedido(vendas_validas)

    if len(vendas_validas) == 0:
        return {
            'cenario': 'C',
            'mensagem': f"NF {doc_nf} não localizada em nenhuma venda. Verifique se você já importou a planilha de vendas deste período.",
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf
        }
    elif len(vendas_validas) == 1:
        v = vendas_validas[0]
        _ok_cnpj_diag, _msg_ok_diag = cnpj_documento_compativel_com_venda(
            getattr(doc, 'cnpj', None), v,
        )
        if not _ok_cnpj_diag:
            return {
                'cenario': 'B',
                'mensagem': (
                    f"NF {doc_nf} encontrada na venda {v.id}, mas {_msg_ok_diag} "
                    f"Selecione manualmente o pedido correto em Documentos Recém-Chegados."
                ),
                'nf_tentada': nf_limpa,
                'nf_lida': doc_nf,
            }
        # Não bloquear pela existência de NF/boletos na venda.
        # Regra: o bloqueio só deve ocorrer se ESTE documento já estiver vinculado (doc.venda_id != None),
        # o que já é tratado no início desta função.
        tipo_doc_lido = 'boleto' if (doc.tipo or '').upper() == 'BOLETO' else 'nota fiscal'
        return {
            'cenario': 'A',
            'mensagem': f"NF {doc_nf} encontrada no sistema (Cliente: {v.cliente.nome_cliente}). O {tipo_doc_lido} pode ser vinculado normalmente a esta venda.",
            'cliente_id': v.cliente.id,
            'cliente_nome': v.cliente.nome_cliente,
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf,
            'venda_id': v.id,
            'nf_venda': v.nf or ''
        }
    else:
        # Múltiplas vendas com mesma NF: requer intervenção manual
        clientes = [v.cliente.nome_cliente for v in vendas_validas[:3]]
        return {
            'cenario': 'B',
            'mensagem': f"NF {doc_nf} encontrada em {len(vendas_validas)} venda(s) para cliente(s) diferentes ({', '.join(clientes)}{'...' if len(vendas_validas) > 3 else ''}). Selecione manualmente qual venda vincular.",
            'nf_tentada': nf_limpa,
            'nf_lida': doc_nf,
            'vendas_multiplas': [{'id': v.id, 'cliente': v.cliente.nome_cliente} for v in vendas_validas]
        }


def _normalizar_path_arquivo(p):
    """Normaliza path/URL para comparação (trim + remove query/fragment de URL)."""
    p = (p or '').strip()
    if not p:
        return ''
    if '://' in p:
        p = p.split('#', 1)[0].split('?', 1)[0].rstrip('/')
    return p


def _paths_do_documento(doc):
    """Retorna set com ``url_arquivo`` e ``caminho_arquivo`` normalizados do doc."""
    paths = set()
    for attr in ('url_arquivo', 'caminho_arquivo'):
        raw = (getattr(doc, attr, None) or '').strip()
        if not raw:
            continue
        paths.add(raw)
        norm = _normalizar_path_arquivo(raw)
        if norm:
            paths.add(norm)
    return paths


def _caminho_venda_casa_com_paths(caminho_venda, paths):
    """True se o caminho da venda casa com algum path do documento."""
    if not caminho_venda or not paths:
        return False
    raw = (caminho_venda or '').strip()
    norm = _normalizar_path_arquivo(raw)
    return bool(raw in paths or (norm and norm in paths))


def _nf_do_documento(doc):
    """NF utilizável do documento. Prefere ``numero_nf`` (UI/edição) a ``nf_extraida``.

    Evita que cache OCR inválido (ex.: ``000`` → ``0``) esconda a NF real
    exibida na fila e impeça a reconciliação com a venda.
    """
    for attr in ('numero_nf', 'nf_extraida'):
        raw = (getattr(doc, attr, None) or '').strip()
        if not raw:
            continue
        nf = _normalizar_nf(raw)
        if nf and nf not in ('S/N', '0'):
            return nf
    return ''


def _tipos_documento_equivalentes(tipo):
    """Normaliza tipo para lista de valores aceitos no banco (NF vs NOTA_FISCAL)."""
    t = (tipo or '').strip().upper()
    if t == 'BOLETO':
        return ['BOLETO']
    return ['NOTA_FISCAL', 'NF']


def _campo_caminho_venda_para_tipo(tipo):
    """Nome do campo em ``Venda`` correspondente ao tipo do documento."""
    t = (tipo or '').strip().upper()
    return 'caminho_boleto' if t == 'BOLETO' else 'caminho_nf'


def _escopo_empresa_query_venda(q, eid):
    """Aplica filtro de empresa permitindo legado sem ``empresa_id``."""
    if eid is None:
        return q
    return q.filter(or_(Venda.empresa_id == eid, Venda.empresa_id.is_(None)))


def _venda_nf_vazia_para_propagacao(venda) -> bool:
    """True se a venda não tem NF utilizável (vazio, ``S/N`` ou ``-``).

    Depois da normalização, ``S/N`` e ``-`` viram string vazia. Uma venda
    nessas condições não pode puxar outros documentos em lote.
    """
    if venda is None:
        return True
    bruto = (getattr(venda, 'nf', None) or '').strip()
    if bruto.upper() in ('', 'S/N', 'SN', '-', 'N/A', 'NA'):
        return True
    norm = _normalizar_nf(bruto)
    return norm in ('', '0', 'S/N')


def _venda_bloqueada_para_propagacao(venda, documento) -> bool:
    """Impede propagação para venda sem NF ou com raiz de CNPJ divergente.

    Só bloqueia o CNPJ quando documento e cliente têm raiz válida e diferente.
    Sem CNPJ em um dos lados, a NF da venda continua sendo o critério.
    """
    if _venda_nf_vazia_para_propagacao(venda):
        return True
    ok_cnpj, _msg = cnpj_documento_compativel_com_venda(
        getattr(documento, 'cnpj', None), venda,
    )
    return not ok_cnpj


def _buscar_venda_que_ja_usa_documento(doc, vendas_com_nf_cache=None, empresa_id_fallback=None):
    """Localiza venda que já referencia o arquivo ou já tem o mesmo tipo vinculado à NF.

    Critérios (mesma empresa):
      1. ``Venda.caminho_nf|caminho_boleto`` igual a ``doc.url_arquivo`` ou
         ``doc.caminho_arquivo`` (com normalização de URL/trim);
      2. Mesma NF normalizada **e** o caminho correspondente já preenchido
         (documento órfão duplicado enquanto a venda já exibe ícone ativo).

    Retorna a ``Venda`` ou ``None``. Documentos cuja NF ainda não tem venda
    (ou cuja venda tem caminho vazio) retornam ``None`` e seguem na fila.
    """
    tipo = (doc.tipo or '').strip().upper()
    if tipo not in ('BOLETO', 'NOTA_FISCAL', 'NF'):
        return None
    campo = _campo_caminho_venda_para_tipo(tipo)
    paths = _paths_do_documento(doc)
    eid = getattr(doc, 'empresa_id', None) or empresa_id_fallback
    nf_doc = _nf_do_documento(doc)

    candidatas = list(vendas_com_nf_cache or [])
    if eid is not None:
        candidatas = [
            v for v in candidatas
            if getattr(v, 'empresa_id', None) in (None, eid)
        ]

    def _pode_puxar(venda_cand):
        if _venda_bloqueada_para_propagacao(venda_cand, doc):
            return False
        return True

    # 1) Match por caminho/URL nas vendas em cache.
    # Venda sem NF (S/N, '-') ou com CNPJ divergente não puxa o documento.
    if paths:
        for v in candidatas:
            if _caminho_venda_casa_com_paths(getattr(v, campo, None), paths) and _pode_puxar(v):
                return v

        # Fallback DB: exact + trim (vende com espaços / URL sem query)
        col = getattr(Venda, campo)
        lista = list(paths)
        q = Venda.query.filter(col.isnot(None), col != '')
        q = _escopo_empresa_query_venda(q, eid)
        # Preferir match SQL exato; depois varrer candidatos com caminho preenchido
        for v_path in q.filter(col.in_(lista)).limit(20).all():
            if _pode_puxar(v_path):
                return v_path
        try:
            for v_trim in q.filter(func.trim(col).in_(lista)).limit(20).all():
                if _pode_puxar(v_trim):
                    return v_trim
        except Exception:
            db.session.rollback()
        for v in q.limit(8000).all():
            if _caminho_venda_casa_com_paths(getattr(v, campo, None), paths) and _pode_puxar(v):
                return v

    # 2) Mesma NF + caminho do tipo já preenchido + mesma faturadora.
    # Sem emitente identificado, não reconcilia se a NF existir em mais
    # de uma faturadora (o PDF ficaria preso na venda errada e sairia da fila).
    if not nf_doc:
        return None
    fat_doc = identificar_faturadora_documento(
        razao_social=getattr(doc, 'razao_social', None),
        nome_arquivo=(getattr(doc, 'caminho_arquivo', None) or getattr(doc, 'url_arquivo', None)),
        cnpj=getattr(doc, 'cnpj', None),
    )

    def _aceita_faturadora(venda_cand, chaves):
        fat_v = normalizar_empresa_faturadora(getattr(venda_cand, 'empresa_faturadora', None))
        if fat_doc:
            return fat_doc == fat_v
        return len(chaves) <= 1

    def _aceita_cnpj(venda_cand):
        ok_cnpj, _ = cnpj_documento_compativel_com_venda(
            getattr(doc, 'cnpj', None), venda_cand,
        )
        return ok_cnpj

    chaves_nf = set()
    for v in candidatas:
        if _nf_match(nf_doc, _normalizar_nf(str(getattr(v, 'nf', None) or ''))):
            chaves_nf.add(normalizar_empresa_faturadora(getattr(v, 'empresa_faturadora', None)))
    for v in candidatas:
        caminho_v = (getattr(v, campo, None) or '').strip()
        if not caminho_v:
            continue
        if (
            _nf_match(nf_doc, _normalizar_nf(str(v.nf or '')))
            and _aceita_faturadora(v, chaves_nf)
            and _aceita_cnpj(v)
            and _pode_puxar(v)
        ):
            return v

    # Fallback DB: cache pode não incluir a venda (limite 5000 / ordem indefinida)
    col = getattr(Venda, campo)
    q_nf = Venda.query.filter(
        Venda.nf.isnot(None),
        Venda.nf != '',
        col.isnot(None),
        col != '',
    )
    q_nf = _escopo_empresa_query_venda(q_nf, eid)
    encontradas = []
    for v in q_nf.limit(8000).all():
        caminho_v = (getattr(v, campo, None) or '').strip()
        if not caminho_v:
            continue
        if _nf_match(nf_doc, _normalizar_nf(str(v.nf or ''))):
            chaves_nf.add(normalizar_empresa_faturadora(getattr(v, 'empresa_faturadora', None)))
            encontradas.append(v)
    for v in encontradas:
        if _aceita_faturadora(v, chaves_nf) and _aceita_cnpj(v) and _pode_puxar(v):
            return v
    return None


def _nf_tem_faturadoras_divergentes(empresa_id, nf_norm):
    """True se, no tenant, a NF normalizada aparece em mais de uma faturadora."""
    if not nf_norm:
        return False
    q = db.session.query(Venda.nf, Venda.empresa_faturadora).filter(
        Venda.nf.isnot(None),
        Venda.nf != '',
        Venda.nf != '-',
    )
    if empresa_id is not None:
        q = q.filter(Venda.empresa_id == empresa_id)
    chaves = set()
    for nf, fat in q.all():
        if not _nf_match(nf_norm, _normalizar_nf(str(nf or ''))):
            continue
        chaves.add(normalizar_empresa_faturadora(fat))
        if len(chaves) > 1:
            return True
    return False


def _sincronizar_documentos_pendentes_apos_vinculo(venda, tipo, path=None, numero_nf=None):
    """Preenche ``Documento.venda_id`` em órfãos da mesma empresa/tipo/NF/path.

    O match por caminho é o arquivo em si. O match só por NF exige a mesma
    empresa faturadora e, quando o PDF tem CNPJ de destinatário/pagador, a
    mesma raiz do CNPJ do cliente da venda. Sem emitente identificado e com
    a NF em faturadoras diferentes, o órfão permanece na fila.

    Venda com NF vazia, ``S/N`` ou ``-`` não puxa nenhum pendente. Raiz de
    CNPJ divergente bloqueia também o match pelo arquivo.

    Deve ser chamado sempre que ``venda.caminho_nf`` ou ``venda.caminho_boleto``
    for preenchido (vínculo manual, upload, clone, auto-link), **antes** do
    ``db.session.commit()``. Não altera caminhos da venda — só a FK dos docs.
    """
    if venda is None or getattr(venda, 'id', None) is None:
        return 0
    if _venda_nf_vazia_para_propagacao(venda):
        app.logger.info(
            "[vinculo-nf] Venda %s sem NF utilizável (valor %r) — "
            "nenhum documento pendente será puxado.",
            venda.id,
            getattr(venda, 'nf', None),
        )
        return 0
    tipos = _tipos_documento_equivalentes(tipo)
    eid = getattr(venda, 'empresa_id', None)
    path = _normalizar_path_arquivo(path) or (path or '').strip()
    nf_ref = _normalizar_nf(
        (numero_nf or getattr(venda, 'nf', None) or '').strip()
    )
    if nf_ref in ('S/N', '0'):
        nf_ref = ''

    q = Documento.query.filter(
        Documento.venda_id.is_(None),
        Documento.tipo.in_(tipos),
    )
    if eid is not None:
        q = q.filter(or_(Documento.empresa_id == eid, Documento.empresa_id.is_(None)))

    path_set = {path} if path else set()
    fat_venda = normalizar_empresa_faturadora(getattr(venda, 'empresa_faturadora', None))
    conflito_nf = None

    def _ha_conflito_nf():
        nonlocal conflito_nf
        if conflito_nf is None:
            conflito_nf = _nf_tem_faturadoras_divergentes(eid, nf_ref)
        return conflito_nf

    atualizados = 0
    for doc in q.all():
        match = False
        if path_set and _caminho_venda_casa_com_paths(path, _paths_do_documento(doc)):
            ok_cnpj_path, msg_cnpj_path = cnpj_documento_compativel_com_venda(
                getattr(doc, 'cnpj', None), venda,
            )
            if not ok_cnpj_path:
                app.logger.warning(
                    "[vinculo-cnpj] Doc %s não sincronizado com a venda %s pelo arquivo: %s",
                    doc.id, venda.id, msg_cnpj_path,
                )
                continue
            match = True
        elif nf_ref:
            nf_doc = _nf_do_documento(doc)
            if nf_doc and _nf_match(nf_doc, nf_ref):
                fat_doc = identificar_faturadora_documento(
                    razao_social=getattr(doc, 'razao_social', None),
                    nome_arquivo=(getattr(doc, 'caminho_arquivo', None) or getattr(doc, 'url_arquivo', None)),
                    cnpj=getattr(doc, 'cnpj', None),
                )
                if fat_doc and fat_doc != fat_venda:
                    app.logger.warning(
                        "[vinculo-faturadora] Doc %s (NF %s, faturadora %s) não sincronizado "
                        "com a venda %s (faturadora %s).",
                        doc.id, nf_ref, fat_doc, venda.id, fat_venda or 'SEM FATURADORA',
                    )
                    continue
                if not fat_doc and _ha_conflito_nf():
                    app.logger.warning(
                        "[vinculo-faturadora] Doc %s NF %s sem faturadora identificada e a nota "
                        "existe em mais de uma faturadora. Mantido na fila (venda %s).",
                        doc.id, nf_ref, venda.id,
                    )
                    continue
                ok_cnpj_sync, msg_cnpj_sync = cnpj_documento_compativel_com_venda(
                    getattr(doc, 'cnpj', None), venda,
                )
                if not ok_cnpj_sync:
                    app.logger.warning(
                        "[vinculo-cnpj] Doc %s (NF %s) não sincronizado com a venda %s: %s",
                        doc.id, nf_ref, venda.id, msg_cnpj_sync,
                    )
                    continue
                match = True
        if not match:
            continue
        doc.venda_id = venda.id
        if not doc.empresa_id and eid is not None:
            doc.empresa_id = eid
        atualizados += 1
    return atualizados


def _venda_referencia_arquivo_documento(documento, empresa_id_fallback=None):
    """Retorna uma ``Venda`` que já usa o arquivo OU já tem o tipo vinculado à NF.

    Usado na exclusão da fila: se a venda já usa o PDF (ou já tem NF/boleto
    da mesma NF), NÃO apagar Cloudinary nem limpar ``caminho_nf``/``caminho_boleto``.
    """
    if documento is None:
        return None
    eid_fb = empresa_id_fallback
    if eid_fb is None:
        try:
            eid_fb = empresa_id_atual()
        except Exception:
            eid_fb = None
    # Busca ampla: path normalizado OU mesma NF com caminho já preenchido
    return _buscar_venda_que_ja_usa_documento(
        documento, empresa_id_fallback=eid_fb or getattr(documento, 'empresa_id', None),
    )


def _listar_documentos_recem_chegados():
    """Lista documentos órfãos e pendentes para a fila do Dashboard.

    Regra de negócio da fila "Documentos Recém-Chegados":
    - exibir apenas documentos sem vínculo com venda (``venda_id IS NULL``)
    - **e** que ainda não estejam efetivamente vinculados (venda com mesmo
      NF/arquivo e ``caminho_nf``/``caminho_boleto`` preenchido)

    AUTO-LINK:
    Quando ``_diagnosticar_vinculo_falhou`` retorna cenário 'A' (exatamente uma
    venda correspondente à NF), o vínculo é gravado imediatamente — o documento
    nunca fica preso na fila exibindo a mensagem azul "NF encontrada" sem ser
    resolvido automaticamente.  Isso cobre documentos sem arquivo local (uploads
    via bot/Cloudinary) que o ``_processar_documentos_pendentes`` nunca alcança.
    """
    resultado_processamento = {"sucesso": 0, "falha": 0, "erros": [], "vinculos_novos": 0, "processados": 0}
    # Auditoria P0 (A2): a fila do dashboard é tenant-aware. Apenas documentos
    # do próprio tenant (ou órfãos legados sem empresa_id) entram na fila.
    eid_atual = empresa_id_atual()
    query = Documento.query.filter(Documento.venda_id.is_(None))
    if eid_atual is not None:
        query = query.filter(
            or_(Documento.empresa_id == eid_atual, Documento.empresa_id.is_(None))
        )
    # Para o Dashboard, documentos órfãos devem ser visíveis independentemente de ownership.
    # Mantemos o parâmetro user_id por compatibilidade, mas sem restringir esta listagem.
    # Limite defensivo para evitar timeout de worker em bases grandes.
    docs = query.order_by(Documento.id.desc()).limit(300).all()
    # Cache da consulta de vendas por NF nesta mesma request (evita N x 5000 scans).
    vendas_query = Venda.query.filter(Venda.nf.isnot(None), Venda.nf != '')
    if eid_atual is not None:
        vendas_query = vendas_query.filter(Venda.empresa_id == eid_atual)
    vendas_com_nf_cache = vendas_query.options(joinedload(Venda.cliente)).limit(5000).all()
    documentos = []
    reconciliados_pendentes = []
    for doc in docs:
        # ── RECONCILIAÇÃO: doc órfão já efetivamente vinculado na venda ───────
        # Cobre o caso em que caminho_nf/caminho_boleto foi preenchido sem
        # atualizar Documento.venda_id (upload manual, clone, etc.) — o ícone
        # na listagem fica ativo, mas o PDF sobra na fila de Recém-Chegados.
        venda_ja = _buscar_venda_que_ja_usa_documento(
            doc, vendas_com_nf_cache=vendas_com_nf_cache, empresa_id_fallback=eid_atual,
        )
        if venda_ja is not None:
            doc.venda_id = venda_ja.id
            if not doc.empresa_id and venda_ja.empresa_id:
                doc.empresa_id = venda_ja.empresa_id
            reconciliados_pendentes.append((doc.id, venda_ja.id, doc.numero_nf))
            resultado_processamento['vinculos_novos'] += 1
            # Não exibe na fila mesmo se o commit em lote falhar depois.
            continue
        # ─────────────────────────────────────────────────────────────────────

        diag = _diagnosticar_vinculo_falhou(doc, vendas_com_nf_cache=vendas_com_nf_cache)

        # ── AUTO-LINK: cenário A = 1 venda única encontrada ───────────────────
        # O diagnóstico já fez a busca e conhece o venda_id correto. Em vez de
        # apenas exibir a mensagem azul esperando clique manual, efetuar o
        # commit aqui mesmo garante que o documento saia da fila imediatamente.
        if diag and diag.get('cenario') == 'A':
            venda_id_diag = diag.get('venda_id')
            if venda_id_diag:
                try:
                    doc.venda_id = venda_id_diag
                    venda_alvo = db.session.get(Venda, venda_id_diag)
                    if venda_alvo and not doc.empresa_id:
                        doc.empresa_id = venda_alvo.empresa_id
                    path_rel = None
                    if venda_alvo:
                        path_rel = (
                            (doc.url_arquivo or '').strip()
                            or (doc.caminho_arquivo or '').strip()
                        )
                        tipo_auto, _motivo_auto = _resolver_tipo_vinculo(
                            caminho=path_rel,
                            tipo_declarado=doc.tipo,
                            nome_arquivo=os.path.basename(doc.caminho_arquivo or path_rel or ''),
                            origem='auto_link_dashboard',
                        )
                        if tipo_auto not in ('BOLETO', 'NOTA_FISCAL'):
                            tipo_auto = 'BOLETO' if (doc.tipo or '').upper() == 'BOLETO' else 'NOTA_FISCAL'
                        if (doc.tipo or '').upper() != tipo_auto:
                            doc.tipo = tipo_auto
                        if path_rel:
                            # Não sobrescreve arquivo já vinculado (protege ícone ativo).
                            _gravar_caminhos_documento(
                                _vendas_do_pedido(venda_alvo),
                                tipo_auto,
                                path_rel,
                                data_vencimento=doc.data_vencimento if tipo_auto == 'BOLETO' else None,
                                somente_se_vazio=True,
                                ler_vencimento=tipo_auto == 'BOLETO',
                            )
                            try:
                                from services.transferencia_documentos import herdar_documentos_transferencia
                                herdar_documentos_transferencia(_vendas_do_pedido(venda_alvo))
                            except Exception:
                                app.logger.exception(
                                    '[transferencia] Falha ao compartilhar referência no auto-link do dashboard'
                                )
                        _sincronizar_documentos_pendentes_apos_vinculo(
                            venda_alvo,
                            doc.tipo,
                            path=path_rel,
                            numero_nf=doc.numero_nf or doc.nf_extraida or venda_alvo.nf,
                        )
                    db.session.commit()
                    resultado_processamento['vinculos_novos'] += 1
                    current_app.logger.info(
                        f"[auto-link-dashboard] Documento ID {doc.id} "
                        f"(NF {doc.numero_nf}) vinculado à venda {venda_id_diag}."
                    )
                    # Documento agora tem venda_id → NÃO entra na fila pendente.
                    continue
                except Exception as exc:
                    db.session.rollback()
                    current_app.logger.warning(
                        f"[auto-link-dashboard] Falha ao vincular doc ID {doc.id} "
                        f"→ venda {venda_id_diag}: {exc}"
                    )
                    # Em caso de falha, o documento cai na fila normalmente.
        # ─────────────────────────────────────────────────────────────────────

        nf_nao = diag is not None and diag.get('cenario') == 'C' and 'não localizada' in (diag.get('mensagem') or '')
        documentos.append({
                'doc': doc,
            'nome_arquivo': os.path.basename(doc.caminho_arquivo or ''),
            'leitura_ok': True,
            'nf_nao_encontrada': nf_nao,
            'etiqueta_pasta': doc.tipo or '',
            'diagnostico': diag
        })

    if reconciliados_pendentes:
        try:
            db.session.commit()
            for doc_id, venda_id, numero_nf in reconciliados_pendentes:
                current_app.logger.info(
                    f"[recem-chegados-reconcile] Documento ID {doc_id} "
                    f"(NF {numero_nf}) marcado venda_id={venda_id} "
                    f"(já havia caminho na venda) — removido da fila."
                )
        except Exception as exc:
            db.session.rollback()
            current_app.logger.warning(
                f"[recem-chegados-reconcile] Falha no commit em lote "
                f"({len(reconciliados_pendentes)} docs): {exc}"
            )

    return documentos, resultado_processamento


def _auto_vincular_documentos_pendentes_por_nf(user_id=None):
    """Vincula documentos já salvos no banco (venda_id=None) usando NF extraída.

    Auditoria P0 (A2): escopa Documentos e Vendas pelo tenant atual quando
    houver request autenticada para evitar matches NF cross-tenant. Em
    contextos sem request (ex.: cron), a varredura segue global por
    compatibilidade.
    """
    resultado = {'vinculados': 0, 'erros': 0}
    eid_atual = None
    try:
        if getattr(current_user, 'is_authenticated', False):
            eid_atual = getattr(current_user, 'empresa_id', None)
    except Exception:
        eid_atual = None

    query = Documento.query.filter(Documento.venda_id.is_(None))
    if user_id is not None:
        query = query.filter(Documento.usuario_id == user_id)
    if eid_atual is not None:
        query = query.filter(
            or_(Documento.empresa_id == eid_atual, Documento.empresa_id.is_(None))
        )
    docs = query.all()

    vendas_query = Venda.query.filter(Venda.nf.isnot(None), Venda.nf != '')
    if eid_atual is not None:
        vendas_query = vendas_query.filter(Venda.empresa_id == eid_atual)
    vendas_com_nf = vendas_query.limit(5000).all()

    for doc in docs:
        try:
            nf_origem = (doc.nf_extraida or doc.numero_nf or '').strip()
            nf_doc = _normalizar_nf(nf_origem)
            if not nf_doc or nf_doc in ('S/N', '0'):
                continue

            vendas_candidatas = []
            for venda in _vendas_da_empresa(vendas_com_nf, _empresa_escopo_vinculo(doc, user_id)):
                nf_venda = _normalizar_nf(str(venda.nf or '').strip())
                if _nf_match(nf_doc, nf_venda):
                    vendas_candidatas.append(venda)
            fat_auto = _faturadora_para_vinculo(documento=doc)
            vendas_candidatas, amb_auto, msg_auto = resolver_candidatas_por_faturadora(
                vendas_candidatas, fat_auto,
            )
            if amb_auto or (msg_auto and not vendas_candidatas):
                app.logger.warning(
                    "[vinculo-faturadora][auto] doc_id=%s: %s",
                    getattr(doc, 'id', '?'), msg_auto,
                )
                continue
            vendas_candidatas, amb_cnpj_auto, msg_cnpj_auto = resolver_candidatas_por_cnpj_documento(
                vendas_candidatas, getattr(doc, 'cnpj', None),
            )
            if msg_cnpj_auto and not vendas_candidatas:
                app.logger.warning(
                    "[vinculo-cnpj][auto] doc_id=%s: %s",
                    getattr(doc, 'id', '?'), msg_cnpj_auto,
                )
                continue
            vendas_candidatas = _deduplicar_vendas_por_pedido(vendas_candidatas)
            if len(vendas_candidatas) != 1:
                continue
            venda_match = vendas_candidatas[0]
            ok_cnpj_auto, msg_ok_auto = cnpj_documento_compativel_com_venda(
                getattr(doc, 'cnpj', None), venda_match,
            )
            if not ok_cnpj_auto:
                app.logger.warning(
                    "[vinculo-cnpj][auto] doc_id=%s venda=%s: %s",
                    getattr(doc, 'id', '?'), venda_match.id, msg_ok_auto,
                )
                continue

            # NF + faturadora + raiz CNPJ já filtradas: vincula à venda encontrada.
            doc.venda_id = venda_match.id
            if not doc.empresa_id:
                doc.empresa_id = venda_match.empresa_id

            # Mantém compatibilidade com fluxos legados que usam caminho_boleto/caminho_nf.
            path = (doc.caminho_arquivo or '').strip() or (doc.url_arquivo or '').strip()
            tipo_auto, _motivo_auto = _resolver_tipo_vinculo(
                caminho=path,
                tipo_declarado=doc.tipo,
                nome_arquivo=os.path.basename(doc.caminho_arquivo or path or ''),
                origem='auto_vinculo_nf',
            )
            if tipo_auto not in ('BOLETO', 'NOTA_FISCAL'):
                tipo_auto = 'BOLETO' if (doc.tipo or '').upper() == 'BOLETO' else 'NOTA_FISCAL'
            if (doc.tipo or '').upper() != tipo_auto:
                doc.tipo = tipo_auto
            if path:
                _gravar_caminhos_documento(
                    _vendas_do_pedido(venda_match),
                    tipo_auto,
                    path,
                    data_vencimento=doc.data_vencimento if tipo_auto == 'BOLETO' else None,
                    ler_vencimento=tipo_auto == 'BOLETO',
                )
                try:
                    from services.transferencia_documentos import herdar_documentos_transferencia
                    herdar_documentos_transferencia(_vendas_do_pedido(venda_match))
                except Exception:
                    app.logger.exception(
                        '[transferencia] Falha ao compartilhar referência no vínculo por NF'
                    )

            _sincronizar_documentos_pendentes_apos_vinculo(
                venda_match,
                doc.tipo,
                path=path or None,
                numero_nf=nf_origem or venda_match.nf,
            )

            resultado['vinculados'] += 1
        except Exception as e:
            resultado['erros'] += 1
            app.logger.error(f"[auto_vinculo_nf] Erro ao vincular documento ID {getattr(doc, 'id', '?')}: {e}")

    try:
        db.session.commit()
        if resultado.get('vinculados', 0) > 0:
            limpar_cache_dashboard()
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"[auto_vinculo_nf] Erro no commit: {e}")
        resultado['erros'] += 1

    return resultado


app = Flask(__name__)
app.config.from_object(Config)

# Inicialização do Sentry para monitoramento de erros e performance.
# try/except defensivo: opções incompatíveis com a versão instalada do
# sentry-sdk nunca devem impedir o boot do Gunicorn.
import sentry_sdk
sentry_dsn = os.getenv("SENTRY_DSN")
if sentry_dsn:
    try:
        sentry_sdk.init(
            dsn=sentry_dsn,
            traces_sample_rate=0.5,
        )
    except Exception as _sentry_init_err:
        logging.getLogger(__name__).warning(
            "Sentry não inicializado (%s). App segue sem monitoramento.",
            _sentry_init_err,
        )
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size

# Caixa preta de erros: log rotativo em arquivo
_logs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
if not os.path.exists(_logs_dir):
    os.mkdir(_logs_dir)

_logs_file = os.path.join(_logs_dir, 'erros_sistema.log')
file_handler = RotatingFileHandler(_logs_file, maxBytes=1_048_576, backupCount=5)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s %(levelname)-8s: %(message)s [%(pathname)s:%(lineno)d]'
))
# Apenas erros reais (ERROR e CRITICAL) são gravados no arquivo de erros críticos
file_handler.setLevel(logging.ERROR)

if not any(isinstance(h, RotatingFileHandler) and getattr(h, 'baseFilename', '') == _logs_file for h in app.logger.handlers):
    app.logger.addHandler(file_handler)
app.logger.setLevel(logging.INFO)

# Duração máxima do cookie de sessão. O timeout real (inatividade e uso
# contínuo) continua em checar_expiracao_sessao.
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SECURE'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

# Configurações para manter a conexão com o banco sempre viva (Blindagem contra EOF Error)
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_pre_ping': True,   # Testa a conexão antes de usar (evita "SSL SYSCALL error: EOF detected")
    'pool_recycle': 300,     # Recria conexões a cada 5 minutos para evitar timeout do servidor
    'pool_timeout': 30,      # Espera 30s por uma conexão antes de dar erro
    'pool_size': 10,         # Mantém até 10 conexões abertas
    'max_overflow': 20       # Em pico, pode abrir mais 20
}

# Blindagem contra worker travado (P0 — laudo de crash em /vendas/editar):
# sem lock_timeout/statement_timeout, um `SELECT ... FOR UPDATE` que espera
# um lock já segurado por outra transação (ou por uma transação "fantasma"
# deixada por um worker morto anteriormente) fica pendurado INDEFINIDAMENTE
# no Postgres. O Gunicorn só mata o worker após --timeout 60s (Procfile),
# sem gerar erro 500 — a conexão do cliente é simplesmente derrubada.
# Com estes timeouts no nível da conexão, o próprio Postgres aborta a
# operação travada em 10-15s, devolvendo uma exceção capturável pelo
# `except Exception` das rotas (rollback + flash de erro) muito antes do
# Gunicorn precisar recorrer ao SIGKILL. Só se aplica a Postgres — SQLite
# (fallback de desenvolvimento) não aceita esses parâmetros via `options`.
if app.config['SQLALCHEMY_DATABASE_URI'].startswith('postgres'):
    app.config['SQLALCHEMY_ENGINE_OPTIONS']['connect_args'] = {
        # lock_timeout: tempo máximo esperando para ADQUIRIR um lock (ex.: FOR UPDATE).
        # statement_timeout: teto absoluto para qualquer statement (rede de segurança).
        'options': '-c lock_timeout=10000 -c statement_timeout=15000'
    }

# Configuração de E-mail (Relatório Mensal)
MAIL_SERVER = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
MAIL_PORT = int(os.environ.get('MAIL_PORT', 587))
MAIL_USERNAME = os.environ.get('MAIL_USERNAME')
MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD')
CRON_SECRET = os.environ.get('CRON_SECRET')

# Chaves VAPID para Web Push — gere com: python scripts_dev/gerar_vapid.py
# Ou via: npx web-push generate-vapid-keys
VAPID_PRIVATE_KEY = os.environ.get('VAPID_PRIVATE_KEY')
VAPID_PUBLIC_KEY = os.environ.get('VAPID_PUBLIC_KEY')
VAPID_CLAIM_EMAIL = os.environ.get('VAPID_CLAIM_EMAIL', 'mailto:admin@meninoalho.com.br')

# Configurar compressão Gzip para HTML, CSS, JS e JSON.
# IMPORTANTE: definir COMPRESS_* ANTES de Compress(app), caso contrário a
# extensão lê os defaults na inicialização e ignora os valores customizados.
app.config['COMPRESS_MIMETYPES'] = [
    'text/html',
    'text/css',
    'text/javascript',
    'application/javascript',
    'application/json',
    'text/xml',
    'application/xml',
    'image/svg+xml',
]
app.config['COMPRESS_LEVEL'] = 6  # 1-9, 6 é o equilíbrio CPU x tamanho
app.config['COMPRESS_MIN_SIZE'] = 500  # bytes (não vale comprimir respostas pequenas)
app.config['COMPRESS_ALGORITHM'] = ['br', 'gzip']  # brotli para clientes modernos, gzip como fallback
Compress(app)


# Cache busting: todo url_for('static', ...) e url_for('service_worker') ganha
# ``?v=<mtime do arquivo>``. Após um deploy a URL muda e o Safari/WebKit não
# fica preso ao JS/CSS antigo (que ele mantém agressivamente via max-age).
# O mtime é o mesmo em todos os workers do Gunicorn (sem --preload), ao
# contrário de um timestamp de inicialização do processo.
_ASSET_VERSION_FALLBACK = (
    os.environ.get('ASSET_VERSION')
    or os.environ.get('HEROKU_SLUG_COMMIT')
    or os.environ.get('SOURCE_VERSION')
    or '1'
)[:12]
_static_versions = {}


def _versao_arquivo_estatico(filename):
    if not app.debug and filename in _static_versions:
        return _static_versions[filename]
    versao = _ASSET_VERSION_FALLBACK
    try:
        static_root = os.path.realpath(app.static_folder)
        caminho = os.path.realpath(os.path.join(static_root, filename))
        if caminho.startswith(static_root + os.sep) and os.path.isfile(caminho):
            versao = str(int(os.path.getmtime(caminho)))
    except (OSError, TypeError, ValueError):
        pass
    _static_versions[filename] = versao
    return versao


@app.url_defaults
def _versionar_arquivos_estaticos(endpoint, values):
    if 'v' in values:
        return
    if endpoint == 'static' and values.get('filename'):
        values['v'] = _versao_arquivo_estatico(values['filename'])
    elif endpoint == 'service_worker':
        values['v'] = _versao_arquivo_estatico('sw.js')

# ─────────────────────────────────────────────────────────────────────────────
# REGISTRO DE TODAS AS EXTENSÕES (db, login_manager, csrf, cache, limiter)
# ─────────────────────────────────────────────────────────────────────────────
# init_extensions cuida de:
#   * db.init_app(app)
#   * login_manager.init_app(app) + login_view='auth.login'
#   * csrf.init_app(app)
#   * cache.init_app(app, ...) escolhendo Redis vs SimpleCache automaticamente
#   * limiter.init_app(app)
init_extensions(app)

# Configurar Fila de Tarefas (RQ) — depende de REDIS_URL (mesmo backend usado
# pelo cache). Mantemos isso fora de extensions.py porque ``fila_tarefas`` é
# usado diretamente em handlers legados via ``from app import fila_tarefas``.
redis_url = os.environ.get('REDIS_URL')
redis_conn = Redis.from_url(redis_url) if redis_url else None
fila_tarefas = Queue(connection=redis_conn) if redis_conn else None


def gerar_arquivo_backup_csv() -> tuple[bytes, str]:
    """
    Gera o arquivo CSV de backup das tabelas críticas do sistema.

    Exporta: Vendas (últimas 10 000), Clientes (5 000),
    Produtos (5 000) e Lançamentos de Caixa (5 000).

    Returns:
        (csv_bytes, nome_arquivo): bytes do CSV em UTF-8-BOM e o nome sugerido
        para salvar/anexar (ex: ``backup_menino_do_alho_2026-03-17_23h50.csv``).
    """
    output = io.StringIO()
    writer = csv.writer(output, delimiter=';')

    # --- Vendas ---
    writer.writerow(["=== VENDAS ==="])
    writer.writerow([
        "ID", "Data", "Cliente", "Produto", "Qtd", "Preço Unit.",
        "Valor Total", "Custo Total", "Lucro", "Situação",
        "Forma Pagto", "Empresa", "Vencimento", "Status Entrega",
    ])
    vendas = (
        Venda.query
        .options(joinedload(Venda.cliente), joinedload(Venda.produto))
        .order_by(Venda.data_venda.desc())
        .limit(10000).all()
    )
    for v in vendas:
        nome_cli = v.cliente.nome_cliente if v.cliente else "Desconhecido"
        dt       = v.data_venda.strftime('%d/%m/%Y') if v.data_venda else ""
        venc     = v.data_vencimento.strftime('%d/%m/%Y') if v.data_vencimento else ""
        total    = float(v.calcular_total())
        lucro    = float(v.calcular_lucro())
        writer.writerow([
            v.id, dt, nome_cli,
            v.produto.nome_produto if v.produto else "-",
            v.quantidade_venda or 0,
            float(v.preco_venda or 0),
            total, total - lucro, lucro,
            v.situacao or "", v.forma_pagamento or "",
            v.empresa_faturadora or "", venc,
            v.status_entrega or "",
        ])

    # --- Clientes ---
    writer.writerow([])
    writer.writerow(["=== CLIENTES ==="])
    writer.writerow(["ID", "Nome", "Razão Social", "CNPJ", "Cidade", "Endereço", "Ativo"])
    for c in Cliente.query.order_by(Cliente.nome_cliente).limit(5000).all():
        writer.writerow([
            c.id, c.nome_cliente or "", c.razao_social or "",
            c.cnpj or "", c.cidade or "", c.endereco or "",
            "Sim" if c.ativo else "Não",
        ])

    # --- Produtos ---
    writer.writerow([])
    writer.writerow(["=== ESTOQUE / PRODUTOS ==="])
    writer.writerow([
        "ID", "Nome", "Tipo", "Fornecedor", "Marca",
        "Preço Custo", "Qtd Entrada", "Estoque Atual", "Data Chegada",
    ])
    # TODO Fase 3 (multi-tenant): este backup agrega dados de TODOS os tenants.
    # Quando houver mais de uma empresa, considerar gerar um CSV por empresa
    # ou prefixar cada linha com empresa_id. Por ora exportamos tudo porque o
    # backup eh enviado apenas para o email do admin da plataforma (MASTER).
    for p in Produto.query.order_by(Produto.data_chegada.desc()).limit(5000).all():
        dc = p.data_chegada.strftime('%d/%m/%Y') if p.data_chegada else ""
        writer.writerow([
            p.id, p.nome_produto or "", p.tipo or "", p.fornecedor or "",
            p.marca or "", float(p.preco_custo or 0),
            p.quantidade_entrada or 0, p.estoque_atual or 0, dc,
        ])

    # --- Caixa ---
    writer.writerow([])
    writer.writerow(["=== CAIXA (últimos 5 000 lançamentos) ==="])
    writer.writerow(["ID", "Data", "Descrição", "Categoria", "Tipo", "Valor", "Forma Pagamento", "Setor"])
    for lc in LancamentoCaixa.query.order_by(LancamentoCaixa.data.desc()).limit(5000).all():
        dl = lc.data.strftime('%d/%m/%Y') if lc.data else ""
        writer.writerow([
            lc.id, dl, lc.descricao or "", lc.categoria or "",
            lc.tipo or "", float(lc.valor or 0),
            lc.forma_pagamento or "", lc.setor or "",
        ])

    csv_bytes = output.getvalue().encode('utf-8-sig')
    output.close()

    timestamp   = datetime.now().strftime('%Y-%m-%d_%Hh%M')
    nome_arquivo = f"backup_menino_do_alho_{timestamp}.csv"
    return csv_bytes, nome_arquivo


def _enviar_backup_por_email(csv_bytes: bytes, nome_arquivo: str) -> int:
    """
    Envia o arquivo de backup CSV como anexo de e-mail para os destinatários
    configurados.  Retorna o número de destinatários que receberam o e-mail.

    Variáveis de ambiente necessárias:
        MAIL_USERNAME, MAIL_PASSWORD — credenciais do remetente
        MAIL_SERVER / MAIL_PORT     — servidor SMTP (padrão: smtp.gmail.com:587)
        BACKUP_DEST_EMAIL           — (opcional) destinatário fixo; se ausente,
                                      envia para todos os admins com e-mail.

    Raises:
        RuntimeError: se credenciais ausentes ou nenhum destinatário encontrado.
    """
    if not MAIL_USERNAME or not MAIL_PASSWORD:
        raise RuntimeError("Credenciais de e-mail não configuradas (MAIL_USERNAME / MAIL_PASSWORD).")

    dest_fixo = os.environ.get('BACKUP_DEST_EMAIL', '').strip()
    if dest_fixo:
        destinatarios = [dest_fixo]
    else:
        admins = Usuario.query.filter(
            Usuario.role == 'admin',
            Usuario.email.isnot(None),
            Usuario.email != '',
        ).all()
        destinatarios = [a.email for a in admins if a.email]

    if not destinatarios:
        raise RuntimeError("Nenhum destinatário de backup encontrado. Configure BACKUP_DEST_EMAIL.")

    data_hoje = datetime.now().strftime('%d/%m/%Y')
    server = smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=_EXTERNAL_TIMEOUT)
    server.starttls()
    server.login(MAIL_USERNAME, MAIL_PASSWORD)

    enviados = 0
    for email_dest in destinatarios:
        msg             = MIMEMultipart()
        msg['Subject']  = f"📦 Backup Diário - Sistema Menino do Alho [{data_hoje}]"
        msg['From']     = MAIL_USERNAME
        msg['To']       = email_dest

        corpo = MIMEText(
            f"Olá,\n\n"
            f"Segue em anexo o backup automático do Sistema Menino do Alho "
            f"gerado em {data_hoje}.\n\n"
            f"Conteúdo do arquivo:\n"
            f"  • Vendas (até 10.000 registros)\n"
            f"  • Clientes (até 5.000 registros)\n"
            f"  • Estoque / Produtos (até 5.000 registros)\n"
            f"  • Caixa — Lançamentos (até 5.000 registros)\n\n"
            f"Arquivo: {nome_arquivo}\n\n"
            f"Este e-mail é enviado automaticamente pelo agendador interno.\n"
            f"Não responda.\n\n— Sistema Menino do Alho",
            'plain', 'utf-8',
        )
        msg.attach(corpo)

        anexo = MIMEBase('application', 'octet-stream')
        anexo.set_payload(csv_bytes)
        encoders.encode_base64(anexo)
        anexo.add_header('Content-Disposition', f'attachment; filename="{nome_arquivo}"')
        msg.attach(anexo)

        server.send_message(msg)
        enviados += 1

    server.quit()
    return enviados


def _executar_backup_diario_job() -> None:
    """
    Tarefa agendada: gera o CSV de backup e tenta entregá-lo via SMTP.

    Fluxo de entrega:
        1. (Primário) Envia por e-mail como anexo via SMTP.
        2. (Fallback) Se SMTP falhar, faz upload para Cloudinary (pasta
           ``menino_do_alho/backups``) e envia a URL segura como Web Push
           para todos os administradores inscritos, se as chaves VAPID
           estiverem configuradas.

    Deve ser executada dentro de um Flask app_context (o scheduler garante
    isso através do wrapper ``_job_com_contexto``).
    """
    import logging as _logging
    _log = _logging.getLogger('backup_scheduler')

    try:
        csv_bytes, nome_arquivo = gerar_arquivo_backup_csv()
        _log.info(f"[backup] CSV gerado: {nome_arquivo} ({len(csv_bytes)} bytes)")
    except Exception as e:
        _log.error(f"[backup] Falha ao gerar CSV: {e}")
        return

    # --- Tentativa 1: E-mail ---
    try:
        enviados = _enviar_backup_por_email(csv_bytes, nome_arquivo)
        _log.info(f"[backup] ✅ E-mail enviado para {enviados} destinatário(s).")
        return  # Sucesso — não precisa de fallback.
    except Exception as e_smtp:
        _log.warning(f"[backup] SMTP falhou ({e_smtp}). Tentando fallback Cloudinary+Push...")

    # --- Fallback: Cloudinary + Web Push ---
    url_cloudinary = None
    try:
        _cloudinary_configured = (
            os.environ.get('CLOUDINARY_URL')
            or (os.environ.get('CLOUDINARY_CLOUD_NAME')
                and os.environ.get('CLOUDINARY_API_KEY'))
        )
        if not _cloudinary_configured:
            raise RuntimeError("Cloudinary não configurado.")

        upload_result = cloudinary.uploader.upload(
            io.BytesIO(csv_bytes),
            public_id=f"menino_do_alho/backups/{nome_arquivo}",
            resource_type='raw',
            timeout=_EXTERNAL_TIMEOUT,
        )
        url_cloudinary = upload_result.get('secure_url', '')
        _log.info(f"[backup] Arquivo enviado ao Cloudinary: {url_cloudinary}")
    except Exception as e_cloud:
        _log.error(f"[backup] Cloudinary também falhou: {e_cloud}. Backup perdido neste ciclo.")
        return

    # Enviar URL via Web Push para admins inscritos
    if url_cloudinary:
        try:
            from services.push_service import enviar_push_para_subscriptions, montar_payload_push
            subscriptions = (
                PushSubscription.query
                .join(Usuario, PushSubscription.user_id == Usuario.id)
                .filter(Usuario.role == 'admin')
                .all()
            )
            payload = montar_payload_push(
                '📦 Backup Diário Disponível',
                'O backup de hoje foi salvo na nuvem. Acesse para baixar.',
                url_cloudinary,
                tag='backup-diario',
            )
            enviar_push_para_subscriptions(subscriptions, payload)
        except Exception as e_push:
            _log.warning(f"[backup] Web Push falhou: {e_push}")


# Criar pasta de uploads se não existir
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# Backup SQLite removido: sistema usa PostgreSQL em produção (DATABASE_URL)
# (db.init_app(app) já foi chamado em init_extensions(app) acima)

# ── Agendador de Backup Diário (APScheduler) ─────────────────────────────────
# Proteção multi-worker Gunicorn: o Gunicorn cria N workers (fork). Sem
# proteção cada worker iniciaria seu próprio scheduler e o backup seria
# enviado N vezes.  A solução é iniciar o scheduler apenas no processo
# principal usando a variável WERKZEUG_RUN_MAIN (dev server) OU verificando
# se não somos um worker forked (Gunicorn define `SERVER_SOFTWARE` e lança
# os workers com argparse; o processo pai não herda `_SCHEDULER_STARTED`).
_scheduler: BackgroundScheduler | None = None
_SCHEDULER_ENV_FLAG = '_MENINO_ALHO_SCHEDULER_PID'

def _iniciar_scheduler() -> None:
    """
    Inicializa o BackgroundScheduler com proteção para evitar execuções
    duplicadas em ambientes multi-worker (Gunicorn).

    Usa RedisJobStore quando Redis estiver disponível (distribui o lock entre
    workers), caso contrário cai para MemoryJobStore.

    O job ``backup_diario`` dispara todo dia às 23h50 (fuso de Brasília/Recife).
    """
    global _scheduler

    # Evitar inicialização duplicada dentro do mesmo processo
    if _scheduler is not None and _scheduler.running:
        return

    # Gunicorn: cada worker fork herda o ambiente do pai. Registramos o PID
    # do primeiro processo que chegou aqui; workers forked terão PIDs diferentes
    # mas a variável já estará setada no ambiente compartilhado (via os.environ).
    # Como cada worker tem seu próprio espaço de memória, usamos um arquivo de
    # lock simples no sistema de arquivos efêmero (válido apenas enquanto o pod
    # estiver vivo — o que é suficiente para evitar duplicatas na mesma sessão).
    lock_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.scheduler.lock')
    try:
        # Verifica se outro processo deste pod já iniciou o scheduler
        if os.path.exists(lock_file):
            with open(lock_file) as fh:
                pid_existente = int(fh.read().strip() or '0')
            # Se o processo ainda existe, não inicialize de novo
            try:
                os.kill(pid_existente, 0)
                app.logger.info(f"[scheduler] Já ativo no pid {pid_existente}. Pulando.")
                return
            except (ProcessLookupError, OSError):
                pass  # Processo morreu; recriar o scheduler
        with open(lock_file, 'w') as fh:
            fh.write(str(os.getpid()))
    except Exception:
        pass  # Não travar a inicialização do app por falha no lock

    # Configurar jobstore: Redis (distribuído) ou Memory (local)
    jobstores = {}
    if _HAS_REDIS_JOBSTORE and redis_url:
        try:
            jobstores['default'] = _RedisJobStore(jobs_key='menino_alho.scheduler.jobs',
                                                   run_times_key='menino_alho.scheduler.run_times',
                                                   url=redis_url)
            app.logger.info("[scheduler] Usando RedisJobStore (distribuído).")
        except Exception:
            jobstores['default'] = MemoryJobStore()
    else:
        jobstores['default'] = MemoryJobStore()

    _scheduler = BackgroundScheduler(
        jobstores=jobstores,
        job_defaults={'coalesce': True, 'max_instances': 1, 'misfire_grace_time': 3600},
        timezone='America/Recife',
    )

    def _job_com_contexto():
        """Wrapper que garante app_context antes de executar o job de backup."""
        with app.app_context():
            _executar_backup_diario_job()

    _scheduler.add_job(
        _job_com_contexto,
        trigger=CronTrigger(hour=23, minute=50, timezone='America/Recife'),
        id='backup_diario',
        replace_existing=True,
    )
    _scheduler.start()
    app.logger.info(f"[scheduler] BackgroundScheduler iniciado (pid {os.getpid()}). Backup às 23h50 (Recife).")


# Inicializar somente fora do processo de reloader do Flask dev server
# e somente quando o módulo for importado como __main__ ou por Gunicorn.
if not os.environ.get('WERKZEUG_RUN_MAIN'):
    _iniciar_scheduler()
# ─────────────────────────────────────────────────────────────────────────────

# Cloudinary: configurar com variáveis de ambiente ou app.config (para fotos de produtos, documentos, etc.)
_cloudinary_url = os.environ.get('CLOUDINARY_URL') or app.config.get('CLOUDINARY_URL')
if _cloudinary_url:
    cloudinary.config(secure=True)  # Usa CLOUDINARY_URL do ambiente
elif app.config.get('CLOUDINARY_CLOUD_NAME') and app.config.get('CLOUDINARY_API_KEY') and app.config.get('CLOUDINARY_API_SECRET'):
    cloudinary.config(
        cloud_name=app.config['CLOUDINARY_CLOUD_NAME'],
        api_key=app.config['CLOUDINARY_API_KEY'],
        api_secret=app.config['CLOUDINARY_API_SECRET'],
        secure=True
    )

# Ativar WAL Mode no SQLite para melhorar concorrência com múltiplos workers
@event.listens_for(Engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    """Ativa Write-Ahead Logging (WAL) no SQLite para suportar múltiplos workers simultaneamente."""
    # Verificar se estamos usando SQLite antes de executar comandos PRAGMA
    uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if uri and uri.startswith("sqlite"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

# (login_manager / csrf já foram inicializados em init_extensions(app))


# --- VACINA CONTRA TRAVAMENTO DO BANCO ---
@app.before_request
def ensure_clean_connection():
    """Verifica se a conexão está limpa antes de processar qualquer coisa. Evita PendingRollbackError."""
    try:
        db.session.execute(text('SELECT 1'))
    except Exception:
        db.session.rollback()
        db.session.remove()


@app.before_request
def limpar_sessao_anterior():
    """Garante que não haja transações pendentes antes de cada requisição."""
    try:
        db.session.rollback()
    except Exception:
        db.session.remove()


def _redirect_login_com_next():
    """Redireciona para o login preservando a rota pretendida em ``next``.

    Usado quando a sessão expira no meio de uma navegação GET (incluindo
    deep links do widget). POST continua indo ao login sem ``next``, para
    não reenviar a ação original depois da autenticação.
    """
    if request.method not in ('GET', 'HEAD'):
        return redirect(url_for('auth.login'))
    destino = request.full_path or '/'
    if destino.endswith('?'):
        destino = destino[:-1]
    if destino and _is_safe_next_url(destino):
        return redirect(url_for('auth.login', next=destino))
    return redirect(url_for('auth.login'))


def _limites_expiracao_sessao():
    """Retorna (segundos_inatividade, segundos_absoluto) do tenant atual."""
    padrao_inat = Configuracao.TIMEOUT_INATIVIDADE_PADRAO_MIN * 60
    padrao_abs = Configuracao.TIMEOUT_SESSAO_PADRAO_HORAS * 60 * 60
    try:
        config = get_config()
        min_inat = config.timeout_inatividade_min_efetivo()
        horas_abs = config.timeout_sessao_max_horas_efetivo()
        return min_inat * 60, horas_abs * 60 * 60
    except Exception:
        return padrao_inat, padrao_abs


@app.before_request
def checar_expiracao_sessao():
    """Encerra sessões por inatividade ou tempo absoluto (configurável por tenant)."""
    if not current_user.is_authenticated:
        return

    endpoint = request.endpoint or ''
    if endpoint.startswith('static') or 'login' in endpoint or 'logout' in endpoint:
        return

    agora = datetime.now(timezone.utc).timestamp()
    tempo_inatividade_max, tempo_absoluto_max = _limites_expiracao_sessao()
    try:
        config = get_config()
        min_inat_msg = config.timeout_inatividade_min_efetivo()
        horas_abs_msg = config.timeout_sessao_max_horas_efetivo()
    except Exception:
        min_inat_msg = Configuracao.TIMEOUT_INATIVIDADE_PADRAO_MIN
        horas_abs_msg = Configuracao.TIMEOUT_SESSAO_PADRAO_HORAS

    if 'login_time' not in session:
        session['login_time'] = agora
    if 'last_activity' not in session:
        session['last_activity'] = agora

    login_time = session['login_time']
    last_activity = session['last_activity']

    if agora - login_time > tempo_absoluto_max:
        logout_user()
        session.clear()
        msg = (
            f'Sua sessão atingiu o limite máximo de {horas_abs_msg} hora(s) de uso contínuo. '
            'Faça login novamente.'
        )
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'session_expired': True, 'message': msg}), 401
        flash(msg, 'warning')
        return _redirect_login_com_next()

    if agora - last_activity > tempo_inatividade_max:
        logout_user()
        session.clear()
        msg = (
            f'Sua sessão expirou por {min_inat_msg} minuto(s) de inatividade. '
            'Por favor, faça login novamente.'
        )
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'session_expired': True, 'message': msg}), 401
        flash(msg, 'warning')
        return _redirect_login_com_next()

    session['last_activity'] = agora


@app.before_request
def rastrear_ultimo_acesso():
    """Atualiza ``Usuario.ultimo_acesso`` com throttle de 5 minutos.

    Evita UPDATE a cada clique/XHR: só grava se o último registro for
    mais antigo que 5 minutos (ou nulo).

    P0 (laudo de contenção no pool de conexões — /clientes/editar):
    antes esta função abria uma SEGUNDA conexão via ``db.engine.begin()``,
    paralela à conexão que a própria ``db.session`` já reserva para a
    requisição. Sob concorrência, isso dobrava a pressão sobre
    ``pool_size``/``max_overflow`` a cada request autenticada, contribuindo
    para o esgotamento do pool que causava os timeouts intermitentes.
    Agora reusa a MESMA ``db.session`` da requisição, com um commit
    isolado (aceitável: o único efeito colateral é expirar os objetos já
    carregados nesta sessão, que serão relidos com uma query extra e
    barata na próxima vez que forem acessados — bem mais leve que manter
    uma segunda conexão aberta).
    """
    try:
        if not getattr(current_user, 'is_authenticated', False):
            return
        endpoint = request.endpoint or ''
        if endpoint == 'static' or endpoint.startswith('static'):
            return
        # Polling/API muito frequentes não precisam disparar o throttle
        # além do intervalo — a checagem de 5 min já cobre isso.

        fuso = pytz.timezone('America/Sao_Paulo')
        agora = datetime.now(fuso).replace(tzinfo=None)
        ultimo = getattr(current_user, 'ultimo_acesso', None)
        if ultimo is not None:
            if getattr(ultimo, 'tzinfo', None) is not None:
                ultimo = ultimo.replace(tzinfo=None)
            if (agora - ultimo).total_seconds() < 5 * 60:
                return

        db.session.execute(
            Usuario.__table__.update()
            .where(Usuario.__table__.c.id == current_user.id)
            .values(ultimo_acesso=agora)
        )
        db.session.commit()
        try:
            current_user.ultimo_acesso = agora
        except Exception:
            pass
    except Exception:
        # Telemetria de presença nunca deve derrubar a request.
        db.session.rollback()


@app.before_request
def _auditar_entrada_requisicao():
    """Log estruturado de cada requisição recebida.

    Ignora arquivos estáticos e ícones para não poluir os logs com
    centenas de entradas de assets. O IP real é extraído do cabeçalho
    ``X-Forwarded-For`` (definido pelo proxy/Render) com fallback para
    ``remote_addr``.
    """
    path = request.path
    if (
        path.startswith('/static')
        or path in ('/favicon.ico', '/apple-touch-icon.png',
                    '/apple-touch-icon-precomposed.png', '/robots.txt')
    ):
        return
    ip_raw = request.headers.get('X-Forwarded-For', request.remote_addr) or '-'
    # X-Forwarded-For pode ser lista "client, proxy1, proxy2" — pega o primeiro
    ip = ip_raw.split(',')[0].strip()
    app.logger.info('--> [%s] %s | IP: %s', request.method, path, ip)


@app.teardown_appcontext
def shutdown_session(exception=None):
    """
    Faxina automática: Toda vez que o site terminar de responder
    (ou se der erro), ele fecha a conexão com o banco e limpa a memória.
    Isso evita o erro 'PendingRollbackError'.
    """
    try:
        if exception:
            db.session.rollback()
        db.session.remove()
    except Exception as e:
        app.logger.error(f"Erro ao fechar conexão DB: {e}")


@app.after_request
def add_cache_control_static(response):
    """Define a política de cache HTTP do app.

    Estratégia:

    * Todas as respostas — ``Vary: Accept-Encoding, User-Agent`` para que
      proxies e o cache do Safari não entreguem um corpo br/gzip a um
      cliente que não o pediu.
    * ``/static/*?v=...`` — URLs versionadas por ``_versionar_arquivos_estaticos``
      mudam a cada deploy, então podem ser ``immutable`` por 1 ano.
    * ``/static/*`` sem versão — cache de 24 h com ETag (um ``max-age``
      maior deixaria o arquivo desatualizado por muito tempo após um deploy).
    * Páginas autenticadas (``current_user.is_authenticated``) — bloqueamos
      explicitamente o ``bfcache`` (back-forward cache) do Safari e demais
      caches de navegador com ``Cache-Control: no-store``. Isto é
      OBRIGATÓRIO em apps com sessão e CSRF token inline:
        - sem ``no-store``, o Safari restaura o snapshot da página com o
          DOM preservado (incluindo botões em estado ``disabled=true`` da
          última submissão e tokens CSRF possivelmente expirados);
        - o usuário tenta postar de novo e o JS bloqueia silenciosamente
          (``e.preventDefault()`` na trava anti-duplo-clique) ou o backend
          recusa o token;
        - sintoma reportado em produção: "primeiro lançamento funciona,
          segundo trava". Modo Incognito do Safari desativa bfcache, daí
          ele "resolver" o problema.
      ``no-cache`` + ``must-revalidate`` + ``Pragma: no-cache`` são
      redundâncias para navegadores legados/proxies que ignoram um ou
      outro header.
    * Demais respostas (públicas anônimas, redirects de autenticação) —
      mantemos o default do Flask, sem cache explícito.
    """
    response.vary.update(('Accept-Encoding', 'User-Agent'))

    if request.path.startswith('/static/'):
        if request.args.get('v') and response.status_code == 200:
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        else:
            response.headers['Cache-Control'] = 'public, max-age=86400'
        # Adicionar ETag para validação de cache
        if not response.headers.get('ETag'):
            etag = hashlib.md5(response.get_data()).hexdigest()
            response.headers['ETag'] = f'"{etag}"'
        return response

    try:
        autenticado = bool(getattr(current_user, 'is_authenticated', False))
    except Exception:
        # Em caminhos onde o LoginManager ainda não rodou (ex.: handler de
        # erro muito cedo no ciclo), preferimos não-cachear por segurança.
        autenticado = True

    if autenticado:
        response.headers['Cache-Control'] = (
            'no-store, no-cache, must-revalidate, max-age=0'
        )
        response.headers['Pragma'] = 'no-cache'
    return response


@app.after_request
def auditar_escrita_sem_log(response):
    """Rede de segurança: escrita autenticada e bem-sucedida sem ``registrar_log``.

    Não substitui o log rico das rotas. Se ``registrar_log`` já marcou
    ``g.log_atividade_registrado``, esta função não grava de novo.
    """
    try:
        if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
            return response
        if getattr(g, 'log_atividade_registrado', False):
            return response
        if not getattr(current_user, 'is_authenticated', False):
            return response
        if response.status_code >= 400:
            return response
        if _auditoria_ignorar_path(request.path):
            return response
        if response.mimetype == 'application/json':
            corpo = response.get_json(silent=True)
            if isinstance(corpo, dict):
                status_corpo = str(corpo.get('status') or '').lower()
                if (
                    corpo.get('ok') is False
                    or corpo.get('success') is False
                    or status_corpo in ('erro', 'error', 'falha')
                ):
                    return response
        registrar_log(
            _acao_auditoria(request.method, request.path),
            _modulo_auditoria(request.path),
            _montar_descricao_auditoria(),
        )
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        app.logger.exception('[auditoria] Falha no interceptor de escrita')
    return response


def limpar_cache_dashboard():
    """Invalida o cache do dashboard de forma imediata e consistente.

    Como o dashboard usa ``@cache.cached`` com key_prefix dinâmico, deletar
    apenas uma chave fixa não é suficiente. Esta função usa versionamento de
    chave: ao atualizar ``dashboard_cache_version``, todas as chaves antigas
    deixam de ser reutilizadas instantaneamente.
    """
    try:
        nova_versao = str(int(datetime.utcnow().timestamp() * 1000))
        cache.set('dashboard_cache_version', nova_versao, timeout=0)
        # Compatibilidade retroativa com implementações anteriores.
        cache.delete('view//dashboard')
    except Exception:
        # Se houver erro, limpa todo o cache como fallback
        try:
            cache.clear()
        except Exception:
            pass  # Ignora erros de cache


def _dashboard_cache_version() -> str:
    """Retorna a versão atual da chave de cache do dashboard."""
    try:
        versao = cache.get('dashboard_cache_version')
        if not versao:
            versao = str(int(datetime.utcnow().timestamp() * 1000))
            cache.set('dashboard_cache_version', versao, timeout=0)
        return str(versao)
    except Exception:
        # Em caso de indisponibilidade do backend de cache, evita quebrar a view.
        return 'no-cache'


def _dashboard_cache_key() -> str:
    """Chave de cache do dashboard, segmentada POR TENANT.

    Usa ``empresa_id`` (multi-tenant) em vez de ``user_id`` para permitir
    que vários funcionários da mesma empresa compartilhem o resultado já
    computado — economiza CPU/banco e mantém o isolamento entre empresas.

    Usuários sem tenant (MASTER) caem em uma chave própria identificada
    pelo ``user_id`` para nunca cruzar dados entre tenants.
    """
    versao = _dashboard_cache_version()
    try:
        ano = session.get('ano_ativo') or datetime.now().year
    except Exception:
        ano = datetime.now().year
    try:
        emp = empresa_id_atual()
    except Exception:
        emp = None
    if emp:
        scope = f"emp:{emp}"
    else:
        # MASTER ou usuário fora de empresa: isola pelo id para não vazar.
        scope = f"u:{getattr(current_user, 'id', 'anon')}"
    return f"dashboard:v{versao}:{scope}:ano:{ano}"


@login_manager.user_loader
def load_user(user_id):
    """Carrega o usuário e valida o token de sessão do navegador.

    Aceita tanto o id legado (``"42"``) quanto o formato ``"42:<token>"``
    gravado por ``Usuario.get_id()``. Se o token do banco existir e não
    bater com o da sessão/cookie, retorna ``None`` — o Flask-Login trata
    como anônimo (logout automático). Token nulo no banco = usuário antigo,
    sessão ainda válida.
    """
    raw = str(user_id or '').strip()
    if not raw:
        return None
    token_do_id = None
    if ':' in raw:
        uid_str, token_do_id = raw.split(':', 1)
    else:
        uid_str = raw
    try:
        usuario = Usuario.query.get(int(uid_str))
    except (TypeError, ValueError):
        return None
    if usuario is None:
        return None
    token_banco = getattr(usuario, 'session_token', None)
    if not token_banco:
        return usuario
    token_navegador = session.get('session_token') or token_do_id
    if token_navegador != token_banco:
        return None
    if session.get('session_token') != token_banco:
        session['session_token'] = token_banco
    return usuario


@app.template_filter('formato_moeda')
def formato_moeda(value):
    """Formata um número como moeda brasileira: R$ 1.000,00. Aceita negativos (ex: -R$ 120,00)."""
    if value is None:
        return 'R$ 0,00'
    try:
        num = float(value)
        negativo = num < 0
        s = f'R$ {abs(num):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
        return ('-' + s) if negativo else s
    except (ValueError, TypeError):
        return 'R$ 0,00'


_DIAS_SEMANA_CAIXA = (
    'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo',
)


def _normalizar_data_calendario(value):
    """Extrai ``date`` de calendário sem deslocar o dia por fuso horário.

    Strings ``YYYY-MM-DD`` / ``DD/MM/YYYY`` são parseadas pelos componentes
    (nunca via ``datetime`` UTC), evitando o clássico “voltar 1 dia”.
    """
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        s = value.strip()
        m_iso = re.match(r'^(\d{4})-(\d{2})-(\d{2})', s)
        if m_iso:
            try:
                return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            except ValueError:
                return None
        m_br = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})$', s)
        if m_br:
            try:
                return date(int(m_br.group(3)), int(m_br.group(2)), int(m_br.group(1)))
            except ValueError:
                return None
        parsed, _ = _parse_data_flex(s)
        return parsed
    if hasattr(value, 'date') and callable(getattr(value, 'date', None)):
        try:
            return value.date()
        except Exception:
            return None
    return None


def formatar_data_com_dia_semana(value):
    """Formata data como ``DD/MM/YYYY (sábado)`` — dia em minúsculo, sem ``-feira``."""
    data = _normalizar_data_calendario(value)
    if data is None:
        return ''
    try:
        dia = _DIAS_SEMANA_CAIXA[data.weekday()]
        return f"{data.strftime('%d/%m/%Y')} ({dia})"
    except Exception:
        try:
            return data.strftime('%d/%m/%Y')
        except Exception:
            return str(value or '')


@app.template_filter('data_com_dia_semana')
def data_com_dia_semana(value):
    """Formata data como ``DD/MM/YYYY (segunda)``."""
    return formatar_data_com_dia_semana(value)


@app.template_filter('extrair_lote_caixa')
def extrair_lote_caixa(descricao):
    """Separa descrição de ``LancamentoCaixa`` em (principal, lote).

    Caso de uso: lançamentos criados por ``receber_lote_cliente`` carregam
    um marcador de auditoria ``(Lote: R$ X,XX)`` no fim da descrição,
    para que o operador veja, no Caixa Diário, o valor TOTAL pago pelo
    cliente — mesmo quando o sistema fatia esse total entre N vendas
    (3 lançamentos de R$ 6.000, 8.400 e 5.600 vindos de um PIX único de
    R$ 20.000). Reconhece também ``(Repasse Lote: R$ X,XX)`` (SAIDA do
    boleto fatiado para o fornecedor).

    Returns:
        dict: ``{'principal': str, 'lote': str|None}``
            * ``principal`` = descrição sem o sufixo do lote (string limpa
              para a primeira linha).
            * ``lote`` = texto curto pronto para destacar (ex.
              ``"Lote: R$ 20.000,00"`` ou ``"Repasse Lote: R$ 20.000,00"``)
              ou ``None`` se não há marcador.

    Não levanta exceção: descrição vazia/None → ``{'principal': '', 'lote': None}``.
    """
    if not descricao:
        return {'principal': '', 'lote': None}
    s = str(descricao)
    m = re.search(r'\((Repasse\s+)?Lote:\s*R\$\s*[\d\.,]+\)\s*$', s)
    if not m:
        return {'principal': s, 'lote': None}
    inicio = m.start()
    principal = s[:inicio].rstrip()
    # m.group(0) é a string completa "(Repasse Lote: R$ X)" / "(Lote: R$ X)"
    # Removemos os parênteses externos para o destaque ficar mais limpo.
    lote = m.group(0).strip()
    if lote.startswith('(') and lote.endswith(')'):
        lote = lote[1:-1]
    return {'principal': principal, 'lote': lote}


@app.template_filter('format_cnpj')
def format_cnpj(value):
    """Formata CNPJ (14 dígitos) como 00.000.000/0001-00 ou CPF (11 dígitos) como 000.000.000-00.
    Se vazio ou inválido, retorna o valor original."""
    if value is None:
        return ''
    s = str(value).strip()
    if not s:
        return ''
    digits = re.sub(r'\D', '', s)
    if len(digits) == 14:
        return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"
    if len(digits) == 11:
        return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
    return s


@app.template_filter('cloudinary_thumb')
def _cloudinary_thumb_url(url: str, w: int = 300, h: int = 300) -> str:
    """Gera URL de thumbnail Cloudinary inserindo transformações no path.

    Exemplo:
        original:  https://res.cloudinary.com/<cloud>/image/upload/v1/foo/bar.jpg
        thumb:     https://res.cloudinary.com/<cloud>/image/upload/w_300,h_300,c_fill,q_auto,f_auto/v1/foo/bar.jpg

    Reduz dramaticamente o peso de imagens em listagens (até 90% menor que
    o original). Para clientes modernos, ``f_auto`` entrega WebP/AVIF
    automaticamente; ``q_auto`` ajusta a qualidade sem perda perceptível.

    Não-Cloudinary ou strings inválidas: devolve a URL original (no-op).

    Permanece em ``app.py`` (em vez de routes/produtos.py) porque é
    registrado como filtro Jinja global — usado em base.html, perfil.html
    e dentro do blueprint de produtos via ``from app import _cloudinary_thumb_url``.
    """
    if not url or 'res.cloudinary.com' not in url:
        return url
    marker = '/upload/'
    idx = url.find(marker)
    if idx < 0:
        return url
    prefix = url[: idx + len(marker)]
    suffix = url[idx + len(marker):]
    transform = f"w_{w},h_{h},c_fill,q_auto,f_auto/"
    # Evita duplicar a transformação se a URL já tiver uma w_/h_/q_auto manualmente.
    if suffix.startswith(('w_', 'h_', 'c_', 'q_', 'f_')):
        return url
    return f"{prefix}{transform}{suffix}"


@app.context_processor
def inject_count_outros():
    """Disponibiliza count_outros (produtos com tipo OUTROS) em todos os templates.

    Multi-tenant: restringe a contagem ao tenant atual. Usuarios MASTER ou
    nao logados recebem 0 (sem badge).
    """
    try:
        if not current_user.is_authenticated:
            return {'count_outros': 0}
        eid = getattr(current_user, 'empresa_id', None)
        if eid is None:
            return {'count_outros': 0}
        n = Produto.query.filter(
            Produto.empresa_id == eid,
            Produto.tipo == 'OUTROS',
        ).count()
        return {'count_outros': n}
    except Exception:
        return {'count_outros': 0}


@app.context_processor
def inject_entregas_pendentes():
    """Disponibiliza entregas_pendentes (vendas com status_entrega PENDENTE).

    Multi-tenant: restringe ao tenant atual. Usuarios MASTER ou nao logados
    recebem 0 (sem badge na navbar).
    """
    try:
        if not current_user.is_authenticated:
            return {'entregas_pendentes': 0}
        eid = getattr(current_user, 'empresa_id', None)
        if eid is None:
            return {'entregas_pendentes': 0}
        n = Venda.query.filter(
            Venda.empresa_id == eid,
            Venda.status_entrega == 'PENDENTE',
        ).count()
        return {'entregas_pendentes': n}
    except Exception:
        return {'entregas_pendentes': 0}


@app.context_processor
def inject_ano_ativo():
    """Disponibiliza ano_ativo e anos_disponiveis em todos os templates."""
    ano_atual = datetime.now().year
    # Inicializar sessão se necessário
    if 'ano_ativo' not in session:
        session['ano_ativo'] = ano_atual
    
    ano_ativo = session.get('ano_ativo', ano_atual)
    
    # Gerar lista de anos disponíveis (do ano atual até 2 anos no futuro)
    # Também buscar anos com dados existentes no banco
    anos_disponiveis = set(range(2024, ano_atual + 2))
    
    try:
        # Multi-tenant: so considera anos com dados do tenant atual.
        eid = None
        if current_user.is_authenticated:
            eid = getattr(current_user, 'empresa_id', None)

        # Buscar anos distintos com vendas
        q_vendas = db.session.query(
            func.distinct(extract('year', Venda.data_venda))
        ).filter(Venda.data_venda.isnot(None))
        if eid is not None:
            q_vendas = q_vendas.filter(Venda.empresa_id == eid)
        for (ano,) in q_vendas.all():
            if ano:
                anos_disponiveis.add(int(ano))

        # Buscar anos distintos com produtos
        q_produtos = db.session.query(
            func.distinct(extract('year', Produto.data_chegada))
        ).filter(Produto.data_chegada.isnot(None))
        if eid is not None:
            q_produtos = q_produtos.filter(Produto.empresa_id == eid)
        for (ano,) in q_produtos.all():
            if ano:
                anos_disponiveis.add(int(ano))
    except Exception:
        pass
    
    # Ordenar anos (mais recente primeiro)
    anos_disponiveis = sorted(anos_disponiveis, reverse=True)
    
    return {
        'ano_ativo': ano_ativo,
        'anos_disponiveis': anos_disponiveis
    }


@app.context_processor
def injetar_datas():
    """Disponibiliza hoje e ontem (fuso Brasil) em todos os templates para destaque visual por data."""
    try:
        hoje = date.today()
        ontem = hoje - timedelta(days=1)
        return dict(hoje=hoje, ontem=ontem)
    except Exception:
        hoje = date.today()
        return dict(hoje=hoje, ontem=hoje - timedelta(days=1))


def _contar_cobrancas_pendentes_visiveis(empresa_id=None, ano=None, quando='vencidos'):
    """Conta pedidos vencidos com as mesmas regras de ``listar_vendas?filtro_vencidos=1``.

    Entram boleto, cheque, dinheiro e PIX (e qualquer outra forma com data)
    quando o pedido está PENDENTE ou PARCIAL e ``data_vencimento`` é anterior
    a hoje. ``quando='hoje'`` conta o que vence no dia, fora desse filtro.

    Diferenças históricas que geravam inconsistência (ex.: alerta 5 vs tabela 4):
    - A notificação contava **vendas** individuais; a tabela lista **pedidos**
      agrupados (cliente+NF+data / consumidor final).
    - A aba Geral da listagem inclui todos os tipos de produto. Esta contagem
      segue a mesma regra (não exclui Bacalhau nem outro tipo).
    - A listagem resolve ``data_vencimento`` via Documento (caminho_boleto)
      quando a venda não tem a data; o caminho admin antigo ignorava isso.
    - A situacao efetiva é a do **pedido agregado**, não a de cada linha.

    Performance (P0 — laudo de crash intermitente em páginas não relacionadas,
    ex. ``/clientes/editar``): esta função roda a cada 60s, em cache de sessão,
    para todo usuário com ``notifica_boletos=True`` (default) em QUALQUER
    página HTML cheia — não só em Vendas. A versão anterior carregava TODAS
    as vendas do ano corrente como objetos ORM (``joinedload(Venda.cliente)``)
    e reagrupava/somava tudo em Python, o que podia significar milhares de
    linhas materializadas na memória do worker a cada minuto, prendendo um
    dos (poucos) workers do Gunicorn e derrubando requisições concorrentes.
    Agora a soma/contagem por pedido é feita via agregação SQL (``func.sum``/
    ``func.min`` + ``GROUP BY``) — nenhuma instância de ``Venda`` é criada; o
    Python só itera sobre os grupos resultantes (pedidos), não sobre as vendas.

    Multi-tenant: restringe ao tenant atual. MASTER (sem empresa_id) recebe 0.
    """
    try:
        from services.query_utils import filtro_ano_data_venda

        hoje = get_hoje_brasil()
        if ano is None:
            ano_ativo = session.get('ano_ativo', datetime.now().year)
        else:
            ano_ativo = int(ano)
        eid = empresa_id if empresa_id is not None else empresa_id_atual()
        if eid is None:
            return 0

        _ano_ini, _ano_fim = filtro_ano_data_venda(ano_ativo, Venda.data_venda)

        tipo_op_norm = func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA'))
        # Mesma regra de ``linha_e_perda``: só ``tipo_operacao == PERDA``
        # fica fora. A venda irmã (PENDENTE, boleto) continua na contagem.
        eh_perda = tipo_op_norm == 'PERDA'

        # Mesma regra de "consumidor final" usada no agrupamento de pedidos
        # da listagem: CNPJ nulo/vazio/"0"/"00000000000000".
        is_consumidor_final = or_(
            Cliente.cnpj.is_(None),
            Cliente.cnpj.in_(['0', '00000000000000', '']),
        )
        nf_norm = func.coalesce(func.trim(Venda.nf), '')
        avulso_norm = func.upper(func.coalesce(func.trim(Venda.cliente_avulso), ''))
        # Discriminador único do pedido: NF para clientes normais, "avulso"
        # para consumidor final — replica exatamente a chave de agrupamento
        # em Python que existia antes (evita misturar pedidos diferentes).
        discriminador_pedido = case(
            (is_consumidor_final, avulso_norm),
            else_=nf_norm,
        )

        valor_financeiro = case((eh_perda, 0), else_=(Venda.preco_venda * Venda.quantidade_venda))
        pago_financeiro = case((eh_perda, 0), else_=func.coalesce(Venda.valor_pago, 0))
        eh_financeira = case((eh_perda, 0), else_=1)
        nao_pago_financeira = case(
            (
                and_(~eh_perda, func.upper(func.coalesce(Venda.situacao, '')) != 'PAGO'),
                1,
            ),
            else_=0,
        )

        # Agregação 100% no banco: uma linha por pedido (grupo), não por venda.
        # Vencimento e caminho ignoram linha de PERDA (tipo_operacao).
        # A data da quebra não pode esconder o vencimento da venda.
        dv_venda = case((eh_perda, None), else_=Venda.data_vencimento)
        caminho_venda = case(
            (
                or_(
                    eh_perda,
                    func.trim(func.coalesce(Venda.caminho_boleto, '')) == '',
                ),
                None,
            ),
            else_=Venda.caminho_boleto,
        )
        grupos = (
            db.session.query(
                func.sum(valor_financeiro).label('total_valor'),
                func.sum(pago_financeiro).label('total_pago'),
                func.sum(eh_financeira).label('qtd_financeiras'),
                func.sum(nao_pago_financeira).label('qtd_nao_pago'),
                func.min(dv_venda).label('dv_direto'),
                func.min(caminho_venda).label('caminho_repr'),
            )
            .select_from(Venda)
            .join(Cliente, Venda.cliente_id == Cliente.id)
            .filter(
                Venda.empresa_id == eid,
                _ano_ini, _ano_fim,
            )
            .group_by(
                Venda.cliente_id,
                Venda.data_venda,
                Venda.empresa_faturadora,
                is_consumidor_final,
                discriminador_pedido,
            )
            .all()
        )

        if not grupos:
            return 0

        total = 0
        pendentes_sem_dv_direto = []  # caminhos_boleto que precisam do fallback via Documento

        for g in grupos:
            qtd_financeiras = int(g.qtd_financeiras or 0)
            if qtd_financeiras == 0:
                continue

            total_valor_financeiro = float(g.total_valor or 0)
            total_pago_financeiro = float(g.total_pago or 0)
            todas_pagas = int(g.qtd_nao_pago or 0) == 0

            if todas_pagas or (
                total_valor_financeiro > 0
                and total_pago_financeiro >= total_valor_financeiro - 0.01
            ):
                situacao_pedido = 'PAGO'
            elif total_pago_financeiro > 0.01:
                situacao_pedido = 'PARCIAL'
            else:
                situacao_pedido = 'PENDENTE'

            if situacao_pedido not in ('PENDENTE', 'PARCIAL'):
                continue

            if g.dv_direto is not None:
                conta = (
                    g.dv_direto == hoje
                    if quando == 'hoje'
                    else g.dv_direto < hoje
                )
                if conta:
                    total += 1
            elif g.caminho_repr and str(g.caminho_repr).strip():
                pendentes_sem_dv_direto.append(g.caminho_repr)

        # Fallback em lote (uma única query) para pedidos sem data_vencimento
        # direta na venda, mas com um boleto vinculado (Documento).
        if pendentes_sem_dv_direto:
            em_request = False
            eid_sessao = None
            try:
                from flask import has_request_context
                em_request = has_request_context()
                if em_request:
                    eid_sessao = empresa_id_atual()
            except Exception:
                em_request = False
                eid_sessao = None
            if em_request and (empresa_id is None or eid_sessao == eid):
                docs_base = query_documentos_tenant()
            else:
                docs_base = Documento.query.filter(
                    or_(Documento.empresa_id == eid, Documento.empresa_id.is_(None))
                )
            docs_boleto = docs_base.with_entities(
                Documento.caminho_arquivo, Documento.data_vencimento
            ).filter(Documento.caminho_arquivo.in_(pendentes_sem_dv_direto)).all()
            venc_por_caminho = {
                d.caminho_arquivo: d.data_vencimento
                for d in docs_boleto
                if d.data_vencimento is not None
            }
            for caminho in pendentes_sem_dv_direto:
                dv = venc_por_caminho.get(caminho)
                if dv is None:
                    continue
                conta_doc = dv == hoje if quando == 'hoje' else dv < hoje
                if conta_doc:
                    total += 1

        return total
    except Exception:
        return 0


@app.context_processor
def inject_permissoes_usuario():
    """Expõe ``usuario_pode(modulo)`` nos templates Jinja2."""

    def usuario_pode(modulo):
        try:
            if not current_user.is_authenticated:
                return False
            nivel = getattr(current_user, 'nivel_acesso', None) or (current_user.role or 'user')
            if nivel in ('admin', 'master'):
                return True
            return modulo in current_user.get_permissoes()
        except Exception:
            return False

    def usuario_acesso_total():
        try:
            return current_user.is_authenticated and usuario_tem_acesso_total(current_user)
        except Exception:
            return False

    return dict(usuario_pode=usuario_pode, usuario_acesso_total=usuario_acesso_total)


@app.context_processor
def inject_onesignal_config():
    """Expõe App ID / Safari Web ID do OneSignal nos templates (nunca a REST key)."""
    return {
        'onesignal_app_id': (app.config.get('ONESIGNAL_APP_ID') or os.environ.get('ONESIGNAL_APP_ID') or '').strip(),
        'onesignal_safari_web_id': (
            app.config.get('ONESIGNAL_SAFARI_WEB_ID')
            or os.environ.get('ONESIGNAL_SAFARI_WEB_ID')
            or ''
        ).strip(),
    }


@app.context_processor
def inject_session_timeout_config():
    """Limites de expiração de sessão para templates e JS (por tenant)."""
    if not current_user.is_authenticated:
        return {}
    try:
        config = get_config()
        return {
            'timeout_inatividade_min': config.timeout_inatividade_min_efetivo(),
            'timeout_sessao_max_horas': config.timeout_sessao_max_horas_efetivo(),
        }
    except Exception:
        return {
            'timeout_inatividade_min': Configuracao.TIMEOUT_INATIVIDADE_PADRAO_MIN,
            'timeout_sessao_max_horas': Configuracao.TIMEOUT_SESSAO_PADRAO_HORAS,
        }


@app.context_processor
def injetar_alertas():
    """Disponibiliza alertas_sistema em todos os templates.

    Optimização C2: o cálculo pesado só é chamado em requisições HTML de
    páginas completas (não em XHR/API/estáticos). O resultado é guardado na
    sessão Flask com TTL de 60 s para não repetir a query em cliques rápidos.

    Fonte única: ``services.notificacoes_pendencias`` (respeita os 3 toggles
    de boletos / radar / logística).
    """
    alertas = []
    try:
        if not current_user.is_authenticated:
            return dict(alertas_sistema=alertas)

        # Não executar em chamadas AJAX/API (reduz carga em requisições frequentes).
        is_ajax = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.args.get('ajax') == '1'
        )
        if is_ajax:
            return dict(alertas_sistema=alertas)

        prefs_ativas = (
            getattr(current_user, 'notifica_boletos', False)
            or getattr(current_user, 'notifica_radar', False)
            or getattr(current_user, 'notifica_logistica', False)
        )
        if not prefs_ativas:
            return dict(alertas_sistema=alertas)

        _cache_key = '_alertas_pendencias_ts_v1'
        _cache_val = '_alertas_pendencias_val_v1'
        _agora = datetime.now().timestamp()
        _ts = session.get(_cache_key, 0)

        if _agora - _ts > 60:
            from services.notificacoes_pendencias import montar_alertas_pendencias
            alertas = montar_alertas_pendencias(current_user, incluir_links=True)
            # Sessão Flask só serializa tipos simples — strip para dicts leves.
            alertas_sessao = [
                {
                    'id': a['id'],
                    'titulo': a['titulo'],
                    'mensagem': a['mensagem'],
                    'cor_border': a.get('cor_border', 'border-red-500'),
                    'cor_text': a.get('cor_text', 'text-red-600'),
                    'link': a.get('link'),
                }
                for a in alertas
            ]
            session[_cache_key] = _agora
            session[_cache_val] = alertas_sessao
            alertas = alertas_sessao
        else:
            alertas = session.get(_cache_val, []) or []
    except Exception:
        alertas = []
    return dict(alertas_sistema=alertas)


@app.route('/alterar_ano/<int:ano>', methods=['POST'])
@login_required
def alterar_ano(ano):
    """Altera o ano ativo na sessão e redireciona de volta."""
    ano_atual = datetime.now().year
    # Validar ano (permitir de 2020 até ano_atual + 2)
    if 2020 <= ano <= ano_atual + 2:
        session['ano_ativo'] = ano
        flash(f'Ano alterado para {ano}.', 'success')
    else:
        flash(f'Ano inválido: {ano}', 'error')
    
    # Redirecionar de volta para a página anterior ou dashboard
    referrer = request.referrer
    if referrer and _is_safe_next_url(referrer):
        return redirect(referrer)
    return redirect(url_for('dashboard.dashboard'))


def admin_required(f):
    """Redireciona para o dashboard com aviso se o usuário não for admin."""
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))
        if not current_user.is_admin():
            flash('Acesso restrito ao Administrador.', 'warning')
            return redirect(url_for('dashboard.dashboard'))
        return f(*args, **kwargs)
    return wrapped


# ============================================================
# MULTI-TENANT — Fase 2
# ============================================================
# Contrato:
#   * empresa_id_atual()   -> int | None
#   * master_required(f)   -> decorator: permite APENAS perfil MASTER
#   * tenant_required(f)   -> decorator: exige empresa_id no usuario;
#                              MASTER eh redirecionado para o painel.
#   * query_tenant(Model)  -> Model.query filtrado por empresa_id do usuario.
#
# Regra de UX definida na Fase 2:
#   MASTER so opera em /master-admin e rotas correlatas. Ao tentar acessar
#   rotas operacionais (produtos, vendas, caixa, etc.), eh redirecionado
#   de volta ao painel. DONO e FUNCIONARIO so veem dados do seu tenant.

def empresa_id_atual():
    """Retorna o empresa_id do usuario logado (ou None).

    NUNCA deve ser chamado por usuario MASTER dentro de rotas operacionais:
    o decorator tenant_required ja faz essa guarda antes de a query rodar.
    """
    if not current_user.is_authenticated:
        return None
    return getattr(current_user, 'empresa_id', None)


def master_required(f):
    """Restringe acesso a usuarios com perfil=MASTER (super admin do SaaS)."""
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))
        if not getattr(current_user, 'is_master', lambda: False)():
            # Nao expomos 404/403 especifico: flash neutro para nao vazar
            # a existencia do painel master para contas comuns.
            flash('Acesso restrito.', 'warning')
            return redirect(url_for('dashboard.dashboard'))
        return f(*args, **kwargs)
    return wrapped


def tenant_required(f):
    """Exige usuario logado com empresa_id definido.

    * Usuario MASTER eh redirecionado para o painel /master-admin
      (MASTER nao opera rotas comuns).
    * Usuario sem empresa_id (edge case de dados corrompidos) eh
      deslogado com flash de erro.
    """
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('auth.login'))
        if getattr(current_user, 'is_master', lambda: False)():
            return redirect(url_for('master.master_admin'))
        if not getattr(current_user, 'empresa_id', None):
            flash(
                'Seu usuario nao esta vinculado a nenhuma empresa. '
                'Contate o administrador.',
                'error',
            )
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return wrapped


def usuario_tem_acesso_total(user):
    """Atalho para ``Usuario.tem_acesso_total()`` com guarda de None."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    fn = getattr(user, 'tem_acesso_total', None)
    return fn() if callable(fn) else False


def usuario_tem_permissao(user, modulo):
    """Verifica permissão granular de módulo para o usuário."""
    if user is None or not getattr(user, 'is_authenticated', False):
        return False
    fn = getattr(user, 'tem_permissao', None)
    return fn(modulo) if callable(fn) else False


def _checar_permissao_ou_redirecionar(modulo):
    """Usado em ``before_request`` dos blueprints. Retorna response se bloqueado."""
    if not current_user.is_authenticated:
        return None
    if usuario_tem_acesso_total(current_user) or usuario_tem_permissao(current_user, modulo):
        return None
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify(ok=False, mensagem='Acesso não autorizado a este módulo.'), 403
    flash('Você não tem permissão para acessar este módulo.', 'warning')
    destino = _pos_login_landing(current_user)
    return redirect(destino or url_for('auth.login'))


def requer_permissao(modulo):
    """Decorator: exige permissão de módulo (admin/MASTER passam automaticamente)."""
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('auth.login'))
            if usuario_tem_acesso_total(current_user) or usuario_tem_permissao(current_user, modulo):
                return f(*args, **kwargs)
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
                return jsonify(ok=False, mensagem='Acesso não autorizado a este módulo.'), 403
            flash('Você não tem permissão para acessar este módulo.', 'warning')
            destino = _pos_login_landing(current_user)
            return redirect(destino or url_for('auth.login'))
        return wrapped
    return decorator


def query_tenant(model):
    """Retorna um Query ja filtrado por empresa_id do usuario atual.

    Uso:
        produtos = query_tenant(Produto).all()
        cliente = query_tenant(Cliente).filter_by(id=id).first_or_404()

    Deve ser usado SEMPRE em rotas operacionais ao inves de Model.query.
    Em rotas que ja usam `tenant_required`, o empresa_id eh garantido.
    """
    eid = empresa_id_atual()
    if eid is None:
        # Com tenant_required aplicado isto nunca ocorre em rotas protegidas;
        # para scripts/jobs sem request context retornamos None para forcar
        # erro explicito ao inves de vazar dados.
        return model.query.filter(db.false())
    return model.query.filter_by(empresa_id=eid)


def query_documentos_tenant():
    """Atalho semântico para `query_tenant(Documento)` — usar em rotas que
    listam/filtram documentos do próprio tenant após a auditoria P0 (A2).

    Garante que QUALQUER consulta sobre Documento numa rota operacional
    seja restrita ao empresa_id do usuário atual.
    """
    return query_tenant(Documento)


def _is_safe_next_url(target):
    """Evita open redirect: só permite redirecionamentos internos para o mesmo host."""
    if not target:
        return False
    ref_url = urllib.parse.urlparse(request.host_url)
    test_url = urllib.parse.urlparse(urllib.parse.urljoin(request.host_url, target))
    return test_url.scheme in ('http', 'https') and ref_url.netloc == test_url.netloc


def _empresa_id_para_documento(venda_id=None, fallback_user_id=None):
    """Resolve o `empresa_id` que deve ser gravado num novo Documento.

    Ordem de prioridade:
        1. `current_user.empresa_id` se houver request autenticada (caminho
           normal: rotas operacionais com @tenant_required).
        2. Empresa da Venda à qual o documento será vinculado (cobre o
           pipeline de processamento de PDFs que pode rodar fora do tenant
           do uploader — ex.: bot/cron usando user_id_forcado).
        3. Empresa do `fallback_user_id` (caminho de scripts/bots que
           passam um usuário canônico do tenant).
        4. Primeira Empresa ativa cadastrada (último recurso para
           preservar o dado histórico em vez de criar Documento órfão).

    Returns:
        int | None: empresa_id resolvido; None apenas em ambientes vazios
        (sem nenhuma Empresa cadastrada) — caso defensivo.
    """
    eid = None
    try:
        if getattr(current_user, 'is_authenticated', False):
            eid = getattr(current_user, 'empresa_id', None)
    except Exception:
        eid = None
    if eid:
        return int(eid)
    if venda_id:
        try:
            v = Venda.query.with_entities(Venda.empresa_id).filter_by(id=int(venda_id)).first()
            if v and v.empresa_id:
                return int(v.empresa_id)
        except Exception:
            db.session.rollback()
    if fallback_user_id:
        try:
            u = Usuario.query.with_entities(Usuario.empresa_id).filter_by(id=int(fallback_user_id)).first()
            if u and u.empresa_id:
                return int(u.empresa_id)
        except Exception:
            db.session.rollback()
    try:
        empresa = Empresa.query.filter_by(ativo=True).order_by(Empresa.id.asc()).first()
        if empresa:
            return int(empresa.id)
    except Exception:
        db.session.rollback()
    return None


def _e_admin_tenant():
    """True se o usuário atual é admin DENTRO do próprio tenant.

    Inclui MASTER (admin global do SaaS) e DONO da empresa atual. NÃO confere
    nada cross-tenant: para isso, combine com `_mesmo_tenant(recurso)` ou use
    `query_tenant()`.

    Use este helper em rotas que ANTES contavam com `current_user.is_admin()`
    para liberar visões/operações administrativas DO TENANT (relatórios,
    fast-paths SQL, listagens completas dentro do tenant). Após a auditoria,
    `is_admin()` virou MASTER-only; este helper preserva o comportamento
    administrativo do DONO sem reabrir a brecha cross-tenant.
    """
    if not getattr(current_user, 'is_authenticated', False):
        return False
    if getattr(current_user, 'is_master', lambda: False)():
        return True
    return getattr(current_user, 'is_dono', lambda: False)()


def _mesmo_tenant(recurso):
    """Compara o empresa_id do recurso com o empresa_id do usuário atual.

    Multi-tenant guard: a checagem PRIMORDIAL antes de qualquer outra regra
    de permissão por recurso. Se o recurso pertence a outra empresa, bloqueia
    imediatamente — nem mesmo um DONO consegue tocar dados de tenant alheio.

    Regras:
        * recurso é None ............... retorna False (defensivo).
        * recurso.empresa_id é None .... retorna True (legado órfão; será
          adotado pela própria operação ou tratado pelos helpers seed).
        * empresa_id bate com usuário .. retorna True.
        * caso contrário ............... retorna False (cross-tenant).
    """
    if recurso is None:
        return False
    eid_recurso = getattr(recurso, 'empresa_id', None)
    if eid_recurso is None:
        # Legado pré-multi-tenant: deixa passar; criação/migration popula depois.
        return True
    eid_usuario = getattr(current_user, 'empresa_id', None)
    if eid_usuario is None:
        return False
    return int(eid_recurso) == int(eid_usuario)


def _usuario_pode_gerenciar_documento(documento):
    """Permissão por recurso para Documento, blindada por tenant.

    Ordem de checagem (Fase 2 — pós auditoria P0):
        1. MASTER do SaaS: passe livre (única exceção global).
        2. Documento de OUTRA empresa: bloqueio imediato. Nem DONO de tenant
           alheio toca aqui — `is_admin()` agora só é True para MASTER.
        3. Dono/Funcionário do mesmo tenant:
              - DONO da empresa: pode gerenciar qualquer documento do tenant.
              - FUNCIONARIO: só gerencia documentos próprios (usuario_id) ou
                documentos órfãos (sem usuario_id) para preservar o fluxo
                operacional legado.
    """
    if documento is None:
        return False
    # 1) MASTER passa livre.
    if getattr(current_user, 'is_master', lambda: False)():
        return True
    # 2) Guard cross-tenant: bloqueia ANTES de qualquer outra checagem.
    if not _mesmo_tenant(documento):
        return False
    # 3) DONO do tenant gerencia tudo dentro da própria empresa.
    if getattr(current_user, 'is_dono', lambda: False)():
        return True
    # 4) FUNCIONARIO: ownership explícito ou documento órfão (legado).
    uid = getattr(current_user, 'id', None)
    dono_doc = getattr(documento, 'usuario_id', None)
    return dono_doc == uid or dono_doc is None


def _usuario_pode_gerenciar_venda(venda):
    """Permissão por recurso para Venda, blindada por tenant.

    Mesma ordem do `_usuario_pode_gerenciar_documento`:
        1. MASTER passa livre.
        2. Venda de outra empresa => bloqueio imediato.
        3. DONO do tenant => libera tudo dentro do próprio tenant.
        4. FUNCIONARIO => libera se for venda órfã (sem documentos com dono)
           ou se houver documento explicitamente associado a ele.
    """
    if venda is None:
        return False
    # 1) MASTER.
    if getattr(current_user, 'is_master', lambda: False)():
        return True
    # 2) Guard cross-tenant.
    if not _mesmo_tenant(venda):
        return False
    # 3) DONO do tenant: livre dentro da própria empresa.
    if getattr(current_user, 'is_dono', lambda: False)():
        return True
    # 4) FUNCIONARIO: regra de ownership operacional via documentos.
    uid = getattr(current_user, 'id', None)
    docs = getattr(venda, 'documentos', None) or []
    if not docs:
        # Legado: venda antiga sem vínculo de documento dentro do mesmo tenant.
        return True
    if any(getattr(d, 'usuario_id', None) == uid for d in docs):
        return True
    return all(getattr(d, 'usuario_id', None) is None for d in docs)


def _assumir_ownership_venda_orfa(venda):
    """Em vendas órfãs, atribui ao usuário atual os documentos sem dono."""
    if venda is None or _e_admin_tenant():
        return 0
    docs = getattr(venda, 'documentos', None) or []
    uid = getattr(current_user, 'id', None)
    atualizados = 0
    for doc in docs:
        if getattr(doc, 'usuario_id', None) is None:
            doc.usuario_id = uid
            atualizados += 1
    return atualizados


def _resposta_sem_permissao():
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify(ok=False, mensagem='Acesso negado.'), 403
    return "Forbidden", 403


def _produto_com_lock(produto_id):
    """Busca produto com lock pessimista para evitar corrida de estoque."""
    return query_tenant(Produto).filter(Produto.id == int(produto_id)).with_for_update().first()


def _public_id_cloudinary_from_url(url):
    """Extrai public_id de uma URL do Cloudinary (fallback legado)."""
    try:
        parsed = urllib.parse.urlparse(url or '')
        path = (parsed.path or '').strip('/')
        marker = '/upload/'
        if marker not in path:
            return None
        tail = path.split(marker, 1)[1]
        parts = tail.split('/')
        if parts and re.match(r'^v\d+$', parts[0]):
            parts = parts[1:]
        if not parts:
            return None
        joined = '/'.join(parts)
        return re.sub(r'\.[A-Za-z0-9]+$', '', joined)
    except Exception:
        return None


def _deletar_cloudinary_seguro(public_id=None, url=None, resource_type='image'):
    """Tenta deletar recurso no Cloudinary sem interromper a transação."""
    pid = (public_id or '').strip() or _public_id_cloudinary_from_url(url)
    if not pid:
        return False
    if not (os.environ.get('CLOUDINARY_URL') or app.config.get('CLOUDINARY_URL')):
        return False
    try:
        cloudinary.uploader.destroy(pid, resource_type=resource_type, timeout=_EXTERNAL_TIMEOUT)
        return True
    except Exception as ex:
        app.logger.error(f"Aviso: falha ao deletar Cloudinary ({pid}): {ex}")
        return False


def _resolver_caminho_documento_seguro(subpasta, nome_arquivo):
    """Monta caminho absoluto seguro dentro de documentos_entrada/<subpasta>."""
    base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'documentos_entrada')
    base_permitida = os.path.normpath(os.path.join(base_dir, subpasta))
    candidato = os.path.normpath(os.path.join(base_permitida, nome_arquivo or ''))
    if not (candidato == base_permitida or candidato.startswith(base_permitida + os.sep)):
        return None
    return candidato


def popular_fornecedores_iniciais():
    fornecedores_padrao = ['ARMAZEM LACERDA', 'PATY', 'DESTAK', 'SERVE BEM']
    houve_insercao = False
    for nome in fornecedores_padrao:
        nome_norm = str(nome or '').strip().upper()
        if not nome_norm:
            continue
        if not Fornecedor.query.filter(func.upper(Fornecedor.nome) == nome_norm).first():
            kwargs = {'nome': nome_norm}
            if nome_norm == 'ARMAZEM LACERDA':
                kwargs['razao_social'] = RAZAO_ARMAZEM_LACERDA
                kwargs['cnpj'] = CNPJ_ARMAZEM_LACERDA
            db.session.add(Fornecedor(**kwargs))
            houve_insercao = True
    # Garante CNPJ/razão da Armazém Lacerda em cadastros já existentes
    try:
        for f in Fornecedor.query.filter(
            func.upper(Fornecedor.nome).like('%ARMAZEM%LACERDA%')
        ).all():
            mudou = False
            if not (f.cnpj or '').strip():
                f.cnpj = CNPJ_ARMAZEM_LACERDA
                mudou = True
            if not (f.razao_social or '').strip():
                f.razao_social = RAZAO_ARMAZEM_LACERDA
                mudou = True
            if mudou:
                houve_insercao = True
    except Exception:
        pass
    if houve_insercao:
        db.session.commit()


def _corrigir_boleto_armazem_lacerda_nf28416():
    """Idempotente: corrige fila com NF='2027' do boleto Armazém Lacerda NF28416.

    O fallback antigo lia o ano do prefixo ``2027-01-07_`` no nome do arquivo
    e o OCR do PDF rasterizado não preenchia valor/vencimento. Dados reais
    enviados pelo bot: NF 28416 | R$ 65.850,00 | vencimento 2027-01-07.
    """
    marcador = 'ARMAZEM_LACERDA_LTDA_NF28416'
    docs = Documento.query.filter(
        db.or_(
            Documento.caminho_arquivo.ilike(f'%{marcador}%'),
            Documento.url_arquivo.ilike(f'%{marcador}%'),
        )
    ).all()
    if not docs:
        return 0
    corrigidos = 0
    for doc in docs:
        nf_atual = (doc.numero_nf or doc.nf_extraida or '').strip()
        precisa_nf = (not nf_atual) or nf_atual == '2027' or _nf_parece_ano_calendario(nf_atual)
        precisa_valor = doc.valor is None
        precisa_venc = doc.data_vencimento is None
        if not (precisa_nf or precisa_valor or precisa_venc):
            continue
        if precisa_nf:
            doc.numero_nf = '28416'
            doc.nf_extraida = '28416'
        if precisa_valor:
            doc.valor = 65850.00
        if precisa_venc:
            doc.data_vencimento = date(2027, 1, 7)
        if not (doc.razao_social or '').strip():
            doc.razao_social = RAZAO_ARMAZEM_LACERDA
        corrigidos += 1
    if corrigidos:
        db.session.commit()
        app.logger.info(
            '[bootstrap] Corrigidos %s documento(s) Armazém Lacerda NF28416 '
            '(numero_nf=28416, valor=65850.00, venc=2027-01-07).',
            corrigidos,
        )
    return corrigidos


# Bootstrap do banco: NÃO executa na importação se SKIP_DB_BOOTSTRAP=1
# (usado por scripts_seed/migrate_recreate_db.py e scripts_dev/criar_master.py).
if not os.environ.get('SKIP_DB_BOOTSTRAP'):
    with app.app_context():
        db.create_all()
        inspector = inspect(db.engine)
        colunas_cache = {}

        def _colunas_tabela(nome_tabela):
            """Retorna set de colunas da tabela (com cache local)."""
            if nome_tabela not in colunas_cache:
                colunas_cache[nome_tabela] = {c['name'] for c in inspector.get_columns(nome_tabela)}
            return colunas_cache[nome_tabela]

        def _adicionar_coluna_se_ausente(nome_tabela, nome_coluna, ddl_coluna):
            """Adiciona coluna apenas quando ausente (compatível SQLite/PostgreSQL)."""
            if nome_coluna in _colunas_tabela(nome_tabela):
                return False
            db.session.execute(text(f'ALTER TABLE {nome_tabela} ADD COLUMN {nome_coluna} {ddl_coluna}'))
            db.session.commit()
            # Atualiza cache local após alteração
            colunas_cache[nome_tabela].add(nome_coluna)
            return True

        # Migração: modo de operação do fornecedor (ESTOQUE / PEDIDO).
        # Fornecedores já existentes ficam como ESTOQUE para não mudar o fluxo atual.
        try:
            try:
                _adicionar_coluna_se_ausente(
                    'fornecedores',
                    'modelo_operacao',
                    "VARCHAR(20) NOT NULL DEFAULT 'ESTOQUE'",
                )
            except (OperationalError, Exception):
                db.session.rollback()
                _adicionar_coluna_se_ausente(
                    'fornecedores',
                    'modelo_operacao',
                    "VARCHAR(20) DEFAULT 'ESTOQUE'",
                )
            db.session.execute(text(
                "UPDATE fornecedores SET modelo_operacao = 'ESTOQUE' "
                "WHERE modelo_operacao IS NULL OR TRIM(modelo_operacao) = ''"
            ))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            popular_fornecedores_iniciais()
        except Exception:
            db.session.rollback()

        try:
            _adicionar_coluna_se_ausente('produtos', 'preco_venda_alvo', 'NUMERIC(10,2)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: adicionar quantidade_entrada e popular com estoque_atual existente
        try:
            _adicionar_coluna_se_ausente('produtos', 'quantidade_entrada', 'INTEGER DEFAULT 0')
            db.session.execute(text('UPDATE produtos SET quantidade_entrada = estoque_atual WHERE quantidade_entrada = 0 OR quantidade_entrada IS NULL'))
            db.session.commit()
        except (OperationalError, Exception):
            try:
                db.session.execute(text('UPDATE produtos SET quantidade_entrada = estoque_atual WHERE quantidade_entrada = 0 OR quantidade_entrada IS NULL'))
                db.session.commit()
            except Exception:
                db.session.rollback()
        # Migração: quantidade_devolvida em produtos (rastro de devolução ao fornecedor)
        try:
            _adicionar_coluna_se_ausente('produtos', 'quantidade_devolvida', 'INTEGER NOT NULL DEFAULT 0')
        except (OperationalError, Exception):
            db.session.rollback()
            # Fallback: alguns SQLites não aceitam NOT NULL sem reescrever a tabela
            try:
                _adicionar_coluna_se_ausente('produtos', 'quantidade_devolvida', 'INTEGER DEFAULT 0')
            except Exception:
                db.session.rollback()
        try:
            db.session.execute(text('UPDATE produtos SET quantidade_devolvida = 0 WHERE quantidade_devolvida IS NULL'))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: garantir tabela documentos (cross-database)
        try:
            Documento.__table__.create(bind=db.engine, checkfirst=True)
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração P0 (Auditoria — A2): adicionar empresa_id em documentos.
        # Faz seed retroativo a partir de Venda; órfãos vão para a primeira
        # empresa existente para preservar o dado histórico sem deixar
        # registros invisíveis em produção. Idempotente.
        try:
            criou_coluna = _adicionar_coluna_se_ausente(
                'documentos', 'empresa_id', 'INTEGER REFERENCES empresas(id)'
            )
        except (OperationalError, Exception):
            db.session.rollback()
            # Fallback para SQLite legado que não aceita REFERENCES inline.
            try:
                criou_coluna = _adicionar_coluna_se_ausente(
                    'documentos', 'empresa_id', 'INTEGER'
                )
            except Exception:
                db.session.rollback()
                criou_coluna = False
        try:
            db.session.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_documentos_empresa_id ON documentos(empresa_id)'
            ))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            # Seed via Venda: documentos vinculados herdam o tenant da Venda.
            db.session.execute(text("""
                UPDATE documentos
                   SET empresa_id = (
                       SELECT v.empresa_id FROM vendas v WHERE v.id = documentos.venda_id
                   )
                 WHERE documentos.empresa_id IS NULL
                   AND documentos.venda_id IS NOT NULL
            """))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            # Órfãos legados: caem no primeiro tenant disponível para
            # preservar o dado. Em produção, cuidar disso manualmente
            # antes de o segundo cliente entrar.
            empresa_fallback = db.session.execute(
                text('SELECT id FROM empresas ORDER BY id ASC LIMIT 1')
            ).scalar()
            if empresa_fallback:
                db.session.execute(text("""
                    UPDATE documentos
                       SET empresa_id = :eid
                     WHERE empresa_id IS NULL
                """), {"eid": int(empresa_fallback)})
                db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: caminho_pdf em vendas (PDF vinculado) — apenas para DBs antigos
        try:
            _adicionar_coluna_se_ausente('vendas', 'caminho_pdf', 'VARCHAR(500)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: caminho_boleto e caminho_nf em vendas
        for col in ('caminho_boleto', 'caminho_nf'):
            try:
                _adicionar_coluna_se_ausente('vendas', col, 'VARCHAR(500)')
            except (OperationalError, Exception):
                db.session.rollback()
        # Desvínculo manual de NF/boleto não pode ser desfeito pela listagem.
        for col in ('heranca_nf_bloqueada', 'heranca_boleto_bloqueada'):
            try:
                _adicionar_coluna_se_ausente(
                    'vendas', col, 'BOOLEAN NOT NULL DEFAULT FALSE',
                )
            except (OperationalError, Exception):
                db.session.rollback()
                try:
                    _adicionar_coluna_se_ausente(
                        'vendas', col, 'BOOLEAN DEFAULT FALSE',
                    )
                except (OperationalError, Exception):
                    db.session.rollback()
        # Índice em vendas.nf para buscas por NF
        try:
            db.session.execute(text('CREATE INDEX IF NOT EXISTS ix_vendas_nf ON vendas(nf)'))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Cache OCR: nf_extraida em documentos (evita re-rodar OCR)
        try:
            _adicionar_coluna_se_ausente('documentos', 'nf_extraida', 'VARCHAR(50)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Valor total extraído do boleto/NF (bot-boleto / OCR)
        try:
            _adicionar_coluna_se_ausente('documentos', 'valor', 'NUMERIC(12,2)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            db.session.execute(text("UPDATE documentos SET nf_extraida = numero_nf WHERE nf_extraida IS NULL AND numero_nf IS NOT NULL"))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: usuario_id em documentos (quem processou/recuperou)
        try:
            _adicionar_coluna_se_ausente('documentos', 'usuario_id', 'INTEGER')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: conteudo_binario em documentos (PDF armazenado no banco)
        try:
            uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
            col_type = 'BYTEA' if 'postgres' in uri.lower() else 'BLOB'
            _adicionar_coluna_se_ausente('documentos', 'conteudo_binario', col_type)
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: url_arquivo e public_id em documentos (Cloudinary)
        for col, col_def in [('url_arquivo', 'VARCHAR(500)'), ('public_id', 'VARCHAR(200)')]:
            try:
                _adicionar_coluna_se_ausente('documentos', col, col_def)
            except (OperationalError, Exception):
                db.session.rollback()
        # Migração: public_id em produto_fotos (Cloudinary)
        try:
            _adicionar_coluna_se_ausente('produto_fotos', 'public_id', 'VARCHAR(200)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: profile_image_url em usuarios (foto de perfil)
        try:
            _adicionar_coluna_se_ausente('usuarios', 'profile_image_url', 'VARCHAR(500)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: nome em usuarios (nome completo/real)
        try:
            _adicionar_coluna_se_ausente('usuarios', 'nome', 'VARCHAR(100)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: email em usuarios
        try:
            _adicionar_coluna_se_ausente('usuarios', 'email', 'VARCHAR(150)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: ultimo_acesso em usuarios (status online / última atividade)
        try:
            _adicionar_coluna_se_ausente('usuarios', 'ultimo_acesso', 'TIMESTAMP')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: session_token em usuarios (invalidação de sessões / force logout)
        try:
            _adicionar_coluna_se_ausente('usuarios', 'session_token', 'VARCHAR(100)')
        except (OperationalError, Exception):
            db.session.rollback()
        # --- MIGRACAO AUTOMATICA: Colunas de notificacao em usuarios (cross-database) ---
        try:
            colunas_notificacao = ('notifica_boletos', 'notifica_radar', 'notifica_logistica', 'notifica_frase')
            adicionadas = []

            for col in colunas_notificacao:
                if _adicionar_coluna_se_ausente('usuarios', col, 'BOOLEAN DEFAULT 1'):
                    adicionadas.append(col)

            if adicionadas:
                app.logger.info(f"Migração: Colunas de notificação adicionadas: {', '.join(adicionadas)}")
            else:
                app.logger.info("Migração: Colunas de notificação já estavam presentes.")
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração notificação (usuarios) falhou: {e}")
        # --- MIGRACAO: horários de disparo das notificações (HH:MM) ---
        try:
            horarios_notif = (
                ('horario_boletos', "VARCHAR(5) DEFAULT '08:00'"),
                ('horario_radar', "VARCHAR(5) DEFAULT '09:00'"),
                ('horario_logistica', "VARCHAR(5) DEFAULT '07:30'"),
                ('horario_frase', "VARCHAR(5) DEFAULT '06:00'"),
            )
            adicionadas_h = []
            for col, tipo in horarios_notif:
                if _adicionar_coluna_se_ausente('usuarios', col, tipo):
                    adicionadas_h.append(col)
            if adicionadas_h:
                app.logger.info(
                    'Migração: colunas de horário de notificação: %s',
                    ', '.join(adicionadas_h),
                )
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração horários notificação (usuarios) falhou: {e}")
        # --- MIGRACAO: OneSignal player/subscription ID ---
        try:
            if _adicionar_coluna_se_ausente('usuarios', 'onesignal_player_id', 'VARCHAR(255)'):
                app.logger.info('Migração: coluna onesignal_player_id adicionada em usuarios.')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração onesignal_player_id (usuarios) falhou: {e}")
        # Migração: permissoes granulares por módulo (JSON em TEXT)
        try:
            import json as _json_perm
            from models import PERMISSOES_PADRAO as _PERM_PADRAO
            if _adicionar_coluna_se_ausente('usuarios', 'permissoes', 'TEXT'):
                padrao_json = _json_perm.dumps(_PERM_PADRAO)
                db.session.execute(
                    text('UPDATE usuarios SET permissoes = :padrao WHERE permissoes IS NULL'),
                    {'padrao': padrao_json},
                )
                db.session.commit()
                app.logger.info('Migração: coluna permissoes adicionada em usuarios.')
        except (OperationalError, Exception) as e:
            db.session.rollback()
            app.logger.error(f"Migração permissoes (usuarios) falhou: {e}")
        # Migração: colunas 2FA (TOTP / Google Authenticator)
        try:
            if _adicionar_coluna_se_ausente('usuarios', 'totp_secret', 'VARCHAR(64)'):
                app.logger.info('Migração: coluna totp_secret adicionada em usuarios.')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração totp_secret (usuarios) falhou: {e}")
        try:
            if _adicionar_coluna_se_ausente('usuarios', 'two_factor_enabled', 'BOOLEAN NOT NULL DEFAULT FALSE'):
                app.logger.info('Migração: coluna two_factor_enabled adicionada em usuarios.')
        except (OperationalError, Exception):
            db.session.rollback()
            try:
                _adicionar_coluna_se_ausente('usuarios', 'two_factor_enabled', 'BOOLEAN DEFAULT 0')
            except Exception as e2:
                db.session.rollback()
                app.logger.error(f"Migração two_factor_enabled (usuarios) falhou: {e2}")
        # Migração: coluna is_root em usuarios (conta raiz protegida)
        try:
            try:
                _adicionar_coluna_se_ausente('usuarios', 'is_root', 'BOOLEAN NOT NULL DEFAULT FALSE')
            except (OperationalError, Exception):
                db.session.rollback()
                _adicionar_coluna_se_ausente('usuarios', 'is_root', 'BOOLEAN DEFAULT 0')
            app.logger.info('Migração: coluna is_root verificada em usuarios.')
        except Exception as _e_root:
            db.session.rollback()
            app.logger.error('Migração is_root (usuarios) falhou: %s', _e_root)
        # Backfill: promove a conta original para is_root=True, apenas uma vez
        # (somente se nenhum registro já tiver is_root = True, garantindo idempotência).
        # Prioridade: username='Jhones' com empresa_id=1; fallback: username='Jhones'
        # com o menor id; assim um renomeio futuro não repromove outra conta.
        try:
            ja_tem_root = db.session.execute(
                text("SELECT 1 FROM usuarios WHERE is_root = TRUE LIMIT 1")
            ).fetchone()
            if not ja_tem_root:
                candidato = db.session.execute(
                    text(
                        "SELECT id FROM usuarios "
                        "WHERE username = 'Jhones' "
                        "ORDER BY CASE WHEN empresa_id = 1 THEN 0 ELSE 1 END, id ASC "
                        "LIMIT 1"
                    )
                ).fetchone()
                if candidato:
                    db.session.execute(
                        text("UPDATE usuarios SET is_root = TRUE WHERE id = :uid"),
                        {'uid': candidato[0]},
                    )
                    db.session.commit()
                    app.logger.info(
                        'Backfill is_root: usuario id=%s promovido a conta raiz.',
                        candidato[0],
                    )
                else:
                    app.logger.info(
                        'Backfill is_root: nenhum usuario Jhones encontrado; '
                        'is_root=TRUE nao atribuido automaticamente.'
                    )
        except Exception as _e_backfill:
            db.session.rollback()
            app.logger.error('Backfill is_root falhou: %s', _e_backfill)
        # Migração: tabela de dispositivos confiáveis (2FA)
        try:
            from models import DispositivoConfiavel as _DC
            _DC.__table__.create(bind=db.engine, checkfirst=True)
            db.session.commit()
            app.logger.info("Migração: tabela dispositivos_confiaveis verificada/criada com sucesso.")
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração dispositivos_confiaveis falhou: {e}")
        # Migração: tabela de inscrições Web Push
        try:
            PushSubscription.__table__.create(bind=db.engine, checkfirst=True)
            db.session.commit()
            app.logger.info("Migração: tabela push_subscriptions verificada/criada com sucesso.")
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Migração push_subscriptions falhou: {e}")
        # Migração: data_vencimento em vendas (vencimento do boleto extraído do PDF)
        try:
            _adicionar_coluna_se_ausente('vendas', 'data_vencimento', 'DATE')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: prazo_dias em vendas (prazo combinado; boleto recalcula no vínculo)
        try:
            criou_prazo = _adicionar_coluna_se_ausente('vendas', 'prazo_dias', 'INTEGER')
            if criou_prazo:
                uri_prazo = app.config.get('SQLALCHEMY_DATABASE_URI', '') or ''
                if uri_prazo.startswith('sqlite'):
                    db.session.execute(text(
                        "UPDATE vendas SET prazo_dias = CAST(julianday(data_vencimento) - julianday(data_venda) AS INTEGER) "
                        "WHERE prazo_dias IS NULL AND data_vencimento IS NOT NULL AND data_venda IS NOT NULL "
                        "AND julianday(data_vencimento) >= julianday(data_venda)"
                    ))
                else:
                    db.session.execute(text(
                        "UPDATE vendas SET prazo_dias = (data_vencimento - data_venda) "
                        "WHERE prazo_dias IS NULL AND data_vencimento IS NOT NULL AND data_venda IS NOT NULL "
                        "AND data_vencimento >= data_venda"
                    ))
                db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Backfill data_vencimento em vendas a partir dos Documentos (boletos) vinculados
        try:
            for v in Venda.query.filter(Venda.caminho_boleto.isnot(None)).filter(Venda.data_vencimento.is_(None)):
                doc = Documento.query.filter_by(caminho_arquivo=v.caminho_boleto).first()
                if doc and doc.data_vencimento:
                    v.aplicar_vencimento_e_prazo(doc.data_vencimento)
            db.session.commit()
        except Exception:
            db.session.rollback()
        # Uma vez: tira data_vencimento que a edição em massa calculou
        # a partir do prazo em cheque/PIX/dinheiro (sem boleto vinculado).
        # Data digitada depois desta limpeza permanece.
        try:
            db.session.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_meta (chave VARCHAR(120) PRIMARY KEY)"
            ))
            db.session.commit()
            _chave_limpa = 'limpa_vencimento_prazo_nao_boleto_v1'
            ja_limpou = db.session.execute(
                text("SELECT 1 FROM schema_meta WHERE chave = :chave"),
                {'chave': _chave_limpa},
            ).first()
            if not ja_limpou:
                uri_limpa = app.config.get('SQLALCHEMY_DATABASE_URI', '') or ''
                if uri_limpa.startswith('sqlite'):
                    _sql_limpa = (
                        "UPDATE vendas SET data_vencimento = NULL "
                        "WHERE data_vencimento IS NOT NULL "
                        "AND prazo_dias IS NOT NULL AND data_venda IS NOT NULL "
                        "AND (caminho_boleto IS NULL OR trim(caminho_boleto) = '') "
                        "AND upper(coalesce(forma_pagamento, '')) NOT LIKE '%BOLETO%' "
                        "AND date(data_vencimento) = date(data_venda, '+' || prazo_dias || ' days')"
                    )
                else:
                    _sql_limpa = (
                        "UPDATE vendas SET data_vencimento = NULL "
                        "WHERE data_vencimento IS NOT NULL "
                        "AND prazo_dias IS NOT NULL AND data_venda IS NOT NULL "
                        "AND (caminho_boleto IS NULL OR trim(caminho_boleto) = '') "
                        "AND upper(coalesce(forma_pagamento, '')) NOT LIKE '%BOLETO%' "
                        "AND data_vencimento = CAST(data_venda + (prazo_dias * INTERVAL '1 day') AS date)"
                    )
                resultado_limpa = db.session.execute(text(_sql_limpa))
                db.session.execute(
                    text("INSERT INTO schema_meta (chave) VALUES (:chave)"),
                    {'chave': _chave_limpa},
                )
                db.session.commit()
                app.logger.info(
                    'Migração: %s venda(s) sem boleto tiveram data_vencimento '
                    'derivada do prazo removida.',
                    getattr(resultado_limpa, 'rowcount', 0),
                )
        except Exception as e_limpa:
            db.session.rollback()
            app.logger.error(
                'Migração limpa_vencimento_prazo_nao_boleto falhou: %s', e_limpa
            )
        # Uma vez, depois da limpeza: PIX, cheque e dinheiro pendentes
        # com prazo e sem vencimento recebem data_venda + prazo_dias.
        # Roda após a limpeza para repor o que ela acabou de esvaziar
        # nos pedidos ainda em aberto. Não repete nas próximas subidas.
        try:
            db.session.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_meta (chave VARCHAR(120) PRIMARY KEY)"
            ))
            db.session.commit()
            _chave_backfill = 'backfill_vencimento_prazo_pix_cheque_dinheiro_v1'
            ja_preencheu = db.session.execute(
                text("SELECT 1 FROM schema_meta WHERE chave = :chave"),
                {'chave': _chave_backfill},
            ).first()
            if not ja_preencheu:
                uri_backfill = app.config.get('SQLALCHEMY_DATABASE_URI', '') or ''
                if uri_backfill.startswith('sqlite'):
                    _sql_backfill = (
                        "UPDATE vendas SET data_vencimento = date(data_venda, '+' || prazo_dias || ' days') "
                        "WHERE data_vencimento IS NULL "
                        "AND prazo_dias > 0 AND data_venda IS NOT NULL "
                        "AND upper(coalesce(situacao, '')) IN ('PENDENTE', 'PARCIAL') "
                        "AND upper(coalesce(tipo_operacao, 'VENDA')) != 'PERDA' "
                        "AND upper(trim(coalesce(forma_pagamento, ''))) IN ('PIX', 'CHEQUE', 'DINHEIRO')"
                    )
                else:
                    _sql_backfill = (
                        "UPDATE vendas SET data_vencimento = CAST(data_venda + (prazo_dias * INTERVAL '1 day') AS date) "
                        "WHERE data_vencimento IS NULL "
                        "AND prazo_dias > 0 AND data_venda IS NOT NULL "
                        "AND upper(coalesce(situacao, '')) IN ('PENDENTE', 'PARCIAL') "
                        "AND upper(coalesce(tipo_operacao, 'VENDA')) != 'PERDA' "
                        "AND upper(trim(coalesce(forma_pagamento, ''))) IN ('PIX', 'CHEQUE', 'DINHEIRO')"
                    )
                resultado_backfill = db.session.execute(text(_sql_backfill))
                db.session.execute(
                    text("INSERT INTO schema_meta (chave) VALUES (:chave)"),
                    {'chave': _chave_backfill},
                )
                db.session.commit()
                app.logger.info(
                    'Migração: %s venda(s) PIX/cheque/dinheiro receberam '
                    'data_vencimento a partir do prazo.',
                    getattr(resultado_backfill, 'rowcount', 0),
                )
        except Exception as e_backfill:
            db.session.rollback()
            app.logger.error(
                'Migração backfill_vencimento_prazo_pix_cheque_dinheiro falhou: %s',
                e_backfill,
            )
        # Verificar se caminho_pdf ainda existe (não foi dropado em migração anterior)
        uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
        tem_caminho_pdf = False
        if uri and uri.startswith("sqlite"):
            colunas_vendas = [r[1] for r in db.session.execute(text('PRAGMA table_info(vendas)')).fetchall()]
            tem_caminho_pdf = 'caminho_pdf' in colunas_vendas
        if tem_caminho_pdf:
            try:
                rp = db.session.execute(text("SELECT id, caminho_pdf FROM vendas WHERE caminho_pdf IS NOT NULL AND trim(caminho_pdf) != ''"))
                for row in rp:
                    vid, path = row[0], (row[1] or '').strip()
                    if not path:
                        continue
                    doc = Documento.query.filter_by(venda_id=vid, caminho_arquivo=path).first()
                    v = Venda.query.get(vid)
                    if not v:
                        continue
                    if doc:
                        if doc.tipo == 'BOLETO':
                            v.caminho_boleto = path
                        else:
                            v.caminho_nf = path
                    else:
                        v.caminho_boleto = path
                db.session.commit()
            except Exception:
                db.session.rollback()
            try:
                db.session.execute(text('ALTER TABLE vendas DROP COLUMN caminho_pdf'))
                db.session.commit()
            except (OperationalError, Exception):
                db.session.rollback()
        # Migração: endereco em clientes (endereço completo para Google Maps)
        try:
            _adicionar_coluna_se_ausente('clientes', 'endereco', 'VARCHAR(255)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: estado em clientes (UF, ex: "PE", "BA")
        # CRÍTICO: sem esta migração o SQLAlchemy inclui clientes.estado no SELECT
        # de joinedload e quebra todas as rotas que carregam objetos Cliente.
        try:
            _adicionar_coluna_se_ausente('clientes', 'estado', 'VARCHAR(2)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: bairro em clientes (rentabilidade por bairro no dashboard)
        try:
            _adicionar_coluna_se_ausente('clientes', 'bairro', 'VARCHAR(100)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: endereço estruturado (CEP / rua / número). ``endereco`` permanece como backup.
        try:
            _adicionar_coluna_se_ausente('clientes', 'cep', 'VARCHAR(20)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('clientes', 'rua', 'VARCHAR(150)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('clientes', 'numero', 'VARCHAR(20)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('clientes', 'inscricao_estadual', 'VARCHAR(50)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Backfill heurístico: ViaCEP grava "LOGRADOURO, NUMERO, BAIRRO, CEP"
        try:
            clientes_sem_bairro = (
                db.session.query(Cliente)
                .filter(
                    or_(Cliente.bairro.is_(None), Cliente.bairro == ''),
                    Cliente.endereco.isnot(None),
                    Cliente.endereco != '',
                )
                .limit(2000)
                .all()
            )
            houve_bairro = False
            for _cli in clientes_sem_bairro:
                partes = [p.strip() for p in str(_cli.endereco or '').split(',') if p.strip()]
                candidato = ''
                if len(partes) >= 4:
                    # penúltimo antes do CEP
                    candidato = partes[-2]
                elif len(partes) == 3:
                    candidato = partes[2]
                # Ignora se parece CEP ou só número
                if candidato and not re.fullmatch(r'[\d.\-\s]+', candidato) and len(candidato) <= 100:
                    _cli.bairro = candidato.upper()[:100]
                    houve_bairro = True
            if houve_bairro:
                db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: status_entrega em vendas (status logístico independente do financeiro)
        try:
            _adicionar_coluna_se_ausente('vendas', 'status_entrega', "VARCHAR(50) DEFAULT 'PENDENTE'")
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            db.session.execute(text("UPDATE vendas SET status_entrega = 'PENDENTE' WHERE status_entrega IS NULL"))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: valor_pago em vendas (abatimento inteligente / pagamento parcial)
        try:
            _adicionar_coluna_se_ausente('vendas', 'valor_pago', 'FLOAT DEFAULT 0.0')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: forma_pagamento em vendas (Dinheiro, Pix, Boleto, Cheque, etc.)
        try:
            _adicionar_coluna_se_ausente('vendas', 'forma_pagamento', 'VARCHAR(50)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: setor em lancamentos_caixa (GERAL/BACALHAU)
        try:
            _adicionar_coluna_se_ausente('lancamentos_caixa', 'setor', "VARCHAR(50) NOT NULL DEFAULT 'GERAL'")
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: cliente_avulso em vendas (identificação quando cliente é "Desconhecido")
        try:
            _adicionar_coluna_se_ausente('vendas', 'cliente_avulso', 'VARCHAR(100)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: tipo_operacao em vendas (VENDA/PERDA)
        try:
            _adicionar_coluna_se_ausente('vendas', 'tipo_operacao', "VARCHAR(20) NOT NULL DEFAULT 'VENDA'")
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: lucro_percentual em vendas (opcional por item)
        try:
            _adicionar_coluna_se_ausente('vendas', 'lucro_percentual', 'NUMERIC(6,2)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: status_envio em lancamentos_caixa (ciclo de vida de cheques)
        try:
            _adicionar_coluna_se_ausente('lancamentos_caixa', 'status_envio', "VARCHAR(20) DEFAULT 'Não Enviado'")
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração P0 (Integridade Financeira): venda_id em lancamentos_caixa.
        # Substitui o vínculo frágil por regex em ``descricao`` ('Venda #N')
        # por uma FK real. Faz backfill automático dos lançamentos
        # históricos extraindo o ID via regex e validando que a venda
        # existe no MESMO ``empresa_id`` (defesa multi-tenant). Idempotente.
        try:
            criou_venda_id = _adicionar_coluna_se_ausente(
                'lancamentos_caixa', 'venda_id', 'INTEGER REFERENCES vendas(id) ON DELETE SET NULL'
            )
        except (OperationalError, Exception):
            db.session.rollback()
            # Fallback SQLite legado (sem REFERENCES inline)
            try:
                criou_venda_id = _adicionar_coluna_se_ausente(
                    'lancamentos_caixa', 'venda_id', 'INTEGER'
                )
            except Exception:
                db.session.rollback()
                criou_venda_id = False
        try:
            db.session.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_lancamentos_caixa_venda_id ON lancamentos_caixa(venda_id)'
            ))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Backfill: percorre lançamentos com venda_id NULL e descrição
        # contendo 'Venda #N'. Só preenche se a venda existir e pertencer
        # ao mesmo empresa_id (segurança multi-tenant).
        try:
            import re as _re_bf
            pendentes = db.session.execute(text(
                "SELECT id, descricao, empresa_id FROM lancamentos_caixa "
                "WHERE venda_id IS NULL AND descricao LIKE 'Venda #%'"
            )).fetchall()
            atualizados = 0
            for row in pendentes:
                lanc_id = row[0]
                descricao = row[1] or ''
                emp_id = row[2]
                m = _re_bf.search(r'Venda #(\d+)', descricao)
                if not m:
                    continue
                try:
                    vid = int(m.group(1))
                except (TypeError, ValueError):
                    continue
                # Valida existência + tenant
                v_exists = db.session.execute(text(
                    'SELECT id FROM vendas WHERE id = :vid AND '
                    '(empresa_id = :eid OR :eid IS NULL OR empresa_id IS NULL)'
                ), {'vid': vid, 'eid': emp_id}).fetchone()
                if not v_exists:
                    continue
                db.session.execute(text(
                    'UPDATE lancamentos_caixa SET venda_id = :vid WHERE id = :lid'
                ), {'vid': vid, 'lid': lanc_id})
                atualizados += 1
            db.session.commit()
            if atualizados:
                app.logger.info(
                    f"Migração P0: {atualizados} lançamentos antigos vinculados a vendas via backfill."
                )
        except (OperationalError, Exception) as _bf_err:
            db.session.rollback()
            app.logger.warning(f"Migração P0 (backfill venda_id): {_bf_err}")
        try:
            db.session.execute(text("UPDATE lancamentos_caixa SET status_envio = 'Não Enviado' WHERE lower(forma_pagamento) LIKE '%cheque%' AND (status_envio IS NULL OR trim(status_envio) = '')"))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: telefone em clientes (WhatsApp / contato)
        try:
            _adicionar_coluna_se_ausente('clientes', 'telefone', 'VARCHAR(20)')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: ativo em clientes (soft delete / inativação)
        try:
            _adicionar_coluna_se_ausente('clientes', 'ativo', 'BOOLEAN NOT NULL DEFAULT TRUE')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: contatos nomeados + segundo telefone em clientes (ex.: "João
        # (Financeiro)" no principal, mais um número/contato alternativo).
        for _col_contato, _ddl_contato in [
            ('nome_contato', 'VARCHAR(100)'),
            ('telefone_secundario', 'VARCHAR(20)'),
            ('nome_contato_secundario', 'VARCHAR(100)'),
        ]:
            try:
                _adicionar_coluna_se_ausente('clientes', _col_contato, _ddl_contato)
            except (OperationalError, Exception):
                db.session.rollback()
        # Migração: latitude/longitude em clientes (cache de geocoding para OSRM)
        try:
            _adicionar_coluna_se_ausente('clientes', 'latitude', 'FLOAT')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('clientes', 'longitude', 'FLOAT')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: endereço do depósito (ponto de partida das rotas logísticas)
        try:
            _adicionar_coluna_se_ausente('configuracoes', 'endereco_deposito', 'VARCHAR(255)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente(
                'configuracoes', 'timeout_inatividade_min', 'INTEGER NOT NULL DEFAULT 15',
            )
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente(
                'configuracoes', 'timeout_sessao_max_horas', 'INTEGER NOT NULL DEFAULT 4',
            )
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: soft-completion de lembretes do calendário
        try:
            _adicionar_coluna_se_ausente('lembretes', 'concluido', 'BOOLEAN NOT NULL DEFAULT FALSE')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: ordem customizada de lembretes (drag & drop iOS)
        try:
            _adicionar_coluna_se_ausente('lembretes', 'ordem', 'INTEGER NOT NULL DEFAULT 0')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: horário, repetição e vínculo da próxima ocorrência
        try:
            _adicionar_coluna_se_ausente('lembretes', 'horario', 'VARCHAR(5)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('lembretes', 'recorrencia', "VARCHAR(20) NOT NULL DEFAULT 'nunca'")
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('lembretes', 'origem_id', 'INTEGER')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: sub-lembretes (parent_id nulo = master; preenchido = filho)
        try:
            _adicionar_coluna_se_ausente('lembretes', 'parent_id', 'INTEGER')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            db.session.execute(text(
                'CREATE INDEX IF NOT EXISTS ix_lembretes_parent_id ON lembretes (parent_id)'
            ))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: tabela de auditoria de ações (log de atividades)
        try:
            LogAtividade.__table__.create(bind=db.engine, checkfirst=True)
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: histórico de logins (auditoria de acesso)
        try:
            HistoricoLogin.__table__.create(bind=db.engine, checkfirst=True)
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('log_atividades', 'arquivo_anexo', 'VARCHAR(500)')
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            if _adicionar_coluna_se_ausente(
                'itens_orcamento',
                'forma_pagamento',
                "VARCHAR(50) DEFAULT 'Pix'",
            ):
                db.session.execute(text(
                    "UPDATE itens_orcamento SET forma_pagamento = 'Pix' "
                    "WHERE forma_pagamento IS NULL OR forma_pagamento = ''"
                ))
                db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        try:
            _adicionar_coluna_se_ausente('itens_orcamento', 'data_vencimento', 'DATE')
        except (OperationalError, Exception):
            db.session.rollback()
        # Migração: empresa_faturadora VARCHAR(20) → VARCHAR(100) para caber
        # qualquer Fornecedor.nome (ex.: nomes longos além de DESTAK/PATY).
        try:
            _uri_emp_fat = app.config.get('SQLALCHEMY_DATABASE_URI', '')
            if _uri_emp_fat.startswith('postgres'):
                db.session.execute(text(
                    'ALTER TABLE vendas ALTER COLUMN empresa_faturadora TYPE VARCHAR(100)'
                ))
                db.session.commit()
        except (OperationalError, ProgrammingError, Exception):
            db.session.rollback()
        # Migração: índices para campos filtráveis (performance em 10k+ registros)
        for idx_sql in [
            'CREATE INDEX IF NOT EXISTS ix_clientes_cnpj ON clientes(cnpj)',
            'CREATE INDEX IF NOT EXISTS ix_vendas_empresa ON vendas(empresa_faturadora)',
            'CREATE INDEX IF NOT EXISTS ix_vendas_forma_pag ON vendas(forma_pagamento)',
            'CREATE INDEX IF NOT EXISTS ix_vendas_status_entrega ON vendas(status_entrega)',
        ]:
            try:
                db.session.execute(text(idx_sql))
                db.session.commit()
            except (OperationalError, Exception):
                db.session.rollback()
        # Migração: UNIQUE global de CNPJ -> UNIQUE composta (empresa_id, cnpj)
        try:
            _uri_cnpj = app.config.get('SQLALCHEMY_DATABASE_URI', '')
            if _uri_cnpj.startswith('postgres'):
                db.session.execute(text(
                    'ALTER TABLE clientes DROP CONSTRAINT IF EXISTS clientes_cnpj_key'
                ))
                db.session.execute(text(
                    'ALTER TABLE clientes ADD CONSTRAINT uq_empresa_cnpj UNIQUE (empresa_id, cnpj)'
                ))
                db.session.commit()
        except (OperationalError, ProgrammingError, Exception):
            db.session.rollback()
        # Migração P0 (laudo de crash em /vendas/editar — Achado #2):
        # editar_venda / _resincronizar_pagamento_venda / _apagar_lancamentos_
        # caixa_por_vendas fazem `descricao LIKE 'Venda #<id> -%'` para achar
        # os lançamentos de uma venda — SEM índice, isso é sequential scan em
        # `lancamentos_caixa`, repetido uma vez por item do pedido, tudo
        # ENQUANTO a transação segura o FOR UPDATE do produto (ver laudo).
        # NÃO trocamos para filtrar por `venda_id` aqui: a maioria dos pontos
        # de criação desses lançamentos em routes/vendas.py e routes/caixa.py
        # ainda não preenche `venda_id` (só routes/clientes.py o faz hoje),
        # então migrar a query quebraria o resync de pagamento para a maior
        # parte do histórico. A correção segura e aditiva é acelerar o
        # próprio LIKE com um índice dedicado. No Postgres, um índice B-tree
        # comum só acelera `LIKE 'prefixo%'` sob collation "C"; para
        # funcionar também sob collations locale-aware (ex.: en_US.UTF-8,
        # comum na Render), é necessário `varchar_pattern_ops` explicitamente.
        try:
            _uri_atual = app.config.get('SQLALCHEMY_DATABASE_URI', '')
            if _uri_atual.startswith('postgres'):
                db.session.execute(text(
                    'CREATE INDEX IF NOT EXISTS ix_lancamentos_caixa_descricao_pattern '
                    'ON lancamentos_caixa (descricao varchar_pattern_ops)'
                ))
            else:
                db.session.execute(text(
                    'CREATE INDEX IF NOT EXISTS ix_lancamentos_caixa_descricao_pattern '
                    'ON lancamentos_caixa (descricao)'
                ))
            db.session.commit()
        except (OperationalError, Exception):
            db.session.rollback()
        # Reparo idempotente: boleto Armazém Lacerda com NF=ano do vencimento
        try:
            _corrigir_boleto_armazem_lacerda_nf28416()
        except (OperationalError, Exception):
            db.session.rollback()
            app.logger.warning(
                '[bootstrap] Falha ao corrigir boleto Armazém Lacerda NF28416',
                exc_info=True,
            )
        # Saneamento único: vendas PAGO com valor_pago nulo/abaixo da face
        # (legado do badge/CSV/edição que marcava situacao sem quitação).
        # Inclui casos como JNS NF 12456 — impede fantasma no extrato.
        try:
            db.session.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_meta (chave VARCHAR(120) PRIMARY KEY)"
            ))
            db.session.commit()
            _chave_heal_pago = 'saneamento_valor_pago_situacao_pago_v1'
            ja_sanou_pago = db.session.execute(
                text("SELECT 1 FROM schema_meta WHERE chave = :chave"),
                {'chave': _chave_heal_pago},
            ).first()
            if not ja_sanou_pago:
                resultado_heal_pago = db.session.execute(text(
                    "UPDATE vendas SET valor_pago = (preco_venda * quantidade_venda) "
                    "WHERE upper(coalesce(situacao, '')) = 'PAGO' "
                    "AND upper(coalesce(tipo_operacao, 'VENDA')) != 'PERDA' "
                    "AND (valor_pago IS NULL OR "
                    "     valor_pago < (preco_venda * quantidade_venda) - 0.01)"
                ))
                db.session.execute(
                    text("INSERT INTO schema_meta (chave) VALUES (:chave)"),
                    {'chave': _chave_heal_pago},
                )
                db.session.commit()
                app.logger.info(
                    'Saneamento: %s venda(s) PAGO com valor_pago dessincronizado '
                    'corrigida(s).',
                    getattr(resultado_heal_pago, 'rowcount', 0),
                )
        except Exception as e_heal_pago:
            db.session.rollback()
            app.logger.error(
                'Saneamento valor_pago/situacao=PAGO falhou: %s', e_heal_pago
            )
        # Saneamento único v2: (a) PENDENTE/PARCIAL já cobertas por
        # valor_pago da própria linha → PAGO; (b) irmãs de pedido cuja
        # SOMA de valor_pago já cobre a face do grupo (NF preenchida) → PAGO.
        # NÃO promove só porque existe uma irmã PAGO — isso apagava saldo
        # legítimo de pedidos PARCIAL (ex.: PAULO_HIPPER 31/08/2026).
        try:
            db.session.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_meta (chave VARCHAR(120) PRIMARY KEY)"
            ))
            db.session.commit()
            _chave_heal_irmas = 'saneamento_irmas_pendente_pedido_pago_v2'
            ja_sanou_irmas = db.session.execute(
                text("SELECT 1 FROM schema_meta WHERE chave = :chave"),
                {'chave': _chave_heal_irmas},
            ).first()
            if not ja_sanou_irmas:
                resultado_heal_cobertas = db.session.execute(text(
                    "UPDATE vendas SET situacao = 'PAGO', "
                    "valor_pago = (preco_venda * quantidade_venda) "
                    "WHERE upper(coalesce(situacao, '')) IN ('PENDENTE', 'PARCIAL') "
                    "AND upper(coalesce(tipo_operacao, 'VENDA')) != 'PERDA' "
                    "AND (preco_venda * quantidade_venda) > 0 "
                    "AND coalesce(valor_pago, 0) >= "
                    "    ((preco_venda * quantidade_venda) - 0.01)"
                ))
                # Só propaga quando o pedido inteiro (NF) já está coberto
                # financeiramente pela soma de valor_pago.
                resultado_heal_irmas = db.session.execute(text(
                    "UPDATE vendas SET situacao = 'PAGO', "
                    "valor_pago = (preco_venda * quantidade_venda) "
                    "WHERE upper(coalesce(situacao, '')) IN ('PENDENTE', 'PARCIAL') "
                    "AND upper(coalesce(tipo_operacao, 'VENDA')) != 'PERDA' "
                    "AND nf IS NOT NULL AND trim(nf) != '' "
                    "AND ("
                    "  SELECT coalesce(sum(coalesce(irma.valor_pago, 0)), 0) "
                    "  FROM vendas AS irma "
                    "  WHERE irma.empresa_id = vendas.empresa_id "
                    "    AND irma.cliente_id = vendas.cliente_id "
                    "    AND irma.data_venda = vendas.data_venda "
                    "    AND irma.nf = vendas.nf "
                    "    AND upper(coalesce(irma.tipo_operacao, 'VENDA')) != 'PERDA'"
                    ") >= ("
                    "  SELECT coalesce(sum(irma.preco_venda * irma.quantidade_venda), 0) "
                    "         - 0.01 "
                    "  FROM vendas AS irma "
                    "  WHERE irma.empresa_id = vendas.empresa_id "
                    "    AND irma.cliente_id = vendas.cliente_id "
                    "    AND irma.data_venda = vendas.data_venda "
                    "    AND irma.nf = vendas.nf "
                    "    AND upper(coalesce(irma.tipo_operacao, 'VENDA')) != 'PERDA'"
                    ")"
                ))
                db.session.execute(
                    text("INSERT INTO schema_meta (chave) VALUES (:chave)"),
                    {'chave': _chave_heal_irmas},
                )
                db.session.commit()
                app.logger.info(
                    'Saneamento irmãs/quitadas v2: %s coberta(s) por valor_pago, '
                    '%s irmã(s) de pedido quitado por soma corrigida(s).',
                    getattr(resultado_heal_cobertas, 'rowcount', 0),
                    getattr(resultado_heal_irmas, 'rowcount', 0),
                )
        except Exception as e_heal_irmas:
            db.session.rollback()
            app.logger.error(
                'Saneamento irmãs PENDENTE de pedido PAGO falhou: %s',
                e_heal_irmas,
            )
        # Jhones sempre admin; criar se não existir.
        # IMPORTANTE: NUNCA logar a senha gerada — em produção o log da Render
        # fica acessível via painel e isso é um vazamento. Exigimos que o
        # operador defina ADMIN_INITIAL_PASS no ambiente; sem ela o bootstrap
        # apenas avisa e segue sem criar o admin.
        u = Usuario.query.filter_by(username='Jhones').first()
        if not u:
            admin_pass = os.environ.get('ADMIN_INITIAL_PASS')
            if not admin_pass:
                app.logger.warning(
                    "ADMIN_INITIAL_PASS não definida; usuário admin 'Jhones' "
                    "NÃO foi criado. Defina a env var e reinicie o serviço, "
                    "ou rode `python init_db.py` em ambiente controlado."
                )
            else:
                u = Usuario(username='Jhones', password_hash=generate_password_hash(admin_pass), role='admin')
                db.session.add(u)
                db.session.commit()
                app.logger.info("Usuário admin 'Jhones' criado a partir de ADMIN_INITIAL_PASS.")




# ========== AUTENTICAÇÃO ==========

def _pos_login_landing(user):
    """Define a pagina inicial apos autenticacao segundo o perfil.

    * MASTER         -> /master-admin (nao opera rotas comuns).
    * DONO (acesso total) -> /vendas.
    * FUNCIONARIO (com empresa_id) -> Vendas, se permitido; senao o
      primeiro módulo da lista.
    * Qualquer outro (sem empresa_id) -> None (o caller manda para o login).
    """
    if getattr(user, 'is_master', lambda: False)():
        return url_for('master.master_admin')
    if not getattr(user, 'empresa_id', None):
        return None
    if usuario_tem_acesso_total(user):
        return url_for('vendas.listar_vendas')
    rotas_por_modulo = (
        ('vendas', 'vendas.listar_vendas'),
        ('dashboard', 'dashboard.dashboard'),
        ('logistica', 'vendas.logistica'),
        ('produtos', 'produtos.listar_produtos'),
        ('caixa', 'caixa.caixa'),
        ('clientes', 'clientes.listar_clientes'),
    )
    permissoes = user.get_permissoes() if hasattr(user, 'get_permissoes') else []
    for modulo, endpoint in rotas_por_modulo:
        if modulo in permissoes:
            return url_for(endpoint)
    return url_for('auth.perfil')



def get_config(empresa_id=None):
    """Retorna a Configuracao do tenant atual (ou de um empresa_id explicito).

    Multi-tenant: cada empresa tem sua propria Configuracao (codigo_cadastro,
    etc.). Se nao existir, cria com valor padrao para aquele tenant.

    Para chamadas sem request context (ex.: jobs), passe empresa_id explicito.
    """
    if empresa_id is None:
        empresa_id = empresa_id_atual()

    if empresa_id is None:
        # Fallback para contexto sem tenant (ex.: bootstrap legado):
        # retorna a primeira config qualquer. Isso nao deve ser chamado a
        # partir de rotas operacionais apos a Fase 2.
        config = Configuracao.query.first()
    else:
        config = Configuracao.query.filter_by(empresa_id=empresa_id).first()

    if config is None:
        config = Configuracao(
            codigo_cadastro="alho123",
            empresa_id=empresa_id,
        )
        db.session.add(config)
        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logging.error("Erro ao criar Configuracao inicial: %s", str(e), exc_info=True)
            raise RuntimeError("Falha ao criar configuração inicial.") from e
    return config




def _ilike_descricao_log(texto):
    """``ILIKE`` literal da descrição. Escapa ``%``, ``_`` e ``\\``."""
    escapado = (
        str(texto or '')
        .replace('\\', '\\\\')
        .replace('%', '\\%')
        .replace('_', '\\_')
    )
    return LogAtividade.descricao.ilike(f'%{escapado}%', escape='\\')


def _condicoes_log_menciona_vendas(ids_venda):
    """Logs que citam ``Venda #id`` ou ``venda#id``, sem casar um id dentro de outro.

    No Postgres um único regex cobre a lista. Nos demais dialetos, cada id
    vira ``ILIKE`` com um caractere seguinte que não é dígito.
    """
    ids = []
    for vid in ids_venda or []:
        try:
            ids.append(int(vid))
        except (TypeError, ValueError):
            continue
    if not ids:
        return []
    try:
        dialeto = (db.engine.dialect.name or '').lower()
    except Exception:
        dialeto = ''
    if dialeto.startswith('postgres'):
        alternados = '|'.join(str(vid) for vid in ids)
        padrao = rf'(?i)venda\s*#\s*({alternados})([^0-9]|$)'
        return [LogAtividade.descricao.op('~')(padrao)]
    condicoes = []
    for vid in ids:
        for trecho in (f'%Venda #{vid}', f'%venda#{vid}', f'%venda #{vid}'):
            condicoes.append(or_(
                LogAtividade.descricao.ilike(f'{trecho} %'),
                LogAtividade.descricao.ilike(f'{trecho}.%'),
                LogAtividade.descricao.ilike(f'{trecho},%'),
                LogAtividade.descricao.ilike(f'{trecho})%'),
                LogAtividade.descricao.ilike(f'{trecho}—%'),
                LogAtividade.descricao.ilike(trecho),
            ))
    return condicoes


@app.route('/historico')
@login_required
@tenant_required
@admin_required
def historico_atividades():
    """
    Exibe o log de auditoria de ações do sistema.

    Multi-tenant: LogAtividade nao tem empresa_id proprio; o escopo do tenant
    eh derivado do usuario_id (apenas logs de usuarios do mesmo tenant).

    Parâmetros de URL:
        modulo: Filtrar por módulo (VENDAS, CLIENTES, PRODUTOS, USUARIOS, DOCUMENTOS).
        acao: Filtrar por ação (CRIAR, EDITAR, EXCLUIR, VINCULAR, DESVINCULAR, AUTO_VINCULO).
        usuario_id: Filtrar por usuário específico.
        cliente_id: Cliente do tenant. Casa nome, razão social e ``Venda #id`` / ``venda#id``.
        q / busca: Trecho da descrição (id da venda, NF, cliente).
        mes: Competência ``YYYY-MM`` (ex.: ``2026-10``). ``data_hora`` é UTC;
            o intervalo do mês civil em UTC-3 é deslocado em +3 horas.
        pagina: Número da página (paginação).

    Returns:
        render_template: historico.html com lista paginada de logs.
    """
    pagina = request.args.get('pagina', 1, type=int)
    modulo_filtro = request.args.get('modulo', '')
    acao_filtro = request.args.get('acao', '')
    usuario_filtro = request.args.get('usuario_id', '', type=str)
    busca_filtro = (request.args.get('q') or request.args.get('busca') or '').strip()[:200]
    cliente_id_filtro = request.args.get('cliente_id', type=int)
    cliente_nome_filtro = ''
    mes = (request.args.get('mes') or '').strip()
    mes_filtro = ''

    # Escopo tenant: ids dos usuarios da propria empresa
    ids_do_tenant = [
        uid
        for (uid,) in db.session.query(Usuario.id)
        .filter(Usuario.empresa_id == empresa_id_atual())
        .all()
    ]

    query = LogAtividade.query.filter(LogAtividade.usuario_id.in_(ids_do_tenant or [0]))

    if modulo_filtro:
        query = query.filter(LogAtividade.modulo == modulo_filtro)
    if acao_filtro:
        query = query.filter(LogAtividade.acao == acao_filtro)
    if usuario_filtro and usuario_filtro.isdigit():
        # Restringe tambem ao proprio tenant para evitar vazar outros logs.
        uid_req = int(usuario_filtro)
        if uid_req in ids_do_tenant:
            query = query.filter(LogAtividade.usuario_id == uid_req)
    if cliente_id_filtro:
        cliente_filtro = query_tenant(Cliente).filter_by(id=cliente_id_filtro).first()
        if cliente_filtro is None:
            cliente_id_filtro = None
        else:
            cliente_nome_filtro = (cliente_filtro.nome_cliente or '').strip()
            condicoes_cliente = []
            if cliente_nome_filtro:
                condicoes_cliente.append(_ilike_descricao_log(cliente_nome_filtro))
            razao_filtro = (cliente_filtro.razao_social or '').strip()
            if razao_filtro and razao_filtro.casefold() != cliente_nome_filtro.casefold():
                condicoes_cliente.append(_ilike_descricao_log(razao_filtro))
            ids_vendas_cliente = [
                vid
                for (vid,) in db.session.query(Venda.id)
                .filter(
                    Venda.cliente_id == cliente_filtro.id,
                    Venda.empresa_id == empresa_id_atual(),
                )
                .all()
            ]
            condicoes_cliente.extend(_condicoes_log_menciona_vendas(ids_vendas_cliente))
            if condicoes_cliente:
                query = query.filter(or_(*condicoes_cliente))
            else:
                query = query.filter(db.false())
    if busca_filtro:
        query = query.filter(_ilike_descricao_log(busca_filtro))
    if len(mes) == 7 and mes[4] == '-':
        try:
            ano = int(mes[:4])
            mes_num = int(mes[5:7])
            inicio_mes = datetime(ano, mes_num, 1)
            if mes_num == 12:
                fim_mes = datetime(ano + 1, 1, 1)
            else:
                fim_mes = datetime(ano, mes_num + 1, 1)
            inicio_utc = inicio_mes + timedelta(hours=3)
            fim_utc = fim_mes + timedelta(hours=3)
            query = query.filter(
                LogAtividade.data_hora >= inicio_utc,
                LogAtividade.data_hora < fim_utc,
            )
            mes_filtro = mes
        except ValueError:
            mes_filtro = ''

    query = query.order_by(LogAtividade.data_hora.desc())
    total = query.count()
    por_pagina = 50
    logs = query.offset((pagina - 1) * por_pagina).limit(por_pagina).all()

    # Carregar nomes de usuários para exibição
    ids_usuarios = {log.usuario_id for log in logs if log.usuario_id}
    mapa_usuarios = {}
    if ids_usuarios:
        for u in Usuario.query.filter(Usuario.id.in_(ids_usuarios)).all():
            mapa_usuarios[u.id] = u.username

    total_paginas = max(1, (total + por_pagina - 1) // por_pagina)
    todos_usuarios = (
        Usuario.query.filter_by(empresa_id=empresa_id_atual())
        .order_by(Usuario.username)
        .all()
    )

    return render_template(
        'historico.html',
        logs=logs,
        mapa_usuarios=mapa_usuarios,
        pagina=pagina,
        total_paginas=total_paginas,
        total=total,
        modulo_filtro=modulo_filtro,
        acao_filtro=acao_filtro,
        usuario_filtro=usuario_filtro,
        busca_filtro=busca_filtro,
        cliente_id_filtro=cliente_id_filtro,
        cliente_nome_filtro=cliente_nome_filtro,
        mes_filtro=mes_filtro,
        todos_usuarios=todos_usuarios,
    )


@app.route('/historico/backup/<int:log_id>/baixar')
@login_required
@tenant_required
@admin_required
def baixar_backup_historico(log_id):
    """Redownload de arquivo anexado ao Histórico de Ações (backup, extrato, etc.)."""
    import mimetypes

    ids_do_tenant = [
        uid
        for (uid,) in db.session.query(Usuario.id)
        .filter(Usuario.empresa_id == empresa_id_atual())
        .all()
    ]
    log = LogAtividade.query.filter_by(id=log_id).first_or_404()
    if log.usuario_id not in (ids_do_tenant or []) and log.usuario_id is not None:
        flash('Arquivo não pertence a esta empresa.', 'error')
        return redirect(url_for('historico_atividades'))

    anexo = (log.arquivo_anexo or '').strip()
    if not anexo:
        flash('Arquivo não encontrado neste registro.', 'error')
        return redirect(url_for('historico_atividades'))

    # URL externa (Cloudinary) — redireciona
    if anexo.startswith('http://') or anexo.startswith('https://'):
        return redirect(anexo)

    # Caminho local relativo à raiz do app
    caminho = anexo
    if not os.path.isabs(caminho):
        caminho = os.path.join(app.root_path, caminho)
    caminho = os.path.normpath(caminho)
    # Evita path traversal fora das pastas permitidas
    roots_ok = [
        os.path.normpath(os.path.join(app.root_path, 'backups')),
        os.path.normpath(os.path.join(app.root_path, 'extratos')),
    ]
    if not any(caminho.startswith(root + os.sep) or caminho == root for root in roots_ok):
        flash('Caminho de arquivo inválido.', 'error')
        return redirect(url_for('historico_atividades'))
    if not os.path.isfile(caminho):
        flash('Arquivo não está mais disponível neste servidor.', 'error')
        return redirect(url_for('historico_atividades'))

    mime = mimetypes.guess_type(caminho)[0] or 'application/octet-stream'
    return send_file(
        caminho,
        mimetype=mime,
        as_attachment=True,
        download_name=os.path.basename(caminho),
    )


# ========== ROTAS PRINCIPAIS ==========

# ---------------------------------------------------------------------------
# Handler CSRF — responde JSON para requisições AJAX (fetch do login.html)
# e redireciona para o login com mensagem flash para navegação normal.
# Sem isso, o frontend recebe HTML 400 onde espera JSON, quebra o parse
# e exibe "Credenciais inválidas" em vez de orientar o usuário a recarregar.
# ---------------------------------------------------------------------------
@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    is_xhr = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.is_json
    )
    if is_xhr:
        return jsonify(
            success=False,
            error='Sessão expirada. A página será atualizada.',
            csrf_expired=True,
        ), 400
    # Navegação normal (formulário sem JS): redireciona de volta ao login
    # com mensagem flash para que o usuário tente novamente com token novo.
    flash('Sua sessão expirou. Por favor, tente fazer login novamente.', 'warning')
    return redirect(url_for('auth.login'))


@app.errorhandler(Exception)
def handle_exception(e):
    """Interceptador global de exceções para registrar falhas não tratadas."""
    if isinstance(e, HTTPException):
        return e

    # Garante que a sessão do banco não fique suja (transação pendente/quebrada)
    try:
        db.session.rollback()
    except Exception:
        pass

    # Captura exceção no Sentry se estiver configurado
    try:
        import sentry_sdk
        sentry_sdk.capture_exception(e)
    except Exception:
        pass

    try:
        user_info = current_user.username if current_user.is_authenticated else 'Anonimo'
    except Exception:
        user_info = 'Desconhecido'

    try:
        url_info = request.url
        method_info = request.method
        # Captura parâmetros para diagnóstico sem expor corpos muito grandes
        args_info = dict(request.args) if request.args else {}
        try:
            form_info = request.get_json(silent=True) or request.form.to_dict()
        except Exception:
            form_info = {}
    except Exception:
        url_info = '(sem contexto de requisição)'
        method_info = ''
        args_info = {}
        form_info = {}

    app.logger.error(
        "❌ [FALHA CRÍTICA] Usuário: %s | %s %s\n"
        "Parâmetros: %s | Form/JSON: %s\n%s",
        user_info, method_info, url_info,
        args_info, form_info,
        traceback.format_exc(),
        exc_info=False,
    )

    wants_json = False
    try:
        wants_json = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or getattr(request, 'is_json', False)
            or (
                request.accept_mimetypes.accept_json
                and not request.accept_mimetypes.accept_html
            )
        )
    except Exception:
        wants_json = False

    if wants_json:
        return jsonify({
            'ok': False,
            'error': 'O servidor encontrou uma instabilidade temporária. Tente novamente.',
        }), 500

    try:
        flash('Instabilidade temporária no servidor. Operação cancelada com segurança.', 'error')
    except Exception:
        pass

    try:
        return render_template('500.html'), 500
    except Exception:
        return "Ocorreu um erro interno. A equipe técnica foi notificada nos logs.", 500


@app.errorhandler(500)
@app.errorhandler(502)
def handle_server_error(e):
    """Handler explícito de 500/502 — cobre erros levantados pelo Flask/proxy."""
    try:
        app.logger.error(f"Erro servidor ({getattr(e, 'code', 500)}): {e}", exc_info=True)
    except Exception:
        pass

    wants_json = False
    try:
        wants_json = (
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or getattr(request, 'is_json', False)
            or (
                request.accept_mimetypes.accept_json
                and not request.accept_mimetypes.accept_html
            )
        )
    except Exception:
        wants_json = False

    if wants_json:
        return jsonify({
            'ok': False,
            'error': 'O servidor encontrou uma instabilidade temporária. Tente novamente.',
        }), 500

    try:
        flash('Instabilidade temporária no servidor. Operação cancelada com segurança.', 'error')
    except Exception:
        pass

    try:
        dest = request.referrer or url_for('dashboard.dashboard')
        return redirect(dest)
    except Exception:
        try:
            return render_template('500.html'), 500
        except Exception:
            return "Erro interno no servidor.", 500










# ============================================================
# Helpers de Vendas/Pedidos compartilhados — permanecem em app.py
# pois são usados por:
#   * routes/vendas.py     (editar/excluir/atualizar_status)
#   * routes/documentos.py (vincular_documento_venda)
#   * _auto_vincular_documentos_pendentes_por_nf (processamento global)
# Movê-los para um blueprint quebraria os imports de processamento.
# ============================================================
def _vendas_do_pedido(venda):
    """Retorna as vendas do mesmo pedido (Cliente+NF+Data ou Cliente+Data se CNPJ 0).

    Multi-tenant: filtra pelo empresa_id da propria venda (preserva funcionamento
    em scripts que passam uma venda ja carregada fora do request context).
    Também exige a mesma empresa faturadora normalizada, para uma NF 7804 da
    DESTAK não carregar as linhas da PATY (mesmo cliente e mesma data).
    """
    cliente_id = venda.cliente_id
    cnpj_cliente = venda.cliente.cnpj or ''
    nf_pedido = venda.nf
    data_pedido = venda.data_venda
    is_consumidor_final = cnpj_cliente in ('0', '00000000000000', '')
    nf_normalizada = str(nf_pedido).strip() if nf_pedido else ''
    _eid_pedido = getattr(venda, 'empresa_id', None)
    if is_consumidor_final:
        query = Venda.query.filter(
            Venda.empresa_id == _eid_pedido,
            Venda.cliente_id == cliente_id,
            Venda.data_venda == data_pedido
        )
    else:
        query = Venda.query.filter(
            Venda.empresa_id == _eid_pedido,
            Venda.cliente_id == cliente_id,
            Venda.data_venda == data_pedido
        )
        if nf_normalizada:
            query = query.filter(Venda.nf == nf_pedido)
        else:
            query = query.filter((Venda.nf.is_(None)) | (Venda.nf == ''))
    fat = normalizar_empresa_faturadora(getattr(venda, 'empresa_faturadora', None))
    linhas = query.all()
    mesmas = [
        v for v in linhas
        if normalizar_empresa_faturadora(getattr(v, 'empresa_faturadora', None)) == fat
    ]
    if len(mesmas) != len(linhas):
        app.logger.info(
            "[pedido-faturadora] Venda %s: %s linha(s) de outra faturadora "
            "fora do pedido (NF %s, faturadora %s).",
            getattr(venda, 'id', None),
            len(linhas) - len(mesmas),
            nf_pedido,
            fat or 'SEM FATURADORA',
        )
    return mesmas


def _apagar_lancamentos_caixa_por_vendas(vendas):
    """Remove lançamentos do caixa vinculados por descrição às vendas informadas.

    Multi-tenant: filtra os lancamentos pelo empresa_id das vendas informadas
    (todas pertencem ao mesmo tenant, pois sao do mesmo pedido).
    """
    venda_ids = sorted({int(v.id) for v in (vendas or []) if getattr(v, 'id', None) is not None})
    if not venda_ids:
        return 0
    filtros = [LancamentoCaixa.descricao.like(f"Venda #{vid} -%") for vid in venda_ids]
    _eid = None
    for v in (vendas or []):
        _eid = getattr(v, 'empresa_id', None)
        if _eid is not None:
            break
    base_q = LancamentoCaixa.query.filter(or_(*filtros))
    if _eid is not None:
        base_q = base_q.filter(LancamentoCaixa.empresa_id == _eid)
    lancamentos = base_q.all()
    for lanc in lancamentos:
        db.session.delete(lanc)
    return len(lancamentos)


def _garantir_valor_pago_se_pago(venda):
    """Se a venda está ``PAGO``, garante ``valor_pago >= calcular_total()``.

    Corrige dessincronização clássica (badge/CSV/edição em massa marcou
    ``situacao='PAGO'`` sem preencher ``valor_pago``). Ignora ``PERDA``.
    NÃO faz commit — o chamador agrupa a transação.

    Returns:
        bool: True se ``valor_pago`` foi ajustado.
    """
    if venda is None:
        return False
    if str(getattr(venda, 'tipo_operacao', '') or '').strip().upper() == 'PERDA':
        return False
    situacao = str(getattr(venda, 'situacao', '') or '').strip().upper()
    if situacao not in ('PAGO', 'CONCLUÍDO'):
        return False
    try:
        valor_total = Decimal(str(venda.calcular_total() or Decimal('0.00')))
    except Exception:
        return False
    valor_pago = Decimal(str(getattr(venda, 'valor_pago', None) or Decimal('0.00')))
    if valor_pago >= (valor_total - Decimal('0.01')):
        return False
    venda.valor_pago = valor_total
    if situacao == 'CONCLUÍDO':
        venda.situacao = 'PAGO'
    return True


def _promover_venda_se_quitada(venda):
    """Se ``valor_pago`` cobre a face, promove ``situacao`` para ``PAGO``.

    Também normaliza ``valor_pago`` para exatamente ``calcular_total()``.
    Ignora ``PERDA`` e totais ≤ 0. NÃO faz commit.

    Returns:
        bool: True se alterou ``situacao`` e/ou ``valor_pago``.
    """
    if venda is None:
        return False
    if str(getattr(venda, 'tipo_operacao', '') or '').strip().upper() == 'PERDA':
        return False
    try:
        valor_total = Decimal(str(venda.calcular_total() or Decimal('0.00')))
    except Exception:
        return False
    if valor_total <= Decimal('0.00'):
        return False
    valor_pago = Decimal(str(getattr(venda, 'valor_pago', None) or Decimal('0.00')))
    if valor_pago < (valor_total - Decimal('0.01')):
        return False
    alterou = False
    if str(getattr(venda, 'situacao', '') or '').strip().upper() != 'PAGO':
        venda.situacao = 'PAGO'
        alterou = True
    if valor_pago != valor_total:
        venda.valor_pago = valor_total
        alterou = True
    return alterou


def _propagar_quitacao_para_irmas(venda):
    """Se o pedido está quitado, marca TODAS as linhas financeiras como ``PAGO``.

    Critério de quitação do grupo (``empresa_id`` + cliente + data + NF):
      * soma de ``valor_pago`` cobre a face do pedido (tol. 1 centavo);
      * **ou** todas as linhas financeiras já estão ``PAGO``.

    Uma irmã ``PAGO`` isolada NÃO propaga quitação — pedidos ``PARCIAL``
    multi-linha mantêm o saldo das linhas ainda abertas. Só propaga quando
    a NF está preenchida (evita agrupar vendas avulsas do mesmo dia).
    Linhas ``PERDA`` são ignoradas. NÃO faz commit.

    Returns:
        int: quantidade de linhas alteradas.
    """
    if venda is None or getattr(venda, 'id', None) is None:
        return 0
    _promover_venda_se_quitada(venda)

    nf_norm = str(getattr(venda, 'nf', None) or '').strip()
    if not nf_norm:
        return 1 if _garantir_valor_pago_se_pago(venda) else 0

    try:
        linhas = _vendas_do_pedido(venda)
    except Exception:
        linhas = [venda]

    financeiras = [
        v for v in (linhas or [])
        if str(getattr(v, 'tipo_operacao', 'VENDA') or 'VENDA').strip().upper() != 'PERDA'
    ]
    if not financeiras:
        return 0

    for v in financeiras:
        _promover_venda_se_quitada(v)

    situacoes = [str(v.situacao or '').strip().upper() for v in financeiras]
    todas_pagas = situacoes and all(s == 'PAGO' for s in situacoes)
    total_face = sum(
        Decimal(str(v.calcular_total() or Decimal('0.00'))) for v in financeiras
    )
    total_pago = sum(
        Decimal(str(getattr(v, 'valor_pago', None) or Decimal('0.00')))
        for v in financeiras
    )
    pedido_quitado = todas_pagas or (
        total_face > Decimal('0.00')
        and total_pago >= (total_face - Decimal('0.01'))
    )
    if not pedido_quitado:
        return 0

    alteradas = 0
    for v in financeiras:
        face = Decimal(str(v.calcular_total() or Decimal('0.00')))
        sit = str(v.situacao or '').strip().upper()
        pago = Decimal(str(getattr(v, 'valor_pago', None) or Decimal('0.00')))
        if sit != 'PAGO' or pago < (face - Decimal('0.01')):
            v.situacao = 'PAGO'
            v.valor_pago = face
            alteradas += 1
    return alteradas


def _resincronizar_pagamento_venda(venda):
    """Recalcula ``valor_pago`` e ``situacao`` de uma Venda a partir do zero.

    Esta é a fonte da verdade para sincronizar pagamento ↔ caixa. Use
    sempre que um ``LancamentoCaixa`` da venda for criado, editado ou
    deletado — em vez de tentar somar/subtrair manualmente delta-a-delta
    (que acumula erros de arredondamento e dessincroniza em deletes em
    massa).

    Algoritmo:
        1. Soma TODOS os ``LancamentoCaixa.tipo == 'ENTRADA'`` ainda
           presentes no banco com descrição matching ``Venda #<id>`` (e
           mesmo ``empresa_id`` da venda).
        2. Atribui essa soma a ``venda.valor_pago``.
        3. Reclassifica ``venda.situacao``:
              * ``valor_pago == 0``                       → 'PENDENTE'
              * ``0 < valor_pago < total - 0.01``         → 'PARCIAL'
              * ``valor_pago >= total - 0.01``            → 'PAGO'
                (e ``valor_pago`` sobe para o total se estiver abaixo)
        4. Preserva ``situacao == 'PERDA'`` (não é tocado por pagamento).

    Multi-tenant: a query é filtrada por ``empresa_id`` da própria venda
    (defensivo, mesmo que a invocação venha de contexto sem tenant).

    NÃO faz commit — o chamador é responsável por ``_safe_db_commit()``
    ou ``db.session.commit()``. Isto permite agrupar várias mudanças
    (delete de N lançamentos, ressync de M vendas) numa única transação.

    Não levanta exceção em caso de venda inválida (None) — apenas
    retorna False. Em caso de erro de cálculo, deixa a venda inalterada
    e retorna False; chamador decide se faz rollback.

    Returns:
        bool: True se ressincronizou (alterou ou confirmou estado), False
        se a venda é inválida.
    """
    if venda is None or getattr(venda, 'id', None) is None:
        return False
    # Vendas marcadas como PERDA não recebem pagamento por definição;
    # o pipeline de criação garante valor_pago=0 e situacao='PERDA'.
    if str(getattr(venda, 'tipo_operacao', '') or '').strip().upper() == 'PERDA':
        return False
    try:
        eid = getattr(venda, 'empresa_id', None)
        q = LancamentoCaixa.query.filter(
            LancamentoCaixa.tipo == 'ENTRADA',
            LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%"),
        )
        if eid is not None:
            q = q.filter(LancamentoCaixa.empresa_id == eid)
        total_pago = q.with_entities(
            func.coalesce(func.sum(LancamentoCaixa.valor), 0)
        ).scalar() or 0
        total_pago = Decimal(str(total_pago))
        # Quantize para 2 casas para evitar diff espúrio no banco
        # (Numeric(10,2) já trunca, mas Decimal puro pode ter mais casas).
        if total_pago < Decimal('0.00'):
            total_pago = Decimal('0.00')
        venda.valor_pago = total_pago

        valor_total_venda = Decimal(str(venda.calcular_total() or Decimal('0.00')))
        # Tolerância de 1 centavo para evitar PARCIAL por arredondamento.
        if total_pago <= Decimal('0.01'):
            venda.valor_pago = Decimal('0.00')
            venda.situacao = 'PENDENTE'
        elif total_pago < (valor_total_venda - Decimal('0.01')):
            venda.situacao = 'PARCIAL'
        else:
            venda.situacao = 'PAGO'
            # Garante coerência situacao↔valor_pago (tolerância de 1 centavo
            # pode classificar PAGO com valor_pago ligeiramente abaixo da face).
            if total_pago < valor_total_venda:
                venda.valor_pago = valor_total_venda
        _promover_venda_se_quitada(venda)
        return True
    except Exception:
        # Não engole o erro silenciosamente: re-levanta para o caller
        # decidir o rollback. Mas não toca em venda.valor_pago além
        # do que já foi atribuído acima (SQLAlchemy session pode reverter).
        raise


def _resincronizar_pagamento_venda_seguro(venda):
    """Versão MÃO ÚNICA de ``_resincronizar_pagamento_venda``.

    Diferença essencial: este resync **só promove** a situação da venda
    (PENDENTE → PARCIAL → PAGO) e **nunca rebaixa**. Foi criado para
    rotas administrativas de recuperação de saldos sobre histórico
    legado, onde existem vendas marcadas como PAGO via badge/CSV/banco
    direto que nunca geraram ``LancamentoCaixa`` com o padrão
    ``Venda #N -%``. A função tradicional iria zerar essas vendas; esta
    aqui respeita a intenção registrada em ``situacao``.

    Regras:
        * Vendas PERDA: ignoradas (return False).
        * Já PAGO + valor_pago coerente com total: nada a fazer.
        * Já PAGO + valor_pago zerado: confia em ``situacao``, sobe
          ``valor_pago`` para o total. Não rebaixa status.
        * PARCIAL: pode subir para PAGO (se a soma do caixa cobrir o
          total) e ``valor_pago`` só pode crescer. Nunca cai para
          PENDENTE, mesmo que o caixa não tenha lançamentos.
        * PENDENTE: pode subir livremente para PARCIAL ou PAGO conforme
          os lançamentos do caixa.

    NÃO faz commit — chamador agrupa.

    Returns:
        bool: True se houve mudança em ``valor_pago`` ou ``situacao``;
        False se nada foi alterado (ou venda inválida/PERDA).
    """
    if venda is None or getattr(venda, 'id', None) is None:
        return False
    if str(getattr(venda, 'tipo_operacao', '') or '').strip().upper() == 'PERDA':
        return False

    situacao_atual = (venda.situacao or '').strip().upper()
    valor_total = Decimal(str(venda.calcular_total() or Decimal('0.00')))
    valor_pago_atual = Decimal(str(venda.valor_pago or Decimal('0.00')))

    # GUARDA-COSTAS 1: vendas já PAGO nunca regridem.
    # Se valor_pago bate com total (tolerância 1 centavo), nada a fazer.
    # Se valor_pago está zerado/baixo (caso clássico do badge/CSV legado
    # que marcou PAGO sem registrar pagamento), corrige só o valor_pago
    # para refletir a intenção registrada em ``situacao``.
    if situacao_atual == 'PAGO':
        if valor_pago_atual >= (valor_total - Decimal('0.01')):
            return False
        venda.valor_pago = valor_total
        return True

    try:
        eid = getattr(venda, 'empresa_id', None)
        q = LancamentoCaixa.query.filter(
            LancamentoCaixa.tipo == 'ENTRADA',
            LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%"),
        )
        if eid is not None:
            q = q.filter(LancamentoCaixa.empresa_id == eid)
        total_pago = Decimal(str(q.with_entities(
            func.coalesce(func.sum(LancamentoCaixa.valor), 0)
        ).scalar() or 0))
        if total_pago < Decimal('0.00'):
            total_pago = Decimal('0.00')

        # GUARDA-COSTAS 2: valor_pago só pode crescer nesta operação.
        novo_valor_pago = max(total_pago, valor_pago_atual)

        if situacao_atual == 'PARCIAL':
            if novo_valor_pago >= (valor_total - Decimal('0.01')):
                venda.valor_pago = valor_total
                venda.situacao = 'PAGO'
                _promover_venda_se_quitada(venda)
                return True
            if novo_valor_pago > valor_pago_atual:
                venda.valor_pago = novo_valor_pago
                _promover_venda_se_quitada(venda)
                return True
            return False

        # PENDENTE (ou status vazio): pode subir livremente.
        if novo_valor_pago <= Decimal('0.01'):
            return False
        venda.valor_pago = novo_valor_pago
        if novo_valor_pago >= (valor_total - Decimal('0.01')):
            venda.situacao = 'PAGO'
        else:
            venda.situacao = 'PARCIAL'
        _promover_venda_se_quitada(venda)
        return True
    except Exception:
        raise


# Restaura pedidos PARCIAL indevidamente promovidos a PAGO pelo saneamento
# v1 (irmã PAGO → todas PAGO). Roda após a definição de
# ``_resincronizar_pagamento_venda``. Só toca grupos em que o caixa real
# cobre parcialmente a face (0 < caixa < face), para não rebaixar
# quitações por badge/CSV sem lançamento (ex.: JNS NF 12456).
if not os.environ.get('SKIP_DB_BOOTSTRAP'):
    with app.app_context():
        try:
            db.session.execute(text(
                "CREATE TABLE IF NOT EXISTS schema_meta (chave VARCHAR(120) PRIMARY KEY)"
            ))
            db.session.commit()
            _chave_heal_parcial = 'saneamento_restaurar_parcial_indevido_v1'
            ja_sanou_parcial = db.session.execute(
                text("SELECT 1 FROM schema_meta WHERE chave = :chave"),
                {'chave': _chave_heal_parcial},
            ).first()
            if not ja_sanou_parcial:
                from collections import defaultdict

                candidatas_parcial = (
                    Venda.query
                    .filter(
                        func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA')) != 'PERDA',
                        (Venda.preco_venda * Venda.quantidade_venda) > 0,
                    )
                    .all()
                )
                grupos_pedido = defaultdict(list)
                for v in candidatas_parcial:
                    nf_norm = str(getattr(v, 'nf', None) or '').strip()
                    chave = (
                        getattr(v, 'empresa_id', None),
                        getattr(v, 'cliente_id', None),
                        getattr(v, 'data_venda', None),
                        nf_norm,
                    )
                    grupos_pedido[chave].append(v)

                restauradas = 0
                for _chave, linhas in grupos_pedido.items():
                    total_face = Decimal('0.00')
                    total_caixa = Decimal('0.00')
                    for v in linhas:
                        face = Decimal(str(v.calcular_total() or Decimal('0.00')))
                        total_face += face
                        eid = getattr(v, 'empresa_id', None)
                        q_cx = LancamentoCaixa.query.filter(
                            LancamentoCaixa.tipo == 'ENTRADA',
                            LancamentoCaixa.descricao.like(f"Venda #{v.id} -%"),
                        )
                        if eid is not None:
                            q_cx = q_cx.filter(LancamentoCaixa.empresa_id == eid)
                        pago_cx = q_cx.with_entities(
                            func.coalesce(func.sum(LancamentoCaixa.valor), 0)
                        ).scalar() or 0
                        total_caixa += Decimal(str(pago_cx))

                    # Pedido genuinamente parcial no caixa: restaurar do zero.
                    if not (
                        total_face > Decimal('0.00')
                        and total_caixa > Decimal('0.01')
                        and total_caixa < (total_face - Decimal('0.01'))
                    ):
                        continue

                    for v in linhas:
                        if _resincronizar_pagamento_venda(v):
                            restauradas += 1

                db.session.execute(
                    text("INSERT INTO schema_meta (chave) VALUES (:chave)"),
                    {'chave': _chave_heal_parcial},
                )
                db.session.commit()
                app.logger.info(
                    'Saneamento restaurar PARCIAL: %s linha(s) ressincronizada(s) '
                    'a partir do caixa.',
                    restauradas,
                )
        except Exception as e_heal_parcial:
            db.session.rollback()
            app.logger.error(
                'Saneamento restaurar PARCIAL indevido falhou: %s',
                e_heal_parcial,
            )


@app.route('/sw.js')
def service_worker():
    """Serve o Service Worker com escopo na raiz (/) para Web Push em background."""
    return send_file('static/sw.js', mimetype='application/javascript')


# ---------------------------------------------------------------------------
# Ícones do Safari/WebKit — silencia os 404 que sobrecarregam o servidor
# O WebKit (Safari, WKWebView) solicita automaticamente estes recursos em toda
# página. Servimos o ícone principal diretamente da pasta static/images, sem
# passar pela engine de rotas/banco, evitando erros 404 e requisições extras.
# ---------------------------------------------------------------------------
@app.route('/favicon.ico')
@app.route('/apple-touch-icon.png')
@app.route('/apple-touch-icon-precomposed.png')
def static_icons_safari():
    return send_from_directory(
        os.path.join(app.root_path, 'static', 'images'),
        'icon-192x192.png',
        mimetype='image/png'
    )


@app.route('/robots.txt')
def robots_txt():
    """Bloqueia crawlers e bots de redes sociais (ex.: facebookexternalhit)."""
    return "User-agent: *\nDisallow: /", 200, {'Content-Type': 'text/plain'}


@app.route('/.well-known/apple-app-site-association')
def apple_app_site_association():
    """Associa o domínio web ao app iOS para iCloud Keychain / AutoFill.

    Público (sem login). Team ID padrão vem do projeto Xcode; pode ser
    sobrescrito com a env ``APPLE_TEAM_ID``.
    """
    team_id = (os.environ.get('APPLE_TEAM_ID') or 'A7YQBGPZ5B').strip()
    payload = {
        'webcredentials': {
            'apps': [f'{team_id}.com.meninodoalho.app'],
        },
    }
    response = jsonify(payload)
    response.headers['Content-Type'] = 'application/json'
    return response


def _validar_cron_token():
    """Valida o token de cron via header ``X-CRON-TOKEN``.

    Retorna ``None`` em sucesso ou uma resposta Flask de erro caso
    contrário. Aceitar token APENAS via header (não via query string ou
    form/body) evita vazamento em logs de servidor, proxies e referer.
    Comparação com ``hmac.compare_digest`` para mitigar timing attacks.
    """
    if not CRON_SECRET:
        return jsonify({'erro': 'CRON_SECRET não configurado no ambiente.'}), 503
    token = request.headers.get('X-CRON-TOKEN') or ''
    if not hmac.compare_digest(token, CRON_SECRET):
        return jsonify({'erro': 'Acesso negado'}), 403
    return None


@app.route('/api/disparar_relatorio', methods=['POST'])
@limiter.limit("5 per hour")
def disparar_relatorio():
    """Envia relatório financeiro mensal por e-mail para admins cadastrados.

    Protegido por token via header ``X-CRON-TOKEN`` (rate-limit 5/h por IP).
    Multi-tenant: aceita ``empresa_id`` no body JSON para limitar o escopo
    do relatório a um tenant específico; sem ele, gera por tenant
    individualmente para evitar agregados globais que vazariam dados
    cross-tenant.
    """
    erro = _validar_cron_token()
    if erro is not None:
        return erro

    if not MAIL_USERNAME or not MAIL_PASSWORD:
        return jsonify({'erro': 'Credenciais de e-mail não configuradas (MAIL_USERNAME / MAIL_PASSWORD)'}), 500

    hoje = datetime.today()
    primeiro_dia_mes_atual = hoje.replace(day=1)
    ultimo_dia_mes_passado = primeiro_dia_mes_atual - timedelta(days=1)
    mes_passado = ultimo_dia_mes_passado.month
    ano_passado = ultimo_dia_mes_passado.year

    meses_pt = {1: 'Janeiro', 2: 'Fevereiro', 3: 'Março', 4: 'Abril', 5: 'Maio', 6: 'Junho',
                7: 'Julho', 8: 'Agosto', 9: 'Setembro', 10: 'Outubro', 11: 'Novembro', 12: 'Dezembro'}
    mes_ano_str = f"{meses_pt.get(mes_passado, '')} de {ano_passado}"

    # Escopo opcional por tenant. Sem ``empresa_id`` no body, geramos o
    # relatório separadamente para cada tenant — cada admin só recebe os
    # números da própria empresa, evitando vazamento cross-tenant.
    body = request.get_json(silent=True) or {}
    empresa_id_filtro = body.get('empresa_id')

    admins_query = Usuario.query.filter(
        Usuario.role == 'admin',
        Usuario.email.isnot(None),
        Usuario.email != '',
    )
    if empresa_id_filtro is not None:
        try:
            empresa_id_filtro = int(empresa_id_filtro)
        except (TypeError, ValueError):
            return jsonify({'erro': 'empresa_id inválido.'}), 400
        admins_query = admins_query.filter(Usuario.empresa_id == empresa_id_filtro)
    admins = admins_query.all()

    if not admins:
        return jsonify({'msg': 'Nenhum administrador com e-mail cadastrado.'}), 200

    # Agrupa admins por ``empresa_id`` para emitir relatórios isolados.
    admins_por_empresa: dict = {}
    for a in admins:
        admins_por_empresa.setdefault(a.empresa_id, []).append(a)

    try:
        server = smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=_EXTERNAL_TIMEOUT)
        server.starttls()
        server.login(MAIL_USERNAME, MAIL_PASSWORD)

        enviados = 0
        for eid, admins_eid in admins_por_empresa.items():
            vendas_mes_q = Venda.query.filter(
                extract('month', Venda.data_venda) == mes_passado,
                extract('year', Venda.data_venda) == ano_passado,
            )
            if eid is not None:
                vendas_mes_q = vendas_mes_q.filter(Venda.empresa_id == eid)
            vendas_mes = vendas_mes_q.options(joinedload(Venda.produto)).all()

            faturamento_total = sum(v.calcular_total() for v in vendas_mes)
            lucro_total = sum(v.calcular_lucro() for v in vendas_mes)
            qtd_vendas = len(vendas_mes)
            ticket_medio = faturamento_total / qtd_vendas if qtd_vendas > 0 else 0

            faturamento_fmt = formato_moeda(faturamento_total)
            lucro_fmt = formato_moeda(lucro_total)
            ticket_fmt = formato_moeda(ticket_medio)

            for admin in admins_eid:
                msg = MIMEMultipart('alternative')
                msg['Subject'] = f"📈 Relatório Mensal: {mes_ano_str} — Menino do Alho"
                msg['From'] = MAIL_USERNAME
                msg['To'] = admin.email

                corpo_html = render_template('emails/relatorio.html',
                                             nome=admin.nome or admin.username,
                                             mes_ano=mes_ano_str,
                                             faturamento=faturamento_fmt,
                                             lucro=lucro_fmt,
                                             qtd_vendas=qtd_vendas,
                                             ticket_medio=ticket_fmt)

                msg.attach(MIMEText(corpo_html, 'html'))
                server.send_message(msg)
                enviados += 1

        server.quit()
        return jsonify({'msg': f'Relatórios enviados com sucesso para {enviados} admin(s).'}), 200
    except Exception as e:
        from services.error_utils import erro_json
        return erro_json(e, 'Falha ao enviar relatório por e-mail.', contexto='disparar_relatorio')


@app.route('/api/backup_diario', methods=['GET', 'POST'])
@limiter.limit("5 per hour")
def backup_diario_email():
    """Gera backup CSV das tabelas críticas e envia por e-mail aos admins.

    Protegido por CRON_SECRET — projetado para ser chamado por um Cron Job
    externo (ex: cron-job.org) diariamente.

    Variáveis de ambiente necessárias na Render:
        CRON_SECRET   – token de autenticação (mesmo usado no relatório mensal)
        MAIL_USERNAME – e-mail remetente (ex: seuemail@gmail.com)
        MAIL_PASSWORD – App Password do Gmail (não a senha normal)
        MAIL_SERVER   – servidor SMTP (padrão: smtp.gmail.com)
        MAIL_PORT     – porta SMTP (padrão: 587)
        BACKUP_DEST_EMAIL – (opcional) e-mail de destino fixo; se ausente,
                            envia para todos os admins com e-mail cadastrado.
    """
    erro = _validar_cron_token()
    if erro is not None:
        return erro

    if not MAIL_USERNAME or not MAIL_PASSWORD:
        return jsonify({'erro': 'Credenciais de e-mail não configuradas (MAIL_USERNAME / MAIL_PASSWORD).'}), 500

    try:
        csv_bytes, nome_arquivo = gerar_arquivo_backup_csv()
        enviados = _enviar_backup_por_email(csv_bytes, nome_arquivo)
        current_app.logger.info(f"Backup diário (via HTTP) enviado para {enviados} destinatário(s).")
        return jsonify({
            'status': 'sucesso',
            'mensagem': f'Backup enviado com sucesso para {enviados} destinatário(s).',
            'arquivo': nome_arquivo,
            'destinatarios': enviados,
        }), 200
    except RuntimeError as e:
        # RuntimeError carrega mensagem de negócio, mas str(e) pode vazar
        # paths internos se originado de bibliotecas de terceiros.
        # Logamos o detalhe e devolvemos mensagem genérica ao caller.
        current_app.logger.warning('backup_diario_email RuntimeError: %s', e)
        return jsonify({'erro': 'Nenhum destinatário configurado ou dados de backup indisponíveis.'}), 404
    except Exception as e:
        from services.error_utils import erro_json
        return erro_json(
            e,
            'Falha ao gerar backup diário por e-mail.',
            extras={'status': 'erro'},
            chave_mensagem='mensagem',
            contexto='backup_diario_email',
        )



def _debug_routes_habilitadas() -> bool:
    """Endpoints com prefixo ``/debug`` só ficam ativos quando
    ``ENABLE_DEBUG_ROUTES=1``. Em produção mantenha desligado por padrão.
    """
    return os.environ.get('ENABLE_DEBUG_ROUTES') == '1'


def _resposta_debug_desabilitado():
    return jsonify({'erro': 'Endpoint de debug desabilitado neste ambiente.'}), 404


@app.route('/api/debug/testar_push', methods=['POST'])
@login_required
@csrf.exempt
@limiter.limit("10 per minute")
def debug_testar_push():
    """Dispara uma notificação Web Push de teste para o dispositivo do usuário atual.

    Busca a subscription mais recente do usuário no banco, envia um payload
    de teste via pywebpush e remove automaticamente subscriptions expiradas
    (HTTP 404/410). Útil para validar o fluxo de ponta a ponta.

    Só responde quando ``ENABLE_DEBUG_ROUTES=1`` no ambiente.

    Returns:
        JSON com ``status``, ``mensagem`` e detalhes do dispositivo testado.
    """
    if not _debug_routes_habilitadas():
        return _resposta_debug_desabilitado()

    from services.push_service import enviar_notificacao_push, vapid_configurado

    if not vapid_configurado():
        return jsonify({
            'status': 'erro',
            'mensagem': 'VAPID_PRIVATE_KEY ou VAPID_PUBLIC_KEY não configuradas no ambiente (Render). '
                        'Adicione as variáveis de ambiente e faça o deploy novamente.'
        }), 503

    sub = (
        PushSubscription.query
        .filter_by(user_id=current_user.id)
        .order_by(PushSubscription.criado_em.desc())
        .first()
    )

    if not sub:
        return jsonify({
            'status': 'erro',
            'mensagem': 'Nenhuma inscrição Push encontrada para este usuário. '
                        'Ative as notificações na seção "Notificações no Dispositivo" acima e tente novamente.'
        }), 404

    resultado = enviar_notificacao_push(
        current_user.id,
        'Teste de Conexão 🟢',
        'Se você está lendo isso, o Menino do Alho está conectado em background no seu aparelho!',
        '/dashboard',
        tag='push-teste',
    )

    if resultado['enviados'] < 1:
        if resultado['removidos'] > 0:
            return jsonify({
                'status': 'erro',
                'mensagem': 'Subscription expirada ou revogada pelo navegador. '
                            'Desative e reative as notificações para se inscrever novamente.',
            }), 410
        return jsonify({
            'status': 'erro',
            'mensagem': 'Falha ao enviar push de teste. Verifique as chaves VAPID e tente novamente.',
        }), 502

    current_app.logger.info(
        f"[DEBUG] Push de teste enviado para user_id={current_user.id} sub_id={sub.id}"
    )
    return jsonify({
        'status': 'ok',
        'mensagem': '✅ Notificação de teste enviada! Verifique seu dispositivo. '
                    'Se não aparecer, certifique-se que o app está fechado e que as permissões estão ativas.',
        'endpoint': sub.endpoint[:50] + '...',
        'sub_id': sub.id
    }), 200


@app.route('/api/cron/enviar_frase_diaria', methods=['GET', 'POST'])
@limiter.limit("120 per hour")
def enviar_frase_diaria():
    """Envia a frase filosófica do dia por e-mail/push no horário de cada usuário.

    Protegido por CRON_SECRET. Projetado para ser disparado **a cada minuto**
    por um cron externo; só envia quando ``horario_frase`` do usuário
    coincide com a hora atual no Brasil (America/Recife).
    """
    erro = _validar_cron_token()
    if erro is not None:
        return erro

    from services.notificacoes_pendencias import horario_bate

    hora_agora = get_hora_brasil_hhmm()
    frase = frase_do_dia()

    destinatarios = Usuario.query.filter(
        Usuario.notifica_frase == True,
        Usuario.email.isnot(None),
        Usuario.email != ''
    ).all()
    # Filtra pelo horário preferido (default 06:00 se coluna vazia).
    destinatarios = [
        u for u in destinatarios
        if horario_bate(getattr(u, 'horario_frase', None) or '06:00', hora_agora)
    ]

    data_hoje = datetime.now().strftime('%d/%m/%Y')

    # ── 1. Envio por e-mail ─────────────────────────────────────────────────
    emails_enviados = 0
    if destinatarios and MAIL_USERNAME and MAIL_PASSWORD:
        try:
            server = smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=_EXTERNAL_TIMEOUT)
            server.starttls()
            server.login(MAIL_USERNAME, MAIL_PASSWORD)

            for user in destinatarios:
                msg = MIMEMultipart('alternative')
                msg['Subject'] = f"🏛️ Sabedoria do Dia — {frase['autor']} [{data_hoje}]"
                msg['From'] = MAIL_USERNAME
                msg['To'] = user.email

                nome = user.nome or user.username or 'colega'
                corpo_html = f"""
                <div style="font-family: Georgia, 'Times New Roman', serif; max-width: 520px; margin: 0 auto; padding: 32px 24px;">
                    <p style="color: #6b7280; font-size: 12px; text-transform: uppercase; letter-spacing: 2px; margin-bottom: 24px;">Sabedoria do Dia</p>
                    <blockquote style="margin: 0; padding: 0 0 0 20px; border-left: 3px solid #059669; color: #1f2937; font-size: 18px; line-height: 1.7; font-style: italic;">
                        &ldquo;{frase['texto']}&rdquo;
                    </blockquote>
                    <p style="text-align: right; color: #6b7280; font-size: 14px; margin-top: 16px; font-weight: 600;">&mdash; {frase['autor']}</p>
                    <hr style="border: none; border-top: 1px solid #e5e7eb; margin: 32px 0 16px;">
                    <p style="color: #9ca3af; font-size: 11px;">
                        Olá, {nome}. Esta mensagem é enviada automaticamente pelo Sistema Menino do Alho.
                        Para deixar de receber, desative &ldquo;Frase Motivacional Diária&rdquo; nas Configurações.
                    </p>
                </div>
                """
                msg.attach(MIMEText(corpo_html, 'html', 'utf-8'))
                server.send_message(msg)
                emails_enviados += 1

            server.quit()
            current_app.logger.info(f"Frase diária enviada por e-mail para {emails_enviados} usuário(s).")
        except Exception as e:
            current_app.logger.error(f"Erro ao enviar frase diária por e-mail: {e}")

    # ── 2. Envio por Web Push ────────────────────────────────────────────────
    push_enviados = 0
    push_erros = 0
    push_removidos = 0
    from services.push_service import enviar_push_para_subscriptions, montar_payload_push, vapid_configurado

    if vapid_configurado():
        # Inclui usuários com frase ativa + horário batendo (mesmo sem e-mail).
        ids_email = {u.id for u in destinatarios}
        extras_push = Usuario.query.filter(
            Usuario.notifica_frase.is_(True),
        ).all()
        ids_notifica = set(ids_email)
        for u in extras_push:
            if horario_bate(getattr(u, 'horario_frase', None) or '06:00', hora_agora):
                ids_notifica.add(u.id)

        subs = PushSubscription.query.filter(
            PushSubscription.user_id.in_(ids_notifica)
        ).all() if ids_notifica else []
        payload = montar_payload_push(
            'Sabedoria do Dia 🏛️',
            f'"{frase["texto"]}" — {frase["autor"]}',
            '/',
            tag='frase-diaria',
        )
        resultado_push = enviar_push_para_subscriptions(subs, payload)
        push_enviados = resultado_push['enviados']
        push_erros = resultado_push['erros']
        push_removidos = resultado_push['removidos']
        current_app.logger.info(
            f"Web Push frase diária ({hora_agora}): {push_enviados} ok, {push_erros} erros, "
            f"{push_removidos} subscriptions removidas."
        )

    total_enviados = emails_enviados + push_enviados
    if total_enviados == 0 and not destinatarios and not push_enviados:
        return jsonify({
            'status': 'ok',
            'mensagem': f'Nenhum usuário com frase no horário {hora_agora}.',
            'hora': hora_agora,
            'enviados': 0,
        }), 200

    return jsonify({
        'status': 'ok',
        'mensagem': f'Frase diária enviada: {emails_enviados} e-mail(s), {push_enviados} push(es).',
        'hora': hora_agora,
        'frase': frase['texto'],
        'autor': frase['autor'],
        'emails_enviados': emails_enviados,
        'push_enviados': push_enviados,
        'push_erros': push_erros
    }), 200


@app.route('/api/cron/enviar_alertas_pendencias', methods=['GET', 'POST'])
@limiter.limit("120 per hour")
def enviar_alertas_pendencias():
    """Web Push de boletos / radar / logística no horário escolhido por usuário.

    Protegido por CRON_SECRET. Chamar **a cada minuto**; só envia o tipo
    cujo ``horario_*`` coincide com a hora atual no Brasil.

    Fundação WEB: com a aba fechada o browser não agenda de forma
    confiável — este cron + Web Push é o caminho suportado.
    """
    erro = _validar_cron_token()
    if erro is not None:
        return erro

    from sqlalchemy import or_
    from services.notificacoes_pendencias import (
        horario_bate,
        montar_alertas_pendencias,
        normalizar_horario,
    )
    from services.push_service import (
        enviar_notificacao_push,
        vapid_configurado,
    )

    if not vapid_configurado():
        return jsonify({
            'status': 'erro',
            'mensagem': 'VAPID não configurado; impossível enviar Web Push.',
        }), 503

    hora_agora = get_hora_brasil_hhmm()

    usuarios = Usuario.query.filter(
        or_(
            Usuario.notifica_boletos.is_(True),
            Usuario.notifica_radar.is_(True),
            Usuario.notifica_logistica.is_(True),
        ),
        Usuario.empresa_id.isnot(None),
    ).all()

    total_push = 0
    total_erros = 0
    usuarios_com_alerta = 0
    disparos = []

    for user in usuarios:
        tem_sub = PushSubscription.query.filter_by(user_id=user.id).count()
        if tem_sub < 1:
            continue

        # Quais tipos caem exatamente neste minuto?
        tipos_na_hora = []
        if user.notifica_boletos and horario_bate(
            getattr(user, 'horario_boletos', None) or '08:00', hora_agora
        ):
            tipos_na_hora.append('boletos')
        if user.notifica_radar and horario_bate(
            getattr(user, 'horario_radar', None) or '09:00', hora_agora
        ):
            tipos_na_hora.append('radar')
        if user.notifica_logistica and horario_bate(
            getattr(user, 'horario_logistica', None) or '07:30', hora_agora
        ):
            tipos_na_hora.append('logistica')

        if not tipos_na_hora:
            continue

        try:
            alertas = montar_alertas_pendencias(
                user,
                incluir_links=True,
                empresa_id=user.empresa_id,
            )
        except Exception as exc:
            current_app.logger.warning(
                'Cron alertas: falha ao montar user_id=%s: %s', user.id, exc
            )
            total_erros += 1
            continue

        alertas_filtrados = [a for a in alertas if a.get('tipo') in tipos_na_hora]
        if not alertas_filtrados:
            continue

        usuarios_com_alerta += 1
        for alerta in alertas_filtrados:
            try:
                resultado = enviar_notificacao_push(
                    user.id,
                    alerta['titulo'],
                    alerta['mensagem'],
                    alerta.get('link') or '/',
                    tag=f"cron-{alerta['tipo']}-{hora_agora}",
                )
                enviados = int(resultado.get('enviados') or 0)
                total_push += enviados
                total_erros += int(resultado.get('erros') or 0)
                if enviados:
                    disparos.append({
                        'user_id': user.id,
                        'tipo': alerta['tipo'],
                        'horario': normalizar_horario(
                            getattr(user, f"horario_{alerta['tipo']}", None)
                        ),
                    })
            except Exception as exc:
                total_erros += 1
                current_app.logger.warning(
                    'Cron alertas: push falhou user_id=%s tipo=%s: %s',
                    user.id, alerta.get('tipo'), exc,
                )

    return jsonify({
        'status': 'ok',
        'hora': hora_agora,
        'mensagem': (
            f'Alertas {hora_agora}: {usuarios_com_alerta} usuário(s), '
            f'{total_push} push(es).'
        ),
        'usuarios_avaliados': len(usuarios),
        'usuarios_com_alerta': usuarios_com_alerta,
        'push_enviados': total_push,
        'push_erros': total_erros,
        'disparos': disparos,
    }), 200


@app.route('/api/backup/excel')
@login_required
@master_required
def backup_excel():
    """Cofre de Dados: exporta Vendas, Clientes, Produtos e Caixa para download CSV.

    MASTER-only (auditoria P0): a função `gerar_arquivo_backup_csv()` consulta
    Venda/Cliente/Produto/LancamentoCaixa SEM filtro de tenant — abrir para
    DONO permitiria vazar dados de outros tenants. A versão tenant-aware
    deve ser construída em separado quando for necessário expor a feature
    para administradores de empresa.
    """
    csv_bytes, nome_arquivo = gerar_arquivo_backup_csv()
    return send_file(
        io.BytesIO(csv_bytes),
        download_name=nome_arquivo,
        as_attachment=True,
        mimetype='text/csv',
    )


# ============================================================
# REGISTRO DE BLUEPRINTS — refatoração estrutural (Fases 1 → 4)
# ============================================================
# IMPORTANTE: o import abaixo é deliberadamente colocado no FINAL
# de app.py. Os blueprints (routes/*.py) fazem ``from app import ...``
# para reusar helpers/decorators (tenant_required, master_required,
# _safe_db_commit, get_config, _logs_file, _pos_login_landing,
# query_tenant, query_documentos_tenant, empresa_id_atual, registrar_log,
# _is_ajax, _cloudinary_thumb_url, _produto_com_lock,
# _deletar_cloudinary_seguro, limpar_cache_dashboard,
# _arquivo_imagem_permitido, _processar_documento, _processar_pdf,
# _processar_documentos_pendentes, _vendas_do_pedido,
# _apagar_lancamentos_caixa_por_vendas, _usuario_pode_gerenciar_*,
# _resposta_sem_permissao, _empresa_id_para_documento, get_hoje_brasil,
# _EXTERNAL_TIMEOUT, COLUNA_ARQUIVO_PARA_BANCO etc.). Singletons
# (db, login_manager, csrf, cache, limiter) já vêm de extensions.py.
#
# IMPORTANTE — Fase 4: ``_limpar_valor_moeda`` migrou para ``routes/caixa.py``.
# Re-exportamos abaixo para que blueprints legados (vendas/produtos) que
# fazem ``from app import _limpar_valor_moeda`` continuem funcionando.
#
# Todos os blueprints de domínio (``produtos_bp``, ``clientes_bp``,
# ``vendas_bp``, ``documentos_bp``, ``dashboard_bp``, ``caixa_bp``) aplicam
# ``tenant_required`` automaticamente via ``before_request``. ``dashboard_bp``
# exempta apenas ``/`` (login ou entrada padrão em Vendas). ``documentos_bp`` mantém uma
# allowlist de endpoints públicos para o bot externo (token-based).
from routes.caixa import _limpar_valor_moeda  # re-export para vendas/produtos
from routes import (
    auth_bp, master_bp, clientes_bp, produtos_bp,
    vendas_bp, documentos_bp, dashboard_bp, caixa_bp, financeiro_bp, push_bp,
)

app.register_blueprint(auth_bp)
app.register_blueprint(master_bp)
app.register_blueprint(clientes_bp)
app.register_blueprint(produtos_bp)
app.register_blueprint(vendas_bp)
app.register_blueprint(documentos_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(caixa_bp)
app.register_blueprint(financeiro_bp)
app.register_blueprint(push_bp)

# CSRF exemption CIRÚRGICA — somente endpoints chamados por bots externos
# (autenticação via token no header Authorization). Todas as demais rotas
# de ``documentos_bp`` continuam protegidas pelo CSRF padrão da aplicação.
#
# Originalmente, no monólito ``app.py``, estas três rotas tinham o
# decorator ``@csrf.exempt`` aplicado diretamente. Em blueprints, o padrão
# oficial Flask-WTF é referenciar a view function via ``view_functions``
# após ``register_blueprint`` (que é o que fazemos abaixo).
for _endpoint in ('documentos.upload_documento',
                  'documentos.api_receber_automatico',
                  'documentos.api_bot_upload',
                  'push.push_subscribe',
                  'push.push_unsubscribe'):
    _vf = app.view_functions.get(_endpoint)
    if _vf is not None:
        csrf.exempt(_vf)
del _endpoint, _vf


if __name__ == '__main__':
    import os
    # Pega a porta da variável de ambiente do servidor (Render usa a variável PORT) ou usa 5000 como fallback local
    port = int(os.environ.get("PORT", 5000))
    # O host '0.0.0.0' é OBRIGATÓRIO para a Render conseguir acessar o app externamente
    app.run(host='0.0.0.0', port=port, debug=False)
