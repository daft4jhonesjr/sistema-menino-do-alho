"""Blueprint ``configuracoes`` — tabela de preços Frinense.

Rotas:
    * ``GET  /configuracoes/precos-frinense``
    * ``POST /api/precos-frinense/salvar``

A foto é lida no navegador. Aqui só entra o que a tela já conferiu.
A linha é sempre da ``empresa_id`` do usuário logado. O corpo da requisição
não escolhe o tenant.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, render_template, request, url_for
from flask_login import login_required

from extensions import limiter
from models import TabelaPrecoFrinense, db
from services.auth_utils import tenant_required
from services.config_helpers import registrar_log
from services.db_utils import _safe_db_commit, empresa_id_atual, query_tenant
from services.precos_frinense import (
    carregar_matriz,
    espelhar_1kg_frinense,
    limpar_nome_cliente,
    normalizar_data,
    sanitizar_para_salvar,
    schema_publico,
)

configuracoes_bp = Blueprint('configuracoes', __name__)

def _erro_tabela_ausente(exc):
    texto = str(exc).lower()
    if 'tabelas_preco_frinense' not in texto:
        return False
    return any(
        marca in texto
        for marca in ('no such table', 'does not exist', 'undefinedtable', 'não existe')
    )


def _query_registro():
    return (
        query_tenant(TabelaPrecoFrinense)
        .order_by(TabelaPrecoFrinense.id.desc())
        .first()
    )


def _buscar_registro():
    """Lê a tabela do tenant. Se ela ainda não existir, cria só essa tabela."""
    try:
        return _query_registro()
    except Exception as exc:
        db.session.rollback()
        if not _erro_tabela_ausente(exc):
            raise
        current_app.logger.warning('Criando tabela ausente tabelas_preco_frinense.')
        TabelaPrecoFrinense.__table__.create(db.engine, checkfirst=True)
        return _query_registro()


def _formatar_atualizado(momento):
    if momento is None:
        return None
    try:
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=timezone.utc)
        local = momento.astimezone(ZoneInfo('America/Recife'))
        return local.strftime('%d/%m/%Y %H:%M')
    except Exception:
        return momento.strftime('%d/%m/%Y %H:%M')


def _descricao_log_salvou(data_tabela, cliente_nome):
    partes = ['Atualizou a tabela de preços Frinense']
    if data_tabela and len(data_tabela) == 10:
        partes.append(
            'data ' + data_tabela[8:10] + '/' + data_tabela[5:7] + '/' + data_tabela[0:4]
        )
    elif data_tabela:
        partes.append('data ' + data_tabela)
    if cliente_nome:
        partes.append('cliente ' + cliente_nome)
    return '. '.join(partes) + '.'


@configuracoes_bp.route('/configuracoes/precos-frinense', methods=['GET'])
@login_required
@tenant_required
def precos_frinense():
    registro = _buscar_registro()
    dados_f = espelhar_1kg_frinense(sanitizar_para_salvar(
        carregar_matriz(registro.dados_frinense) if registro else {},
        'frinense',
    ))
    dados_c = sanitizar_para_salvar(
        carregar_matriz(registro.dados_cliente) if registro else {},
        'cliente',
    )
    esquema = schema_publico()
    boot = {
        'data_tabela': (registro.data_tabela or '') if registro else '',
        'cliente_nome': (registro.cliente_nome or '') if registro else '',
        'dados_frinense': dados_f,
        'dados_cliente': dados_c,
        'limiar_pacote': esquema['limiar_pacote'],
        'fatores_pacote': esquema['fatores_pacote'],
        'salvar_url': url_for('configuracoes.salvar_precos_frinense'),
    }
    return render_template(
        'configuracoes/precos_frinense.html',
        schema=esquema,
        boot=boot,
        atualizado_em=_formatar_atualizado(registro.atualizado_em) if registro else None,
    )


@configuracoes_bp.route('/api/precos-frinense/salvar', methods=['POST'])
@limiter.limit(
    '30 per minute',
    methods=['POST'],
    error_message='Muitas gravações seguidas. Aguarde um instante.',
)
@login_required
@tenant_required
def salvar_precos_frinense():
    if request.content_length and request.content_length > 200_000:
        return jsonify(ok=False, erro='Os dados enviados são grandes demais.'), 400
    corpo = request.get_json(silent=True)
    if not isinstance(corpo, dict):
        return jsonify(ok=False, erro='Envie os preços em JSON.'), 400
    eid = empresa_id_atual()
    if not eid:
        return jsonify(ok=False, erro='Empresa não identificada.'), 403

    bruto_data = corpo.get('data_tabela')
    data_tabela = normalizar_data(bruto_data)
    if bruto_data not in (None, '') and data_tabela is None:
        return jsonify(ok=False, erro='Data da tabela inválida. Use o formato AAAA-MM-DD.'), 400
    cliente_nome = limpar_nome_cliente(corpo.get('cliente_nome'))
    dados_f = sanitizar_para_salvar(corpo.get('dados_frinense') or {}, 'frinense')
    dados_c = sanitizar_para_salvar(corpo.get('dados_cliente') or {}, 'cliente')

    registro = _buscar_registro()
    agora = datetime.utcnow()
    if registro is None:
        registro = TabelaPrecoFrinense(empresa_id=eid, atualizado_em=agora)
        db.session.add(registro)
    registro.empresa_id = eid
    registro.data_tabela = data_tabela
    registro.cliente_nome = cliente_nome
    registro.dados_frinense = json.dumps(dados_f, ensure_ascii=False, separators=(',', ':'))
    registro.dados_cliente = json.dumps(dados_c, ensure_ascii=False, separators=(',', ':'))
    registro.atualizado_em = agora
    ok, err = _safe_db_commit()
    if not ok:
        current_app.logger.error('Falha ao salvar preços Frinense: %s', err)
        return jsonify(ok=False, erro='Não foi possível salvar. Tente de novo.'), 500
    try:
        registrar_log('EDITAR', 'CONFIGURACOES', _descricao_log_salvou(data_tabela, cliente_nome))
    except Exception:
        current_app.logger.exception('Falha ao auditar preços Frinense')
    return jsonify(
        ok=True,
        atualizado_em=_formatar_atualizado(agora),
        data_tabela=data_tabela or '',
        cliente_nome=cliente_nome or '',
    )
