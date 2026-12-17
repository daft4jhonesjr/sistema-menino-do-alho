"""Blueprint ``vendas`` — CRUD operacional de Vendas/Pedidos.

Rotas extraídas do legado ``app.py`` (Fase 3 da refatoração):
    * GET  /vendas                                  listar_vendas
    * GET  /api/clientes/buscar                     buscar_clientes_vendas
    * GET  /api/vendas/sugerir-empresa              sugerir_empresa_venda
    * GET  /api/vendas/sugerir-quantidade           sugerir_quantidade_venda
    * POST /vendas/exportar_relatorio               exportar_relatorio_vendas
    * GET  /logistica                               logistica
    * POST /logistica/toggle/<venda_id>             toggle_entrega
    * POST /logistica/bulk_update                   logistica_bulk_update
    * POST /api/logistica/otimizar-rota             otimizar_rota_logistica
    * GET/POST /vendas/novo                         nova_venda
    * POST /add_venda                               add_venda             (alias AJAX)
    * POST /processar_carrinho                      processar_carrinho
    * POST /venda/adicionar_item                    venda_adicionar_item
    * POST /api/vendas/item/trocar                  trocar_item_venda
    * GET/POST /vendas/editar/<id>                  editar_venda
    * POST /venda/excluir_item/<id>                 excluir_item_venda
    * POST /vendas/excluir/<id>                     excluir_venda
    * POST /venda/atualizar_status/<id_venda>       atualizar_status_venda
    * POST /vendas/<id>/atualizar_situacao_rapida   atualizar_situacao_rapida
    * GET  /venda/recibo/<id>                       recibo_venda
    * POST /vendas/pedidos-selecionados/pdf         pdf_pedidos_selecionados
    * GET  /api/pedidos                             api_pedidos
    * POST /api/vendas/<id>/desvincular/<tipo>      desvincular_documento_rapido
    * POST /api/vendas/sincronizar_transferencias   sincronizar_transferencias
    * POST /api/vendas/<id>/clonar_documentos       clonar_documentos_por_nf
    * POST /vendas/deletar_massa                    vendas_deletar_massa
    * POST /vendas/editar_massa                     vendas_editar_massa
    * GET/POST /vendas/importar                     importar_vendas       (admin)

Endpoints novos: prefixo ``vendas.`` (ex.: ``vendas.listar_vendas``).

Proteção automática de tenant
-----------------------------
Toda rota deste blueprint exige ``login_required`` + ``tenant_required``,
aplicados via ``before_request``, exceto o feed público
``/api/calendario/feed.ics`` (autenticado por token HMAC na query).
Rotas que precisam de privilégio extra (ex.: ``importar_vendas``)
mantêm o ``@admin_required`` no handler.

Helpers compartilhados (``_vendas_do_pedido``, ``_apagar_lancamentos_caixa_por_vendas``)
permanecem em ``app.py`` e são importados via late import porque são usados
por documentos e pelo módulo de processamento automático de PDFs.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import ceil
import csv
import io
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, jsonify, session, current_app, Response, make_response,
)
from flask_login import current_user
from sqlalchemy import and_, asc, case, desc, exists, func, nulls_last, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, joinedload, selectinload
import pandas as pd
from werkzeug.utils import secure_filename

from models import db, Cliente, Produto, Venda, Documento, LancamentoCaixa, Lembrete, ItemOrcamento, Fornecedor, TipoProduto
from quotes import frase_do_dia, FRASES
from services.auth_utils import (
    tenant_required, admin_required, _is_ajax,
    _e_admin_tenant, _usuario_pode_gerenciar_venda,
    _resposta_sem_permissao, _assumir_ownership_venda_orfa,
    _checar_permissao_ou_redirecionar,
)
from services.db_utils import (
    query_tenant, query_documentos_tenant, empresa_id_atual,
)
from services.cache_utils import limpar_cache_dashboard
from services.error_utils import erro_json
from services.documentos_services import (
    _listar_documentos_recem_chegados,
    _sincronizar_documentos_pendentes_apos_vinculo,
)
from services.config_helpers import (
    registrar_log, get_hoje_brasil,
)
from services.query_utils import filtro_ano_data_venda
from services.files_utils import _deletar_cloudinary_seguro
from services.pendencia_documental import texto_pendencia_documental
from services.perda_edicao import (
    _abater_excedente_grupo,
    _ajustar_lancamentos_perda,
    _aplicar_regra_perda,
    _decimal_moeda,
    _edicao_marca_perda,
)
from services.totais_mes_vendas import totais_por_mes_pedidos
from services.vencimento_boleto import (
    classificar_financeiro_pedido,
    linha_e_perda,
    montar_blocos_vencidos,
    pedido_esta_vencido,
    registrar_prazo_comercial,
    separar_linhas_pedido,
)
from services.faturadora import (
    explicar_bloqueio_documento_na_venda,
    grupo_dentro_limite_transferencia,
    identificar_faturadora_documento,
    montar_chaves_transferencia,
    nf_digitos,
    normalizar_empresa_faturadora,
    obter_raiz_cnpj_cliente,
    qtd_pedidos_transferencia,
)
from services.transferencia_documentos import (
    herdar_documentos_transferencia,
    marcar_heranca_bloqueada,
    nfs_brutas_dos_grupos_na_pagina,
    realocar_documentos_compartilhados,
    sincronizar_lista_por_grupos,
)
from services.fornecedor_pedido import (
    expr_eh_fornecedor_pedido,
    faturadora_eh_pedido,
    nomes_fornecedores_pedido,
)
from services.pedido_consolidado import (
    formatar_moeda_br,
    linhas_resumo_clientes_pdf,
    montar_documento_pedido,
    nome_arquivo_pedido_pdf,
    nomes_fornecedores_modelo_pedido,
    parse_ids_selecionados,
)
from services.vendas_services import (
    _vendas_do_pedido, _apagar_lancamentos_caixa_por_vendas,
    _produto_com_lock,
    _resincronizar_pagamento_venda,
    _garantir_valor_pago_se_pago,
    _propagar_quitacao_para_irmas,
)
from services.pendencias_financeiras import (
    expr_pedido_quitado_por_soma,
    filtros_linha_pendente_cobravel,
    saldo_aberto_expr,
)
from services.estoque_fifo import alocar_baixa_fifo
from services.csv_utils import (
    _msg_linha, _strip_quotes,
    _normalizar_nome_busca, _parse_preco, _parse_quantidade,
    _parse_data_flex,
)
# ``_limpar_valor_moeda`` é helper nativo do livro caixa, reutilizado
# aqui em formulários monetários.
from routes.caixa import _limpar_valor_moeda


vendas_bp = Blueprint('vendas', __name__)


# ============================================================
# Proteção automática de tenant para todo o blueprint
# ============================================================
# Feed ICS: Apple/Google Calendar sincronizam sem cookie de sessão.
_ENDPOINTS_PUBLICOS = frozenset({
    'vendas.calendario_feed_ics',
})

# Endpoints de logística exigem permissão 'logistica'; demais rotas exigem 'vendas'.
_ENDPOINTS_LOGISTICA = frozenset({
    'vendas.logistica',
    'vendas.api_logistica_dados',
    'vendas.toggle_entrega',
    'vendas.marcar_entregue_rapido',
    'vendas.logistica_bulk_update',
    'vendas.logistica_remanejo',
    'vendas.salvar_ordem_logistica',
    'vendas.otimizar_rota_logistica',
})


@vendas_bp.before_request
def _exigir_tenant_em_todas_rotas():
    """Aplica ``@login_required`` + ``@tenant_required`` em todas as rotas
    deste blueprint via hook centralizado."""
    if request.endpoint in _ENDPOINTS_PUBLICOS:
        return None

    @tenant_required
    def _ok():
        return None

    resp = _ok()
    if resp is not None:
        return resp
    modulo = 'logistica' if request.endpoint in _ENDPOINTS_LOGISTICA else 'vendas'
    return _checar_permissao_ou_redirecionar(modulo)


# ============================================================
# Feed Webcal / ICS (Apple Calendar, Google Calendar, etc.)
# ============================================================
@vendas_bp.route('/api/calendario/feed.ics', methods=['GET'])
def calendario_feed_ics():
    """Exporta entregas, boletos, lembretes e orçamento (mês atual + futuro) em ICS.

    Autenticação: ``?token={empresa_id}.{hmac}`` — o cliente de calendário
    não envia cookies Flask-Login.
    """
    from services.calendario_ics import (
        validar_token_calendario,
        montar_feed_ics,
    )

    empresa_id = validar_token_calendario(request.args.get('token'))
    if empresa_id is None:
        return Response(
            'Token inválido ou ausente.',
            status=401,
            mimetype='text/plain',
        )

    try:
        hoje = get_hoje_brasil()
        inicio = date(hoje.year, hoje.month, 1)
        payload = montar_feed_ics(empresa_id, inicio=inicio)
    except Exception:
        current_app.logger.exception('Falha ao gerar feed ICS do calendário')
        db.session.rollback()
        return Response(
            'Erro ao gerar calendário.',
            status=500,
            mimetype='text/plain',
        )

    return Response(
        payload,
        mimetype='text/calendar',
        headers={
            'Content-Disposition': 'inline; filename=feed.ics',
            'Cache-Control': 'no-cache, no-store, must-revalidate',
        },
    )


def _webcal_url_calendario():
    """Monta ``webcal://host/api/calendario/feed.ics?token=...`` do tenant atual."""
    eid = empresa_id_atual()
    if not eid:
        return None
    from services.calendario_ics import gerar_token_calendario

    token = gerar_token_calendario(eid)
    path = url_for('vendas.calendario_feed_ics', token=token)
    # Protocolo webcal força o SO a abrir o app nativo de calendário.
    return f'webcal://{request.host}{path}'


# ============================================================
# Lembretes do Calendário de Vendas
# ============================================================
_RECORRENCIAS_LEMBRETE = {
    'nunca': 'nunca',
    'never': 'nunca',
    'none': 'nunca',
    'diaria': 'diaria',
    'diariamente': 'diaria',
    'daily': 'diaria',
    'semanal': 'semanal',
    'semanalmente': 'semanal',
    'weekly': 'semanal',
    'mensal': 'mensal',
    'mensalmente': 'mensal',
    'monthly': 'mensal',
    'anual': 'anual',
    'anualmente': 'anual',
    'yearly': 'anual',
}


def _normalizar_horario_lembrete(raw):
    """Devolve ``HH:MM``, ``None`` se vazio, ou ``False`` se inválido."""
    txt = (raw or '').strip()
    if not txt:
        return None
    m = re.match(r'^(\d{1,2}):(\d{2})$', txt)
    if not m:
        return False
    hora, minuto = int(m.group(1)), int(m.group(2))
    if hora > 23 or minuto > 59:
        return False
    return f'{hora:02d}:{minuto:02d}'


def _normalizar_recorrencia_lembrete(raw):
    """Devolve a chave canônica ou ``None`` se o valor não for reconhecido."""
    val = (raw or '').strip().lower()
    if not val:
        return 'nunca'
    return _RECORRENCIAS_LEMBRETE.get(val)


def _proxima_data_lembrete(data_obj, recorrencia):
    """Próxima data da série. ``None`` quando a repetição é 'nunca'."""
    import calendar

    if recorrencia == 'diaria':
        return data_obj + timedelta(days=1)
    if recorrencia == 'semanal':
        return data_obj + timedelta(days=7)
    if recorrencia == 'mensal':
        mes = data_obj.month + 1
        ano = data_obj.year
        if mes > 12:
            mes = 1
            ano += 1
        ultimo = calendar.monthrange(ano, mes)[1]
        return data_obj.replace(year=ano, month=mes, day=min(data_obj.day, ultimo))
    if recorrencia == 'anual':
        try:
            return data_obj.replace(year=data_obj.year + 1)
        except ValueError:
            return data_obj.replace(year=data_obj.year + 1, day=28)
    return None


def _lembrete_para_dict(lembrete, filhos=None):
    horario = (getattr(lembrete, 'horario', None) or '')
    recorrencia = (getattr(lembrete, 'recorrencia', None) or 'nunca')
    data_iso = lembrete.data.isoformat() if getattr(lembrete, 'data', None) else ''
    parent_id = getattr(lembrete, 'parent_id', None)
    try:
        parent_id = int(parent_id) if parent_id else None
    except (TypeError, ValueError):
        parent_id = None
    return {
        'id': lembrete.id,
        'data': data_iso,
        'descricao': lembrete.descricao,
        'concluido': bool(getattr(lembrete, 'concluido', False)),
        'ordem': int(getattr(lembrete, 'ordem', 0) or 0),
        'horario': horario,
        'time': horario,
        'recorrencia': recorrencia,
        'recurrence': recorrencia,
        'parent_id': parent_id,
        'filhos': list(filhos or []),
        'tipo': 'manual',
    }


def _horario_ordenacao_lembrete(horario):
    """``HH:MM`` normalizado, ou vazio quando não há horário utilizável."""
    txt = (horario or '').strip()
    if re.match(r'^\d{2}:\d{2}$', txt):
        return txt
    return ''


def _chave_ordenacao_lembrete_pai(item):
    """Pais com horário primeiro (cedo → tarde); sem horário no fim; depois ``ordem``.

    Espelha ``key=lambda x: (sem_horario, horario, ordem)``. O id desempata
    registros com a mesma ordem.
    """
    if isinstance(item, dict):
        horario = item.get('horario') or item.get('time') or ''
        ordem = item.get('ordem') or 0
        ident = item.get('id') or 0
    else:
        horario = getattr(item, 'horario', None) or ''
        ordem = getattr(item, 'ordem', None) or 0
        ident = getattr(item, 'id', None) or 0
    horario = _horario_ordenacao_lembrete(horario)
    try:
        ordem = int(ordem or 0)
    except (TypeError, ValueError):
        ordem = 0
    try:
        ident = int(ident or 0)
    except (TypeError, ValueError):
        ident = 0
    return (horario == '', horario, ordem, ident)


def _ordenar_lembretes_pai(raizes):
    """Ordena só a lista de raízes. Os ``filhos`` de cada pai permanecem no lugar."""
    if not raizes:
        return raizes
    raizes.sort(key=_chave_ordenacao_lembrete_pai)
    return raizes


def _arvore_lembretes(lembretes):
    """Aninha sub-lembretes no master quando os dois estão no mesmo conjunto.

    Itens cujo pai não está no conjunto (outro dia, excluído) sobem como raiz
    para não sumirem da agenda. As raízes (lembretes pai) saem ordenadas por
    horário; a lista ``filhos`` de cada pai conserva a ordem em que chegou.
    """
    nos = {}
    for lem in lembretes:
        nos[lem.id] = _lembrete_para_dict(lem, filhos=[])
    raizes = []
    for lem in lembretes:
        no = nos[lem.id]
        pai_id = no.get('parent_id')
        if pai_id and pai_id in nos and pai_id != lem.id:
            nos[pai_id]['filhos'].append(no)
        else:
            raizes.append(no)
    return _ordenar_lembretes_pai(raizes)


def _resolver_pai_lembrete():
    """Valida ``parent_id`` do formulário. Devolve ``(pai_ou_None, erro)``."""
    raw = (request.form.get('parent_id') or '').strip()
    if not raw:
        return None, None
    try:
        pid = int(raw)
    except (TypeError, ValueError):
        return None, 'Lembrete principal inválido.'
    if pid <= 0:
        return None, 'Lembrete principal inválido.'
    pai = query_tenant(Lembrete).filter_by(id=pid).first()
    if not pai:
        return None, 'Lembrete principal não encontrado.'
    if getattr(pai, 'parent_id', None):
        return None, 'Só é possível criar sub-lembretes em um lembrete principal.'
    if not pai.data:
        return None, 'Lembrete principal sem data.'
    return pai, None


def _proxima_ordem_lembrete(empresa_id, data_obj, parent_id):
    consulta = (
        db.session.query(func.coalesce(func.max(Lembrete.ordem), -1))
        .filter(
            Lembrete.empresa_id == empresa_id,
            Lembrete.data == data_obj,
        )
    )
    if parent_id:
        consulta = consulta.filter(Lembrete.parent_id == parent_id)
    else:
        consulta = consulta.filter(Lembrete.parent_id.is_(None))
    valor = consulta.scalar()
    if valor is None:
        valor = -1
    return int(valor) + 1


def _excluir_lembrete_e_filhos(lembrete):
    """Remove o lembrete e toda a subárvore (o banco pode não ter FK CASCADE)."""
    filhos = query_tenant(Lembrete).filter_by(parent_id=lembrete.id).all()
    for filho in filhos:
        _excluir_lembrete_e_filhos(filho)
    db.session.delete(lembrete)


def _mover_arvore_para_data(lembrete, data_origem, data_destino):
    """Leva o lembrete e os sub-lembretes que ainda estão no mesmo dia."""
    lembrete.data = data_destino
    filhos = (
        query_tenant(Lembrete)
        .filter_by(parent_id=lembrete.id, data=data_origem)
        .all()
    )
    for filho in filhos:
        _mover_arvore_para_data(filho, data_origem, data_destino)


def _ler_horario_recorrencia_form():
    horario = _normalizar_horario_lembrete(
        request.form.get('time') or request.form.get('horario')
    )
    if horario is False:
        return None, None, 'Horário inválido. Use o formato HH:MM.'
    recorrencia = _normalizar_recorrencia_lembrete(
        request.form.get('recurrence') or request.form.get('recorrencia')
    )
    if recorrencia is None:
        return None, None, 'Repetição inválida.'
    return horario, recorrencia, None


def _gerar_proximo_lembrete(lembrete):
    """Cria a ocorrência seguinte ao concluir um lembrete recorrente.

    Não duplica se essa conclusão já tiver gerado a próxima.
    """
    recorrencia = (getattr(lembrete, 'recorrencia', None) or 'nunca')
    if recorrencia == 'nunca' or not lembrete.data:
        return None
    ja_gerado = (
        query_tenant(Lembrete)
        .filter_by(origem_id=lembrete.id)
        .first()
    )
    if ja_gerado:
        return None
    proxima = _proxima_data_lembrete(lembrete.data, recorrencia)
    if not proxima:
        return None
    novo = Lembrete(
        empresa_id=lembrete.empresa_id,
        data=proxima,
        descricao=lembrete.descricao,
        concluido=False,
        ordem=_proxima_ordem_lembrete(
            lembrete.empresa_id, proxima, getattr(lembrete, 'parent_id', None),
        ),
        horario=getattr(lembrete, 'horario', None),
        recorrencia=recorrencia,
        origem_id=lembrete.id,
        parent_id=getattr(lembrete, 'parent_id', None),
    )
    db.session.add(novo)
    db.session.flush()
    return novo


@vendas_bp.route('/lembretes/criar', methods=['POST'])
def criar_lembrete():
    """Cria um lembrete manual para o calendário de entregas/vendas."""
    data_raw   = (request.form.get('data') or '').strip()
    descricao  = (request.form.get('descricao') or '').strip()[:500]

    if not data_raw or not descricao:
        return jsonify({'ok': False, 'erro': 'Data e descrição são obrigatórias.'}), 400

    try:
        from datetime import date as _date
        data_obj = _date.fromisoformat(data_raw)
    except ValueError:
        return jsonify({'ok': False, 'erro': 'Data inválida.'}), 400

    horario, recorrencia, erro_meta = _ler_horario_recorrencia_form()
    if erro_meta:
        return jsonify({'ok': False, 'erro': erro_meta}), 400

    pai, erro_pai = _resolver_pai_lembrete()
    if erro_pai:
        status = 404 if erro_pai == 'Lembrete principal não encontrado.' else 400
        return jsonify({'ok': False, 'erro': erro_pai}), status
    if pai and pai.data != data_obj:
        return jsonify({
            'ok': False,
            'erro': 'O sub-lembrete deve ficar no mesmo dia do lembrete principal.',
        }), 400

    try:
        parent_id = pai.id if pai else None
        lembrete = Lembrete(
            empresa_id=empresa_id_atual(),
            data=data_obj,
            descricao=descricao,
            ordem=_proxima_ordem_lembrete(empresa_id_atual(), data_obj, parent_id),
            horario=horario,
            recorrencia=recorrencia,
            parent_id=parent_id,
        )
        db.session.add(lembrete)
        db.session.commit()
        payload = _lembrete_para_dict(lembrete)
        payload['ok'] = True
        return jsonify(payload)
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao salvar lembrete.'}), 500


@vendas_bp.route('/lembretes/<int:id>/editar', methods=['POST'])
def editar_lembrete(id):
    """Atualiza descrição, horário e repetição de um lembrete manual."""
    lembrete = query_tenant(Lembrete).filter_by(id=id).first_or_404()
    descricao = (request.form.get('descricao') or '').strip()[:500]
    if not descricao:
        return jsonify({'ok': False, 'erro': 'A descrição não pode estar vazia.'}), 400
    horario, recorrencia, erro_meta = _ler_horario_recorrencia_form()
    if erro_meta:
        return jsonify({'ok': False, 'erro': erro_meta}), 400
    try:
        lembrete.descricao = descricao
        lembrete.horario = horario
        lembrete.recorrencia = recorrencia
        db.session.commit()
        payload = _lembrete_para_dict(lembrete)
        payload['ok'] = True
        return jsonify(payload)
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao editar lembrete.'}), 500


@vendas_bp.route('/lembretes/<int:id>/concluir', methods=['POST'])
def concluir_lembrete(id):
    """Alterna o status concluído do lembrete (soft-completion).

    Ao marcar como concluído um lembrete com repetição, gera a próxima
    ocorrência (mesmo horário e mesma regra) na data seguinte da série.
    """
    lembrete = query_tenant(Lembrete).filter_by(id=id).first_or_404()
    try:
        lembrete.concluido = not bool(lembrete.concluido)
        proximo = _gerar_proximo_lembrete(lembrete) if lembrete.concluido else None
        db.session.commit()
        payload = _lembrete_para_dict(lembrete)
        payload['ok'] = True
        payload['proximo'] = _lembrete_para_dict(proximo) if proximo else None
        return jsonify(payload)
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao concluir lembrete.'}), 500


@vendas_bp.route('/lembretes/<int:id>/excluir', methods=['POST'])
def excluir_lembrete(id):
    """Remove um lembrete do calendário."""
    lembrete = query_tenant(Lembrete).filter_by(id=id).first_or_404()
    try:
        _excluir_lembrete_e_filhos(lembrete)
        db.session.commit()
        return jsonify({'ok': True})
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao excluir lembrete.'}), 500


@vendas_bp.route('/lembretes/<int:id>/adiar', methods=['POST'])
def adiar_lembrete(id):
    """Adia o lembrete em 1 dia (mantém descrição e status concluído)."""
    lembrete = query_tenant(Lembrete).filter_by(id=id).first_or_404()
    try:
        if not lembrete.data:
            return jsonify({'ok': False, 'erro': 'Lembrete sem data.'}), 400
        origem = lembrete.data
        destino = origem + timedelta(days=1)
        _mover_arvore_para_data(lembrete, origem, destino)
        db.session.commit()
        payload = _lembrete_para_dict(lembrete)
        payload.update({
            'ok': True,
            'status': 'success',
            'nova_data': lembrete.data.strftime('%Y-%m-%d'),
        })
        return jsonify(payload)
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao adiar lembrete.'}), 500


@vendas_bp.route('/lembretes/<int:id>/voltar', methods=['POST'])
def voltar_lembrete(id):
    """Retrocede o lembrete em 1 dia (desfazer adiamento / antecipar)."""
    lembrete = query_tenant(Lembrete).filter_by(id=id).first_or_404()
    try:
        if not lembrete.data:
            return jsonify({'ok': False, 'erro': 'Lembrete sem data.'}), 400
        origem = lembrete.data
        destino = origem - timedelta(days=1)
        _mover_arvore_para_data(lembrete, origem, destino)
        db.session.commit()
        payload = _lembrete_para_dict(lembrete)
        payload.update({
            'ok': True,
            'status': 'success',
            'nova_data': lembrete.data.strftime('%Y-%m-%d'),
        })
        return jsonify(payload)
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao voltar lembrete.'}), 500


@vendas_bp.route('/lembretes/reordenar', methods=['POST'])
def reordenar_lembretes():
    """Persiste a ordem dos lembretes manuais após drag & drop (iOS)."""
    payload = request.get_json(silent=True) or {}
    ids_raw = payload.get('ids') or request.form.getlist('ids[]') or []
    if isinstance(ids_raw, str):
        ids_raw = [x.strip() for x in ids_raw.split(',') if x.strip()]

    ids = []
    for raw in ids_raw:
        try:
            ids.append(int(str(raw).replace('lem-', '').strip()))
        except (TypeError, ValueError):
            continue

    if not ids:
        return jsonify({'ok': False, 'erro': 'Lista de IDs vazia.'}), 400

    try:
        lembretes = (
            query_tenant(Lembrete)
            .filter(Lembrete.id.in_(ids))
            .all()
        )
        by_id = {l.id: l for l in lembretes}
        for idx, lid in enumerate(ids):
            lem = by_id.get(lid)
            if lem is not None:
                lem.ordem = idx
        db.session.commit()
        return jsonify({'ok': True, 'ids': ids})
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao reordenar lembretes.'}), 500


@vendas_bp.route('/logistica/ordem', methods=['POST'])
def salvar_ordem_logistica():
    """Persiste a ordem da carga/rota na sessão (drag & drop iOS)."""
    payload = request.get_json(silent=True) or {}
    ids = payload.get('ids') or []
    if not isinstance(ids, list):
        return jsonify({'ok': False, 'erro': 'ids deve ser uma lista.'}), 400
    # Normaliza para strings (grupos data-ids podem ter vírgulas)
    session['logistica_ordem'] = [str(x) for x in ids if x is not None and str(x).strip()]
    session.modified = True
    return jsonify({'ok': True, 'count': len(session['logistica_ordem'])})


# Fallback do galpão quando Configuracao.endereco_deposito estiver vazio
# ou a geocodificação Nominatim falhar. Env: GALPAO_LAT / GALPAO_LON / GALPAO_ENDERECO.
_GALPAO_LAT_DEFAULT = -9.3891
_GALPAO_LON_DEFAULT = -40.5030
_GALPAO_ENDERECO_DEFAULT = 'Petrolina, PE'
_NOMINATIM_USER_AGENT = 'SistemaMeninoDoAlho/1.0 (logistica-rota; contato@meninodoalho.local)'


def _coords_galpao_fallback():
    """Coordenadas de fallback (env ou default hardcoded). Retorna (lat, lon)."""
    try:
        lat = float(os.environ.get('GALPAO_LAT', _GALPAO_LAT_DEFAULT))
        lon = float(os.environ.get('GALPAO_LON', _GALPAO_LON_DEFAULT))
        return lat, lon
    except (TypeError, ValueError):
        return _GALPAO_LAT_DEFAULT, _GALPAO_LON_DEFAULT


def _endereco_galpao():
    """Endereço textual do depósito: Configuracao → env → fallback Petrolina, PE."""
    try:
        from app import get_config
        config = get_config()
        end = (getattr(config, 'endereco_deposito', None) or '').strip()
        if end:
            return end
    except Exception:
        pass
    return (os.environ.get('GALPAO_ENDERECO') or _GALPAO_ENDERECO_DEFAULT).strip()


def _resolver_origem_galpao():
    """Resolve (lat, lon, endereco) do depósito via Nominatim.

    Usa o endereço configurado no banco; se a geocodificação falhar,
    cai no fallback de coordenadas (env/default).
    """
    endereco = _endereco_galpao()
    lat, lon = _geocodificar_nominatim(endereco)
    if lat is None or lon is None:
        lat, lon = _coords_galpao_fallback()
    return lat, lon, endereco


def _geocodificar_nominatim(endereco):
    """Consulta Nominatim e retorna (lat, lon) ou (None, None). Timeout 2s."""
    endereco = (endereco or '').strip()
    if not endereco:
        return None, None
    q = urllib.parse.quote(endereco)
    url = (
        'https://nominatim.openstreetmap.org/search'
        f'?format=json&q={q}&limit=1&countrycodes=br'
    )
    req = urllib.request.Request(
        url,
        headers={'User-Agent': _NOMINATIM_USER_AGENT, 'Accept': 'application/json'},
    )
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        if not data:
            return None, None
        return float(data[0]['lat']), float(data[0]['lon'])
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None, None


def _resolver_coords_cliente(cliente):
    """Usa lat/lon cacheados ou geocodifica e persiste no cliente.

    Returns:
        tuple: (lat, lon, endereco_usado) ou (None, None, endereco_ou_vazio).
    """
    if not cliente:
        return None, None, ''

    endereco = (getattr(cliente, 'endereco_para_mapa', None) or cliente.endereco or '').strip()

    if cliente.latitude is not None and cliente.longitude is not None:
        try:
            return float(cliente.latitude), float(cliente.longitude), endereco
        except (TypeError, ValueError):
            pass

    if not endereco:
        return None, None, ''

    lat, lon = _geocodificar_nominatim(endereco)
    if lat is None or lon is None:
        return None, None, endereco

    cliente.latitude = lat
    cliente.longitude = lon
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        # Coordenadas ainda são válidas para esta requisição mesmo se o save falhar
    return lat, lon, endereco


def _chamar_osrm_trip(coords_lon_lat):
    """Chama OSRM Trip Service. coords_lon_lat: lista de (lon, lat).

    Returns:
        dict com distance_m, duration_s, waypoint_indices (ordem dos índices de entrada)
        ou None em falha.
    """
    if len(coords_lon_lat) < 2:
        return None
    coords_fmt = ';'.join(f'{lon:.6f},{lat:.6f}' for lon, lat in coords_lon_lat)
    url = (
        f'https://router.project-osrm.org/trip/v1/driving/{coords_fmt}'
        '?source=first&roundtrip=false&overview=false'
    )
    req = urllib.request.Request(
        url,
        headers={'User-Agent': _NOMINATIM_USER_AGENT, 'Accept': 'application/json'},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ValueError, json.JSONDecodeError):
        return None

    if not data or data.get('code') != 'Ok':
        return None
    trips = data.get('trips') or []
    waypoints = data.get('waypoints') or []
    if not trips or len(waypoints) != len(coords_lon_lat):
        return None

    trip = trips[0]
    # waypoints na ordem de entrada; waypoint_index = posição na viagem otimizada
    order_by_trip = sorted(
        range(len(waypoints)),
        key=lambda i: int(waypoints[i].get('waypoint_index', i)),
    )
    return {
        'distance_m': float(trip.get('distance') or 0),
        'duration_s': float(trip.get('duration') or 0),
        'order_by_trip': order_by_trip,
    }


@vendas_bp.route('/api/logistica/otimizar-rota', methods=['POST'])
def otimizar_rota_logistica():
    """Otimiza a ordem de entrega dos pedidos selecionados via OSRM Trip + Nominatim."""
    payload = request.get_json(silent=True) or {}
    pedido_ids_raw = payload.get('pedido_ids') or payload.get('ids') or []

    if not isinstance(pedido_ids_raw, list) or len(pedido_ids_raw) < 2:
        return jsonify({
            'success': False,
            'message': 'Selecione pelo menos 2 entregas para otimizar a rota.',
        }), 400

    try:
        pedido_ids = []
        vistos = set()
        for x in pedido_ids_raw:
            pid = int(x)
            if pid not in vistos:
                vistos.add(pid)
                pedido_ids.append(pid)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'message': 'IDs de pedido inválidos.'}), 400

    if len(pedido_ids) < 2:
        return jsonify({
            'success': False,
            'message': 'Selecione pelo menos 2 entregas distintas.',
        }), 400

    vendas = (
        query_tenant(Venda)
        .filter(Venda.id.in_(pedido_ids))
        .options(joinedload(Venda.cliente))
        .all()
    )
    vendas_por_id = {v.id: v for v in vendas}

    pontos = []  # dicts com pedido_id, cliente, lat, lon, endereco...
    avisos = []
    geocode_feitos = 0

    for pid in pedido_ids:
        venda = vendas_por_id.get(pid)
        if not venda:
            avisos.append(f'Pedido #{pid} não encontrado neste tenant.')
            continue
        cliente = venda.cliente
        if not cliente:
            avisos.append(f'Pedido #{pid} sem cliente vinculado.')
            continue

        precisa_geocode = cliente.latitude is None or cliente.longitude is None
        if precisa_geocode and geocode_feitos > 0:
            # Nominatim: no máximo 1 req/s
            time.sleep(1.1)

        lat, lon, endereco = _resolver_coords_cliente(cliente)
        if precisa_geocode:
            geocode_feitos += 1

        if lat is None or lon is None:
            nome = cliente.nome_cliente or f'#{cliente.id}'
            avisos.append(
                f'Endereço não localizado para "{nome}"'
                + (f' ({endereco})' if endereco else ' — endereço vazio')
                + '.'
            )
            continue

        pontos.append({
            'pedido_id': pid,
            'cliente_id': cliente.id,
            'cliente_nome': cliente.nome_cliente or 'Sem Nome',
            'endereco': endereco,
            'rua': (cliente.rua or '').strip() or None,
            'numero': (cliente.numero or '').strip() or None,
            'bairro': (cliente.bairro or '').strip() or None,
            'cidade': (cliente.cidade or '').strip() or None,
            'estado': (cliente.estado or '').strip() or None,
            'cep': (cliente.cep or '').strip() or None,
            'latitude': lat,
            'longitude': lon,
        })

    if len(pontos) < 2:
        return jsonify({
            'success': False,
            'message': (
                'Não foi possível geocodificar pelo menos 2 endereços. '
                'Verifique os cadastros dos clientes.'
            ),
            'avisos': avisos,
        }), 422

    galpao_lat, galpao_lon, galpao_end = _resolver_origem_galpao()
    # OSRM usa lon,lat; primeiro ponto = partida fixa (source=first)
    coords = [(galpao_lon, galpao_lat)] + [
        (p['longitude'], p['latitude']) for p in pontos
    ]

    resultado = _chamar_osrm_trip(coords)
    if not resultado:
        return jsonify({
            'success': False,
            'message': 'Falha ao calcular a rota no OSRM. Tente novamente em instantes.',
            'avisos': avisos,
        }), 502

    # order_by_trip inclui o galpão (índice 0 em coords). Entregas começam em 1.
    ordem_otima = [
        i for i in resultado['order_by_trip']
        if i >= 1
    ]
    pedidos_ordenados = []
    for trip_pos, coord_idx in enumerate(ordem_otima, start=1):
        ponto = pontos[coord_idx - 1]
        pedidos_ordenados.append({
            'parada': trip_pos,
            'pedido_id': ponto['pedido_id'],
            'cliente_id': ponto['cliente_id'],
            'cliente_nome': ponto['cliente_nome'],
            'endereco': ponto['endereco'],
            'rua': ponto.get('rua'),
            'numero': ponto.get('numero'),
            'bairro': ponto.get('bairro'),
            'cidade': ponto.get('cidade'),
            'estado': ponto.get('estado'),
            'cep': ponto.get('cep'),
            'latitude': ponto['latitude'],
            'longitude': ponto['longitude'],
        })

    distancia_km = round(resultado['distance_m'] / 1000.0, 1)
    duracao_min = max(1, int(round(resultado['duration_s'] / 60.0)))

    # URL Google Maps com endereços em texto (geocoding do Google, não Nominatim).
    enderecos_txt = [
        (p.get('endereco') or '').strip()
        for p in pedidos_ordenados
        if (p.get('endereco') or '').strip()
    ]
    if len(enderecos_txt) >= 1:
        destination = enderecos_txt[-1]
        waypoints = enderecos_txt[:-1]
        maps_url = (
            'https://www.google.com/maps/dir/?api=1'
            f'&origin={urllib.parse.quote(galpao_end)}'
            f'&destination={urllib.parse.quote(destination)}'
            '&travelmode=driving'
        )
        if waypoints:
            maps_url += '&waypoints=' + urllib.parse.quote('|'.join(waypoints))
    else:
        maps_url = None

    # Persiste a nova ordem na sessão (chaves como na listagem: pode ser só o id)
    session['logistica_ordem'] = [str(p['pedido_id']) for p in pedidos_ordenados]
    session.modified = True

    return jsonify({
        'success': True,
        'pedidos': pedidos_ordenados,
        'distancia_km': distancia_km,
        'duracao_min': duracao_min,
        'origem': {
            'nome': 'Depósito',
            'endereco': galpao_end,
            'latitude': galpao_lat,
            'longitude': galpao_lon,
        },
        'maps_url': maps_url,
        'avisos': avisos,
    })


@vendas_bp.route('/vendas/ordem', methods=['POST'])
def salvar_ordem_vendas():
    """Persiste ordem customizada da grade/lista de vendas na sessão."""
    payload = request.get_json(silent=True) or {}
    ids = payload.get('ids') or []
    if not isinstance(ids, list):
        return jsonify({'ok': False, 'erro': 'ids deve ser uma lista.'}), 400
    session['vendas_ordem'] = [str(x) for x in ids if x is not None and str(x).strip()]
    session.modified = True
    return jsonify({'ok': True, 'count': len(session['vendas_ordem'])})


# ============================================================
# Helpers exclusivos de vendas (importação CSV/TSV)
# ============================================================

# Mapeamento posicional para importação de vendas em formato TSV/raw
# (sem cabeçalho). Index 4 = Valor Total (ignorado).
_VENDAS_RAW_IMPORT_MAP = [
    ('cliente', 0),
    ('nf', 1),
    ('preco_venda', 2),
    ('quantidade', 3),
    None,  # Index 4: Valor Total (ignorar)
    ('produto', 5),
    ('data_venda', 6),
    ('empresa', 7),
    ('situacao', 8),
    ('forma_pagamento', 9),
]


def _parse_nf_vendas(raw):
    """Converte valor de NF para string armazenável.
    S/N, Falta_nota, vazio ou não numérico → '0'."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return '0'
    s = str(raw).strip().upper()
    if not s or s in ('S/N', 'FALTA_NOTA', 'FALTA NOTA'):
        return '0'
    only_digits = re.sub(r'[\s.,]', '', s)
    if only_digits.isdigit():
        return only_digits.lstrip('0') or '0'
    return '0'


def _validar_empresa_faturadora(empresa_raw):
    """Aceita NENHUM ou qualquer fornecedor cadastrado do tenant atual.

    Retorna ``(nome_normalizado, None)`` em sucesso ou
    ``(None, mensagem_erro)`` se inválida. Não usa whitelist fixa
    (DESTAK/PATY/…) para não bloquear novos cadastros.
    """
    empresa = (empresa_raw or '').strip()
    if not empresa:
        return None, 'Empresa faturadora é obrigatória.'
    if empresa.upper() == 'NENHUM':
        return 'NENHUM', None
    fornecedor = (
        Fornecedor.query
        .filter(Fornecedor.empresa_id == empresa_id_atual())
        .filter(func.upper(Fornecedor.nome) == empresa.upper())
        .first()
    )
    if not fornecedor:
        return None, (
            f'Empresa faturadora "{empresa}" não está cadastrada. '
            'Cadastre o fornecedor antes de usar na venda.'
        )
    return fornecedor.nome, None


def _texto_maiusculo(valor):
    """Maiúsculas com espaços internos colapsados."""
    return ' '.join(str(valor or '').upper().split())


def _montar_opcao_pedido(tipo_nome, variante, eixo):
    """Uma opção vendável sob pedido: rótulo, value estável e metadados."""
    tipo_nome = _texto_maiusculo(tipo_nome)
    variante = _texto_maiusculo(variante)
    if not tipo_nome:
        return None
    if variante and (variante == tipo_nome or variante.startswith(tipo_nome + ' ')):
        label = variante
    elif variante:
        label = f'{tipo_nome} {variante}'
    else:
        label = tipo_nome
    label = ' '.join(label.split())
    return {
        'label': label,
        'value': f'PEDIDO::{tipo_nome}::{variante}',
        'tipo_nome': tipo_nome,
        'nome_produto': label,
        'variante': variante,
        'eixo': eixo,
    }


def _opcoes_pedido_do_tipo(tipo):
    """Gera as opções de venda a partir do config_atributos do tipo.

    Tamanhos têm prioridade. Sem tamanhos, usa nacionalidades e marcas.
    Sem nenhuma lista, a opção é só o nome do tipo.
    """
    nome = _texto_maiusculo(getattr(tipo, 'nome', ''))
    if not nome:
        return []
    cfg = tipo.get_config() if hasattr(tipo, 'get_config') else {}
    tamanhos = []
    for item in (cfg.get('tamanhos_opcoes') or []):
        texto = _texto_maiusculo(item)
        if texto and texto not in tamanhos:
            tamanhos.append(texto)
    if tamanhos:
        return [op for op in (_montar_opcao_pedido(nome, t, 'tamanho') for t in tamanhos) if op]

    opcoes = []
    for eixo, chave in (
        ('nacionalidade', 'nacionalidades_opcoes'),
        ('marca', 'marcas_opcoes'),
    ):
        vistos = []
        for item in (cfg.get(chave) or []):
            texto = _texto_maiusculo(item)
            if texto and texto not in vistos:
                vistos.append(texto)
        for texto in vistos:
            op = _montar_opcao_pedido(nome, texto, eixo)
            if op:
                opcoes.append(op)
    if opcoes:
        return opcoes
    unica = _montar_opcao_pedido(nome, '', 'tipo')
    return [unica] if unica else []


def _mapa_operacao_fornecedores(fornecedores):
    """Mapa nome → modo e opções de pedido, para o select de Nova Venda."""
    mapa = {}
    for fornecedor in fornecedores or []:
        nome = (getattr(fornecedor, 'nome', None) or '').strip()
        if not nome:
            continue
        modo = _texto_maiusculo(getattr(fornecedor, 'modelo_operacao', None) or 'ESTOQUE')
        if modo not in ('ESTOQUE', 'PEDIDO'):
            modo = 'ESTOQUE'
        detalhes = []
        if modo == 'PEDIDO':
            vistos = set()
            for tipo in list(getattr(fornecedor, 'tipos_produtos', None) or []):
                for op in _opcoes_pedido_do_tipo(tipo):
                    if op['value'] in vistos:
                        continue
                    vistos.add(op['value'])
                    detalhes.append(op)
        mapa[nome] = {
            'modelo_operacao': modo,
            'opcoes_pedido': [item['label'] for item in detalhes],
            'opcoes': detalhes,
        }
    return mapa


def _fornecedor_por_nome(nome, empresa_id=None):
    nome = (nome or '').strip()
    if not nome or nome.upper() == 'NENHUM':
        return None
    eid = empresa_id_atual() if empresa_id is None else empresa_id
    if eid is None:
        return None
    return (
        Fornecedor.query
        .filter(Fornecedor.empresa_id == eid)
        .filter(func.upper(Fornecedor.nome) == nome.upper())
        .first()
    )


def _fornecedor_modo_pedido(nome, empresa_id=None):
    fornecedor = _fornecedor_por_nome(nome, empresa_id)
    if not fornecedor:
        return False
    return _texto_maiusculo(getattr(fornecedor, 'modelo_operacao', None) or 'ESTOQUE') == 'PEDIDO'


def _item_marcado_como_pedido(obj):
    """True quando o carrinho marca o item como sob pedido (flag ou prefixo)."""
    if not isinstance(obj, dict):
        return False
    raw = obj.get('produto_id')
    if isinstance(raw, str) and raw.strip().upper().startswith('PEDIDO::'):
        return True
    flag = obj.get('modo_pedido')
    if flag is True:
        return True
    return str(flag or '').strip().lower() in ('1', 'true', 'on', 'yes', 'sim')


def _dados_opcao_pedido(obj):
    """Extrai tipo, variante e nome do produto a partir do payload do carrinho."""
    obj = obj if isinstance(obj, dict) else {}
    tipo_nome = _texto_maiusculo(obj.get('tipo_nome') or '')
    variante = _texto_maiusculo(obj.get('variante_pedido') or obj.get('variante') or '')
    eixo = (obj.get('eixo_pedido') or obj.get('eixo') or '').strip().lower()
    nome = _texto_maiusculo(obj.get('nome_produto_pedido') or '')
    raw = str(obj.get('produto_id') or '').strip()
    if raw.upper().startswith('PEDIDO::'):
        partes = raw.split('::')
        if len(partes) >= 2 and not tipo_nome:
            tipo_nome = _texto_maiusculo(partes[1])
        if len(partes) >= 3 and not variante:
            variante = _texto_maiusculo('::'.join(partes[2:]))
    if not nome:
        if tipo_nome and variante:
            nome = _texto_maiusculo(f'{tipo_nome} {variante}')
        else:
            nome = tipo_nome
    if not tipo_nome and nome:
        tipo_nome = nome.split(' ')[0]
    return nome, tipo_nome, variante, eixo


def _resolver_produto_pedido(obj, empresa_nome):
    """Acha ou cria o Produto de catálogo (estoque zero) de um item sob pedido.

    Não movimenta estoque. O registro existe só para satisfazer a FK de Venda.
    """
    nome, tipo_nome, variante, eixo = _dados_opcao_pedido(obj)
    if not nome:
        raise ValueError('Selecione o produto do pedido.')
    existente = (
        query_tenant(Produto)
        .filter(func.upper(Produto.nome_produto) == nome)
        .order_by(Produto.id.asc())
        .first()
    )
    if existente:
        return existente

    if eixo == 'nacionalidade':
        nacionalidade = (variante or 'N/A')[:20] or 'N/A'
        marca = 'N/A'
        tamanho = 'S/N'
    elif eixo == 'marca':
        nacionalidade = 'N/A'
        marca = (variante or 'N/A')[:100] or 'N/A'
        tamanho = 'S/N'
    elif variante:
        nacionalidade = 'N/A'
        marca = 'N/A'
        tamanho = (variante or 'S/N')[:10] or 'S/N'
    else:
        nacionalidade = 'N/A'
        marca = 'N/A'
        tamanho = 'S/N'

    fornecedor_txt = (empresa_nome or 'PEDIDO').strip()[:20] or 'PEDIDO'
    produto = Produto(
        empresa_id=empresa_id_atual(),
        tipo=(tipo_nome or 'OUTROS')[:50] or 'OUTROS',
        nacionalidade=nacionalidade,
        marca=marca,
        tamanho=tamanho,
        fornecedor=fornecedor_txt,
        caminhoneiro='PEDIDO',
        preco_custo=Decimal('0.00'),
        quantidade_entrada=0,
        estoque_atual=0,
        data_chegada=date.today(),
        nome_produto=nome[:200],
    )
    db.session.add(produto)
    db.session.flush()
    return produto


def _criar_venda_sem_baixa(produto, **campos):
    """Grava a linha de Venda sem consumir estoque (fornecedor sob pedido)."""
    venda = Venda(produto_id=produto.id, **campos)
    db.session.add(venda)
    return venda


def _devolver_estoque_da_venda(venda):
    """Devolve a quantidade ao lote. Vendas de fornecedor PEDIDO não mexem no saldo."""
    if not venda or not getattr(venda, 'produto_id', None):
        return None
    if _fornecedor_modo_pedido(
        getattr(venda, 'empresa_faturadora', None),
        getattr(venda, 'empresa_id', None),
    ):
        return None
    produto = _produto_com_lock(venda.produto_id)
    if produto:
        produto.estoque_atual += int(venda.quantidade_venda or 0)
    return produto


def _parse_prazo_dias(raw):
    """Converte prazo em dias. Vazio → None. Aceita 0 (à vista)."""
    if raw is None:
        return None
    txt = str(raw).strip()
    if txt == '' or txt.lower() in ('none', 'null', 'undefined'):
        return None
    try:
        n = int(float(txt.replace(',', '.')))
    except (TypeError, ValueError):
        return None
    if n < 0:
        return None
    if n > 3650:
        n = 3650
    return n


def _normalizar_situacao_vendas(s):
    """Correção automática: PENDETE -> PENDENTE."""
    if not s or (isinstance(s, float) and pd.isna(s)):
        return ''
    u = str(s).strip().upper()
    if u == 'PENDETE':
        return 'PENDENTE'
    return u


def _load_csv_vendas_flexible(filepath):
    """Carrega CSV/TSV de importação de vendas com detecção de formato.
    - Se a primeira linha contiver TAB, usa TSV (tab). Caso contrário, usa vírgula.
    - Se a primeira linha contiver 'R$', assume formato raw (sem cabeçalho) e
      mapeamento posicional.
    Retorna (df, is_raw). Em modo raw, df já tem colunas canônicas e
    NF/situação normalizados."""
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
            for entry in _VENDAS_RAW_IMPORT_MAP:
                if entry is None:
                    continue
                key, idx = entry
                raw_val = row[idx] if idx < len(row) else ''
                if key == 'nf':
                    d[key] = _parse_nf_vendas(raw_val)
                elif key == 'situacao':
                    d[key] = _normalizar_situacao_vendas(raw_val)
                else:
                    d[key] = raw_val
            rows.append(d)
        df = pd.DataFrame(rows)
        return df, True
    df = pd.read_csv(io.StringIO(content), sep=sep, engine='python', quoting=csv.QUOTE_MINIMAL, on_bad_lines='warn')
    return df, False


def _clientes_com_historico_nf(cliente_ids):
    """Clientes que já faturaram com nota via boleto ou PATY/DESTAK.

    Sinal de que o cliente costuma receber NF e boleto. A venda atual
    entra na conta quando ela mesma já tem NF e esse perfil — o filtro
    de forma isenta (DINHEIRO/PIX/etc.) continua na regra da tag.
    """
    ids = [cid for cid in set(cliente_ids or []) if cid]
    if not ids:
        return set()

    nf_numero = and_(
        Venda.nf.isnot(None),
        func.trim(Venda.nf) != '',
        func.trim(Venda.nf) != '-',
    )
    nf_arquivo = and_(
        Venda.caminho_nf.isnot(None),
        func.trim(Venda.caminho_nf) != '',
    )
    sinal_faturamento = or_(
        func.upper(func.coalesce(Venda.forma_pagamento, '')).like('%BOLETO%'),
        func.upper(func.coalesce(Venda.empresa_faturadora, '')).in_(('PATY', 'DESTAK')),
    )
    rows = (
        query_tenant(Venda)
        .with_entities(Venda.cliente_id)
        .filter(
            Venda.cliente_id.in_(ids),
            or_(nf_numero, nf_arquivo),
            sinal_faturamento,
        )
        .distinct()
        .all()
    )
    return {cid for (cid,) in rows}


# ============================================================
# Rotas
# ============================================================

def _resolver_tipo_filtro_vendas():
    """Aba de tipo da listagem. GERAL (padrão) não filtra produto.

    ``tipo`` é o parâmetro atual. O link antigo ``filtro=bacalhau``
    continua abrindo a aba BACALHAU. Qualquer outro ``filtro`` legado,
    inclusive ``geral``, cai em GERAL — todos os pedidos.
    """
    bruto = (request.args.get('tipo') or '').strip()
    if not bruto:
        legado = (request.args.get('filtro') or '').strip().upper()
        bruto = 'BACALHAU' if legado == 'BACALHAU' else 'GERAL'
    tipo_filtro = bruto.upper()
    if not tipo_filtro or tipo_filtro == 'GERAL':
        return 'GERAL'
    return tipo_filtro


def _nomes_fornecedores_pedido_do_tipo(tipo_filtro):
    """Fornecedores com modelo PEDIDO vinculados ao tipo da empresa logada.

    Lista vazia em GERAL, tipo inexistente ou tipo só de estoque. A listagem
    usa o resultado para mostrar o botão do PDF; a rota do PDF recusa o
    download quando a lista volta vazia.
    """
    nome = (tipo_filtro or '').strip().upper()
    if not nome or nome == 'GERAL':
        return []
    eid = empresa_id_atual()
    if not eid:
        return []
    tipo = (
        TipoProduto.query
        .filter(TipoProduto.empresa_id == eid)
        .filter(func.upper(func.trim(TipoProduto.nome)) == nome)
        .options(selectinload(TipoProduto.fornecedores))
        .first()
    )
    if tipo is None:
        return []
    return nomes_fornecedores_modelo_pedido(
        list(getattr(tipo, 'fornecedores', None) or []),
        empresa_id=eid,
    )


def normalizar_texto_busca(texto):
    """Normaliza texto para busca simétrica (acentos, _, ., -, espaços)."""
    if not texto:
        return ''
    texto = unicodedata.normalize('NFKD', str(texto))
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = texto.lower()
    # Underscore, ponto, hífen e espaços viram um único espaço nos dois lados.
    texto = re.sub(r'[_\.\-\s]+', ' ', texto).strip()
    return texto


def _score_relevancia_busca_cliente(termo_norm, nome_norm, razao_norm):
    """Retorna score (menor = mais relevante) ou None se não casa."""
    palavras_busca = termo_norm.split()
    if not palavras_busca:
        return None
    if not all(p in nome_norm or p in razao_norm for p in palavras_busca):
        return None
    if nome_norm.startswith(termo_norm):
        return 0
    if any(palavra.startswith(termo_norm) for palavra in nome_norm.split()):
        return 1
    if termo_norm in nome_norm:
        return 2
    return 3


@vendas_bp.route('/api/clientes/buscar', methods=['GET'])
def buscar_clientes_vendas():
    """Autocomplete de clientes da empresa logada para o filtro de /vendas.

    ``?q=`` casa com nome ou razão social (normalização simétrica, até 20,
    ordenado por relevância — quem começa com o termo vem primeiro).
    """
    q = (request.args.get('q') or '').strip()
    if len(q) > 80:
        q = q[:80]
    termo_norm = normalizar_texto_busca(q)
    if not termo_norm:
        return jsonify({'clientes': []})

    # Filtra/pontua em Python para tratar _, acentos etc. sem LIKE com wildcards.
    clientes = (
        query_tenant(Cliente)
        .filter(Cliente.ativo.is_(True))
        .all()
    )

    resultados = []
    for c in clientes:
        nome_norm = normalizar_texto_busca(c.nome_cliente)
        razao_norm = normalizar_texto_busca(c.razao_social)
        score = _score_relevancia_busca_cliente(termo_norm, nome_norm, razao_norm)
        if score is None:
            continue
        resultados.append((score, nome_norm, c))

    resultados.sort(key=lambda item: (item[0], item[1], item[2].id))
    top = resultados[:20]
    return jsonify({
        'clientes': [
            {
                'id': c.id,
                'nome': c.nome_cliente or '',
                'razao': (c.razao_social or '').strip(),
            }
            for _, _, c in top
        ]
    })


def _norm_nome_empresa(valor):
    """Maiúsculas sem espaços nas pontas, para não duplicar a mesma empresa."""
    return str(valor or '').strip().upper()


def _ordinal_data_venda(valor):
    """Chave numérica da data da venda. Vazio fica por último no desempate."""
    if valor is None or valor == '':
        return -1
    if isinstance(valor, datetime):
        valor = valor.date()
    if isinstance(valor, date):
        return valor.toordinal()
    if isinstance(valor, str):
        texto = valor.strip()[:10]
        try:
            return date.fromisoformat(texto).toordinal()
        except ValueError:
            return -1
    return -1


def _escolher_empresa_sugerida(candidatas, fornecedor_lote, historico):
    """Escolhe a empresa entre candidatas já normalizadas.

    ``candidatas`` mapeia nome em maiúsculas para o nome gravado no
    fornecedor. ``historico`` é uma lista de
    ``(nome, quantidade_de_pedidos, data_venda)`` do cliente, só com
    faturadoras que vendem aquele tipo. Sem candidata, devolve
    ``(None, None)``.
    """
    if not candidatas:
        return None, None
    if len(candidatas) == 1:
        return next(iter(candidatas.values())), 'unica'

    def _chave_hist(item):
        nome, qtd, quando = item
        return (-int(qtd or 0), -_ordinal_data_venda(quando), _norm_nome_empresa(nome))

    for nome, _qtd, _quando in sorted(historico or [], key=_chave_hist):
        chave = _norm_nome_empresa(nome)
        if chave in candidatas:
            return candidatas[chave], 'historico_cliente'

    lote = _norm_nome_empresa(fornecedor_lote)
    if lote in candidatas:
        return candidatas[lote], 'lote'

    primeira = sorted(candidatas)[0]
    return candidatas[primeira], 'padrao'


def _candidatas_empresa_produto(produto, eid):
    """Fornecedores do tipo do produto, mais o fornecedor gravado no lote.

    Os dois lados são da empresa logada. A chave é o nome normalizado para
    o mesmo fornecedor não entrar duas vezes.
    """
    candidatas = {}
    if produto is None or not eid:
        return candidatas

    def incluir(fornecedor):
        if fornecedor is None or getattr(fornecedor, 'empresa_id', None) != eid:
            return
        nome = (getattr(fornecedor, 'nome', None) or '').strip()
        chave = nome.upper()
        if not chave:
            return
        candidatas.setdefault(chave, nome)

    tipo_norm = _norm_nome_empresa(getattr(produto, 'tipo', None))
    if tipo_norm:
        vinculados = (
            query_tenant(Fornecedor)
            .join(Fornecedor.tipos_produtos)
            .filter(TipoProduto.empresa_id == eid)
            .filter(func.upper(func.trim(TipoProduto.nome)) == tipo_norm)
            .order_by(Fornecedor.nome.asc(), Fornecedor.id.asc())
            .all()
        )
        for fornecedor in vinculados:
            incluir(fornecedor)

    lote_norm = _norm_nome_empresa(getattr(produto, 'fornecedor', None))
    if lote_norm:
        do_lote = (
            query_tenant(Fornecedor)
            .filter(func.upper(func.trim(Fornecedor.nome)) == lote_norm)
            .order_by(Fornecedor.id.asc())
            .first()
        )
        incluir(do_lote)
    return candidatas


def _historico_faturadora_por_tipo(eid, cliente_id, tipo_norm, chaves):
    """Pedidos do cliente para o mesmo tipo, só entre as empresas candidatas.

    A contagem agrupa pelo nome normalizado da faturadora, para "Alfa" e
    "ALFA" não virarem dois históricos.
    """
    chaves = [chave for chave in (chaves or []) if chave]
    if not eid or not cliente_id or not tipo_norm or not chaves:
        return []
    fat_expr = func.upper(func.trim(Venda.empresa_faturadora))
    qtd = func.count(Venda.id)
    ultima = func.max(Venda.data_venda)
    linhas = (
        db.session.query(
            fat_expr.label('fat'),
            qtd.label('qtd'),
            ultima.label('ultima'),
        )
        .select_from(Venda)
        .join(Produto, Venda.produto_id == Produto.id)
        .filter(Venda.empresa_id == eid)
        .filter(Produto.empresa_id == eid)
        .filter(Venda.cliente_id == cliente_id)
        .filter(func.upper(func.trim(Produto.tipo)) == tipo_norm)
        .filter(fat_expr.in_(chaves))
        .group_by(fat_expr)
        .order_by(qtd.desc(), ultima.desc(), fat_expr.asc())
        .all()
    )
    historico = []
    for fat, qtd, ultima in linhas:
        chave = _norm_nome_empresa(fat)
        if not chave:
            continue
        historico.append((chave, int(qtd or 0), ultima))
    return historico


@vendas_bp.route('/api/vendas/sugerir-empresa', methods=['GET'])
def sugerir_empresa_venda():
    """Sugere a empresa da Nova Venda pelo produto e pelo histórico do cliente.

    Query: ``produto_id`` (obrigatório) e ``cliente_id`` (opcional).
    Tudo fica restrito à empresa do usuário logado. Sem candidata válida,
    devolve ``empresa`` nula — o select continua editável no navegador.
    """
    try:
        eid = empresa_id_atual()
        produto_id = request.args.get('produto_id', type=int)
        if not eid or not produto_id:
            return jsonify({'success': False, 'empresa': None})

        produto = query_tenant(Produto).filter(Produto.id == produto_id).first()
        if produto is None:
            return jsonify({'success': False, 'empresa': None})

        cliente_id = request.args.get('cliente_id', type=int)
        if cliente_id and query_tenant(Cliente).filter(Cliente.id == cliente_id).first() is None:
            cliente_id = None

        candidatas = _candidatas_empresa_produto(produto, eid)
        historico = []
        if len(candidatas) > 1 and cliente_id:
            historico = _historico_faturadora_por_tipo(
                eid,
                cliente_id,
                _norm_nome_empresa(produto.tipo),
                candidatas.keys(),
            )
        empresa, origem = _escolher_empresa_sugerida(
            candidatas,
            getattr(produto, 'fornecedor', None),
            historico,
        )
        if not empresa:
            return jsonify({'success': False, 'empresa': None})
        return jsonify({'success': True, 'empresa': empresa, 'origem': origem})
    except Exception:
        current_app.logger.exception('Falha ao sugerir empresa da venda')
        return jsonify({'success': False, 'empresa': None})


def _moda_quantidade_recente(quantidades):
    """Quantidade inteira mais frequente. No empate, a que aparece primeiro.

    A lista entra da venda mais recente para a mais antiga, então o
    desempate fica com a quantidade da compra mais nova.
    """
    validas = []
    for quantidade in quantidades or []:
        try:
            inteiro = int(quantidade)
        except (TypeError, ValueError):
            continue
        if inteiro >= 1:
            validas.append(inteiro)
    if not validas:
        return None
    contagem = {}
    for quantidade in validas:
        contagem[quantidade] = contagem.get(quantidade, 0) + 1
    maior = max(contagem.values())
    empatadas = {quantidade for quantidade, vezes in contagem.items() if vezes == maior}
    for quantidade in validas:
        if quantidade in empatadas:
            return quantidade
    return validas[0]


def _passo_sugestao_quantidade(base):
    """Distância entre os três atalhos, proporcional à quantidade habitual."""
    base = int(base)
    if base <= 4:
        return 1
    if base <= 15:
        if base % 5 == 0:
            return 5
        return max(1, int(round(base * 0.5)))
    if base >= 40:
        return 10
    return 5


def _sugestoes_quantidade(base):
    """Três inteiros positivos, únicos e ordenados, em volta da moda."""
    try:
        base = int(base)
    except (TypeError, ValueError):
        return []
    if base < 1:
        return []
    passo = _passo_sugestao_quantidade(base)
    vistos = []
    for valor in (base - passo, base, base + passo):
        inteiro = int(valor)
        if inteiro < 1 or inteiro in vistos:
            continue
        vistos.append(inteiro)
    proximo = (vistos[-1] if vistos else base) + max(1, passo)
    while len(vistos) < 3:
        if proximo >= 1 and proximo not in vistos:
            vistos.append(proximo)
        proximo += max(1, passo)
        if proximo > base + passo * 20:
            break
    return sorted(vistos)[:3]


def _quantidades_recentes_do_tipo(eid, cliente_id, tipo_norm, limite=30):
    """Quantidades das compras recentes do cliente para o mesmo tipo.

    A ordem é da mais nova para a mais antiga. Perda não entra: não é
    uma quantidade que o cliente costuma pedir.
    """
    if not eid or not cliente_id or not tipo_norm:
        return []
    linhas = (
        db.session.query(Venda.quantidade_venda)
        .join(Produto, Venda.produto_id == Produto.id)
        .filter(Venda.empresa_id == eid)
        .filter(Produto.empresa_id == eid)
        .filter(Venda.cliente_id == cliente_id)
        .filter(func.upper(func.trim(Produto.tipo)) == tipo_norm)
        .filter(func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA')) != 'PERDA')
        .filter(Venda.quantidade_venda >= 1)
        .order_by(Venda.data_venda.desc(), Venda.id.desc())
        .limit(limite)
        .all()
    )
    return [linha[0] for linha in linhas]


@vendas_bp.route('/api/vendas/sugerir-quantidade', methods=['GET'])
def sugerir_quantidade_venda():
    """Sugere três quantidades a partir do que o cliente costuma comprar.

    Query: ``cliente_id`` e ``produto_id``, ambos obrigatórios. O histórico
    é do mesmo tipo de produto, só na empresa do usuário logado. Sem
    compras anteriores, ``sugestoes`` volta vazia.
    """
    try:
        eid = empresa_id_atual()
        produto_id = request.args.get('produto_id', type=int)
        cliente_id = request.args.get('cliente_id', type=int)
        if not eid or not produto_id or not cliente_id:
            return jsonify({'success': False, 'base': None, 'sugestoes': []})

        produto = query_tenant(Produto).filter(Produto.id == produto_id).first()
        if produto is None:
            return jsonify({'success': False, 'base': None, 'sugestoes': []})
        if query_tenant(Cliente).filter(Cliente.id == cliente_id).first() is None:
            return jsonify({'success': False, 'base': None, 'sugestoes': []})

        tipo_norm = _norm_nome_empresa(getattr(produto, 'tipo', None))
        base = _moda_quantidade_recente(
            _quantidades_recentes_do_tipo(eid, cliente_id, tipo_norm),
        )
        if not base:
            return jsonify({'success': True, 'base': None, 'sugestoes': []})
        return jsonify({
            'success': True,
            'base': base,
            'sugestoes': _sugestoes_quantidade(base),
        })
    except Exception:
        current_app.logger.exception('Falha ao sugerir quantidade da venda')
        return jsonify({'success': False, 'base': None, 'sugestoes': []})


def _agregar_graficos_situacao_e_pendentes(query_factory, eh_pedido_sql):
    """Totais de "Por Situação" e "Pendentes por Pagamento" pelo saldo real.

    A face da linha é ``preco_venda * quantidade_venda``, zerada quando
    ``tipo_operacao`` é PERDA. ``valor_pago`` entra limitado a essa face
    (nunca negativo, nunca acima do total).

    Fatias em aberto (o que ainda é a receber, fora fornecedor PEDIDO):
    PENDENTE e PARCIAL usam o saldo. O que já foi recebido numa linha
    PARCIAL sai da fatia PARCIAL e entra em PAGO. Linha PAGO legada, com
    ``valor_pago`` zerado, continua pela face inteira.

    A soma PENDENTE + PARCIAL é o mesmo conjunto do gráfico por forma de
    pagamento: linhas PENDENTE/PARCIAL, não PEDIDO, com saldo maior que zero.
    """
    valor_total_expr = Venda.preco_venda * Venda.quantidade_venda
    filtro_perda = func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA')) != 'PERDA'
    valor_face = case((filtro_perda, valor_total_expr), else_=0)
    valor_pago_bruto = func.coalesce(Venda.valor_pago, 0)
    valor_pago_nao_negativo = case(
        (valor_pago_bruto > 0, valor_pago_bruto),
        else_=0,
    )
    valor_pago_efetivo = case(
        (valor_pago_nao_negativo > valor_face, valor_face),
        else_=valor_pago_nao_negativo,
    )
    saldo_aberto_expr = case(
        (valor_face - valor_pago_efetivo > 0, valor_face - valor_pago_efetivo),
        else_=0,
    )

    situacao_norm = func.upper(func.trim(func.coalesce(Venda.situacao, '')))
    eh_pendente = situacao_norm == 'PENDENTE'
    eh_parcial = situacao_norm == 'PARCIAL'
    eh_pago = situacao_norm == 'PAGO'
    fatia_aberta = situacao_norm.in_(('PENDENTE', 'PARCIAL'))
    # Pedido com NF só sai do a receber se a soma de valor_pago cobre a face.
    # Uma irmã PAGO isolada NÃO oculta saldo de pedidos PARCIAL multi-linha.
    pedido_quitado = expr_pedido_quitado_por_soma(Venda)
    pedido_nao_quitado = ~pedido_quitado
    recebivel = and_(filtro_perda, ~eh_pedido_sql, pedido_nao_quitado, saldo_aberto_expr > 0.01)
    saldo_a_receber = case((recebivel, saldo_aberto_expr), else_=0)
    pago_de_parcial = case(
        (and_(eh_parcial, recebivel), valor_pago_efetivo),
        else_=0,
    )
    conta_pago_de_parcial = case(
        (and_(eh_parcial, recebivel, valor_pago_efetivo > 0), 1),
        else_=0,
    )
    valor_situacao = case(
        (eh_pendente, saldo_a_receber),
        (eh_parcial, saldo_a_receber),
        # PAGO legado entra pela face, mesmo com valor_pago = 0.
        # Fornecedor PEDIDO marcado PAGO continua aqui, como antes.
        (eh_pago, valor_face),
        else_=case(
            (
                and_(filtro_perda, or_(~fatia_aberta, ~eh_pedido_sql)),
                valor_total_expr,
            ),
            else_=0,
        ),
    )
    conta_situacao = case(
        (
            and_(
                fatia_aberta,
                or_(eh_pedido_sql, saldo_aberto_expr <= 0, pedido_quitado),
            ),
            0,
        ),
        else_=1,
    )

    rows_situacao = query_factory().with_entities(
        Venda.situacao,
        func.coalesce(func.sum(conta_situacao), 0),
        func.coalesce(func.sum(valor_situacao), 0),
        func.coalesce(func.sum(pago_de_parcial), 0),
        func.coalesce(func.sum(conta_pago_de_parcial), 0),
    ).group_by(Venda.situacao).all()

    fatias = {}
    pago_extra = 0.0
    pago_extra_count = 0
    for situacao, count_v, total_v, pago_v, conta_pago_v in rows_situacao:
        pago_extra += float(pago_v or 0)
        pago_extra_count += int(conta_pago_v or 0)
        chave = str(situacao or '').strip().upper()
        if not chave:
            continue
        slot = fatias.setdefault(chave, {'count': 0, 'total': 0.0})
        slot['count'] += int(count_v or 0)
        slot['total'] += float(total_v or 0)

    if pago_extra > 0:
        slot_pago = fatias.setdefault('PAGO', {'count': 0, 'total': 0.0})
        slot_pago['total'] += pago_extra
        if slot_pago['count'] <= 0:
            slot_pago['count'] = pago_extra_count

    graficos_situacao = {}
    for chave, slot in fatias.items():
        if slot['total'] <= 0:
            continue
        graficos_situacao[chave] = {
            'count': slot['count'],
            'total': slot['total'],
        }

    rows_pendentes = (
        query_factory()
        .filter(*filtros_linha_pendente_cobravel(Venda))
        .filter(~eh_pedido_sql)
        .with_entities(
            Venda.forma_pagamento,
            func.count(Venda.id),
            func.coalesce(func.sum(saldo_aberto_expr), 0),
        )
        .group_by(Venda.forma_pagamento)
        .all()
    )
    pendentes_pagamento = {}
    for forma, count_v, total_v in rows_pendentes:
        total_f = float(total_v or 0)
        if total_f <= 0:
            continue
        forma_norm = str(forma or '').strip() or 'Não informado'
        pendentes_pagamento[forma_norm] = {
            'count': int(count_v or 0),
            'total': total_f,
        }
    return graficos_situacao, pendentes_pagamento


_NF_COPIA_VAZIA = frozenset({'-', 'S/N', 'SN', 'N/A', 'NA', 'NONE'})


def _valor_positivo_documento(doc):
    """Valor oficial do Documento, ou None quando não há ``valor > 0``."""
    if doc is None:
        return None
    bruto = getattr(doc, 'valor', None)
    if bruto is None:
        return None
    try:
        valor = float(bruto)
    except (TypeError, ValueError):
        return None
    if valor > 0:
        return valor
    return None


def _nf_chave_copia(nf_val):
    """NF só com dígitos, sem zeros à esquerda, para agrupar ``07775`` e ``7775``."""
    digitos = nf_digitos(nf_val)
    if not digitos or not str(digitos).isdigit():
        return ''
    sem_zeros = str(digitos).lstrip('0')
    return sem_zeros or '0'


def _predicado_linha_na_forma(forma_pagto):
    """Linha entra no filtro de forma mesmo com a irmã PERDA sem pagamento.

    Casa a forma da própria linha ou de uma venda do mesmo pedido. Em
    BOLETO, a venda sem forma também entra quando outra cobrança da mesma
    NF e faturadora já é boleto — é o caso da busca por cliente com
    ``forma_pagto=BOLETO`` ainda na URL.
    """
    forma = (forma_pagto or '').strip().upper()
    if not forma or forma == 'TODAS':
        return None
    irma = aliased(Venda)
    mesmo_pedido = and_(
        irma.empresa_id == Venda.empresa_id,
        irma.cliente_id == Venda.cliente_id,
        irma.data_venda == Venda.data_venda,
        func.coalesce(func.trim(irma.nf), '') == func.coalesce(func.trim(Venda.nf), ''),
        func.upper(func.coalesce(irma.empresa_faturadora, ''))
        == func.upper(func.coalesce(Venda.empresa_faturadora, '')),
    )
    tipo_irma = func.upper(func.coalesce(irma.tipo_operacao, 'VENDA'))
    forma_irma = func.upper(func.coalesce(irma.forma_pagamento, ''))
    tem_irma = exists().where(
        mesmo_pedido,
        tipo_irma != 'PERDA',
        forma_irma == forma,
    )
    propria = func.upper(func.coalesce(Venda.forma_pagamento, '')) == forma
    predicado = or_(propria, tem_irma)
    if forma != 'BOLETO':
        return predicado
    mesma_nf = and_(
        irma.empresa_id == Venda.empresa_id,
        func.coalesce(func.trim(irma.nf), '') == func.coalesce(func.trim(Venda.nf), ''),
        func.upper(func.coalesce(irma.empresa_faturadora, ''))
        == func.upper(func.coalesce(Venda.empresa_faturadora, '')),
    )
    tem_boleto_nf = exists().where(
        mesma_nf,
        tipo_irma != 'PERDA',
        or_(
            forma_irma == 'BOLETO',
            func.trim(func.coalesce(irma.caminho_boleto, '')) != '',
        ),
    )
    tipo_linha = func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA'))
    forma_vazia = func.trim(func.coalesce(Venda.forma_pagamento, '')) == ''
    return or_(
        predicado,
        and_(tipo_linha != 'PERDA', forma_vazia, tem_boleto_nf),
        and_(tipo_linha == 'PERDA', tem_boleto_nf),
    )


def _aplicar_classificacao_listagem(pedido, hoje):
    """Recalcula situação, saldo e vencimento só com as linhas de venda."""
    clas = classificar_financeiro_pedido(
        pedido.get('vendas') or [],
        pedido.get('caminho_boleto'),
    )
    for chave in (
        'situacao', 'forma_pagamento', 'data_vencimento',
        'total_valor', 'total_valor_pago', 'total_saldo_devedor',
        'tem_item_perda', 'tem_item_venda',
    ):
        pedido[chave] = clas[chave]
    doc = pedido.get('doc_boleto')
    if (
        pedido['data_vencimento'] is None
        and pedido['tem_item_venda']
        and doc is not None
        and getattr(doc, 'data_vencimento', None) is not None
    ):
        pedido['data_vencimento'] = doc.data_vencimento
    pedido['is_vencido'] = pedido_esta_vencido(pedido, hoje)
    pedido['is_vencido_para_abatimento'] = pedido['is_vencido']


def _nf_busca_documento(nf_val):
    """Variantes do número para casar ``Documento.numero_nf`` numa única consulta."""
    bruto = str(nf_val or '').strip()
    if not bruto or bruto.upper() in _NF_COPIA_VAZIA:
        return []
    variantes = [bruto]
    digitos = nf_digitos(bruto)
    if digitos and str(digitos).isdigit():
        variantes.append(str(digitos))
        sem_zeros = str(digitos).lstrip('0')
        if sem_zeros:
            variantes.append(sem_zeros)
    return variantes


_NF_AVISO_VAZIA = frozenset({'', '-', 'S/N', 'SN', 'N/A', 'NA', 'NONE', '0'})


def _nf_util_para_aviso(nf_val):
    """NF normalizada que pode ser comparada com a fila. Vazio, ``S/N`` e ``-`` não entram."""
    bruto = str(nf_val or '').strip()
    if not bruto or bruto.upper() in _NF_AVISO_VAZIA:
        return ''
    from app import _normalizar_nf
    nf = _normalizar_nf(bruto)
    if not nf or nf in _NF_AVISO_VAZIA:
        return ''
    return nf


def _documentos_pendentes_para_aviso_nf():
    """PDFs ainda sem venda, só da empresa logada, com algum número de NF."""
    eid = empresa_id_atual()
    if eid is None:
        return []
    return (
        Documento.query.filter(
            Documento.venda_id.is_(None),
            Documento.empresa_id == eid,
            or_(Documento.numero_nf.isnot(None), Documento.nf_extraida.isnot(None)),
        )
        .order_by(Documento.id.desc())
        .limit(300)
        .all()
    )


def _avisos_documentos_contra_pedido(docs, nf_exibicao, cnpj_cliente, faturadora_venda, curto=False):
    """Mensagens dos pendentes da mesma NF que o vínculo automático recusa neste pedido."""
    from app import _faturadora_para_vinculo, _normalizar_nf

    nf_alvo = _nf_util_para_aviso(nf_exibicao)
    if not nf_alvo:
        return []
    avisos = []
    for doc in docs or []:
        nf_doc = _normalizar_nf(str(
            getattr(doc, 'numero_nf', None) or getattr(doc, 'nf_extraida', None) or ''
        ))
        if nf_doc != nf_alvo:
            continue
        numero = str(getattr(doc, 'numero_nf', None) or nf_exibicao).strip() or str(nf_exibicao)
        texto = explicar_bloqueio_documento_na_venda(
            numero_nf=numero,
            cnpj_documento=getattr(doc, 'cnpj', None),
            razao_documento=getattr(doc, 'razao_social', None),
            faturadora_documento=_faturadora_para_vinculo(documento=doc),
            cnpj_cliente=cnpj_cliente,
            faturadora_venda=faturadora_venda,
            curto=curto,
        )
        if texto and texto not in avisos:
            avisos.append(texto)
    return avisos


def _resumir_avisos_nf(avisos):
    if not avisos:
        return ''
    if len(avisos) == 1:
        return avisos[0]
    return (
        avisos[0]
        + f' Há mais {len(avisos) - 1} documento(s) da mesma NF com o vínculo automático bloqueado.'
    )


def _texto_aviso_nf_vendas(vendas):
    """Aviso único para as vendas recém-salvas. Vazio quando nenhuma NF da fila foi bloqueada."""
    vendas = list(vendas or [])
    if not any(_nf_util_para_aviso(getattr(v, 'nf', None)) for v in vendas):
        return ''
    try:
        docs = _documentos_pendentes_para_aviso_nf()
    except Exception:
        current_app.logger.exception('[aviso-nf] Falha ao ler documentos pendentes')
        return ''
    if not docs:
        return ''
    partes = []
    for venda in vendas:
        cliente = getattr(venda, 'cliente', None)
        cnpj = getattr(cliente, 'cnpj', None) if cliente is not None else ''
        for aviso in _avisos_documentos_contra_pedido(
            docs,
            getattr(venda, 'nf', None),
            cnpj,
            getattr(venda, 'empresa_faturadora', None),
            curto=False,
        ):
            if aviso not in partes:
                partes.append(aviso)
    return ' '.join(partes)


def _publicar_aviso_nf_vendas(vendas):
    """Grava o flash de divergência e devolve o texto para o JSON."""
    try:
        texto = _texto_aviso_nf_vendas(vendas)
    except Exception:
        current_app.logger.exception('[aviso-nf] Falha ao montar aviso de divergência')
        return ''
    if texto:
        flash(texto, 'warning')
    return texto


def _anexar_avisos_divergencia_nf(pedidos):
    """Marca pedidos com NF preenchida e sem arquivo, quando a fila tem a mesma nota de outro CNPJ/faturadora."""
    candidatos = []
    for pedido in pedidos or []:
        if not _nf_util_para_aviso(pedido.get('nf')):
            continue
        if (pedido.get('caminho_nf') or '').strip():
            continue
        forma = str(pedido.get('forma_pagamento') or '').upper()
        if 'BOLETO' in forma and (pedido.get('caminho_boleto') or '').strip():
            continue
        candidatos.append(pedido)
    if not candidatos:
        return
    try:
        docs = _documentos_pendentes_para_aviso_nf()
    except Exception:
        current_app.logger.exception('[aviso-nf] Falha ao ler a fila para a listagem')
        return
    if not docs:
        return
    for pedido in candidatos:
        texto = _resumir_avisos_nf(_avisos_documentos_contra_pedido(
            docs,
            pedido.get('nf'),
            pedido.get('cliente_cnpj'),
            pedido.get('empresa_faturadora'),
            curto=True,
        ))
        if texto:
            pedido['aviso_divergencia_nf'] = texto


@vendas_bp.route('/vendas')
def listar_vendas():
    """
    Lista vendas do ano ativo com filtros e agrupamento por pedido.

    Query params: produto_id, cliente_id, cliente_nome (só exibição),
    tipo (GERAL ou nome de TipoProduto; ``filtro=bacalhau`` permanece
    aceito), ordenar_por, ordem_data, filtro_vencidos, forma_pagto.

    Com ``cliente_id``, a primeira resposta traz todos os pedidos desse
    cliente no ano ativo (sem o corte de 40 e sem o teto da listagem geral).
    """
    produto_id = request.args.get('produto_id', type=int)
    cliente_id = request.args.get('cliente_id', type=int)
    filtro_vencidos = request.args.get('filtro_vencidos', type=int) == 1
    tipo_filtro = _resolver_tipo_filtro_vendas()
    forma_pagto = (request.args.get('forma_pagto') or 'Todas').strip().upper()
    if forma_pagto in ('', 'TODAS'):
        forma_pagto = 'TODAS'

    ordenar_por = request.args.get('ordenar_por')
    sort = (request.args.get('sort') or '').strip().lower()
    if sort not in ('cliente_asc', 'cliente_desc'):
        sort = ''
    ordem_data = (request.args.get('ordem_data') or 'decrescente').strip().lower()
    if ordem_data not in ('crescente', 'decrescente', 'vencimento_crescente', 'vencimento_decrescente'):
        ordem_data = 'decrescente'

    ano_ativo = session.get('ano_ativo', datetime.now().year)

    # Range em vez de extract('year', ...) preserva o uso do índice
    # composto ix_vendas_empresa_data (extract aplica função sobre a
    # coluna e mata o index lookup no planner).
    _ano_ini, _ano_fim = filtro_ano_data_venda(ano_ativo, Venda.data_venda)
    subq_ids = db.session.query(Venda.id).filter(
        Venda.empresa_id == empresa_id_atual(),
        _ano_ini, _ano_fim,
    )
    # GERAL traz todos os pedidos. Um tipo específico restringe às vendas
    # cujo Produto.tipo coincide (sem diferenciar maiúsculas).
    if tipo_filtro != 'GERAL':
        subq_ids = subq_ids.join(Produto, Venda.produto_id == Produto.id).filter(
            func.upper(func.coalesce(Produto.tipo, '')) == tipo_filtro
        )
    if produto_id:
        subq_ids = subq_ids.filter(Venda.produto_id == produto_id)
    if cliente_id:
        subq_ids = subq_ids.filter(Venda.cliente_id == cliente_id)

    # ------------------------------------------------------------------
    # TOTALIZADORES (rodapé): universo COMPLETO dos filtros, sem LIMIT.
    # A listagem geral continua limitada. Com cliente_id, a listagem
    # abaixo traz o ano inteiro desse cliente.
    # Regra de "Total a Receber": saldo (face - valor_pago) em linhas
    # PENDENTE/PARCIAL, excluindo PERDA e fornecedor modelo PEDIDO
    # (o cliente paga direto à fornecedora), já restrito ao tipo_filtro.
    # ------------------------------------------------------------------
    _nomes_pedido = nomes_fornecedores_pedido()
    _eh_pedido_sql = expr_eh_fornecedor_pedido(Venda.empresa_faturadora, _nomes_pedido)
    _saldo_devedor_expr = saldo_aberto_expr(Venda)
    _filtros_pendente = filtros_linha_pendente_cobravel(Venda)
    _q_totais = db.session.query(
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(*_filtros_pendente, ~_eh_pedido_sql),
                        _saldo_devedor_expr,
                    ),
                    else_=0,
                )
            ),
            0,
        )
    ).filter(Venda.id.in_(subq_ids))
    _predicado_forma = _predicado_linha_na_forma(forma_pagto)
    if _predicado_forma is not None:
        _q_totais = _q_totais.filter(_predicado_forma)
    if filtro_vencidos:
        _hoje_totais = get_hoje_brasil()
        _q_totais = _q_totais.filter(
            Venda.data_vencimento.isnot(None),
            Venda.data_vencimento < _hoje_totais,
        )
    total_geral_a_receber = float(_q_totais.scalar() or 0)

    # Limite dinâmico baseado na página solicitada. A "paginação real
    # em SQL" é difícil de fazer aqui sem perder semântica das
    # ordenações derivadas (vencimento/situação/forma_pagamento que
    # dependem de campos consolidados em Python depois do agrupamento
    # virtual). Em vez disso reduzimos o teto agressivamente:
    #
    # * default=400 cobre as ~10 primeiras páginas (per_page=40) com
    #   folga, em vez do 1000 anterior que era largura morta.
    # * usuários que paginam para o fundo ganham elasticidade via
    #   `?page=N` — somamos N*per_page*3 ao teto, com cap em 2000.
    # * filtro por produto_id recebe teto menor: o conjunto costuma ser pequeno.
    # * cliente_id NÃO leva LIMIT: a tela pede todos os pedidos daquele
    #   cliente no ano, para editar sem "Carregar todos os dados".
    # Este LIMIT vale APENAS para a listagem/render — NÃO para totais.
    _page_param = max(1, request.args.get('page', 1, type=int) or 1)
    _per_page_default = 40
    _limite_base = 400 if not produto_id else 600
    _limite_dinamico = min(2000, max(_limite_base, _page_param * _per_page_default * 3))
    subq_ids_select = (
        subq_ids
        .order_by(desc(Venda.data_venda), desc(Venda.id))
        .with_entities(Venda.id)
    )
    if not cliente_id and not filtro_vencidos:
        subq_ids_select = subq_ids_select.limit(_limite_dinamico)

    opcoes_carga = [joinedload(Venda.cliente), joinedload(Venda.produto)]
    if cliente_id:
        opcoes_carga.append(selectinload(Venda.documentos))
    query = query_tenant(Venda).options(*opcoes_carga).filter(Venda.id.in_(subq_ids_select))
    if _predicado_forma is not None:
        query = query.filter(_predicado_forma)

    if ordem_data == 'crescente':
        vendas_raw = query.order_by(
            Venda.cliente_id,
            asc(Venda.data_venda),
            Venda.nf,
            asc(Venda.id),
        ).all()
    else:
        vendas_raw = query.order_by(
            Venda.cliente_id,
            desc(Venda.data_venda),
            Venda.nf,
            desc(Venda.id),
        ).all()

    pedidos_dict = {}

    def _nome_cliente_exibicao(venda_obj):
        nome = str(venda_obj.cliente.nome_cliente if venda_obj.cliente else 'Cliente').strip()
        avulso = str(getattr(venda_obj, 'cliente_avulso', '') or '').strip()
        if 'DESCONHECIDO' in nome.upper() and avulso:
            return f'{nome} ({avulso})'
        return nome

    for venda in vendas_raw:
        cnpj_cliente = venda.cliente.cnpj or ''
        is_consumidor_final = cnpj_cliente in ('0', '00000000000000', '')
        data_venda_normalizada = venda.data_venda.date() if hasattr(venda.data_venda, 'date') else venda.data_venda
        _fat_norm = normalizar_empresa_faturadora(venda.empresa_faturadora)
        if is_consumidor_final:
            avulso_norm = str(getattr(venda, 'cliente_avulso', '') or '').strip().upper()
            pedido_key = (venda.cliente_id, data_venda_normalizada, avulso_norm, _fat_norm)
        else:
            nf_normalizada = str(venda.nf).strip() if venda.nf else ''
            pedido_key = (venda.cliente_id, nf_normalizada, data_venda_normalizada, _fat_norm)

        if pedido_key not in pedidos_dict:
            pedidos_dict[pedido_key] = {
                'key': pedido_key,
                'cliente_id': venda.cliente_id,
                'cliente_nome': _nome_cliente_exibicao(venda),
                'cliente_cnpj': cnpj_cliente,
                'nf': venda.nf or '-',
                'data_venda': venda.data_venda,
                'empresa_faturadora': venda.empresa_faturadora,
                'situacao': venda.situacao,
                'forma_pagamento': getattr(venda, 'forma_pagamento', None),
                'prazo_dias': getattr(venda, 'prazo_dias', None),
                'is_consumidor_final': is_consumidor_final,
                'vendas': [],
                'total_quantidade': 0,
                'total_valor': 0,
                'total_lucro': 0,
                'primeira_venda_id': venda.id,
            }

        pedidos_dict[pedido_key]['vendas'].append(venda)
        pedidos_dict[pedido_key]['total_quantidade'] += venda.quantidade_venda
        pedidos_dict[pedido_key]['total_valor'] += float(venda.calcular_total())
        pedidos_dict[pedido_key]['total_lucro'] += float(venda.calcular_lucro())
        pedidos_dict[pedido_key]['total_valor_pago'] = pedidos_dict[pedido_key].get('total_valor_pago', 0) + float(getattr(venda, 'valor_pago', None) or 0)
        if pedidos_dict[pedido_key].get('prazo_dias') is None:
            _prazo_item = getattr(venda, 'prazo_dias', None)
            if _prazo_item is not None:
                pedidos_dict[pedido_key]['prazo_dias'] = _prazo_item

    # Loop 2 removido: dict do Python (3.7+) preserva ordem de inserção,
    # então `pedidos_dict.values()` já devolve os pedidos na mesma ordem
    # em que foram vistos pela primeira vez no loop acima — exatamente
    # o que o segundo loop fazia recalculando a chave de cada venda.
    pedidos_agrupados = list(pedidos_dict.values())

    if not ordenar_por and ordem_data in ('crescente', 'decrescente'):
        reverse_order = (ordem_data == 'decrescente')
        pedidos_agrupados.sort(
            key=lambda x: x['data_venda'].date() if hasattr(x['data_venda'], 'date') else x['data_venda'],
            reverse=reverse_order,
        )

    docs_por_venda = {}
    all_venda_ids = [vv.id for pedido in pedidos_agrupados for vv in pedido.get('vendas', [])]
    if all_venda_ids:
        # Auditoria P0 (A2): escopo explícito ao tenant atual.
        docs_vinculados = query_documentos_tenant().filter(
            Documento.venda_id.in_(all_venda_ids)
        ).order_by(desc(Documento.id)).all()
        for doc in docs_vinculados:
            docs_por_venda.setdefault(doc.venda_id, []).append(doc)

    _todos_caminhos_boleto = set()
    _todos_caminhos_nf = set()
    _nfs_busca = set()
    for _pedido in pedidos_agrupados:
        for _nf_bruto in _nf_busca_documento(_pedido.get('nf')):
            _nfs_busca.add(_nf_bruto)
        for _v in _pedido.get('vendas', []):
            _cb = (_v.caminho_boleto or '').strip()
            _cn = (_v.caminho_nf or '').strip()
            if _cb:
                _todos_caminhos_boleto.add(_cb)
            if _cn:
                _todos_caminhos_nf.add(_cn)
            for _nf_bruto in _nf_busca_documento(getattr(_v, 'nf', None)):
                _nfs_busca.add(_nf_bruto)

    _todos_caminhos = _todos_caminhos_boleto | _todos_caminhos_nf
    _docs_por_caminho: dict = {}
    # Valor oficial (boleto ou DANFE) em dict simples. Uma consulta cruza
    # caminho e numero_nf; o float sobrevive ao commit da herança de boleto,
    # que expira as instâncias ORM.
    _valor_por_caminho: dict = {}
    _valor_boleto_por_nf: dict = {}
    _valor_nf_por_nf: dict = {}
    _condicoes_docs = []
    if _todos_caminhos:
        _lista_caminhos = list(_todos_caminhos)
        _condicoes_docs.append(Documento.caminho_arquivo.in_(_lista_caminhos))
        _condicoes_docs.append(Documento.url_arquivo.in_(_lista_caminhos))
    if _nfs_busca:
        _condicoes_docs.append(and_(
            Documento.numero_nf.in_(list(_nfs_busca)),
            Documento.valor.isnot(None),
            Documento.valor > 0,
        ))
    if _condicoes_docs:
        # query_documentos_tenant já restringe empresa_id == empresa atual.
        _docs_pre = query_documentos_tenant().filter(or_(*_condicoes_docs)).all()
        for _d in _docs_pre:
            _ca = (_d.caminho_arquivo or '').strip()
            _ua = (_d.url_arquivo or '').strip()
            if _ca:
                _docs_por_caminho[_ca] = _d
            if _ua:
                _docs_por_caminho[_ua] = _d
            _valor_doc = _valor_positivo_documento(_d)
            if _valor_doc is None:
                continue
            if _ca:
                _valor_por_caminho.setdefault(_ca, _valor_doc)
            if _ua:
                _valor_por_caminho.setdefault(_ua, _valor_doc)
            _nf_key_doc = _nf_chave_copia(getattr(_d, 'numero_nf', None))
            if not _nf_key_doc:
                continue
            _fat_doc = normalizar_empresa_faturadora(identificar_faturadora_documento(
                razao_social=getattr(_d, 'razao_social', None),
                cnpj=getattr(_d, 'cnpj', None),
                nome_arquivo=_ca or _ua or '',
            ))
            if not _fat_doc:
                continue
            _tipo_doc = str(getattr(_d, 'tipo', '') or '').strip().upper()
            _mapa_nf = _valor_boleto_por_nf if _tipo_doc == 'BOLETO' else _valor_nf_por_nf
            _mapa_nf.setdefault((_fat_doc, _nf_key_doc), _valor_doc)

    for pedido in pedidos_agrupados:
        cb, cn = None, None
        doc_boleto, doc_nf = None, None

        # Listagem é GET puro: NÃO mutar o estado das vendas aqui (sem
        # `v.caminho_boleto = None` + `db.session.flush()`). A "limpeza"
        # de caminhos órfãos foi extraída para uma rotina de manutenção
        # offline — toda vez que isso era feito inline forçava round-trip
        # ao banco em cada listagem, sem benefício pro usuário do GET.
        # Aqui apenas escolhemos o primeiro caminho que casa com um doc
        # existente; caminhos órfãos são simplesmente ignorados na
        # exibição do pedido.
        for v in pedido.get('vendas', []):
            caminho_b = (v.caminho_boleto or '').strip()
            if caminho_b and _docs_por_caminho.get(caminho_b):
                cb = caminho_b
                doc_boleto = _docs_por_caminho[caminho_b]
                break

        for v in pedido.get('vendas', []):
            caminho_n = (v.caminho_nf or '').strip()
            if caminho_n and _docs_por_caminho.get(caminho_n):
                cn = caminho_n
                doc_nf = _docs_por_caminho[caminho_n]
                break

        pedido['caminho_boleto'] = cb
        pedido['caminho_nf'] = cn
        pedido['doc_boleto'] = doc_boleto
        pedido['doc_nf'] = doc_nf
        docs_do_pedido = []
        for vv in pedido.get('vendas', []):
            docs_do_pedido.extend(docs_por_venda.get(vv.id, []))
        pedido['tem_documentos'] = bool(docs_do_pedido or doc_boleto or doc_nf or cb or cn)
        pedido['primeiro_documento_id'] = docs_do_pedido[0].id if docs_do_pedido else (doc_nf.id if doc_nf else (doc_boleto.id if doc_boleto else None))
        # A query ordena por id decrescente: a PERDA, gravada depois,
        # vinha primeiro e congelava forma vazia (`--`) e um vencimento
        # que não é o da cobrança. Situação, forma, vencimento e saldo
        # saem só das linhas de venda. O lucro (já somado no loop) fica
        # com o prejuízo da quebra.
        _aplicar_classificacao_listagem(pedido, get_hoje_brasil())
        pedido['eh_fornecedor_pedido'] = faturadora_eh_pedido(
            pedido.get('empresa_faturadora'), _nomes_pedido,
        )

    # Pedido misto sem forma na linha de venda herda BOLETO se outra
    # cobrança da mesma NF e faturadora já é boleto (transferência).
    # A forma também é gravada na linha de VENDA, senão o próximo GET
    # volta a filtrar a linha fora (forma nula no SQL).
    houve_sync_forma = False
    _boleto_por_nf_fat = set()
    for _p_forma in pedidos_agrupados:
        _nf_forma = nf_digitos(_p_forma.get('nf'))
        if not _nf_forma:
            continue
        _fat_forma = normalizar_empresa_faturadora(_p_forma.get('empresa_faturadora'))
        _fp_forma = str(_p_forma.get('forma_pagamento') or '').upper()
        if 'BOLETO' in _fp_forma or (_p_forma.get('caminho_boleto') or '').strip():
            _boleto_por_nf_fat.add((_nf_forma, _fat_forma))
    for _p_forma in pedidos_agrupados:
        if str(_p_forma.get('situacao') or '').strip().upper() == 'PERDA':
            continue
        if (_p_forma.get('forma_pagamento') or '').strip():
            continue
        _nf_forma = nf_digitos(_p_forma.get('nf'))
        _fat_forma = normalizar_empresa_faturadora(_p_forma.get('empresa_faturadora'))
        if not _nf_forma or (_nf_forma, _fat_forma) not in _boleto_por_nf_fat:
            continue
        _p_forma['forma_pagamento'] = 'BOLETO'
        for _v_forma in separar_linhas_pedido(_p_forma.get('vendas') or [])[0]:
            if not (getattr(_v_forma, 'forma_pagamento', None) or '').strip():
                _v_forma.forma_pagamento = 'BOLETO'
                houve_sync_forma = True

    n_nf = sum(1 for p in pedidos_agrupados if (p.get('caminho_nf') or '').strip())  # noqa: F841
    n_boleto = sum(1 for p in pedidos_agrupados if (p.get('caminho_boleto') or '').strip())  # noqa: F841

    if sort == 'cliente_asc':
        pedidos_agrupados.sort(key=lambda x: str(x.get('cliente_nome') or '').upper())
    elif sort == 'cliente_desc':
        pedidos_agrupados.sort(key=lambda x: str(x.get('cliente_nome') or '').upper(), reverse=True)
    elif ordenar_por == 'situacao':
        pedidos_agrupados.sort(
            key=lambda x: (x.get('data_venda').date() if hasattr(x.get('data_venda'), 'date') else x.get('data_venda') or date.min),
            reverse=True,
        )
        pedidos_agrupados.sort(key=lambda x: str(x.get('situacao') or ''))
    elif ordenar_por == 'forma_pagamento':
        pedidos_agrupados.sort(
            key=lambda x: (x.get('data_venda').date() if hasattr(x.get('data_venda'), 'date') else x.get('data_venda') or date.min),
            reverse=True,
        )
        pedidos_agrupados.sort(key=lambda x: str(x.get('forma_pagamento') or ''))
    elif ordem_data == 'vencimento_crescente':
        pedidos_agrupados.sort(
            key=lambda x: (x.get('data_vencimento') is None, x.get('data_vencimento') or date.max)
        )
        pedidos_agrupados.sort(
            key=lambda x: 1 if str(x.get('situacao') or '').upper() == 'PAGO' else 0
        )
    elif ordem_data == 'vencimento_decrescente':
        pedidos_agrupados.sort(
            key=lambda x: (x.get('data_vencimento') is None, x.get('data_vencimento') or date.min),
            reverse=True,
        )
        pedidos_agrupados.sort(
            key=lambda x: 1 if str(x.get('situacao') or '').upper() == 'PAGO' else 0
        )

    # O corte de vencidos fica depois da herança do boleto: a data da
    # cobrança pode estar só na outra linha da mesma NF.

    # Transferência: (NF, empresa faturadora, raiz do CNPJ do cliente)
    # no mesmo tenant. Matriz e filial compartilham os 8 primeiros
    # dígitos; JNS e outra empresa com a mesma NF não herdam tag nem boleto.
    # Conta pedidos distintos (cliente + data), não linhas de item.
    # A tag só entra com 2 ou 3 pedidos nesse grupo.
    # NF e boleto da transferência são a mesma referência de arquivo
    # (``_sincronizar_documentos_grupo_transferencia``). A rota
    # POST /api/vendas/sincronizar_transferencias faz o mesmo no tenant.
    _rows_nf_fat = (
        db.session.query(
            Venda.nf,
            Venda.empresa_faturadora,
            Venda.cliente_id,
            Venda.data_venda,
            Cliente.cnpj,
            Venda.id,
        )
        .outerjoin(Cliente, Cliente.id == Venda.cliente_id)
        .filter(
            Venda.empresa_id == empresa_id_atual(),
            Venda.nf.isnot(None),
            Venda.nf != '',
            Venda.nf != '-',
        )
        .all()
    )
    chaves_transferencia = montar_chaves_transferencia(_rows_nf_fat)
    # O template usa ``pedido.is_transferencia``. Este conjunto não é mais
    # a lista crua de NFs (isso recolocava a tag só pelo número).
    nfs_multiplas = {f'{nk}|{fk}|{raiz}' for nk, fk, raiz in chaves_transferencia}

    _nf_grupos: dict = {}
    for _p in pedidos_agrupados:
        _nf = (_p.get('nf') or '').strip()
        _nf_key = nf_digitos(_nf) if _nf and _nf != '-' else ''
        _fat_key = normalizar_empresa_faturadora(_p.get('empresa_faturadora'))
        _raiz_key = obter_raiz_cnpj_cliente(_p)
        _p['is_transferencia'] = bool(
            _nf_key and (_nf_key, _fat_key, _raiz_key) in chaves_transferencia
        )
        if _p['is_transferencia'] and _nf_key:
            _nf_grupos.setdefault((_nf_key, _fat_key, _raiz_key), []).append(_p)

    houve_alteracao_transferencia = False
    # Linha de venda sem forma ou vencimento herda o boleto já vinculado
    # ao próprio pedido (a PERDA não recebe esses campos).
    for _pedido_sync in pedidos_agrupados:
        _doc_sync = _pedido_sync.get('doc_boleto')
        _dv_doc = getattr(_doc_sync, 'data_vencimento', None) if _doc_sync is not None else None
        _cb_sync = (_pedido_sync.get('caminho_boleto') or '').strip()
        for _v_sync in separar_linhas_pedido(_pedido_sync.get('vendas') or [])[0]:
            _boleto_bloqueado = bool(getattr(_v_sync, 'heranca_boleto_bloqueada', False))
            if (
                _cb_sync
                and not (getattr(_v_sync, 'caminho_boleto', None) or '').strip()
                and not _boleto_bloqueado
            ):
                _v_sync.caminho_boleto = _cb_sync
                houve_sync_forma = True
            if _dv_doc and not getattr(_v_sync, 'data_vencimento', None) and not _boleto_bloqueado:
                _v_sync.aplicar_vencimento_e_prazo(_dv_doc)
                houve_sync_forma = True
            if _cb_sync and not (getattr(_v_sync, 'forma_pagamento', None) or '').strip():
                _v_sync.forma_pagamento = 'BOLETO'
                houve_sync_forma = True
    for _grupo in _nf_grupos.values():
        if len(_grupo) < 2:
            # Outro pedido da NF pode estar fora do filtro atual (ano/página);
            # a tag já veio do banco — herança de boleto só entre os visíveis.
            continue

        def _total_pedido(p):
            try:
                return sum(float(v.calcular_total() or 0) for v in p.get('vendas', []))
            except Exception:
                return 0.0

        # Herança de boleto: coluna real no banco é ``caminho_boleto``.
        # Lê o caminho bruto das vendas (não só o dict de exibição) e
        # propaga para TODOS os pedidos do grupo que ainda não têm arquivo.
        def _caminho_bruto(p):
            for v in p.get('vendas', []):
                cb = (getattr(v, 'caminho_boleto', None) or '').strip()
                if cb:
                    return cb
            return (p.get('caminho_boleto') or '').strip()

        _fonte = max(
            (_p for _p in _grupo if _caminho_bruto(_p)),
            key=_total_pedido,
            default=None,
        )
        if not _fonte:
            continue
        _cb_fonte = _caminho_bruto(_fonte)
        _linhas_fonte = separar_linhas_pedido(_fonte.get('vendas') or [])[0]
        _dv_fonte = next(
            (v.data_vencimento for v in _linhas_fonte if v.data_vencimento),
            None,
        )
        _fp_fonte = next(
            (
                (getattr(v, 'forma_pagamento', None) or '').strip()
                for v in _linhas_fonte
                if (getattr(v, 'forma_pagamento', None) or '').strip()
            ),
            None,
        ) or ('BOLETO' if _cb_fonte else None)
        for _alvo in _grupo:
            _ativas_alvo = separar_linhas_pedido(_alvo.get('vendas') or [])[0]
            for _v_alvo in _ativas_alvo:
                # Caminho de NF/boleto fica na sincronização central logo
                # abaixo: ela respeita o desvínculo manual e inclui irmãs
                # que não estão nesta página.
                _boleto_bloqueado = bool(getattr(_v_alvo, 'heranca_boleto_bloqueada', False))
                if _dv_fonte and not _v_alvo.data_vencimento and not _boleto_bloqueado:
                    _v_alvo.aplicar_vencimento_e_prazo(_dv_fonte)
                    houve_alteracao_transferencia = True
                if _fp_fonte and not (getattr(_v_alvo, 'forma_pagamento', None) or '').strip():
                    _v_alvo.forma_pagamento = _fp_fonte
                    houve_alteracao_transferencia = True
            if _dv_fonte and not _alvo.get('data_vencimento'):
                _alvo['data_vencimento'] = _dv_fonte

    # Mesma URL de NF e de boleto para matriz/filial (até 3 pedidos).
    # Busca irmãs fora do recorte da página e não recria arquivo.
    houve_sync_docs = False
    _nfs_sync = nfs_brutas_dos_grupos_na_pagina(_rows_nf_fat, pedidos_agrupados)
    if _nfs_sync:
        # Só NFs cujo grupo completo tem 2 ou 3 pedidos. Um recorte da
        # página com 2 de 4 não pode ser tratado como transferência.
        _vendas_irmas = (
            query_tenant(Venda)
            .options(joinedload(Venda.cliente))
            .filter(Venda.nf.in_(_nfs_sync))
            .all()
        )
        houve_sync_docs = sincronizar_lista_por_grupos(_vendas_irmas)

    if houve_sync_docs:
        _paths_novos = set()
        for _pedido_reflete in pedidos_agrupados:
            for _venda_reflete in _pedido_reflete.get('vendas') or []:
                for _campo_reflete in ('caminho_boleto', 'caminho_nf'):
                    _caminho_reflete = (getattr(_venda_reflete, _campo_reflete, None) or '').strip()
                    if _caminho_reflete and _caminho_reflete not in _docs_por_caminho:
                        _paths_novos.add(_caminho_reflete)
        if _paths_novos:
            _docs_novos = query_documentos_tenant().filter(or_(
                Documento.caminho_arquivo.in_(list(_paths_novos)),
                Documento.url_arquivo.in_(list(_paths_novos)),
            )).all()
            for _doc_novo in _docs_novos:
                for _chave_doc in (
                    (_doc_novo.caminho_arquivo or '').strip(),
                    (_doc_novo.url_arquivo or '').strip(),
                ):
                    if _chave_doc:
                        _docs_por_caminho.setdefault(_chave_doc, _doc_novo)
                        _valor_novo = _valor_positivo_documento(_doc_novo)
                        if _valor_novo is not None:
                            _valor_por_caminho.setdefault(_chave_doc, _valor_novo)

    def _refletir_caminhos_pedido(_pedido_reflete):
        _cb_reflete = _cn_reflete = None
        for _venda_reflete in _pedido_reflete.get('vendas') or []:
            if not _cb_reflete:
                _bruto_b = (getattr(_venda_reflete, 'caminho_boleto', None) or '').strip()
                if _bruto_b:
                    _cb_reflete = _bruto_b
            if not _cn_reflete:
                _bruto_n = (getattr(_venda_reflete, 'caminho_nf', None) or '').strip()
                if _bruto_n:
                    _cn_reflete = _bruto_n
        if _cb_reflete:
            _pedido_reflete['caminho_boleto'] = _cb_reflete
            _doc_b = _docs_por_caminho.get(_cb_reflete)
            if _doc_b is not None:
                _pedido_reflete['doc_boleto'] = _doc_b
        if _cn_reflete:
            _pedido_reflete['caminho_nf'] = _cn_reflete
            _doc_n = _docs_por_caminho.get(_cn_reflete)
            if _doc_n is not None:
                _pedido_reflete['doc_nf'] = _doc_n
        if _cb_reflete or _cn_reflete:
            _pedido_reflete['tem_documentos'] = True

    if houve_sync_docs or houve_alteracao_transferencia:
        for _pedido_reflete in pedidos_agrupados:
            _refletir_caminhos_pedido(_pedido_reflete)

    # Valor oficial do boleto ou da DANFE para o botão "Copiar NFs".
    # Atributo transiente: não é coluna e não entra no flush/commit.
    # Prioridade: caminho do boleto, caminho da NF, depois numero_nf + faturadora.
    # Roda depois da herança para a filial enxergar o mesmo arquivo da matriz.
    def _resolver_valor_documento(caminho_boleto, caminho_nf, nf, empresa):
        """Retorna ``(valor, prioridade)``. Prioridade 1 é o boleto vinculado."""
        _cb = (caminho_boleto or '').strip()
        if _cb and _valor_por_caminho.get(_cb) is not None:
            return _valor_por_caminho[_cb], 1
        _cn = (caminho_nf or '').strip()
        if _cn and _valor_por_caminho.get(_cn) is not None:
            return _valor_por_caminho[_cn], 2
        _nf_key = _nf_chave_copia(nf)
        _fat = normalizar_empresa_faturadora(empresa)
        if not _nf_key or not _fat:
            return None, 9
        _por_boleto = _valor_boleto_por_nf.get((_fat, _nf_key))
        if _por_boleto is not None:
            return _por_boleto, 3
        _por_nota = _valor_nf_por_nf.get((_fat, _nf_key))
        if _por_nota is not None:
            return _por_nota, 4
        return None, 9

    for _pedido_vb in pedidos_agrupados:
        _fat_ped = _pedido_vb.get('empresa_faturadora')
        _nf_ped = _pedido_vb.get('nf')
        _oficial_ped = None
        _prio_ped = 9
        for _v_vb in _pedido_vb.get('vendas') or []:
            _valor_v, _prio_v = _resolver_valor_documento(
                getattr(_v_vb, 'caminho_boleto', None),
                getattr(_v_vb, 'caminho_nf', None),
                getattr(_v_vb, 'nf', None) or _nf_ped,
                getattr(_v_vb, 'empresa_faturadora', None) or _fat_ped,
            )
            _v_vb.valor_documento_oficial = _valor_v
            if _valor_v is not None and _prio_v < _prio_ped:
                _oficial_ped = _valor_v
                _prio_ped = _prio_v
        _valor_cam, _prio_cam = _resolver_valor_documento(
            _pedido_vb.get('caminho_boleto'),
            _pedido_vb.get('caminho_nf'),
            _nf_ped,
            _fat_ped,
        )
        if _valor_cam is not None and _prio_cam < _prio_ped:
            _oficial_ped = _valor_cam
            _prio_ped = _prio_cam
        if _oficial_ped is not None:
            for _v_vb in _pedido_vb.get('vendas') or []:
                if _v_vb.valor_documento_oficial is None:
                    _v_vb.valor_documento_oficial = _oficial_ped
        _pedido_vb['valor_documento_oficial'] = _oficial_ped

    # A herança pode ter preenchido vencimento e forma da linha de venda
    # que a PERDA tinha escondido. Reclassifica antes de cortar vencidos.
    _hoje_pos_heranca = get_hoje_brasil()
    for _pedido_ref in pedidos_agrupados:
        _aplicar_classificacao_listagem(_pedido_ref, _hoje_pos_heranca)

    if filtro_vencidos:
        pedidos_agrupados = [
            p for p in pedidos_agrupados if p.get('is_vencido_para_abatimento')
        ]

    # Auto-healing: persiste a herança de boleto nas transferências.
    # É o único write aceito nesta rota GET — acontece só quando detecta
    # inconsistência real (filial sem boleto enquanto a matriz já tem,
    # ou linha de venda sem forma enquanto a NF já é boleto).
    if houve_alteracao_transferencia or houve_sync_forma or houve_sync_docs:
        try:
            # Sincroniza Documentos órfãos dos arquivos herdados (sai da fila).
            _paths_doc_sync = set()
            for _p in pedidos_agrupados:
                for _v in _p.get('vendas') or []:
                    _cb = (getattr(_v, 'caminho_boleto', None) or '').strip()
                    _cn = (getattr(_v, 'caminho_nf', None) or '').strip()
                    if _cb:
                        _paths_doc_sync.add((_v.id, 'BOLETO', _cb, getattr(_v, 'nf', None)))
                    if _cn:
                        _paths_doc_sync.add((_v.id, 'NOTA_FISCAL', _cn, getattr(_v, 'nf', None)))
            _vistos_path = set()
            for _vid, _tipo_sync, _caminho_sync, _nf in _paths_doc_sync:
                if (_tipo_sync, _caminho_sync) in _vistos_path:
                    continue
                _vistos_path.add((_tipo_sync, _caminho_sync))
                _v_ref = db.session.get(Venda, _vid)
                if _v_ref is not None:
                    _sincronizar_documentos_pendentes_apos_vinculo(
                        _v_ref, _tipo_sync, path=_caminho_sync, numero_nf=_nf,
                    )
            db.session.commit()
            total_geral_a_receber = float(_q_totais.scalar() or 0)
        except Exception:
            current_app.logger.error(
                '[listar_vendas] Falha ao persistir herança de boleto'
                ' em vendas de transferência',
                exc_info=True,
            )
            db.session.rollback()

    # Sem `db.session.commit()` aqui para o restante: esta é uma rota GET de listagem
    # e não deveria alterar estado do banco. O commit antigo era um
    # acidente herdado dos `v.caminho_boleto/nf = None` + `flush()` que
    # foram removidos acima — sem mutações pendentes não há nada para
    # commitar, e qualquer erro em SELECT é capturado pelo Flask.

    # Tag de pendência documental (NF/boleto). Roda depois da herança de
    # boleto entre transferências para não marcar filial que já recebeu
    # o arquivo da matriz. A tag não é persistida: na próxima listagem
    # ela some se `nf`/`caminho_nf` e `caminho_boleto` estiverem preenchidos.
    _ids_clientes_pedidos = [p.get('cliente_id') for p in pedidos_agrupados]
    _clientes_historico_nf = _clientes_com_historico_nf(_ids_clientes_pedidos)
    for _pedido_doc in pedidos_agrupados:
        _pedido_doc['pendencia_documental'] = texto_pendencia_documental(
            _pedido_doc,
            cliente_tem_historico_nf=_pedido_doc.get('cliente_id') in _clientes_historico_nf,
        )

    # ``total_geral_a_receber`` já foi calculado acima via SQL sobre o
    # universo filtrado completo (sem LIMIT da listagem).

    # Faixa do mês: soma da listagem filtrada inteira, antes do corte de 40.
    # A ordem dos pedidos não muda. PERDA não entra no valor; o lucro sim.
    totais_por_mes = totais_por_mes_pedidos(pedidos_agrupados)
    _anexar_avisos_divergencia_nf(pedidos_agrupados)

    page = request.args.get('page', 1, type=int) or 1
    per_page = 40

    total_pedidos = len(pedidos_agrupados)
    if cliente_id or filtro_vencidos:
        # Um cliente no ano, ou a lista agrupada de vencidos, cabe na
        # primeira resposta. Sem página 2, o scroll infinito não parte
        # os blocos de forma de pagamento.
        page = 1
        per_page = max(total_pedidos, 1)
    total_pages = ceil(total_pedidos / per_page) if total_pedidos > 0 else 1

    if page < 1:
        page = 1
    elif page > total_pages and total_pages > 0:
        page = total_pages

    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    pedidos_paginados = pedidos_agrupados[start_idx:end_idx]

    class Pagination:
        def __init__(self, page, per_page, total, items):
            self.page = page
            self.per_page = per_page
            self.total = total
            self.items = items
            self.pages = total_pages
            self.has_prev = page > 1
            self.has_next = page < total_pages
            self.prev_num = page - 1 if self.has_prev else None
            self.next_num = page + 1 if self.has_next else None

    pagination = Pagination(page, per_page, total_pedidos, pedidos_paginados)

    is_ajax = request.args.get('ajax', type=int) == 1

    if is_ajax:
        # Caminho AJAX (paginação/filtro/ordenação) só precisa do HTML
        # das linhas e cards — NÃO carrega listas auxiliares (clientes,
        # produtos, todos_*) nem agrega `graficos_data`. Tudo isso é
        # responsabilidade do caminho non-AJAX abaixo (primeira
        # renderização da página).
        rows_html = render_template(
            '_linhas_venda.html',
            pedidos=pedidos_paginados,
            current_page=page,
            nfs_multiplas=nfs_multiplas,
            totais_por_mes=totais_por_mes,
        )
        cards_html = render_template(
            '_cards_venda.html',
            pedidos=pedidos_paginados,
            nfs_multiplas=nfs_multiplas,
        )
        return jsonify(rows=rows_html, cards=cards_html, totais_por_mes=totais_por_mes)

    produto_filtro = None
    cliente_filtro = None

    if produto_id:
        produto_filtro = query_tenant(Produto).filter_by(id=produto_id).first()

    if cliente_id:
        cliente_filtro = query_tenant(Cliente).filter_by(id=cliente_id).first()

    clientes = query_tenant(Cliente).filter(Cliente.ativo.is_(True)).order_by(Cliente.nome_cliente).limit(500).all()
    produtos = query_tenant(Produto).filter(Produto.estoque_atual > 0).order_by(Produto.nome_produto).limit(500).all()
    todos_clientes = query_tenant(Cliente).order_by(Cliente.nome_cliente).limit(500).all()
    # Modal de edição: com estoque (>0) primeiro; zerados no fim; A–Z em cada grupo.
    todos_produtos = (
        query_tenant(Produto)
        .order_by(
            case((Produto.estoque_atual > 0, 0), else_=1),
            Produto.nome_produto,
        )
        .limit(500)
        .all()
    )

    # Agregações dos gráficos: universo filtrado COMPLETO (sem o LIMIT
    # da listagem), para bater com o rodapé / Dashboard.
    graficos_data = {'situacao': {}, 'pagamento': {}, 'empresa': {}}
    _valor_total_expr = Venda.preco_venda * Venda.quantidade_venda
    _filtro_perda_grafico = func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA')) != 'PERDA'

    def _query_grafico_base():
        q = db.session.query(Venda).filter(Venda.id.in_(subq_ids))
        if _predicado_forma is not None:
            q = q.filter(_predicado_forma)
        return q

    # Por Situação e Pendentes por Pagamento: saldo em aberto.
    # PENDENTE + PARCIAL fecha com o gráfico por forma de pagamento.
    graficos_data['situacao'], dados_pendentes_pagamento = (
        _agregar_graficos_situacao_e_pendentes(_query_grafico_base, _eh_pedido_sql)
    )

    # Forma de pagamento
    rows_forma = _query_grafico_base().with_entities(
        Venda.forma_pagamento,
        func.count(Venda.id),
        func.coalesce(
            func.sum(case((_filtro_perda_grafico, _valor_total_expr), else_=0)),
            0,
        ),
    ).group_by(Venda.forma_pagamento).all()
    for forma, count_v, total_v in rows_forma:
        forma_norm = str(forma or '').strip()
        if not forma_norm:
            continue
        graficos_data['pagamento'][forma_norm] = {
            'count': int(count_v or 0),
            'total': float(total_v or 0),
        }

    # Empresa faturadora
    rows_empresa = _query_grafico_base().with_entities(
        Venda.empresa_faturadora,
        func.count(Venda.id),
        func.coalesce(
            func.sum(case((_filtro_perda_grafico, _valor_total_expr), else_=0)),
            0,
        ),
    ).group_by(Venda.empresa_faturadora).all()
    for empresa, count_v, total_v in rows_empresa:
        empresa_norm = str(empresa or '').strip()
        if not empresa_norm:
            continue
        graficos_data['empresa'][empresa_norm] = {
            'count': int(count_v or 0),
            'total': float(total_v or 0),
        }

    # Fila de "Documentos Recém-Chegados" — migrada do Dashboard para
    # centralizar o fluxo de trabalho de vendas (boletos/NFs chegam e o
    # vendedor já os vincula/cria a venda sem trocar de página). Roda só
    # no carregamento completo da página (o `is_ajax` acima já retornou
    # antes daqui para as chamadas de paginação/scroll), evitando
    # reprocessar e reflashar mensagens a cada "carregar mais".
    documentos_pendentes, resultado_processamento = _listar_documentos_recem_chegados()
    documentos_recem_chegados = documentos_pendentes
    vinculos_novos = resultado_processamento.get('vinculos_novos', 0)
    qtd_pendentes_doc = len(documentos_pendentes)
    processados_doc = resultado_processamento.get('processados', 0)
    erros_doc_raw = resultado_processamento.get('erros', [])
    if isinstance(erros_doc_raw, list):
        erros_doc = erros_doc_raw
    elif isinstance(erros_doc_raw, int):
        erros_doc = list(range(erros_doc_raw))
    else:
        erros_doc = []

    # Estatísticas de saúde do sistema de documentos — tenant-aware.
    docs_tenant = query_documentos_tenant()
    total_documentos = docs_tenant.count()
    documentos_vinculados = docs_tenant.filter(Documento.venda_id.isnot(None)).count()
    documentos_sem_vinculo = total_documentos - documentos_vinculados
    total_boletos = docs_tenant.filter(Documento.tipo == 'BOLETO').count()
    total_notas = docs_tenant.filter(Documento.tipo == 'NOTA_FISCAL').count()
    boletos_vinculados = docs_tenant.filter(Documento.tipo == 'BOLETO', Documento.venda_id.isnot(None)).count()
    notas_vinculadas = docs_tenant.filter(Documento.tipo == 'NOTA_FISCAL', Documento.venda_id.isnot(None)).count()

    if vinculos_novos > 0:
        flash(f"✅ Sucesso: {vinculos_novos} documento(s) vinculado(s) automaticamente pela NF.", 'success')
    elif qtd_pendentes_doc > 0:
        flash(f"Processamento concluído: {processados_doc} documento(s) processado(s), {qtd_pendentes_doc} boleto(s) ainda pendente(s) de correção.", 'warning')
    if len(erros_doc) > 0:
        flash(f"Erro ao processar {len(erros_doc)} documento(s).", 'error')

    # Calendário split (topo de Vendas): datas + detalhes agrupados por dia.
    # Estrutura de detalhes_entrega_pendente:
    #   {"2026-08-17": [{"cliente": "...", "itens": "10x ALHO...", "valor": "R$ 1.900,00"}, ...]}
    def _fmt_moeda_cal(valor):
        """Formata Decimal/float como moeda BR para uso nos dois calendários."""
        try:
            num = float(valor or 0)
        except (TypeError, ValueError):
            num = 0.0
        negativo = num < 0
        s = f'R$ {abs(num):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
        return ('-' + s) if negativo else s

    datas_entrega_pendente = []
    detalhes_entrega_pendente = {}
    try:
        _ano_cal = session.get('ano_ativo', datetime.now().year)
        _ini_cal, _fim_cal = filtro_ano_data_venda(_ano_cal, Venda.data_venda)

        _vendas_cal = (
            query_tenant(Venda)
            .options(joinedload(Venda.cliente), joinedload(Venda.produto))
            .filter(
                _ini_cal,
                _fim_cal,
            )
            .order_by(Venda.data_venda.asc(), Venda.cliente_id.asc(), Venda.id.asc())
            .limit(2000)
            .all()
        )

        # Agrupa linhas de venda em "pedidos" por (data, cliente, nf/avulso).
        _pedidos_cal = {}
        for _v in _vendas_cal:
            if not _v.data_venda:
                continue
            _d = _v.data_venda.date() if hasattr(_v.data_venda, 'date') else _v.data_venda
            _iso = _d.isoformat()
            _cnpj = (_v.cliente.cnpj if _v.cliente else '') or ''
            _is_cf = _cnpj in ('0', '00000000000000', '')
            if _is_cf:
                _avulso = str(getattr(_v, 'cliente_avulso', '') or '').strip().upper()
                _pkey = (_iso, _v.cliente_id, _avulso)
            else:
                _nf = str(_v.nf).strip() if _v.nf else ''
                _pkey = (_iso, _v.cliente_id, _nf)

            _st = str(getattr(_v, 'status_entrega', None) or 'PENDENTE').strip().upper()
            _eh_entregue = (_st == 'ENTREGUE')

            if _pkey not in _pedidos_cal:
                _nome = str(
                    (_v.cliente.nome_cliente if _v.cliente else None)
                    or getattr(_v, 'cliente_avulso', None)
                    or 'Cliente'
                ).strip()
                _pedidos_cal[_pkey] = {
                    'iso': _iso,
                    'id': _v.id,  # 1ª venda do grupo — usada no toggle rápido
                    'cliente': _nome,
                    'itens_parts': [],
                    'valor': Decimal('0.00'),
                    # Se qualquer item do pedido ainda não estiver entregue, fica pendente.
                    'entregue': _eh_entregue,
                }
            elif not _eh_entregue:
                _pedidos_cal[_pkey]['entregue'] = False

            _prod = (
                _v.produto.nome_produto if _v.produto else 'Produto'
            )
            _qtd = int(getattr(_v, 'quantidade_venda', 0) or 0)
            _pedidos_cal[_pkey]['itens_parts'].append(f'{_qtd}x {_prod}')
            try:
                _pedidos_cal[_pkey]['valor'] += Decimal(str(_v.calcular_total() or 0))
            except Exception:
                pass

        _det = {}
        for _p in _pedidos_cal.values():
            _iso = _p['iso']
            _det.setdefault(_iso, []).append({
                'id': _p['id'],
                'cliente': _p['cliente'],
                'itens': ' · '.join(_p['itens_parts']) if _p['itens_parts'] else '—',
                'valor': _fmt_moeda_cal(_p['valor']),
                'entregue': bool(_p['entregue']),
            })

        detalhes_entrega_pendente = dict(sorted(_det.items()))
        # Indicador laranja do calendário: só dias com pelo menos 1 pendente.
        datas_entrega_pendente = sorted(
            iso for iso, itens in detalhes_entrega_pendente.items()
            if any(not it.get('entregue') for it in itens)
        )
    except Exception:
        db.session.rollback()
        datas_entrega_pendente = []
        detalhes_entrega_pendente = {}

    # Vencimentos de boletos no mesmo calendário: agrupa pedidos com
    # data_vencimento definida e situação ainda pendente/parcial.
    # Estrutura: {"2026-08-17": [{"titulo": "...", "valor": "R$ ...", "status": "PENDENTE", "nf": "...", "arquivo_boleto": "/venda/1/ver_boleto"}]}
    vencimentos_por_data = {}
    try:
        _ano_vc = session.get('ano_ativo', datetime.now().year)
        _ini_vc, _fim_vc = filtro_ano_data_venda(_ano_vc, Venda.data_vencimento)

        _vendas_vc = (
            query_tenant(Venda)
            .options(joinedload(Venda.cliente))
            .filter(
                _ini_vc,
                _fim_vc,
                Venda.data_vencimento.isnot(None),
                func.upper(func.coalesce(Venda.situacao, 'PENDENTE')).in_(
                    ['PENDENTE', 'PARCIAL']
                ),
                func.upper(func.coalesce(Venda.tipo_operacao, 'VENDA')) != 'PERDA',
            )
            .order_by(
                Venda.data_vencimento.asc(),
                Venda.cliente_id.asc(),
                Venda.id.asc(),
            )
            .limit(1000)
            .all()
        )

        _pedidos_vc = {}
        for _vv in _vendas_vc:
            _dvc = _vv.data_vencimento
            if not _dvc:
                continue
            _dv = _dvc.date() if hasattr(_dvc, 'date') else _dvc
            _iso_vc = _dv.isoformat()
            _cnpj_vc = (_vv.cliente.cnpj if _vv.cliente else '') or ''
            _is_cf_vc = _cnpj_vc in ('0', '00000000000000', '')
            _nf_vc = str(_vv.nf).strip() if _vv.nf else ''
            if _is_cf_vc:
                _av_vc = str(getattr(_vv, 'cliente_avulso', '') or '').strip().upper()
                _pk_vc = (_iso_vc, _vv.cliente_id, _av_vc)
            else:
                _pk_vc = (_iso_vc, _vv.cliente_id, _nf_vc)

            if _pk_vc not in _pedidos_vc:
                _nm_vc = str(
                    (_vv.cliente.nome_cliente if _vv.cliente else None)
                    or getattr(_vv, 'cliente_avulso', None)
                    or 'Cliente'
                ).strip()
                _pedidos_vc[_pk_vc] = {
                    'iso': _iso_vc,
                    'titulo': _nm_vc,
                    'nf': _nf_vc,
                    'valor': Decimal('0.00'),
                    'status': str(_vv.situacao or 'PENDENTE').upper(),
                    'venda_id': _vv.id,
                    'caminho_boleto': (getattr(_vv, 'caminho_boleto', None) or '').strip() or None,
                }

            try:
                _pedidos_vc[_pk_vc]['valor'] += Decimal(str(_vv.calcular_total() or 0))
                if str(_vv.situacao or '').upper() == 'PARCIAL':
                    _pedidos_vc[_pk_vc]['status'] = 'PARCIAL'
            except Exception:
                pass

            # Prefere NF e boleto da primeira venda do grupo que tiver esses dados.
            if _nf_vc and not _pedidos_vc[_pk_vc].get('nf'):
                _pedidos_vc[_pk_vc]['nf'] = _nf_vc
            _caminho_b = (getattr(_vv, 'caminho_boleto', None) or '').strip()
            if _caminho_b and not _pedidos_vc[_pk_vc].get('caminho_boleto'):
                _pedidos_vc[_pk_vc]['caminho_boleto'] = _caminho_b
                _pedidos_vc[_pk_vc]['venda_id'] = _vv.id

        for _pvc in _pedidos_vc.values():
            _arquivo_boleto = None
            if _pvc.get('caminho_boleto') and _pvc.get('venda_id'):
                try:
                    _arquivo_boleto = url_for(
                        'documentos.ver_boleto_venda',
                        id=_pvc['venda_id'],
                    )
                except Exception:
                    _arquivo_boleto = None
            vencimentos_por_data.setdefault(_pvc['iso'], []).append({
                'titulo': _pvc['titulo'],
                'valor': _fmt_moeda_cal(_pvc['valor']),
                'status': _pvc['status'],
                'nf': _pvc.get('nf') or '',
                'arquivo_boleto': _arquivo_boleto,
            })

        vencimentos_por_data = dict(sorted(vencimentos_por_data.items()))
    except Exception:
        db.session.rollback()
        vencimentos_por_data = {}

    # Itens de orçamento pessoal (vencimento recorrente mensal no ano ativo).
    orcamentos_por_data = {}
    orcamento_agrupado = {}
    try:
        from services.calendario_ics import agrupar_orcamentos_por_data
        from services.orcamento_utils import (
            agrupar_orcamento_por_dia_vencimento,
            ids_pagos_no_mes,
            mes_ano_atual,
        )

        _eid_orc = empresa_id_atual()
        if _eid_orc:
            _ano_orc = session.get('ano_ativo', datetime.now().year)
            _ini_orc = date(int(_ano_orc), 1, 1)
            _fim_orc = date(int(_ano_orc), 12, 31)
            orcamentos_por_data = agrupar_orcamentos_por_data(_eid_orc, _ini_orc, _fim_orc)
            _itens_orc = (
                query_tenant(ItemOrcamento)
                .filter(ItemOrcamento.data_vencimento.isnot(None))
                .order_by(ItemOrcamento.data_vencimento.asc(), ItemOrcamento.descricao.asc())
                .all()
            )
            _mes_comp = mes_ano_atual()
            _pagos = ids_pagos_no_mes([i.id for i in _itens_orc], _mes_comp)
            orcamento_agrupado = dict(agrupar_orcamento_por_dia_vencimento(
                _itens_orc, _pagos, mes_ano=_mes_comp,
            ))
    except Exception:
        db.session.rollback()
        orcamentos_por_data = {}
        orcamento_agrupado = {}

    # Lembretes manuais do operador para o calendário (qualquer data do ano ativo).
    lembretes_por_data = {}
    try:
        _ano_lem = session.get('ano_ativo', datetime.now().year)
        _ini_lem, _fim_lem = filtro_ano_data_venda(_ano_lem, Lembrete.data)
        # Pais (parent_id nulo): horário HH:MM crescente, vazios por último, depois ordem.
        # Filhos não entram nessa chave de horário para a hierarquia seguir ``ordem``.
        _horario_efetivo = case(
            (or_(Lembrete.horario.is_(None), Lembrete.horario == ''), None),
            else_=Lembrete.horario,
        )
        _horario_pai = case(
            (Lembrete.parent_id.is_(None), _horario_efetivo),
            else_=None,
        )
        _lembs = (
            query_tenant(Lembrete)
            .filter(_ini_lem, _fim_lem)
            .order_by(
                Lembrete.data.asc(),
                case((Lembrete.parent_id.is_(None), 0), else_=1).asc(),
                nulls_last(_horario_pai.asc()),
                Lembrete.ordem.asc(),
                Lembrete.criado_em.asc(),
                Lembrete.id.asc(),
            )
            .all()
        )
        _por_dia = {}
        for _l in _lembs:
            _por_dia.setdefault(_l.data.isoformat(), []).append(_l)
        for _iso_l, _grupo in _por_dia.items():
            lembretes_por_data[_iso_l] = _arvore_lembretes(_grupo)
    except Exception:
        db.session.rollback()
        lembretes_por_data = {}

    # Alertas dinâmicos do Radar de Recompra (É Hoje! / Atrasado) — sem persistir no banco.
    try:
        from routes.dashboard import get_radar_recompra, radar_alertas_para_agenda
        _hoje_radar = get_hoje_brasil()
        _radar_por_data = radar_alertas_para_agenda(
            alertas=get_radar_recompra(),
            hoje=_hoje_radar,
        )
        for _iso_r, _itens_r in (_radar_por_data or {}).items():
            lembretes_por_data.setdefault(_iso_r, [])
            # Radar primeiro (prioridade visual), depois lembretes manuais
            lembretes_por_data[_iso_r] = list(_itens_r) + list(lembretes_por_data[_iso_r])
    except Exception:
        current_app.logger.exception('Falha ao injetar radar de recompra na agenda')
        db.session.rollback()

    fornecedores = (
        Fornecedor.query.filter_by(empresa_id=empresa_id_atual())
        .options(selectinload(Fornecedor.tipos_produtos))
        .order_by(Fornecedor.nome.asc())
        .all()
    )
    fornecedores_operacao = _mapa_operacao_fornecedores(fornecedores)
    tipos_produto = (
        query_tenant(TipoProduto)
        .order_by(TipoProduto.nome.asc())
        .all()
    )

    blocos_vencidos = None
    soma_vencidos_geral = 0.0
    if filtro_vencidos:
        blocos_vencidos, soma_vencidos_geral = montar_blocos_vencidos(pedidos_paginados)
        for _bloco_mes in blocos_vencidos or []:
            _bloco_mes['totais_por_mes'] = totais_por_mes_pedidos(_bloco_mes.get('pedidos') or [])

    return render_template(
        'vendas/listar.html',
        pedidos=pedidos_paginados,
        totais_por_mes=totais_por_mes,
        blocos_vencidos=blocos_vencidos,
        soma_vencidos_geral=soma_vencidos_geral,
        pagination=pagination,
        produto_filtro=produto_filtro,
        cliente_filtro=cliente_filtro,
        cliente_filtro_id=cliente_filtro.id if cliente_filtro else None,
        cliente_filtro_nome=cliente_filtro.nome_cliente if cliente_filtro else '',
        clientes=clientes,
        produtos=produtos,
        todos_clientes=todos_clientes,
        todos_produtos=todos_produtos,
        ordem_data=ordem_data,
        ordenar_por=ordenar_por,
        sort=sort,
        forma_pagto=forma_pagto,
        filtro=tipo_filtro.lower(),
        tipo_filtro=tipo_filtro,
        tipos_produto=tipos_produto,
        filtro_vencidos=filtro_vencidos,
        nfs_multiplas=nfs_multiplas,
        graficos_data=graficos_data,
        dados_pendentes_pagamento=dados_pendentes_pagamento,
        total_geral_a_receber=total_geral_a_receber,
        documentos_recem_chegados=documentos_recem_chegados,
        documentos_pendentes=documentos_pendentes,
        total_documentos=total_documentos,
        documentos_vinculados=documentos_vinculados,
        documentos_sem_vinculo=documentos_sem_vinculo,
        total_boletos=total_boletos,
        total_notas=total_notas,
        boletos_vinculados=boletos_vinculados,
        notas_vinculadas=notas_vinculadas,
        processados=processados_doc,
        vinculos_novos=vinculos_novos,
        erros=len(erros_doc),
        datas_entrega_pendente=datas_entrega_pendente,
        detalhes_entrega_pendente=detalhes_entrega_pendente,
        vencimentos_por_data=vencimentos_por_data,
        orcamentos_por_data=orcamentos_por_data,
        orcamento_agrupado=orcamento_agrupado,
        lembretes_por_data=lembretes_por_data,
        webcal_url=_webcal_url_calendario(),
        frase_do_dia=frase_do_dia(),
        todas_frases=[{"texto": t, "autor": a} for t, a in FRASES],
        fornecedores=fornecedores,
        fornecedores_operacao=fornecedores_operacao,
        is_tipo_pedido=bool(_nomes_fornecedores_pedido_do_tipo(tipo_filtro)),
    )


@vendas_bp.route('/vendas/exportar_relatorio', methods=['POST'])
def exportar_relatorio_vendas():
    ano_ativo = session.get('ano_ativo', datetime.now().year)
    filtro_empresa = (request.form.get('filtro_empresa') or 'TODAS').strip().upper()
    filtro_situacao = (request.form.get('filtro_situacao') or 'TODAS').strip().upper()
    filtro_forma_pagamento = (request.form.get('filtro_forma_pagamento') or 'TODAS').strip().upper()
    filtro_mes_raw = (request.form.get('filtro_mes') or '').strip()
    filtro_mes = None
    if filtro_mes_raw:
        try:
            mes_int = int(filtro_mes_raw)
            if 1 <= mes_int <= 12:
                filtro_mes = mes_int
        except (TypeError, ValueError):
            filtro_mes = None
    colunas_solicitadas = request.form.getlist('colunas')

    colunas_disponiveis = {
        'data': 'Data',
        'cliente': 'Cliente',
        'nf': 'NF',
        'preco_unit': 'Preco Unit.',
        'qtd': 'Qtd',
        'valor_total': 'Valor Total',
        'lucro': 'Lucro',
        'vencimento': 'Vencimento',
        'empresa': 'Empresa',
        'situacao': 'Situacao',
        'forma_pagto': 'Forma Pagto',
    }
    ordem_padrao_colunas = [
        'data', 'cliente', 'nf', 'preco_unit', 'qtd', 'valor_total',
        'lucro', 'vencimento', 'empresa', 'situacao', 'forma_pagto',
    ]

    colunas = [c for c in ordem_padrao_colunas if c in colunas_solicitadas and c in colunas_disponiveis]
    if not colunas:
        colunas = ordem_padrao_colunas

    # "A_RECEBER" (e alias legado "PENDENTE") = mesma regra do KPI
    # "Financeiro - Pendente" do Dashboard: PENDENTE + PARCIAL, saldo
    # nas parciais, sem PERDA e sem Bacalhau.
    filtro_a_receber = filtro_situacao in ('A_RECEBER', 'PENDENTE')

    _ini_export, _fim_export = filtro_ano_data_venda(ano_ativo, Venda.data_venda)
    query = query_tenant(Venda).options(
        joinedload(Venda.cliente),
        joinedload(Venda.produto),
    ).filter(_ini_export, _fim_export)

    if filtro_empresa != 'TODAS':
        query = query.filter(func.upper(func.coalesce(Venda.empresa_faturadora, 'NENHUM')) == filtro_empresa)
    if filtro_a_receber:
        query = query.filter(*filtros_linha_pendente_cobravel(Venda))
        query = query.join(Produto, Venda.produto_id == Produto.id).filter(
            ~Produto.tipo.ilike('%BACALHAU%'),
            ~Produto.nome_produto.ilike('%BACALHAU%'),
        )
    elif filtro_situacao != 'TODAS':
        query = query.filter(func.upper(func.coalesce(Venda.situacao, '')) == filtro_situacao)
    if filtro_forma_pagamento != 'TODAS':
        query = query.filter(func.upper(func.coalesce(Venda.forma_pagamento, '')) == filtro_forma_pagamento)
    if filtro_mes is not None:
        # Range do mês dentro do ano ativo (preserva índice em data_venda).
        _mes_ini = date(int(ano_ativo), int(filtro_mes), 1)
        if int(filtro_mes) == 12:
            _mes_fim = date(int(ano_ativo) + 1, 1, 1)
        else:
            _mes_fim = date(int(ano_ativo), int(filtro_mes) + 1, 1)
        query = query.filter(Venda.data_venda >= _mes_ini, Venda.data_venda < _mes_fim)

    vendas = query.order_by(Venda.data_venda.desc(), Venda.id.desc()).all()
    if not _e_admin_tenant():
        vendas = [v for v in vendas if _usuario_pode_gerenciar_venda(v)]
    if filtro_a_receber:
        _nomes_pedido_export = nomes_fornecedores_pedido()
        vendas = [
            v for v in vendas
            if not faturadora_eh_pedido(v.empresa_faturadora, _nomes_pedido_export)
        ]

    if filtro_a_receber:
        colunas_disponiveis['valor_total'] = 'Valor a Receber'

    def _fmt_num(valor):
        try:
            numero = Decimal(str(valor or 0))
        except Exception:
            numero = Decimal('0.00')
        return f"{numero:.2f}".replace('.', ',')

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

    soma_qtd = 0
    soma_valor_total = Decimal('0.0')
    soma_lucro = Decimal('0.0')

    for venda in vendas:
        qtd_venda = int(getattr(venda, 'quantidade_venda', 0) or 0)
        try:
            valor_face = Decimal(str(venda.calcular_total() or Decimal('0.00')))
        except Exception:
            valor_face = Decimal('0.00')
        sit_venda = (venda.situacao or '').strip().upper()
        # Alinhado ao Dashboard: PARCIAL exporta/soma só o saldo devedor.
        if filtro_a_receber and sit_venda == 'PARCIAL':
            try:
                valor_pago = Decimal(str(getattr(venda, 'valor_pago', None) or Decimal('0.00')))
            except Exception:
                valor_pago = Decimal('0.00')
            valor_total_venda = valor_face - valor_pago
            if valor_total_venda < 0:
                valor_total_venda = Decimal('0.00')
        else:
            valor_total_venda = valor_face
        try:
            lucro_venda = Decimal(str(venda.calcular_lucro() or Decimal('0.00')))
        except Exception:
            lucro_venda = Decimal('0.00')

        soma_qtd += qtd_venda
        soma_valor_total += valor_total_venda
        soma_lucro += lucro_venda

        cliente_nome = venda.cliente.nome_cliente if venda.cliente else (getattr(venda, 'cliente_avulso', None) or '-')
        linha = {
            'data': _fmt_data(venda.data_venda),
            'cliente': _csv_safe(cliente_nome),
            'nf': _csv_safe(venda.nf or '-'),
            'preco_unit': _fmt_num(getattr(venda, 'preco_venda', 0)),
            'qtd': str(qtd_venda),
            'valor_total': _fmt_num(valor_total_venda),
            'lucro': _fmt_num(lucro_venda),
            'vencimento': _fmt_data(getattr(venda, 'data_vencimento', None)),
            'empresa': _csv_safe(venda.empresa_faturadora or 'NENHUM'),
            'situacao': _csv_safe(venda.situacao or ''),
            'forma_pagto': _csv_safe(venda.forma_pagamento or ''),
        }
        writer.writerow([linha[c] for c in colunas])

    def _fmt_total_br(valor):
        try:
            numero = Decimal(str(valor or 0))
        except Exception:
            numero = Decimal('0.00')
        return f"{numero:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')

    linha_total = [''] * len(colunas)
    if linha_total:
        linha_total[0] = 'TOTAL GERAL'
    if 'qtd' in colunas:
        linha_total[colunas.index('qtd')] = str(soma_qtd)
    if 'valor_total' in colunas:
        linha_total[colunas.index('valor_total')] = _fmt_total_br(soma_valor_total)
    if 'lucro' in colunas:
        linha_total[colunas.index('lucro')] = _fmt_total_br(soma_lucro)
    writer.writerow(linha_total)

    csv_content = output.getvalue()
    output.close()

    data_hoje = datetime.now().strftime('%d-%m-%Y')
    partes_nome = ['relatorio_vendas', data_hoje]

    def _normalizar_nome_arquivo(parte):
        txt = str(parte or '').strip().upper().replace(' ', '_')
        txt = re.sub(r'[^A-Z0-9_\-]', '', txt)
        return txt

    if filtro_empresa and filtro_empresa != 'TODAS':
        partes_nome.append(_normalizar_nome_arquivo(filtro_empresa))
    if filtro_situacao and filtro_situacao != 'TODAS':
        partes_nome.append(_normalizar_nome_arquivo(filtro_situacao))
    if filtro_forma_pagamento and filtro_forma_pagamento != 'TODAS':
        partes_nome.append(_normalizar_nome_arquivo(filtro_forma_pagamento))
    if filtro_mes is not None:
        partes_nome.append(f"MES_{filtro_mes:02d}")

    nome_arquivo = f"{'_'.join([p for p in partes_nome if p])}.csv"

    return Response(
        csv_content,
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename={nome_arquivo}'},
    )


def _formatar_data_com_dia_semana(data_venda):
    """Retorna ``DD/MM/YYYY (sábado)`` — utilitário compartilhado de ``app``."""
    from app import formatar_data_com_dia_semana
    return formatar_data_com_dia_semana(data_venda)


_TAMANHOS_RESUMO_IGNORADOS = frozenset({'', 'N/A', 'NA', 'S/N', 'NENHUMA'})


def _tamanho_resumo_caixa(tamanho):
    """Tamanho útil no resumo de caixas. Valores vazios ou genéricos viram string vazia."""
    valor = (tamanho or '').strip().upper()
    if valor in _TAMANHOS_RESUMO_IGNORADOS:
        return ''
    return valor


def _item_resumo_caixa(venda):
    """Item estruturado (tipo, tamanho, quantidade) para o romaneio do WhatsApp."""
    produto = getattr(venda, 'produto', None)
    tipo = ''
    tamanho = ''
    if produto is not None:
        tipo = (getattr(produto, 'tipo', None) or '').strip().upper()
        tamanho = _tamanho_resumo_caixa(getattr(produto, 'tamanho', None))
    item = {
        'tipo': tipo or 'OUTROS',
        'quantidade': int(getattr(venda, 'quantidade_venda', 0) or 0),
    }
    if tamanho:
        item['tamanho'] = tamanho
    return item


def _agrupar_pedidos_logistica(vendas, ordem_log=None):
    """Agrupa vendas em pedidos (cliente/NF/data) e aplica ordem customizada da sessão."""
    pedidos_dict = {}
    pedidos_ordenados_keys = []

    for v in vendas:
        cliente = v.cliente
        if not cliente:
            continue

        cnpj_cliente = (cliente.cnpj or '').strip()
        is_consumidor_final = cnpj_cliente in ('0', '00000000000000', '')
        data_venda_normalizada = v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda
        if is_consumidor_final:
            pedido_key = (v.cliente_id, data_venda_normalizada)
        else:
            nf_normalizada = str(v.nf).strip() if v.nf else ''
            pedido_key = (v.cliente_id, nf_normalizada, data_venda_normalizada)

        if pedido_key not in pedidos_dict:
            pedidos_dict[pedido_key] = {
                'pedido_key': str(pedido_key),
                'ids': [],
                'venda_id': v.id,
                'data': _formatar_data_com_dia_semana(v.data_venda),
                'cliente_nome': cliente.nome_cliente or 'Sem Nome',
                'endereco': (cliente.endereco_para_mapa or cliente.endereco or ''),
                'produtos': [],
                'itens_resumo': [],
                'quantidade': 0,
                'total': 0.0,
                'status_entrega': v.status_entrega or 'PENDENTE',
            }
            pedidos_ordenados_keys.append(pedido_key)

        produto_nome = v.produto.nome_produto if v.produto else 'Item'
        pedidos_dict[pedido_key]['ids'].append(v.id)
        pedidos_dict[pedido_key]['produtos'].append(f"{v.quantidade_venda}x {produto_nome}")
        pedidos_dict[pedido_key]['itens_resumo'].append(_item_resumo_caixa(v))
        pedidos_dict[pedido_key]['quantidade'] += int(getattr(v, 'quantidade_venda', 0) or 0)
        pedidos_dict[pedido_key]['total'] += float(v.calcular_total())

    pedidos_agrupados = [pedidos_dict[k] for k in pedidos_ordenados_keys]

    _ordem_log = ordem_log if ordem_log is not None else (session.get('logistica_ordem') or [])
    if _ordem_log and pedidos_agrupados:
        _idx = {','.join(str(i) for i in e['ids']): n for n, e in enumerate(pedidos_agrupados)}

        def _sort_key(e):
            key = ','.join(str(i) for i in e['ids'])
            try:
                return (_ordem_log.index(key), _idx.get(key, 0))
            except ValueError:
                return (len(_ordem_log) + _idx.get(key, 0), _idx.get(key, 0))

        pedidos_agrupados = sorted(pedidos_agrupados, key=_sort_key)

    return pedidos_agrupados


def _data_venda_logistica(venda):
    """Normaliza ``Venda.data_venda`` para ``date`` (coluna Date ou datetime legado)."""
    dv = getattr(venda, 'data_venda', None)
    if dv is None:
        return None
    if isinstance(dv, datetime):
        return dv.date()
    if isinstance(dv, date):
        return dv
    return None


def _venda_entregue_nos_ultimos_dias(venda, hoje, dias=7):
    """Entregas concluídas nos últimos ``dias`` corridos até ``hoje`` (inclusivo), fuso Brasil."""
    if dias < 1:
        return False
    data_pedido = _data_venda_logistica(venda)
    if data_pedido is None:
        return False
    inicio = hoje - timedelta(days=dias - 1)
    return inicio <= data_pedido <= hoje


def _carregar_resumo_logistica(per_page=20, dias_entregues_recentes=7):
    """Agrega pedidos pendentes/entregues para a gaveta lateral e API JSON."""
    vendas = query_tenant(Venda).filter(
        Venda.status_entrega.in_(('PENDENTE', 'ENTREGUE'))
    ).options(
        joinedload(Venda.cliente),
        joinedload(Venda.produto),
    ).order_by(Venda.data_venda.desc()).all()

    vendas_pendentes = [
        v for v in vendas if (v.status_entrega or 'PENDENTE') == 'PENDENTE'
    ]
    vendas_entregues = [
        v for v in vendas if (v.status_entrega or '') == 'ENTREGUE'
    ]

    hoje = get_hoje_brasil()
    vendas_entregues_recentes = [
        v for v in vendas_entregues
        if _venda_entregue_nos_ultimos_dias(v, hoje, dias=dias_entregues_recentes)
    ]

    _ordem_log = session.get('logistica_ordem') or []
    pedidos_pendentes = _agrupar_pedidos_logistica(vendas_pendentes, _ordem_log)
    pedidos_entregues_todos = _agrupar_pedidos_logistica(vendas_entregues, _ordem_log)
    pedidos_entregues_recentes = _agrupar_pedidos_logistica(
        vendas_entregues_recentes, _ordem_log
    )

    total_caixas_pendentes = sum(
        int(getattr(v, 'quantidade_venda', 0) or 0) for v in vendas_pendentes
    )

    for lista in (pedidos_pendentes, pedidos_entregues_recentes):
        for pedido in lista:
            pedido['total'] = float(pedido.get('total') or 0)

    return {
        'total_caixas_pendentes': total_caixas_pendentes,
        'total_pedidos_pendentes': len(pedidos_pendentes),
        'total_pedidos_entregues': len(pedidos_entregues_todos),
        'entregas_pendentes': pedidos_pendentes[:per_page],
        'entregas_entregues': pedidos_entregues_recentes[:per_page],
        'has_more_pendentes': len(pedidos_pendentes) > per_page,
        'has_more_entregues': len(pedidos_entregues_recentes) > per_page,
        'entregues_recentes_dias': dias_entregues_recentes,
    }


@vendas_bp.route('/api/logistica/dados')
def api_logistica_dados():
    """JSON com resumo de entregas para a gaveta lateral (sem redirecionar rota)."""
    per_page = request.args.get('limit', 20, type=int)
    per_page = max(1, min(per_page, 50))
    dados = _carregar_resumo_logistica(per_page=per_page)
    return jsonify({
        'success': True,
        **dados,
        'pagina_completa_url': url_for('vendas.logistica'),
    })


@vendas_bp.route('/logistica')
def logistica():
    """Roteirizador de Entregas: lista pedidos pendentes e concluídos na mesma página."""
    filtro_status = request.args.get('status', 'PENDENTE')
    if filtro_status not in ('PENDENTE', 'ENTREGUE'):
        filtro_status = 'PENDENTE'

    page = request.args.get('page', 1, type=int)
    per_page = 20
    is_ajax = (
        request.args.get('ajax') == '1'
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )

    vendas = query_tenant(Venda).filter(
        Venda.status_entrega.in_(('PENDENTE', 'ENTREGUE'))
    ).options(
        joinedload(Venda.cliente),
        joinedload(Venda.produto),
    ).order_by(Venda.data_venda.desc()).all()

    vendas_pendentes = [
        v for v in vendas if (v.status_entrega or 'PENDENTE') == 'PENDENTE'
    ]
    vendas_entregues = [
        v for v in vendas if (v.status_entrega or '') == 'ENTREGUE'
    ]

    _ordem_log = session.get('logistica_ordem') or []
    pedidos_pendentes = _agrupar_pedidos_logistica(vendas_pendentes, _ordem_log)
    pedidos_entregues = _agrupar_pedidos_logistica(vendas_entregues, _ordem_log)

    pedidos_agrupados = (
        pedidos_pendentes if filtro_status == 'PENDENTE' else pedidos_entregues
    )
    total_pedidos = len(pedidos_agrupados)
    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    entregas = pedidos_agrupados[start_idx:end_idx]
    has_next = end_idx < total_pedidos

    total_caixas_pendentes = sum(
        int(getattr(v, 'quantidade_venda', 0) or 0) for v in vendas_pendentes
    )

    if is_ajax:
        return jsonify({
            'success': True,
            'entregas': entregas,
            'has_next': has_next,
            'page': page,
            'status': filtro_status,
            'total_caixas_pendentes': total_caixas_pendentes,
        })

    entregas_pendentes = pedidos_pendentes[:per_page]
    entregas_concluidas = pedidos_entregues[:per_page]
    has_next_pendentes = len(pedidos_pendentes) > per_page
    has_next_entregues = len(pedidos_entregues) > per_page

    # Resumo das últimas 3 semanas + semana atual (segunda a domingo).
    hoje = get_hoje_brasil()
    segunda_atual = hoje - timedelta(days=hoje.weekday())
    inicio_periodo = segunda_atual - timedelta(weeks=3)
    domingo_atual = hoje + timedelta(days=6 - hoje.weekday())

    vendas_semana = (
        query_tenant(Venda)
        .filter(
            Venda.status_entrega == 'ENTREGUE',
            Venda.data_venda >= inicio_periodo,
            Venda.data_venda <= domingo_atual,
        )
        .options(
            joinedload(Venda.cliente),
            joinedload(Venda.produto),
        )
        .order_by(Venda.data_venda.asc())
        .all()
    )

    semana_dict = {}
    semana_keys = []
    for v in vendas_semana:
        cliente = v.cliente
        if not cliente:
            continue

        cnpj_cliente = (cliente.cnpj or '').strip()
        is_consumidor_final = cnpj_cliente in ('0', '00000000000000', '')
        data_venda_normalizada = v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda
        if is_consumidor_final:
            pedido_key = (v.cliente_id, data_venda_normalizada)
        else:
            nf_normalizada = str(v.nf).strip() if v.nf else ''
            pedido_key = (v.cliente_id, nf_normalizada, data_venda_normalizada)

        if pedido_key not in semana_dict:
            semana_dict[pedido_key] = {
                'data': _formatar_data_com_dia_semana(v.data_venda),
                'data_ordenacao': data_venda_normalizada,
                'cliente_nome': cliente.nome_cliente or 'Sem Nome',
                'produtos': [],
                'qtd_itens': 0,
                'total': 0.0,
            }
            semana_keys.append(pedido_key)

        produto_nome = v.produto.nome_produto if v.produto else 'Item'
        semana_dict[pedido_key]['produtos'].append(f"{v.quantidade_venda}x {produto_nome}")
        semana_dict[pedido_key]['qtd_itens'] += int(getattr(v, 'quantidade_venda', 0) or 0)
        semana_dict[pedido_key]['total'] += float(v.calcular_total())

    entregues_semana = [semana_dict[k] for k in semana_keys]
    total_semana = sum(p['total'] for p in entregues_semana)

    # Agrupa entregas por semana (segunda a domingo); exibição da mais recente para a mais antiga.
    from collections import OrderedDict
    semanas_map = OrderedDict()
    for item in entregues_semana:
        data_ref = item['data_ordenacao']
        segunda = data_ref - timedelta(days=data_ref.weekday())
        domingo = segunda + timedelta(days=6)
        periodo = f"{segunda.strftime('%d/%m/%Y')} a {domingo.strftime('%d/%m/%Y')}"
        if periodo not in semanas_map:
            semanas_map[periodo] = {
                'periodo': periodo,
                'entregas': [],
                'total_semana': 0.0,
                '_segunda': segunda,
            }
        semanas_map[periodo]['entregas'].append(item)
        semanas_map[periodo]['total_semana'] += float(item['total'] or 0)

    semanas_agrupadas = sorted(
        semanas_map.values(),
        key=lambda bloco: bloco['_segunda'],
        reverse=True,
    )
    for bloco in semanas_agrupadas:
        bloco.pop('_segunda', None)

    return render_template(
        'logistica.html',
        entregas=entregas_pendentes,
        lista_entregas_pendentes=entregas_pendentes,
        entregas_concluidas=entregas_concluidas,
        filtro_status=filtro_status,
        has_next_logistica=has_next_pendentes,
        has_next_pendentes=has_next_pendentes,
        has_next_entregues=has_next_entregues,
        total_caixas_pendentes=total_caixas_pendentes,
        entregues_semana=entregues_semana,
        semanas_agrupadas=semanas_agrupadas,
        total_semana=total_semana,
        inicio_semana=inicio_periodo,
        fim_semana=domingo_atual,
    )


@vendas_bp.route('/logistica/toggle/<int:venda_id>', methods=['POST'])
def toggle_entrega(venda_id):
    """Alterna o status de entrega entre PENDENTE e ENTREGUE."""
    ids_raw = (request.form.get('ids') or '').strip()
    ids = []
    if ids_raw:
        for p in ids_raw.split(','):
            p = p.strip()
            if not p:
                continue
            try:
                ids.append(int(p))
            except ValueError:
                continue
    if not ids:
        ids = [venda_id]

    venda_ref = query_tenant(Venda).filter_by(id=ids[0]).first_or_404()
    if not _e_admin_tenant() and not _usuario_pode_gerenciar_venda(venda_ref):
        flash('Você não tem permissão para alterar o status desta venda.', 'error')
        return redirect(url_for('vendas.logistica'))
    try:
        novo_status = 'ENTREGUE' if (venda_ref.status_entrega or 'PENDENTE') == 'PENDENTE' else 'PENDENTE'
        query_tenant(Venda).filter(Venda.id.in_(ids)).update({'status_entrega': novo_status}, synchronize_session=False)
        db.session.commit()
        flash('Status de entrega atualizado com sucesso!', 'success')
    except Exception:
        db.session.rollback()
        flash('Erro ao atualizar status de entrega. Tente novamente.', 'error')
    return redirect(url_for('vendas.logistica'))


@vendas_bp.route('/vendas/<int:id>/marcar_entregue', methods=['POST'])
def marcar_entregue_rapido(id):
    """Toggle rápido: alterna status_entrega do pedido entre PENDENTE e ENTREGUE."""
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _e_admin_tenant() and not _usuario_pode_gerenciar_venda(venda):
        return jsonify({'ok': False, 'erro': 'Sem permissão para alterar esta venda.'}), 403

    try:
        atual = str(getattr(venda, 'status_entrega', None) or 'PENDENTE').strip().upper()
        novo_status = 'PENDENTE' if atual == 'ENTREGUE' else 'ENTREGUE'
        vendas_pedido = _vendas_do_pedido(venda) or [venda]
        ids = [v.id for v in vendas_pedido]
        query_tenant(Venda).filter(Venda.id.in_(ids)).update(
            {'status_entrega': novo_status},
            synchronize_session=False,
        )
        db.session.commit()
        entregue = (novo_status == 'ENTREGUE')
        return jsonify({
            'ok': True,
            'success': True,
            'entregue': entregue,
            'status': novo_status,
            'ids': ids,
        })
    except Exception:
        db.session.rollback()
        return jsonify({'ok': False, 'erro': 'Erro ao atualizar status de entrega.'}), 500


@vendas_bp.route('/logistica/bulk_update', methods=['POST'])
def logistica_bulk_update():
    """Atualiza status de entrega de vários pedidos de uma vez (ação em massa)."""
    dados = request.get_json() or {}
    ids_raw = dados.get('ids', [])
    novo_status = dados.get('status')

    if not ids_raw or not novo_status:
        return jsonify({'success': False, 'message': 'Dados inválidos.'}), 400

    try:
        ids = [int(x) for x in ids_raw]
    except (ValueError, TypeError):
        return jsonify({'success': False, 'message': 'IDs inválidos.'}), 400
    if novo_status not in ('PENDENTE', 'ENTREGUE'):
        return jsonify({'success': False, 'message': 'Status inválido.'}), 400

    try:
        vendas_solicitadas = query_tenant(Venda).filter(Venda.id.in_(ids)).all()

        if _e_admin_tenant():
            ids_permitidos = [v.id for v in vendas_solicitadas]
        else:
            ids_permitidos = [
                v.id for v in vendas_solicitadas
                if _usuario_pode_gerenciar_venda(v)
            ]

        if not ids_permitidos:
            return jsonify({'success': False, 'message': 'Sem permissão para alterar estas vendas.'}), 403

        atualizados = query_tenant(Venda).filter(Venda.id.in_(ids_permitidos)).update(
            {'status_entrega': novo_status}, synchronize_session=False
        )
        db.session.commit()
        flash(f'{atualizados} pedido(s) atualizado(s) com sucesso!', 'success')
        return jsonify({'success': True, 'atualizados': atualizados})
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Falha ao atualizar status dos pedidos.',
            extras={'success': False},
            chave_mensagem='message',
            contexto='atualizar_status_lote',
        )


@vendas_bp.route('/vendas/novo', methods=['GET', 'POST'])
def nova_venda():
    # B1 (auditoria): Carregar listas de clientes ativos e produtos com estoque
    # APENAS UMA VEZ por request. Antes, cada validação que falhava recarregava
    # ambas as listas, causando até 8 round-trips ao banco em fluxos de erro.
    _cache_form = {}

    def _carregar_listas_form():
        if 'clientes' not in _cache_form:
            _cache_form['clientes'] = (
                query_tenant(Cliente)
                .filter(Cliente.ativo.is_(True))
                .order_by(Cliente.nome_cliente)
                .limit(1000)
                .all()
            )
            _cache_form['produtos'] = (
                query_tenant(Produto)
                .filter(Produto.estoque_atual > 0)
                .order_by(Produto.nome_produto)
                .limit(500)
                .all()
            )
        return _cache_form['clientes'], _cache_form['produtos']

    def _render_form():
        clientes, produtos = _carregar_listas_form()
        fornecedores = Fornecedor.query.filter_by(
            empresa_id=empresa_id_atual()
        ).order_by(Fornecedor.nome.asc()).all()
        return render_template(
            'vendas/formulario.html',
            venda=None,
            clientes=clientes,
            produtos=produtos,
            fornecedores=fornecedores,
        )

    if request.method == 'POST':
        produto_raw = (request.form.get('produto_id') or '').strip()
        try:
            quantidade_venda = int(request.form.get('quantidade_venda', 0))
        except (ValueError, TypeError):
            msg = 'Produto e quantidade são obrigatórios.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            return _render_form()

        if quantidade_venda <= 0:
            msg = 'A quantidade deve ser maior que zero (mesmo para perdas).'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return _render_form()

        cliente_id_raw = request.form.get('cliente_id')
        data_venda_raw = request.form.get('data_venda')
        empresa_faturadora_raw = request.form.get('empresa_faturadora', '')
        empresa_faturadora, err_empresa = _validar_empresa_faturadora(empresa_faturadora_raw)
        if err_empresa:
            if _is_ajax():
                return jsonify(ok=False, success=False, mensagem=err_empresa, error=err_empresa), 400
            flash(err_empresa, 'error')
            return _render_form()
        payload_pedido = {
            'produto_id': produto_raw,
            'modo_pedido': request.form.get('modo_pedido'),
            'nome_produto_pedido': request.form.get('nome_produto_pedido'),
            'tipo_nome': request.form.get('tipo_nome'),
            'variante_pedido': request.form.get('variante_pedido'),
            'eixo_pedido': request.form.get('eixo_pedido'),
        }
        eh_pedido = _item_marcado_como_pedido(payload_pedido) or _fornecedor_modo_pedido(empresa_faturadora)
        if eh_pedido:
            try:
                if produto_raw.isdigit() and not _item_marcado_como_pedido(payload_pedido):
                    produto = query_tenant(Produto).filter_by(id=int(produto_raw)).first()
                    if not produto:
                        raise ValueError('Produto não encontrado.')
                else:
                    produto = _resolver_produto_pedido(payload_pedido, empresa_faturadora)
            except ValueError as e_ped:
                msg = str(e_ped)
                if _is_ajax():
                    return jsonify(ok=False, mensagem=msg), 400
                flash(msg, 'error')
                return _render_form()
        else:
            try:
                produto_id = int(produto_raw or 0)
            except (ValueError, TypeError):
                produto_id = 0
            produto = query_tenant(Produto).filter_by(id=produto_id).first() if produto_id else None
            if not produto:
                msg = 'Produto não encontrado.'
                if _is_ajax():
                    return jsonify(ok=False, mensagem=msg), 404
                flash(msg, 'error')
                return redirect(url_for('vendas.listar_vendas'))
        situacao = request.form.get('situacao', 'PENDENTE')
        try:
            cliente_id = int(cliente_id_raw) if cliente_id_raw else None
        except (ValueError, TypeError):
            cliente_id = None
        cliente_avulso_raw = (request.form.get('cliente_avulso') or '').strip()
        if not cliente_id:
            msg = 'Cliente é obrigatório.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            return _render_form()
        cliente_obj = query_tenant(Cliente).filter_by(id=cliente_id).first()
        if not cliente_obj:
            msg = 'Cliente não encontrado.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return _render_form()
        cliente_avulso = cliente_avulso_raw if 'DESCONHECIDO' in str(cliente_obj.nome_cliente or '').upper() else None
        forma_pagamento = (request.form.get('forma_pagamento') or '').strip() or None
        prazo_dias = _parse_prazo_dias(request.form.get('prazo_dias'))
        tipo_operacao = (request.form.get('tipo_operacao') or 'VENDA').strip().upper()
        if tipo_operacao not in ('VENDA', 'PERDA'):
            tipo_operacao = 'VENDA'
        if tipo_operacao != 'PERDA' and not forma_pagamento:
            msg = 'Selecione a forma de pagamento.'
            if _is_ajax():
                return jsonify(ok=False, mensagem=msg), 400
            flash(msg, 'error')
            return _render_form()
        lucro_percentual_raw = (request.form.get('lucro_percentual') or '').strip()
        lucro_percentual = None
        if lucro_percentual_raw:
            try:
                lucro_percentual = Decimal(str(lucro_percentual_raw).replace(',', '.'))
                if lucro_percentual < 0:
                    lucro_percentual = Decimal('0')
            except Exception:
                lucro_percentual = None
        preco_venda = Decimal(str(_limpar_valor_moeda(request.form.get('preco_venda', 0))))
        if tipo_operacao == 'PERDA':
            preco_venda = Decimal('0')
            situacao = 'PERDA'
            forma_pagamento = None
            lucro_percentual = None
            prazo_dias = None
        # "Já entregue?" → status_entrega=ENTREGUE (fora da fila PENDENTE da Logística).
        ja_entregue = str(request.form.get('ja_entregue') or '').strip().lower() in (
            '1', 'true', 'sim', 'yes', 'on',
        )
        status_entrega = 'ENTREGUE' if ja_entregue else 'PENDENTE'
        data_venda = date.fromisoformat(data_venda_raw) if data_venda_raw else date.today()
        nf_val = request.form.get('nf', '')

        campos_venda = dict(
            cliente_id=cliente_id,
            cliente_avulso=cliente_avulso,
            nf=nf_val,
            preco_venda=preco_venda,
            data_venda=data_venda,
            empresa_faturadora=empresa_faturadora,
            situacao=situacao,
            forma_pagamento=forma_pagamento,
            tipo_operacao=tipo_operacao,
            lucro_percentual=lucro_percentual,
            status_entrega=status_entrega,
            empresa_id=empresa_id_atual(),
        )
        vendas_gravadas = []
        venda = None
        if eh_pedido:
            venda = _criar_venda_sem_baixa(
                produto,
                quantidade_venda=quantidade_venda,
                **campos_venda,
            )
            vendas_gravadas.append(venda)
        else:
            try:
                alocacoes = alocar_baixa_fifo(produto, quantidade_venda)
            except ValueError as e_fifo:
                msg = str(e_fifo)
                if _is_ajax():
                    return jsonify(ok=False, mensagem=msg), 400
                flash(msg, 'error')
                return _render_form()

            for lote, qtd_lote in alocacoes:
                venda = Venda(
                    produto_id=lote.id,
                    quantidade_venda=qtd_lote,
                    **campos_venda,
                )
                db.session.add(venda)
                vendas_gravadas.append(venda)
        for venda_gravada in vendas_gravadas:
            registrar_prazo_comercial(venda_gravada, prazo_dias)
        db.session.flush()
        herdar_documentos_transferencia(vendas_gravadas)
        # --- INTEGRAÇÃO COM CAIXA (PILOTO AUTOMÁTICO V4) ---
        if venda and tipo_operacao != 'PERDA' and str(venda.situacao or '').strip().upper() in ('PAGO', 'CONCLUÍDO'):
            for venda_gravada in vendas_gravadas:
                venda_gravada.situacao = 'PAGO'
                _garantir_valor_pago_se_pago(venda_gravada)
            lancamentos_existentes = query_tenant(LancamentoCaixa).filter(
                LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%")
            ).all()
            if not lancamentos_existentes:
                cliente = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
                nome_cliente = cliente.nome_cliente if cliente else "Cliente Avulso"
                forma_pgto = request.form.get('forma_pagamento', 'Dinheiro') or 'Dinheiro'
                valor_venda = sum(
                    Decimal(str(vg.calcular_total() or Decimal('0.00')))
                    for vg in vendas_gravadas
                )
                forma_pgto_upper = str(forma_pgto or '').upper()
                data_venc = getattr(venda, 'data_vencimento', None)
                if 'BOLETO' in forma_pgto_upper and data_venc:
                    data_lancamento_caixa = data_venc
                else:
                    data_lancamento_caixa = date.today()
                novo_lanc = LancamentoCaixa(
                    data=data_lancamento_caixa,
                    descricao=f"Venda #{venda.id} - {nome_cliente}",
                    tipo='ENTRADA',
                    categoria='Entrada Cliente',
                    forma_pagamento=forma_pgto,
                    valor=valor_venda,
                    usuario_id=current_user.id,
                    empresa_id=empresa_id_atual(),
                )
                db.session.add(novo_lanc)
                if 'boleto' in forma_pgto.lower():
                    repasse_lanc = LancamentoCaixa(
                        data=data_lancamento_caixa,
                        descricao=f"Venda #{venda.id} - {nome_cliente} (Repasse Fornecedor)",
                        tipo='SAIDA',
                        categoria='Saída Fornecedor',
                        forma_pagamento=forma_pgto,
                        valor=valor_venda,
                        usuario_id=current_user.id,
                        empresa_id=empresa_id_atual(),
                    )
                    db.session.add(repasse_lanc)
        db.session.commit()
        limpar_cache_dashboard()
        _nome_cli_log = venda.cliente.nome_cliente if venda.cliente else (venda.cliente_avulso or 'Avulso')
        registrar_log(
            'CRIAR', 'VENDAS',
            f"Venda #{venda.id} — {venda.quantidade_venda} un. de {venda.produto.nome_produto} "
            f"para {_nome_cli_log}. NF: {venda.nf or '-'}, Total: R$ {venda.calcular_total():.2f}, "
            f"Situação: {venda.situacao}.",
        )

        aviso_nf = _publicar_aviso_nf_vendas(vendas_gravadas)
        if _is_ajax():
            payload_ok = dict(
                ok=True,
                mensagem='Venda registrada com sucesso!',
                venda={
                    'id': venda.id,
                    'cliente_nome': f"{venda.cliente.nome_cliente} ({venda.cliente_avulso})" if (venda.cliente and venda.cliente_avulso and 'DESCONHECIDO' in str(venda.cliente.nome_cliente or '').upper()) else venda.cliente.nome_cliente,
                    'produto_nome': venda.produto.nome_produto,
                    'nf': venda.nf or '-',
                    'quantidade_venda': venda.quantidade_venda,
                    'preco_venda': float(venda.preco_venda),
                    'total': float(venda.preco_venda * venda.quantidade_venda),
                    'lucro': float(venda.calcular_lucro()),
                    'data_venda': venda.data_venda.strftime('%d/%m/%Y'),
                    'empresa_faturadora': venda.empresa_faturadora,
                    'situacao': venda.situacao,
                    'tipo_operacao': venda.tipo_operacao,
                },
            )
            if aviso_nf:
                payload_ok['aviso_nf'] = aviso_nf
            return jsonify(payload_ok)
        flash('Venda registrada com sucesso!', 'success')
        return redirect(url_for('vendas.listar_vendas'))

    return _render_form()


@vendas_bp.route('/add_venda', methods=['POST'])
def add_venda():
    """Alias para criação de venda via AJAX (listar). Sempre retorna JSON."""
    return nova_venda()


@vendas_bp.route('/processar_carrinho', methods=['POST'])
def processar_carrinho():
    """Processa itens do carrinho em lote: cria Venda e atualiza estoque
    em uma única transação."""
    data = request.get_json(silent=True) or {}
    itens = data.get('itens', [])
    if not itens:
        return jsonify(ok=False, mensagem='Carrinho vazio. Adicione itens antes de finalizar.'), 400

    try:
        processados = 0
        vendas_criadas = []
        for obj in itens:
            if not isinstance(obj, dict):
                return jsonify(ok=False, mensagem='Item do carrinho em formato inválido.'), 400
            try:
                cliente_id = int(obj.get('cliente_id'))
                quantidade_venda = int(obj.get('quantidade_venda', 0))
                preco_venda = Decimal(str(_limpar_valor_moeda(obj.get('preco_venda', 0))))
                empresa_faturadora = (obj.get('empresa_faturadora') or '').strip() or None
                situacao = (obj.get('situacao') or 'PENDENTE').strip()
                forma_pagamento = (obj.get('forma_pagamento') or '').strip() or None
                prazo_dias = _parse_prazo_dias(obj.get('prazo_dias'))
                tipo_operacao = (obj.get('tipo_operacao') or 'VENDA').strip().upper()
                lucro_percentual = None
                lucro_percentual_raw = obj.get('lucro_percentual')
                if lucro_percentual_raw not in (None, ''):
                    try:
                        lucro_percentual = Decimal(str(lucro_percentual_raw).replace(',', '.'))
                        if lucro_percentual < 0:
                            lucro_percentual = Decimal('0')
                    except Exception:
                        lucro_percentual = None
                nf = (obj.get('nf') or '').strip() or None
                data_venda_raw = obj.get('data_venda')
                if data_venda_raw:
                    data_venda = date.fromisoformat(data_venda_raw)
                else:
                    data_venda = date.today()
            except (TypeError, ValueError) as e:
                return jsonify(ok=False, mensagem=f'Dados inválidos em um item: {e}'), 400

            if quantidade_venda < 1:
                return jsonify(ok=False, success=False, mensagem='Quantidade deve ser maior que zero.', error='Quantidade deve ser maior que zero.'), 400
            if tipo_operacao not in ('VENDA', 'PERDA'):
                tipo_operacao = 'VENDA'
            empresa_faturadora, err_empresa = _validar_empresa_faturadora(empresa_faturadora)
            if err_empresa:
                return jsonify(ok=False, success=False, mensagem=err_empresa, error=err_empresa), 400

            eh_pedido = _item_marcado_como_pedido(obj) or _fornecedor_modo_pedido(empresa_faturadora)
            raw_produto = obj.get('produto_id')
            if eh_pedido:
                try:
                    raw_txt = str(raw_produto or '').strip()
                    if raw_txt.isdigit() and not _item_marcado_como_pedido(obj):
                        produto = query_tenant(Produto).filter_by(id=int(raw_txt)).first()
                        if not produto:
                            raise ValueError('Produto não encontrado para este pedido.')
                    else:
                        produto = _resolver_produto_pedido(obj, empresa_faturadora)
                except ValueError as e_ped:
                    db.session.rollback()
                    msg = str(e_ped)
                    return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400
            else:
                try:
                    produto_id = int(raw_produto)
                except (TypeError, ValueError):
                    msg = 'Selecione um produto com estoque disponível.'
                    return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400
                produto = query_tenant(Produto).filter_by(id=produto_id).first()
                if not produto:
                    msg = f'Produto ID {produto_id} não encontrado.'
                    return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400

            cliente = query_tenant(Cliente).filter_by(id=cliente_id).first()
            if not cliente:
                msg = f'Cliente ID {cliente_id} não encontrado.'
                return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400
            cliente_avulso_raw = (obj.get('cliente_avulso') or '').strip()
            cliente_avulso = cliente_avulso_raw if 'DESCONHECIDO' in str(cliente.nome_cliente or '').upper() else None
            if (tipo_operacao == 'PERDA'):
                preco_venda = Decimal('0')
                situacao = 'PERDA'
                forma_pagamento = None
                lucro_percentual = None
                prazo_dias = None

            # Logística lista apenas status_entrega=PENDENTE. Se o usuário
            # marcou "Já entregue?", grava ENTREGUE e a venda não entra na
            # fila de pendentes (sem criar coluna nova).
            ja_entregue_raw = obj.get('ja_entregue')
            ja_entregue = (
                ja_entregue_raw is True
                or str(ja_entregue_raw or '').strip().lower() in ('1', 'true', 'sim', 'yes', 'on')
            )
            status_entrega = 'ENTREGUE' if ja_entregue else 'PENDENTE'

            campos_venda = dict(
                cliente_id=cliente_id,
                cliente_avulso=cliente_avulso,
                nf=nf,
                preco_venda=preco_venda,
                data_venda=data_venda,
                empresa_faturadora=empresa_faturadora,
                situacao=situacao,
                forma_pagamento=forma_pagamento,
                tipo_operacao=tipo_operacao,
                lucro_percentual=lucro_percentual,
                status_entrega=status_entrega,
                empresa_id=empresa_id_atual(),
            )
            if eh_pedido:
                # Sob pedido: grava a venda no produto de catálogo, sem baixa FIFO.
                venda_pedido = _criar_venda_sem_baixa(
                    produto,
                    quantidade_venda=quantidade_venda,
                    **campos_venda,
                )
                registrar_prazo_comercial(venda_pedido, prazo_dias)
                vendas_criadas.append(venda_pedido)
                processados += 1
                continue

            # Baixa FIFO: consome lotes mais antigos do mesmo SKU.
            try:
                alocacoes = alocar_baixa_fifo(produto, quantidade_venda)
            except ValueError as e_fifo:
                db.session.rollback()
                msg = str(e_fifo)
                return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400

            for lote, qtd_lote in alocacoes:
                venda_lote = Venda(
                    produto_id=lote.id,
                    quantidade_venda=qtd_lote,
                    **campos_venda,
                )
                registrar_prazo_comercial(venda_lote, prazo_dias)
                db.session.add(venda_lote)
                vendas_criadas.append(venda_lote)
                processados += 1

        db.session.flush()
        herdar_documentos_transferencia(vendas_criadas)
        db.session.commit()
        limpar_cache_dashboard()
        try:
            for venda_criada in vendas_criadas:
                nome_cli = (
                    venda_criada.cliente.nome_cliente
                    if venda_criada.cliente and (venda_criada.cliente.nome_cliente or '').strip()
                    else (venda_criada.cliente_avulso or '—')
                )
                nome_prod = (
                    venda_criada.produto.nome_produto
                    if venda_criada.produto and (venda_criada.produto.nome_produto or '').strip()
                    else '—'
                )
                registrar_log(
                    'CRIAR',
                    'VENDAS',
                    (
                        f"Venda #{venda_criada.id} — {venda_criada.quantidade_venda} un. de {nome_prod} "
                        f"para {nome_cli}. NF: {venda_criada.nf or '-'}, "
                        f"Total: R$ {venda_criada.calcular_total():.2f}, Situação: {venda_criada.situacao}. "
                        f"Cliente: {nome_cli}."
                    ),
                )
        except Exception:
            current_app.logger.exception('[processar_carrinho] Falha ao gravar log de criação')
        msg_ok = f'{processados} venda(s) registrada(s) com sucesso.'
        aviso_nf = _publicar_aviso_nf_vendas(vendas_criadas)
        payload_ok = dict(ok=True, success=True, mensagem=msg_ok, processados=processados)
        if aviso_nf:
            payload_ok['aviso_nf'] = aviso_nf
        return jsonify(payload_ok)
    except ValueError as e:
        db.session.rollback()
        msg = str(e)
        return jsonify(ok=False, success=False, mensagem=msg, error=msg), 400
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Falha ao processar o carrinho de vendas.',
            extras={'ok': False, 'success': False, 'error': 'Falha ao processar o carrinho de vendas.'},
            chave_mensagem='mensagem',
            contexto='processar_carrinho',
        )


@vendas_bp.route('/venda/adicionar_item', methods=['POST'])
def venda_adicionar_item():
    """Adiciona um novo item (produto) a um pedido/venda existente.
    Baixa estoque e mantém dados do pedido."""
    venda_id = request.form.get('venda_id')
    produto_id = request.form.get('produto_id')
    quantidade_venda = request.form.get('quantidade_venda')
    preco_venda_raw = request.form.get('preco_venda')

    if not venda_id or not produto_id or not quantidade_venda or not preco_venda_raw:
        flash('Preencha todos os campos obrigatórios.', 'error')
        return redirect(url_for('vendas.listar_vendas'))

    try:
        venda_id = int(venda_id)
        produto_id = int(produto_id)
        quantidade_venda = int(quantidade_venda)
    except (ValueError, TypeError):
        flash('Dados inválidos.', 'error')
        return redirect(url_for('vendas.listar_vendas'))

    venda_existente = query_tenant(Venda).filter_by(id=venda_id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda_existente):
        return _resposta_sem_permissao()
    _assumir_ownership_venda_orfa(venda_existente)
    produto = query_tenant(Produto).filter_by(id=produto_id).first()
    if not produto:
        flash('Produto não encontrado.', 'error')
        return redirect(url_for('vendas.listar_vendas'))

    preco_venda = _limpar_valor_moeda(preco_venda_raw)
    tipo_operacao = str(getattr(venda_existente, 'tipo_operacao', 'VENDA') or 'VENDA').strip().upper()
    if tipo_operacao not in ('VENDA', 'PERDA'):
        tipo_operacao = 'VENDA'
    if tipo_operacao != 'PERDA' and preco_venda <= 0:
        flash('Preço unitário inválido.', 'error')
        return redirect(url_for('vendas.listar_vendas'))
    if tipo_operacao == 'PERDA':
        preco_venda = 0

    try:
        alocacoes = alocar_baixa_fifo(produto, quantidade_venda)
    except ValueError as e_fifo:
        flash(str(e_fifo), 'error')
        return redirect(url_for('vendas.listar_vendas'))

    novas_linhas = []
    for lote, qtd_lote in alocacoes:
        nova_venda_obj = Venda(
            cliente_id=venda_existente.cliente_id,
            cliente_avulso=venda_existente.cliente_avulso,
            produto_id=lote.id,
            nf=venda_existente.nf or '',
            preco_venda=Decimal(str(preco_venda)),
            quantidade_venda=qtd_lote,
            data_venda=venda_existente.data_venda,
            empresa_faturadora=venda_existente.empresa_faturadora,
            situacao='PERDA' if tipo_operacao == 'PERDA' else venda_existente.situacao,
            forma_pagamento=None if tipo_operacao == 'PERDA' else venda_existente.forma_pagamento,
            prazo_dias=None if tipo_operacao == 'PERDA' else getattr(venda_existente, 'prazo_dias', None),
            tipo_operacao=tipo_operacao,
            empresa_id=empresa_id_atual(),
        )
        db.session.add(nova_venda_obj)
        novas_linhas.append((nova_venda_obj, lote))
    db.session.flush()
    herdar_documentos_transferencia([venda_existente])
    db.session.commit()
    limpar_cache_dashboard()
    nome_cli_item = (
        venda_existente.cliente.nome_cliente
        if venda_existente.cliente and (venda_existente.cliente.nome_cliente or '').strip()
        else (venda_existente.cliente_avulso or '—')
    )
    try:
        for nova_venda_obj, lote in novas_linhas:
            nome_prod = (getattr(lote, 'nome_produto', None) or '').strip() or '—'
            registrar_log(
                'CRIAR',
                'VENDAS',
                (
                    f"Venda #{nova_venda_obj.id} — {nova_venda_obj.quantidade_venda} un. de {nome_prod} "
                    f"adicionada ao pedido. NF: {nova_venda_obj.nf or '-'}, "
                    f"Total: R$ {nova_venda_obj.calcular_total():.2f}. Cliente: {nome_cli_item}."
                ),
            )
    except Exception:
        current_app.logger.exception('[venda_adicionar_item] Falha ao gravar log de criação')
    flash('Produto adicionado ao pedido com sucesso!', 'success')
    return redirect(url_for('vendas.listar_vendas'))


def _limpar_caixa_da_linha_perda(venda, face_anterior, irmas):
    """Tira do caixa a entrada (e o repasse pareado) da linha convertida em PERDA.

    Não devolve estoque. Lançamento exclusivo desta linha é removido.
    Lançamento do pedido, maior que a face, só perde o valor desta linha
    para o saldo das irmãs de VENDA não virar fantasma nem sumir.
    """
    outras = [
        item for item in (irmas or [])
        if getattr(item, 'id', None) != getattr(venda, 'id', None) and not linha_e_perda(item)
    ]
    diretos = query_tenant(LancamentoCaixa).filter(
        or_(
            LancamentoCaixa.venda_id == venda.id,
            LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%"),
        )
    ).all()
    if diretos:
        apagar = _ajustar_lancamentos_perda(
            diretos,
            face_anterior,
            bool(outras),
            venda.id,
            outras[0].id if outras else None,
        )
        for lanc in apagar:
            db.session.delete(lanc)
        return

    face = _decimal_moeda(face_anterior)
    if face <= 0 or not outras:
        return
    ids = [item.id for item in outras if getattr(item, 'id', None) is not None]
    if not ids:
        return
    filtros = [LancamentoCaixa.descricao.like(f"Venda #{vid} -%") for vid in ids]
    filtros.append(LancamentoCaixa.venda_id.in_(ids))
    grupo = query_tenant(LancamentoCaixa).filter(or_(*filtros)).all()
    _abater_excedente_grupo(grupo, face)


def _garantir_lancamento_caixa_da_linha(venda, forma_pagamento=None):
    """Cria a entrada (e o repasse de boleto) só desta linha, se ainda não houver."""
    total = _decimal_moeda(venda.calcular_total() or 0)
    if total <= Decimal('0.00'):
        return
    ja_existe = query_tenant(LancamentoCaixa).filter(
        LancamentoCaixa.tipo == 'ENTRADA',
        or_(
            LancamentoCaixa.venda_id == venda.id,
            LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%"),
        ),
    ).first()
    if ja_existe:
        return
    cliente = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
    nome_cliente = cliente.nome_cliente if cliente else 'Cliente Avulso'
    forma = forma_pagamento or venda.forma_pagamento or 'Dinheiro'
    forma_upper = str(forma or '').upper()
    data_venc = getattr(venda, 'data_vencimento', None)
    data_lanc = data_venc if ('BOLETO' in forma_upper and data_venc) else date.today()
    descricao = f"Venda #{venda.id} - {nome_cliente}"
    eid = empresa_id_atual() or getattr(venda, 'empresa_id', None)
    uid = getattr(current_user, 'id', None)
    db.session.add(LancamentoCaixa(
        data=data_lanc,
        descricao=descricao,
        tipo='ENTRADA',
        categoria='Entrada Cliente',
        forma_pagamento=forma,
        valor=total,
        usuario_id=uid,
        empresa_id=eid,
        venda_id=venda.id,
    ))
    if 'boleto' in str(forma or '').lower():
        db.session.add(LancamentoCaixa(
            data=data_lanc,
            descricao=f"{descricao} (Repasse Fornecedor)",
            tipo='SAIDA',
            categoria='Saída Fornecedor',
            forma_pagamento=forma,
            valor=total,
            usuario_id=uid,
            empresa_id=eid,
            venda_id=venda.id,
        ))


def _json_erro_troca(mensagem, status=400):
    return jsonify(success=False, error=mensagem, ok=False, mensagem=mensagem), status


@vendas_bp.route('/api/vendas/item/trocar', methods=['POST'])
def trocar_item_venda():
    """Troca parcial ou total de um item do pedido por outro lote em estoque.

    Payload JSON: ``venda_id``, ``item_venda_id``, ``qtd_troca``,
    ``novo_produto_id``, ``novo_preco_unitario``.

    Neste sistema cada linha de ``Venda`` é um item do pedido; não há
    tabela ``ItemVenda``. Totais/lucro são derivados via ``calcular_total``
    / ``calcular_lucro`` (quantidade × preço × custo do lote).

    Após a troca, a mercadoria nova fica com ``status_entrega=PENDENTE``
    para entrar na fila de Logística (reentrega).
    """
    try:
        data = request.get_json(silent=True) or {}

        def _int_campo(valor):
            try:
                return int(valor)
            except (TypeError, ValueError):
                return None

        venda_id = _int_campo(data.get('venda_id'))
        item_venda_id = _int_campo(data.get('item_venda_id') or data.get('venda_item_id'))
        qtd_troca = _int_campo(data.get('qtd_troca'))
        novo_produto_id = _int_campo(data.get('novo_produto_id'))
        novo_preco = _limpar_valor_moeda(data.get('novo_preco_unitario'))

        if not item_venda_id:
            return _json_erro_troca('Item do pedido não encontrado.')

        item = query_tenant(Venda).filter_by(id=item_venda_id).first()
        if item is None:
            return _json_erro_troca('Item do pedido não encontrado.')

        if venda_id and venda_id != item.id:
            ancora = query_tenant(Venda).filter_by(id=venda_id).first()
            if ancora is None:
                return _json_erro_troca('Venda não encontrada.')
            ids_pedido = {v.id for v in _vendas_do_pedido(ancora)}
            if item.id not in ids_pedido:
                return _json_erro_troca(
                    'O item informado não pertence à venda/pedido selecionado.'
                )

        if not _usuario_pode_gerenciar_venda(item):
            return jsonify(
                success=False,
                error='Acesso negado.',
                ok=False,
                mensagem='Acesso negado.',
            ), 403

        qtd_atual = int(item.quantidade_venda or 0)
        if qtd_troca is None or qtd_troca <= 0 or qtd_troca > qtd_atual:
            return _json_erro_troca(
                f'A quantidade para troca deve ser entre 1 e {max(qtd_atual, 1)} caixas.'
            )

        if not novo_produto_id:
            return _json_erro_troca('Selecione o produto de destino da troca.')

        if novo_produto_id == item.produto_id:
            return _json_erro_troca('Selecione um produto diferente do item atual.')

        if str(getattr(item, 'tipo_operacao', 'VENDA') or 'VENDA').upper() == 'PERDA':
            return _json_erro_troca('Não é possível trocar itens de uma operação de perda.')

        if novo_preco <= 0:
            return _json_erro_troca('Informe um preço unitário válido para o novo item.')

        _assumir_ownership_venda_orfa(item)

        ids_para_travar = sorted({
            pid for pid in (item.produto_id, novo_produto_id) if pid
        })
        produtos_travados = {}
        for pid in ids_para_travar:
            p = _produto_com_lock(pid)
            if p:
                produtos_travados[pid] = p

        item = query_tenant(Venda).filter_by(id=item.id).with_for_update().first()
        if item is None:
            db.session.rollback()
            return _json_erro_troca('Item do pedido não encontrado.')

        qtd_atual = int(item.quantidade_venda or 0)
        if qtd_troca <= 0 or qtd_troca > qtd_atual:
            db.session.rollback()
            return _json_erro_troca(
                f'A quantidade para troca deve ser entre 1 e {max(qtd_atual, 1)} caixas.'
            )

        produto_antigo = produtos_travados.get(item.produto_id)
        novo_produto = produtos_travados.get(novo_produto_id)
        if produto_antigo is None:
            db.session.rollback()
            return _json_erro_troca('Produto original do item não encontrado.')
        if novo_produto is None:
            db.session.rollback()
            return _json_erro_troca('Novo produto/lote não encontrado ou sem estoque.')

        estoque_novo = int(novo_produto.estoque_atual or 0)
        if estoque_novo < qtd_troca:
            db.session.rollback()
            return _json_erro_troca(
                f'Estoque insuficiente no lote selecionado! Restam apenas {estoque_novo} caixas.'
            )

        # Devolve ao lote antigo e debita do novo (transação atômica).
        produto_antigo.estoque_atual = int(produto_antigo.estoque_atual or 0) + qtd_troca
        novo_produto.estoque_atual = estoque_novo - qtd_troca

        # Mercadoria trocada precisa ser reentregue: força PENDENTE para
        # aparecer na fila de /logistica (mesmo padrão de "Adicionar Produto").
        if qtd_troca == qtd_atual:
            # Troca total: substitui produto/preço no próprio item.
            item.produto_id = novo_produto.id
            item.preco_venda = Decimal(str(novo_preco))
            item.status_entrega = 'PENDENTE'
            novo_item = None
        else:
            # Troca parcial: reduz o item original e cria linha irmã no pedido.
            item.quantidade_venda = qtd_atual - qtd_troca
            novo_item = Venda(
                cliente_id=item.cliente_id,
                cliente_avulso=item.cliente_avulso,
                produto_id=novo_produto.id,
                nf=item.nf or '',
                preco_venda=Decimal(str(novo_preco)),
                quantidade_venda=qtd_troca,
                data_venda=item.data_venda,
                empresa_faturadora=item.empresa_faturadora,
                situacao=item.situacao,
                forma_pagamento=item.forma_pagamento,
                prazo_dias=getattr(item, 'prazo_dias', None),
                data_vencimento=getattr(item, 'data_vencimento', None),
                status_entrega='PENDENTE',
                tipo_operacao=item.tipo_operacao or 'VENDA',
                lucro_percentual=item.lucro_percentual,
                empresa_id=item.empresa_id or empresa_id_atual(),
            )
            db.session.add(novo_item)

        db.session.flush()
        _resincronizar_pagamento_venda(item)
        if novo_item is not None:
            _resincronizar_pagamento_venda(novo_item)

        nome_cli_troca = (
            item.cliente.nome_cliente
            if item.cliente and (item.cliente.nome_cliente or '').strip()
            else (item.cliente_avulso or '—')
        )
        db.session.commit()
        limpar_cache_dashboard()
        try:
            registrar_log(
                'EDITAR',
                'VENDAS',
                (
                    f'Troca de mercadoria: {qtd_troca} cx do item #{item.id} '
                    f'para lote #{novo_produto.id} ({novo_produto.nome_produto}). '
                    f'Cliente: {nome_cli_troca}.'
                ),
            )
        except Exception:
            pass

        return jsonify(
            success=True,
            message='Troca de mercadoria realizada com sucesso!',
            ok=True,
            mensagem='Troca de mercadoria realizada com sucesso!',
        )
    except IntegrityError:
        db.session.rollback()
        return _json_erro_troca(
            'Não foi possível concluir a troca: estoque insuficiente ou dados inconsistentes.'
        )
    except Exception as exc:
        db.session.rollback()
        return erro_json(
            exc,
            'Tivemos uma instabilidade temporária. Por favor, tente novamente.',
            extras={
                'success': False,
                'error': 'Tivemos uma instabilidade temporária. Por favor, tente novamente.',
            },
            chave_mensagem='mensagem',
            contexto='trocar_item_venda',
        )


@vendas_bp.route('/vendas/editar/<int:id>', methods=['GET', 'POST'])
def editar_venda(id):
    # Higiene defensiva (P0 — laudo de crash em /vendas/editar): uma
    # transação pendente deixada por outra rota/request anterior na mesma
    # conexão do pool pode "contaminar" esta requisição antes mesmo do
    # primeiro SELECT. Mesmo padrão já usado em routes/caixa.py:adicionar_caixa.
    try:
        db.session.rollback()
    except Exception:
        pass
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()
    produto_original = venda.produto
    quantidade_original = venda.quantidade_venda
    vendas_do_pedido_alvo = _vendas_do_pedido(venda)

    if request.method == 'POST':
        def _clean_nullable_text(value):
            txt = str(value or '').strip()
            return None if txt == '' or txt.lower() in ('none', 'null', 'undefined') else txt

        try:
            _assumir_ownership_venda_orfa(venda)

            def safe_float(value, default=0.0):
                if value is None:
                    return default
                raw = str(value).strip()
                if raw == '' or raw.lower() == 'none':
                    return default
                try:
                    if ',' in raw and '.' in raw:
                        raw = raw.replace('.', '').replace(',', '.')
                    else:
                        raw = raw.replace(',', '.')
                    return float(raw)
                except (ValueError, TypeError):
                    return default

            def safe_int(value, default=0):
                try:
                    return int(float(safe_float(value, default=float(default))))
                except (ValueError, TypeError):
                    return default

            produto_id = safe_int(request.form.get('produto_id'), default=0)
            quantidade_val = safe_float(
                request.form.get('quantidade_venda', request.form.get('quantidade')),
                default=1.0,
            )
            quantidade_venda = safe_int(quantidade_val, default=1)

            if quantidade_venda < 1:
                quantidade_venda = 1

            if not produto_id:
                db.session.rollback()
                flash('Produto é obrigatório.', 'error')
                return redirect(url_for('vendas.listar_vendas'))

            # Blindagem anti-deadlock (P0 — laudo de crash em /vendas/editar):
            # quando o produto é trocado, duas linhas de `Produto` precisam
            # ser travadas (a nova e a original). Travar sempre pelo MENOR
            # id primeiro — nunca "novo, depois original" ou vice-versa —
            # elimina matematicamente o ciclo de espera (deadlock) com outras
            # rotas que também travam múltiplos produtos em lote
            # (processar_carrinho, excluir_venda, vendas_deletar_massa).
            produto_original_id = produto_original.id if produto_original else None
            ids_para_travar = sorted({
                pid for pid in (produto_id, produto_original_id) if pid is not None
            })

            produtos_travados = {}
            for pid in ids_para_travar:
                p = query_tenant(Produto).filter(Produto.id == pid).with_for_update().first()
                if p:
                    produtos_travados[pid] = p

            produto = produtos_travados.get(produto_id)
            if not produto:
                db.session.rollback()
                flash('Produto não encontrado.', 'error')
                return redirect(url_for('vendas.listar_vendas'))

            if produto_original_id is not None and produto_original_id in produtos_travados:
                produto_original = produtos_travados[produto_original_id]

            mesmo_produto = (produto.id == produto_original_id)
            # Venda de fornecedor sob pedido não teve baixa física: editar
            # quantidade não devolve nem consome estoque.
            era_pedido = _fornecedor_modo_pedido(
                venda.empresa_faturadora, getattr(venda, 'empresa_id', None),
            )

            if not era_pedido:
                # PERDA não estorna a baixa: a mercadoria saiu do galpão.
                # Só entra a diferença de quantidade (ou a troca de lote).
                # Quantidade igual e mesmo produto deixam o estoque quieto.
                if mesmo_produto:
                    estoque_disponivel = produto.estoque_atual + quantidade_original
                else:
                    estoque_disponivel = produto.estoque_atual

                if estoque_disponivel < quantidade_venda:
                    db.session.rollback()
                    flash(f'Estoque insuficiente! Disponível: {estoque_disponivel}', 'error')
                    return redirect(url_for('vendas.listar_vendas'))

                if mesmo_produto:
                    produto.estoque_atual = produto.estoque_atual + quantidade_original - quantidade_venda
                else:
                    produto_original.estoque_atual += quantidade_original
                    produto.estoque_atual -= quantidade_venda

            cliente_id = safe_int(request.form.get('cliente_id'), default=venda.cliente_id or 0)
            data_venda_raw = _clean_nullable_text(request.form.get('data_venda'))
            cliente_id_novo = cliente_id if cliente_id else venda.cliente_id
            nf_nova = _clean_nullable_text(request.form.get('nf'))
            empresa_raw_edit = _clean_nullable_text(request.form.get('empresa_faturadora')) or (venda.empresa_faturadora or '')
            empresa_nova, err_empresa_edit = _validar_empresa_faturadora(empresa_raw_edit)
            if err_empresa_edit:
                db.session.rollback()
                flash(err_empresa_edit, 'error')
                return redirect(url_for('vendas.listar_vendas'))
            situacao_nova = _clean_nullable_text(request.form.get('situacao')) or (venda.situacao or 'PENDENTE')
            situacao_informada = str(situacao_nova or '').strip().upper()
            if situacao_informada == 'CONCLUÍDO':
                situacao_informada = 'PAGO'
            tipo_informado = (_clean_nullable_text(request.form.get('tipo_operacao')) or '').strip().upper()
            era_perda = linha_e_perda(venda)
            eh_perda = _edicao_marca_perda(situacao_informada, tipo_informado or venda.tipo_operacao)
            # Face anterior entra no abatimento do caixa. Captura antes de zerar o preço.
            face_antes = (
                Decimal(str(venda.preco_venda or 0)) * Decimal(str(quantidade_original or 0))
            ).quantize(Decimal('0.01'))
            fp = _clean_nullable_text(request.form.get('forma_pagamento'))
            forma_pagamento_nova = fp
            prazo_enviado = 'prazo_dias' in request.form
            prazo_novo = _parse_prazo_dias(request.form.get('prazo_dias')) if prazo_enviado else None
            if not eh_perda and not forma_pagamento_nova:
                db.session.rollback()
                flash('Selecione a forma de pagamento.', 'error')
                return redirect(request.referrer or url_for('vendas.listar_vendas'))
            data_venda_nova = None
            if data_venda_raw:
                try:
                    data_venda_nova = date.fromisoformat(data_venda_raw)
                except Exception:
                    db.session.rollback()
                    flash('Data da venda inválida.', 'error')
                    return redirect(url_for('vendas.listar_vendas'))

            for v_pedido in vendas_do_pedido_alvo:
                v_pedido.cliente_id = cliente_id_novo
                v_pedido.nf = nf_nova
                if data_venda_nova:
                    v_pedido.data_venda = data_venda_nova
                v_pedido.empresa_faturadora = empresa_nova

            # Conversão ou reversão vale só para a linha deste formulário.
            # Irmãs de um pedido misto permanecem VENDA ou PERDA como estavam.
            propagar_financeiro = (not eh_perda) and (not era_perda)
            if propagar_financeiro:
                for v_pedido in vendas_do_pedido_alvo:
                    if linha_e_perda(v_pedido):
                        v_pedido.situacao = 'PERDA'
                        v_pedido.forma_pagamento = None
                        registrar_prazo_comercial(v_pedido, None)
                        continue
                    v_pedido.situacao = situacao_informada if situacao_informada in ('PENDENTE', 'PARCIAL', 'PAGO') else (v_pedido.situacao or 'PENDENTE')
                    v_pedido.forma_pagamento = forma_pagamento_nova
                    if prazo_enviado:
                        registrar_prazo_comercial(v_pedido, prazo_novo)

            venda.produto_id = produto_id
            preco_venda = safe_float(
                request.form.get('preco_venda', request.form.get('preco_unitario')),
                default=0.0,
            )
            venda.quantidade_venda = quantidade_venda
            lucro_percentual_float = safe_float(request.form.get('lucro_percentual'), default=0.0)
            lucro_percentual = Decimal(str(lucro_percentual_float))
            if lucro_percentual < 0:
                lucro_percentual = Decimal('0')

            if eh_perda:
                _aplicar_regra_perda(venda)
            else:
                venda.tipo_operacao = 'VENDA'
                venda.preco_venda = Decimal(str(preco_venda))
                venda.lucro_percentual = lucro_percentual if lucro_percentual > 0 else None
                if era_perda:
                    sit_reversao = situacao_informada if situacao_informada in ('PENDENTE', 'PARCIAL', 'PAGO') else 'PENDENTE'
                    venda.situacao = sit_reversao
                    venda.forma_pagamento = forma_pagamento_nova
                    if prazo_enviado:
                        registrar_prazo_comercial(venda, prazo_novo)
                    if sit_reversao == 'PENDENTE':
                        venda.valor_pago = Decimal('0.00')

            # --- INTEGRAÇÃO COM CAIXA (PILOTO AUTOMÁTICO V4) ---
            vendas_do_pedido = vendas_do_pedido_alvo
            venda_id_busca = vendas_do_pedido[0].id if vendas_do_pedido else venda.id
            lancamentos_existentes = query_tenant(LancamentoCaixa).filter(
                LancamentoCaixa.descricao.like(f"Venda #{venda_id_busca} -%")
            ).all()
            status_atual = str(venda.situacao).strip().upper() if venda.situacao else ''
            status_pago = status_atual in ('PAGO', 'CONCLUÍDO', 'PARCIAL')
            if eh_perda:
                _limpar_caixa_da_linha_perda(venda, face_antes, vendas_do_pedido_alvo)
                _aplicar_regra_perda(venda)
            elif era_perda:
                # Reversão desta linha: não apaga o recebimento das irmãs.
                if status_atual == 'PAGO':
                    _garantir_lancamento_caixa_da_linha(venda, forma_pagamento_nova)
            elif status_pago and not lancamentos_existentes:
                cliente = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
                nome_cliente = cliente.nome_cliente if cliente else "Cliente Avulso"
                forma_pgto = _clean_nullable_text(request.form.get('forma_pagamento')) or 'Dinheiro'
                valor_pedido = sum(float(v.calcular_total()) for v in vendas_do_pedido)
                forma_pgto_upper = str(forma_pgto or '').upper()
                data_venc = None
                for v in vendas_do_pedido:
                    dv = getattr(v, 'data_vencimento', None)
                    if dv:
                        data_venc = dv
                        break
                if 'BOLETO' in forma_pgto_upper and data_venc:
                    data_lancamento_caixa = data_venc
                else:
                    data_lancamento_caixa = date.today()
                novo_lanc = LancamentoCaixa(
                    data=data_lancamento_caixa,
                    descricao=f"Venda #{venda_id_busca} - {nome_cliente}",
                    tipo='ENTRADA',
                    categoria='Entrada Cliente',
                    forma_pagamento=forma_pgto,
                    valor=valor_pedido,
                    usuario_id=current_user.id,
                    empresa_id=empresa_id_atual(),
                )
                db.session.add(novo_lanc)
                if 'boleto' in forma_pgto.lower():
                    repasse_lanc = LancamentoCaixa(
                        data=data_lancamento_caixa,
                        descricao=f"Venda #{venda_id_busca} - {nome_cliente} (Repasse Fornecedor)",
                        tipo='SAIDA',
                        categoria='Saída Fornecedor',
                        forma_pagamento=forma_pgto,
                        valor=valor_pedido,
                        usuario_id=current_user.id,
                        empresa_id=empresa_id_atual(),
                    )
                    db.session.add(repasse_lanc)
            elif not status_pago and lancamentos_existentes:
                for lanc in lancamentos_existentes:
                    db.session.delete(lanc)

            # Blindagem anti-fantasma: ressincroniza valor_pago/situacao de
            # TODAS as vendas do pedido_alvo. Em pedidos compostos (várias
            # vendas com mesma NF), o marcador no caixa usa só o ID da 1ª
            # venda (venda_id_busca), mas valor_pago é por venda. Sem este
            # flush+loop, deletar lançamentos pelo formulário deixava o
            # valor_pago antigo "fantasma" nas vendas individuais, gerando
            # buckets inconsistentes em /admin/diagnosticar_saldos.
            # Conversão/reversão de PERDA não reclassifica as irmãs.
            db.session.flush()
            if eh_perda or era_perda:
                if not eh_perda:
                    _resincronizar_pagamento_venda(venda)
                    if situacao_informada == 'PAGO':
                        venda.situacao = 'PAGO'
                        venda.tipo_operacao = 'VENDA'
                        _garantir_valor_pago_se_pago(venda)
                    elif situacao_informada == 'PARCIAL':
                        venda.situacao = 'PARCIAL'
                        venda.tipo_operacao = 'VENDA'
                    else:
                        venda.situacao = 'PENDENTE'
                        venda.tipo_operacao = 'VENDA'
                        venda.valor_pago = Decimal('0.00')
                else:
                    _aplicar_regra_perda(venda)
            else:
                for v_alvo in vendas_do_pedido_alvo:
                    _resincronizar_pagamento_venda(v_alvo)

                # Pedido marcado PAGO no formulário: o lançamento ancora só no
                # 1º ID, então o resync acima pode rebaixar irmãs a PENDENTE
                # com valor_pago=0. Reaplica a quitação em todas as linhas
                # financeiras e garante valor_pago == face.
                sit_form = situacao_informada
                if sit_form == 'PAGO':
                    for v_alvo in vendas_do_pedido_alvo:
                        if linha_e_perda(v_alvo):
                            continue
                        v_alvo.situacao = 'PAGO'
                        _garantir_valor_pago_se_pago(v_alvo)
                    _propagar_quitacao_para_irmas(venda)
                else:
                    for v_alvo in vendas_do_pedido_alvo:
                        _garantir_valor_pago_se_pago(v_alvo)
                        _propagar_quitacao_para_irmas(v_alvo)

            db.session.flush()
            for _v_herda in vendas_do_pedido_alvo:
                db.session.expire(_v_herda, ['cliente'])
            herdar_documentos_transferencia(vendas_do_pedido_alvo)
            db.session.commit()

            limpar_cache_dashboard()
            _venda_editada = query_tenant(Venda).filter_by(id=venda.id).first()
            if _venda_editada:
                _cli_edit = query_tenant(Cliente).filter_by(id=_venda_editada.cliente_id).first()
                if eh_perda and not era_perda:
                    _extra_log = ' Convertida em PERDA: preço e recebíveis zerados; estoque não foi estornado.'
                elif era_perda and not eh_perda:
                    _extra_log = f" Revertida de PERDA para {_venda_editada.situacao}."
                elif eh_perda:
                    _extra_log = ' Mantida como PERDA.'
                else:
                    _extra_log = ''
                registrar_log(
                    'EDITAR', 'VENDAS',
                    f"Venda #{_venda_editada.id} editada — Cliente: "
                    f"{_cli_edit.nome_cliente if _cli_edit else 'N/A'}, NF: {_venda_editada.nf or '-'}, "
                    f"Total: R$ {_venda_editada.calcular_total():.2f}.{_extra_log}",
                )
            flash('Venda atualizada com sucesso!', 'success')
            _publicar_aviso_nf_vendas([_venda_editada or venda])
            _next = request.form.get('_next', '').strip()
            # Aceita apenas URLs locais (evita open-redirect)
            if _next and _next.startswith('/') and '//' not in _next:
                return redirect(_next)
            return redirect(url_for('vendas.listar_vendas'))
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"ERRO AO EDITAR VENDA: {str(e)}")
            current_app.logger.exception('Falha inesperada na edição da venda')
            flash('Erro ao salvar: verifique os dados preenchidos.', 'error')
            return redirect(request.referrer or url_for('vendas.listar_vendas'))

    clientes = query_tenant(Cliente).order_by(Cliente.nome_cliente).limit(1000).all()
    # Na edição: só produtos com estoque > 0, mas sempre inclui o produto
    # já vinculado à venda (mesmo com estoque 0) para manter a seleção ativa.
    # Ordenação: com estoque primeiro; zerados no fim; A–Z em cada grupo.
    produtos = (
        query_tenant(Produto)
        .filter(or_(Produto.estoque_atual > 0, Produto.id == venda.produto_id))
        .order_by(
            case((Produto.estoque_atual > 0, 0), else_=1),
            Produto.nome_produto,
        )
        .limit(1000)
        .all()
    )
    venda_nf = venda.nf if venda.nf else ''
    fornecedores = Fornecedor.query.filter_by(
        empresa_id=empresa_id_atual()
    ).order_by(Fornecedor.nome.asc()).all()
    return render_template(
        'vendas/formulario.html',
        venda=venda,
        venda_nf=venda_nf,
        clientes=clientes,
        produtos=produtos,
        fornecedores=fornecedores,
    )


@vendas_bp.route('/venda/excluir_item/<int:id>', methods=['POST'])
def excluir_item_venda(id):
    """Exclui um item individual de venda (uma linha), devolvendo estoque."""
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()
    nome_cli_exclusao = (
        venda.cliente.nome_cliente
        if venda.cliente and (venda.cliente.nome_cliente or '').strip()
        else (venda.cliente_avulso or '—')
    )
    nome_prod_exclusao = venda.produto.nome_produto if venda.produto else '—'
    qtd_exclusao = venda.quantidade_venda
    nf_exclusao = venda.nf or '-'
    try:
        total_exclusao = venda.calcular_total()
    except Exception:
        total_exclusao = Decimal('0')
    id_exclusao = venda.id
    try:
        # Coleta metadados Cloudinary ANTES dos locks; delete na nuvem só após commit.
        cloudinary_alvos = []
        for doc in list(getattr(venda, 'documentos', []) or []):
            cloudinary_alvos.append({
                'public_id': getattr(doc, 'public_id', None),
                'url': getattr(doc, 'url_arquivo', None),
            })

        _apagar_lancamentos_caixa_por_vendas([venda])
        _devolver_estoque_da_venda(venda)
        db.session.delete(venda)
        db.session.commit()
        limpar_cache_dashboard()

        for alvo in cloudinary_alvos:
            _deletar_cloudinary_seguro(
                public_id=alvo.get('public_id'),
                url=alvo.get('url'),
                resource_type='raw',
            )

        registrar_log(
            'EXCLUIR',
            'VENDAS',
            (
                f"Item excluído — Venda #{id_exclusao}, {qtd_exclusao} un. de {nome_prod_exclusao}, "
                f"NF: {nf_exclusao}, Total: R$ {total_exclusao:.2f}. Cliente: {nome_cli_exclusao}."
            ),
        )

        if _is_ajax():
            return jsonify(ok=True, mensagem='Item removido com sucesso.')
        flash('Item removido com sucesso.', 'success')
    except Exception as e:
        db.session.rollback()
        if _is_ajax():
            return erro_json(
                e,
                'Falha ao remover item da venda.',
                extras={'ok': False},
                chave_mensagem='mensagem',
                contexto='excluir_item_venda',
            )
        current_app.logger.error('Falha ao remover item da venda', exc_info=True)
        flash('Erro ao remover item.', 'error')
    return redirect(url_for('vendas.listar_vendas'))


@vendas_bp.route('/vendas/excluir/<int:id>', methods=['POST'])
def excluir_venda(id):
    """Exclui uma venda e todas as outras vendas do mesmo pedido.
    Regra A (CNPJ preenchido): Cliente + NF + Data
    Regra B (CNPJ = '0' ou '00000000000000'): Cliente + Data (ignora NF)
    """
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()

    nome_cliente = venda.cliente.nome_cliente
    cliente_id = venda.cliente_id
    cnpj_cliente = venda.cliente.cnpj or ''
    nf_pedido = venda.nf
    data_pedido = venda.data_venda

    is_consumidor_final = cnpj_cliente in ('0', '00000000000000', '')
    nf_normalizada = str(nf_pedido).strip() if nf_pedido else ''

    if is_consumidor_final:
        query = query_tenant(Venda).filter(
            Venda.cliente_id == cliente_id,
            Venda.data_venda == data_pedido,
        )
    else:
        query = query_tenant(Venda).filter(
            Venda.cliente_id == cliente_id,
            Venda.data_venda == data_pedido,
        )
        if nf_normalizada:
            query = query.filter(Venda.nf == nf_pedido)
        else:
            query = query.filter((Venda.nf.is_(None)) | (Venda.nf == ''))

    _fat_excluir = normalizar_empresa_faturadora(venda.empresa_faturadora)
    vendas_do_pedido = [
        v for v in query.all()
        if normalizar_empresa_faturadora(v.empresa_faturadora) == _fat_excluir
    ]

    try:
        # 1) Coletar alvos Cloudinary sem I/O de rede (libera locks depois do commit).
        cloudinary_alvos = []
        for v in vendas_do_pedido:
            for doc in list(getattr(v, 'documentos', []) or []):
                cloudinary_alvos.append({
                    'public_id': getattr(doc, 'public_id', None),
                    'url': getattr(doc, 'url_arquivo', None),
                })

        # 2) Locks + exclusão no banco + commit.
        lancamentos_removidos = _apagar_lancamentos_caixa_por_vendas(vendas_do_pedido)

        logs = []
        for v in vendas_do_pedido:
            produto = v.produto if v.produto_id else None
            quantidade = v.quantidade_venda
            nome_produto = produto.nome_produto if produto else 'Desconhecido'
            pedido_sem_estoque = _fornecedor_modo_pedido(
                v.empresa_faturadora, getattr(v, 'empresa_id', None),
            )
            if pedido_sem_estoque:
                logs.append(
                    f"{quantidade} un. do pedido [{nome_produto}] removidas sem devolver estoque"
                )
            else:
                _devolver_estoque_da_venda(v)
                logs.append(f"{quantidade} unidades devolvidas ao produto [{nome_produto}]")
            db.session.delete(v)

        db.session.commit()
        limpar_cache_dashboard()

        # 3) Só após commit bem-sucedido: delete na nuvem (fora da transação).
        for alvo in cloudinary_alvos:
            _deletar_cloudinary_seguro(
                public_id=alvo.get('public_id'),
                url=alvo.get('url'),
                resource_type='raw',
            )

        current_app.logger.info(
            f"Pedido excluído (Cliente: {nome_cliente}, NF: {nf_pedido or 'N/A'}, "
            f"Data: {data_pedido.strftime('%d/%m/%Y')}):"
        )
        for log in logs:
            current_app.logger.info(f"  - {log}")
        if lancamentos_removidos:
            current_app.logger.info(f"  - {lancamentos_removidos} lançamento(s) de caixa removido(s).")

        registrar_log(
            'EXCLUIR', 'VENDAS',
            f"Pedido excluído — Cliente: {nome_cliente}, NF: {nf_pedido or 'N/A'}, "
            f"Data: {data_pedido.strftime('%d/%m/%Y')}, {len(vendas_do_pedido)} item(ns).",
        )
        flash(f'Pedido completo excluído com sucesso! {len(vendas_do_pedido)} item(ns) removido(s) e {lancamentos_removidos} lançamento(s) de caixa removido(s).', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Erro ao deletar venda: {e}")
        flash('Erro ao deletar a venda. Tente novamente.', 'error')
    return redirect(url_for('vendas.listar_vendas'))


@vendas_bp.route('/venda/atualizar_status/<int:id_venda>', methods=['POST'])
def atualizar_status_venda(id_venda):
    """Alterna o status do pedido: PENDENTE ↔ PAGO. Aplica a todos os itens do grupo."""
    venda = query_tenant(Venda).filter_by(id=id_venda).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()
    _assumir_ownership_venda_orfa(venda)
    vendas_do_pedido = _vendas_do_pedido(venda)
    vendas_financeiras = [
        v for v in vendas_do_pedido
        if str(getattr(v, 'tipo_operacao', 'VENDA') or 'VENDA').upper() != 'PERDA'
    ]
    valor_total_financeiro = sum(float(v.calcular_total()) for v in vendas_financeiras)
    if not vendas_financeiras or valor_total_financeiro <= 0:
        msg_perda = 'Pedidos de PERDA/QUEBRA não geram cobrança nem movimentação no caixa.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify(ok=False, mensagem=msg_perda), 400
        flash(msg_perda, 'warning')
        return redirect(url_for('vendas.listar_vendas'))
    atual = vendas_financeiras[0].situacao if vendas_financeiras else 'PENDENTE'
    novo = 'PAGO' if atual == 'PENDENTE' else 'PENDENTE'
    # Sincroniza ``situacao`` E ``valor_pago`` em UM SÓ ponto para evitar
    # o bug histórico do badge: virar PAGO mexendo só em ``situacao`` e
    # deixar ``valor_pago=0``. Isso entupia o ``recuperar_saldos`` com
    # vendas no bucket ``PAGO_AJUSTE_VALOR_PAGO`` toda vez que o usuário
    # clicava no badge. Ao reverter para PENDENTE, zeramos ``valor_pago``
    # — o lançamento de caixa associado é deletado abaixo (``elif not
    # status_pago``), então o saldo lógico bate.
    for v in vendas_financeiras:
        v.situacao = novo
        if novo == 'PAGO':
            v.valor_pago = Decimal(str(v.calcular_total() or Decimal('0.00')))
            _garantir_valor_pago_se_pago(v)
        else:
            v.valor_pago = Decimal('0.00')
    if novo == 'PAGO':
        _propagar_quitacao_para_irmas(venda)
    # --- INTEGRAÇÃO COM CAIXA (PILOTO AUTOMÁTICO V4) ---
    lancamentos_existentes = query_tenant(LancamentoCaixa).filter(
        LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%")
    ).all()
    eh_bacalhau = any(
        (getattr(vv, 'produto', None) is not None) and
        ('BACALHAU' in str(getattr(vv.produto, 'tipo', '') or '').upper())
        for vv in vendas_do_pedido
    )
    setor_destino = 'BACALHAU' if eh_bacalhau else 'GERAL'
    status_pago = novo and novo.upper() in ('PAGO', 'CONCLUÍDO', 'PARCIAL')
    if status_pago and not lancamentos_existentes:
        cliente = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
        nome_cliente = cliente.nome_cliente if cliente else "Cliente Avulso"
        forma_pgto = request.form.get('forma_pagamento') or (request.get_json(silent=True) or {}).get('forma_pagamento', 'Dinheiro') or 'Dinheiro'
        valor_pedido = valor_total_financeiro
        forma_pgto_upper = str(forma_pgto or '').upper()
        data_venc = None
        for v in vendas_financeiras:
            dv = getattr(v, 'data_vencimento', None)
            if dv:
                data_venc = dv
                break
        if 'BOLETO' in forma_pgto_upper and data_venc:
            data_lancamento_caixa = data_venc
        else:
            data_lancamento_caixa = date.today()
        novo_lancamento = LancamentoCaixa(
            data=data_lancamento_caixa,
            descricao=f"Venda #{venda.id} - {nome_cliente}",
            tipo='ENTRADA',
            categoria='Entrada Cliente',
            forma_pagamento=forma_pgto,
            valor=valor_pedido,
            setor=setor_destino,
            usuario_id=current_user.id,
            empresa_id=empresa_id_atual(),
        )
        db.session.add(novo_lancamento)
        if 'boleto' in forma_pgto.lower():
            repasse_lanc = LancamentoCaixa(
                data=data_lancamento_caixa,
                descricao=f"Venda #{venda.id} - {nome_cliente} (Repasse Fornecedor)",
                tipo='SAIDA',
                categoria='Saída Fornecedor',
                forma_pagamento=forma_pgto,
                valor=valor_pedido,
                setor=setor_destino,
                usuario_id=current_user.id,
                empresa_id=empresa_id_atual(),
            )
            db.session.add(repasse_lanc)
    elif not status_pago and lancamentos_existentes:
        for lanc in lancamentos_existentes:
            db.session.delete(lanc)

    db.session.commit()
    limpar_cache_dashboard()
    nf = venda.nf or '-'
    _cli_nome = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
    registrar_log(
        'PAGAR', 'VENDAS',
        f"Status do pedido NF: {nf} (Cliente: {_cli_nome.nome_cliente if _cli_nome else 'N/A'}) "
        f"alterado de {atual} para {novo}.",
    )
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify(ok=True, novo_status=novo, mensagem=f'Pedido (NF: {nf}) atualizado para {novo}.')
    flash(f'Pedido (NF: {nf}) atualizado para {novo}.', 'success')
    return redirect(url_for('vendas.listar_vendas'))


@vendas_bp.route('/vendas/<int:id>/atualizar_situacao_rapida', methods=['POST'])
def atualizar_situacao_rapida(id):
    """Mudança rápida de situação via select no modal de edição.

    Aceita: PENDENTE, PAGO, PERDA.

    **NÃO aceita PARCIAL** — o estado PARCIAL é uma derivação automática
    da soma de ``LancamentoCaixa`` vs total da venda. Forçar PARCIAL
    pelo select cria venda com ``valor_pago=0`` mas ``situacao='PARCIAL'``,
    que é fisicamente impossível e quebra ``recuperar_saldos``. O fluxo
    correto para criar PARCIAL é o botão "Receber Pagamento" na listagem,
    que aceita um valor e gera o ``LancamentoCaixa``.

    Mudança PENDENTE → PAGO: cria ``LancamentoCaixa`` de ENTRADA e seta
    ``valor_pago = total``. Espelha a lógica de ``atualizar_status_venda``
    (sem iterar pelos itens do pedido — esta rota é por venda individual).

    Mudança PAGO → PENDENTE: deleta o(s) ``LancamentoCaixa`` associado(s)
    pela descrição ``Venda #N -%`` e zera ``valor_pago``.
    """
    try:
        data = request.get_json(silent=True) or {}
        nova_situacao = str(data.get('situacao') or '').strip().upper()
        if nova_situacao == 'PARCIAL':
            return jsonify({
                'status': 'erro',
                'mensagem': (
                    'Para registrar pagamento parcial, use o botão '
                    '"Receber Pagamento" na linha da venda. Ele permite '
                    'informar o valor recebido e gera o lançamento no caixa.'
                ),
            }), 400
        if nova_situacao not in ('PENDENTE', 'PAGO', 'PERDA'):
            return jsonify({'status': 'erro', 'mensagem': 'Situação inválida.'}), 400

        venda = query_tenant(Venda).filter_by(id=id).first_or_404()
        if not _usuario_pode_gerenciar_venda(venda):
            return jsonify({'status': 'erro', 'mensagem': 'Acesso negado.'}), 403
        _assumir_ownership_venda_orfa(venda)

        era_perda = linha_e_perda(venda)
        face_antes = (
            Decimal(str(venda.preco_venda or 0)) * Decimal(str(venda.quantidade_venda or 0))
        ).quantize(Decimal('0.01'))
        situacao_atual = (venda.situacao or '').strip().upper()
        venda.situacao = nova_situacao

        if nova_situacao == 'PERDA':
            # Não devolve estoque: a quebra não volta para o galpão.
            _aplicar_regra_perda(venda)
            _limpar_caixa_da_linha_perda(venda, face_antes, _vendas_do_pedido(venda))
            _aplicar_regra_perda(venda)
        elif nova_situacao == 'PAGO':
            if era_perda:
                venda.tipo_operacao = 'VENDA'
            valor_total = Decimal(str(venda.calcular_total() or Decimal('0.00')))
            venda.valor_pago = valor_total
            _garantir_valor_pago_se_pago(venda)
            if not era_perda:
                _propagar_quitacao_para_irmas(venda)
            # Cria lançamento no caixa só se ainda não existir um casando
            # ``Venda #N -%``. Evita duplicar quando o usuário alterna o
            # select PAGO → PAGO (idempotência defensiva).
            if valor_total > Decimal('0.00') and situacao_atual != 'PAGO':
                lancamentos_existentes = query_tenant(LancamentoCaixa).filter(
                    LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%")
                ).all()
                if not lancamentos_existentes:
                    cliente = query_tenant(Cliente).filter_by(id=venda.cliente_id).first()
                    nome_cliente = cliente.nome_cliente if cliente else 'Cliente Avulso'
                    forma_pgto = (
                        data.get('forma_pagamento')
                        or venda.forma_pagamento
                        or 'Dinheiro'
                    )
                    forma_pgto_upper = str(forma_pgto or '').upper()
                    data_venc = getattr(venda, 'data_vencimento', None)
                    data_lanc = data_venc if ('BOLETO' in forma_pgto_upper and data_venc) else date.today()
                    novo_lanc = LancamentoCaixa(
                        data=data_lanc,
                        descricao=f"Venda #{venda.id} - {nome_cliente}",
                        tipo='ENTRADA',
                        categoria='Entrada Cliente',
                        forma_pagamento=forma_pgto,
                        valor=valor_total,
                        usuario_id=current_user.id,
                        empresa_id=empresa_id_atual(),
                    )
                    db.session.add(novo_lanc)
                    if 'boleto' in str(forma_pgto or '').lower():
                        repasse_lanc = LancamentoCaixa(
                            data=data_lanc,
                            descricao=f"Venda #{venda.id} - {nome_cliente} (Repasse Fornecedor)",
                            tipo='SAIDA',
                            categoria='Saída Fornecedor',
                            forma_pagamento=forma_pgto,
                            valor=valor_total,
                            usuario_id=current_user.id,
                            empresa_id=empresa_id_atual(),
                        )
                        db.session.add(repasse_lanc)
        else:  # PENDENTE
            if era_perda:
                venda.tipo_operacao = 'VENDA'
            # Reabre a cobrança: deleta lançamentos da venda e zera valor_pago.
            if situacao_atual in ('PAGO', 'PARCIAL'):
                lancamentos_existentes = query_tenant(LancamentoCaixa).filter(
                    LancamentoCaixa.descricao.like(f"Venda #{venda.id} -%")
                ).all()
                for lanc in lancamentos_existentes:
                    db.session.delete(lanc)
            venda.valor_pago = Decimal('0.00')

        db.session.commit()
        limpar_cache_dashboard()
        if nova_situacao == 'PERDA' or era_perda:
            registrar_log(
                'EDITAR', 'VENDAS',
                f"Venda #{venda.id}: situação {situacao_atual or '-'} → {nova_situacao} "
                f"(operação {venda.tipo_operacao}).",
            )
        return jsonify({'status': 'sucesso'}), 200
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Falha ao atualizar situação da venda.',
            extras={'status': 'erro'},
            chave_mensagem='mensagem',
            contexto='atualizar_situacao_rapida',
        )


@vendas_bp.route('/venda/recibo/<int:id>')
def recibo_venda(id):
    """Gera recibo de venda em formato de impressão (uma página A4).
    Agrupa todos os itens do mesmo pedido (mesma lógica de _vendas_do_pedido)."""
    venda_base = query_tenant(Venda).options(
        joinedload(Venda.cliente),
        joinedload(Venda.produto),
    ).filter_by(id=id).first_or_404()
    cliente = venda_base.cliente

    vendas_pedido = _vendas_do_pedido(venda_base)
    vendas_ids = [v.id for v in vendas_pedido]
    if vendas_ids:
        itens_pedido = (
            query_tenant(Venda)
            .options(joinedload(Venda.produto))
            .filter(Venda.id.in_(vendas_ids))
            .order_by(Venda.id)
            .all()
        )
    else:
        itens_pedido = [venda_base]

    total_recibo = sum(float(v.calcular_total()) for v in itens_pedido)
    qtd_total = sum(int(v.quantidade_venda or 0) for v in itens_pedido)
    data_emissao = date.today()

    return render_template(
        'vendas/recibo.html',
        cliente=cliente,
        venda_base=venda_base,
        itens_pedido=itens_pedido,
        total_recibo=total_recibo,
        qtd_total=qtd_total,
        data_emissao=data_emissao,
    )


@vendas_bp.route('/venda/recibo/<int:id>/pdf')
def recibo_venda_pdf(id):
    """Gera recibo de venda em PDF para download direto.

    Utilizado pelo fluxo de envio via WhatsApp: o navegador baixa o arquivo
    automaticamente e o operador o anexa na conversa aberta no WhatsApp.
    Requer a biblioteca ``weasyprint`` (e as dependências de sistema pango,
    cairo e fontconfig). Em ambientes Linux instale via:
        apt-get install -y libpango-1.0-0 libpangoft2-1.0-0 libcairo2
    Em macOS via Homebrew:
        brew install pango
    """
    import re as _re

    # ── Tenta importar weasyprint ────────────────────────────────────────────
    try:
        from weasyprint import HTML as _WP_HTML  # noqa: N811
    except ImportError:
        return (
            'Geração de PDF indisponível: instale weasyprint '
            '(pip install weasyprint) e as dependências de sistema (pango).',
            501,
        )

    # ── Busca a venda e monta o contexto idêntico ao recibo HTML ────────────
    venda_base = query_tenant(Venda).options(
        joinedload(Venda.cliente),
        joinedload(Venda.produto),
    ).filter_by(id=id).first_or_404()
    cliente = venda_base.cliente

    vendas_pedido = _vendas_do_pedido(venda_base)
    vendas_ids = [v.id for v in vendas_pedido]
    if vendas_ids:
        itens_pedido = (
            query_tenant(Venda)
            .options(joinedload(Venda.produto))
            .filter(Venda.id.in_(vendas_ids))
            .order_by(Venda.id)
            .all()
        )
    else:
        itens_pedido = [venda_base]

    total_recibo = sum(float(v.calcular_total()) for v in itens_pedido)
    qtd_total = sum(int(v.quantidade_venda or 0) for v in itens_pedido)
    data_emissao = date.today()

    # ── Renderiza o template do recibo como string HTML ─────────────────────
    html_string = render_template(
        'vendas/recibo.html',
        cliente=cliente,
        venda_base=venda_base,
        itens_pedido=itens_pedido,
        total_recibo=total_recibo,
        qtd_total=qtd_total,
        data_emissao=data_emissao,
    )

    # ── Converte HTML → PDF (base_url resolve as URLs das imagens estáticas) ─
    pdf_bytes = _WP_HTML(string=html_string, base_url=request.url_root).write_pdf()

    # ── Monta nome de arquivo seguro ─────────────────────────────────────────
    nome_cliente = (
        (cliente.razao_social or '').strip()
        or (cliente.nome_cliente or '').strip()
        or 'Cliente'
    )
    nome_arquivo = f'Pedido_{id}_{nome_cliente}.pdf'
    nome_arquivo = _re.sub(r'[^\w\s\-\.]', '', nome_arquivo).replace(' ', '_')
    total_fmt = _numero_moeda_log(formatar_moeda_br(total_recibo))
    _registrar_geracao_pdf(
        f"Gerou Recibo PDF da Venda #{venda_base.id} — Cliente: {nome_cliente}, "
        f"NF: {venda_base.nf or '-'}, Total: R$ {total_fmt}."
    )

    response = make_response(pdf_bytes)
    response.headers['Content-Type'] = 'application/pdf'
    # ?inline=1 abre no visualizador nativo (Safari iOS). Sem o parâmetro,
    # o download (attachment) segue o fluxo de anexo no WhatsApp.
    inline = request.args.get('inline', '').strip().lower() in ('1', 'true', 'yes', 'sim')
    disposicao = 'inline' if inline else 'attachment'
    response.headers['Content-Disposition'] = f'{disposicao}; filename="{nome_arquivo}"'
    return response


def _numero_moeda_log(texto):
    """Tira o prefixo ``R$`` para a frase ``Total: R$ 2.850,00``."""
    bruto = str(texto or '').strip()
    if bruto.startswith('-R$ '):
        return '-' + bruto[4:]
    if bruto.startswith('R$ '):
        return bruto[3:]
    return bruto or '0,00'


def _registrar_geracao_pdf(descricao):
    """Grava GERAR_PDF sem impedir o download se o histórico falhar."""
    try:
        registrar_log('GERAR_PDF', 'VENDAS', descricao)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception('[vendas] Falha ao registrar geração de PDF')


def _erro_pdf_pedido(mensagem, status):
    resp = make_response(mensagem, status)
    resp.headers['Content-Type'] = 'text/plain; charset=utf-8'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


def _ids_brutos_pdf_pedido():
    if request.form:
        lista = request.form.getlist('ids')
        if len(lista) > 1:
            return lista
        if lista and str(lista[0]).strip():
            return lista[0]
    if request.is_json:
        corpo = request.get_json(silent=True) or {}
        if 'ids' in corpo:
            return corpo.get('ids')
    return request.args.get('ids')


def _tipo_pdf_pedido():
    tipo = (request.form.get('tipo') or '').strip()
    if not tipo and request.is_json:
        corpo = request.get_json(silent=True) or {}
        tipo = str(corpo.get('tipo') or '').strip()
    if not tipo:
        tipo = (request.args.get('tipo') or '').strip()
    return tipo.upper()[:100]


@vendas_bp.route('/vendas/pedidos-selecionados/pdf', methods=['POST'])
def pdf_pedidos_selecionados():
    """Baixa um PDF consolidado dos pedidos marcados na listagem.

    Só responde quando o tipo informado tem fornecedor com modelo PEDIDO
    na empresa logada. Perdas e itens de outro tipo ficam de fora.
    """
    try:
        ids = parse_ids_selecionados(_ids_brutos_pdf_pedido())
    except ValueError as exc:
        return _erro_pdf_pedido(str(exc), 400)
    if not ids:
        return _erro_pdf_pedido('Selecione ao menos um pedido.', 400)

    tipo_nome = _tipo_pdf_pedido()
    nomes = _nomes_fornecedores_pedido_do_tipo(tipo_nome)
    if not nomes:
        return _erro_pdf_pedido(
            'Este tipo de produto não opera no modelo Pedido.',
            400,
        )

    vendas = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente), joinedload(Venda.produto))
        .filter(Venda.id.in_(ids))
        .all()
    )
    documento = montar_documento_pedido(vendas, tipo_nome, hoje=get_hoje_brasil())
    if documento is None:
        return _erro_pdf_pedido(
            'Nenhum item de venda deste tipo para incluir no PDF. Itens de perda ficam de fora.',
            400,
        )

    try:
        from weasyprint import HTML as _WP_HTML  # noqa: N811
    except ImportError:
        return _erro_pdf_pedido(
            'Geração de PDF indisponível: instale weasyprint '
            '(pip install weasyprint) e as dependências de sistema (pango).',
            501,
        )

    empresa = getattr(current_user, 'empresa', None)
    nome_empresa = (getattr(empresa, 'nome_fantasia', None) or '').strip() or 'Menino do Alho'
    cnpj_empresa = (getattr(empresa, 'cnpj', None) or '').strip()
    try:
        html_string = render_template(
            'vendas/pedido_consolidado.html',
            nome_empresa=nome_empresa,
            cnpj_empresa=cnpj_empresa,
            fornecedores_pedido=nomes,
            documento=documento,
        )
        pdf_bytes = _WP_HTML(string=html_string, base_url=request.url_root).write_pdf()
    except Exception:
        current_app.logger.exception('Falha ao gerar PDF consolidado de pedidos')
        return _erro_pdf_pedido('Não foi possível gerar o PDF.', 500)

    nome_arquivo = nome_arquivo_pedido_pdf(documento['tipo_nome'], documento['data_emissao'])
    resumo_clientes = linhas_resumo_clientes_pdf(vendas, documento['tipo_nome']) or '—'
    valor_total_fmt = _numero_moeda_log(documento.get('valor_fmt'))
    _registrar_geracao_pdf(
        f"Gerou Pedido PDF ({nome_arquivo}) — {documento['pedidos']} pedido(s), "
        f"{documento['quantidade']} cx, Total: R$ {valor_total_fmt} | "
        f"Cliente(s): {resumo_clientes}."
    )
    response = make_response(pdf_bytes)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Content-Disposition'] = (
        f'attachment; filename="{nome_arquivo}"; '
        f"filename*=UTF-8''{urllib.parse.quote(nome_arquivo)}"
    )
    return response


@vendas_bp.route('/logistica/remanejo')
def logistica_remanejo():
    """Gera documento de remanejo para impressão (sem canhoto).

    Recebe uma lista de IDs de vendas via query string ``ids=1,2,3``.
    Agrupa cada ID pelo seu pedido (cliente + data + NF) e renderiza
    um template limpo — uma seção por pedido, sem segunda via.
    """
    ids_raw = request.args.get('ids', '').strip()
    if not ids_raw:
        return 'Nenhum pedido informado.', 400

    try:
        ids = [int(x) for x in ids_raw.split(',') if x.strip().lstrip('-').isdigit()]
    except ValueError:
        return 'IDs inválidos.', 400

    if not ids:
        return 'Nenhum ID válido informado.', 400

    vendas = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente), joinedload(Venda.produto))
        .filter(Venda.id.in_(ids))
        .order_by(Venda.data_venda.asc(), Venda.id.asc())
        .all()
    )

    if not vendas:
        return 'Nenhuma venda encontrada para os IDs informados.', 404

    # Agrupa vendas em pedidos (cliente + data + NF)
    from collections import OrderedDict

    pedidos_dict = OrderedDict()
    for v in vendas:
        cliente = v.cliente
        if not cliente:
            continue
        cnpj = (cliente.cnpj or '').strip()
        is_cf = cnpj in ('0', '00000000000000', '')
        data_norm = v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda
        if is_cf:
            key = (v.cliente_id, data_norm)
        else:
            key = (v.cliente_id, (v.nf or '').strip(), data_norm)

        if key not in pedidos_dict:
            pedidos_dict[key] = {
                'venda_base': v,
                'cliente': cliente,
                'vendas': [],
                'data_emissao': date.today(),
            }
        pedidos_dict[key]['vendas'].append(v)

    # Calcula total por pedido
    pedidos = []
    for entry in pedidos_dict.values():
        entry['total'] = sum(float(v.calcular_total()) for v in entry['vendas'])
        pedidos.append(entry)

    return render_template('vendas/remanejo.html', pedidos=pedidos, now=date.today())


@vendas_bp.route('/api/pedidos')
def api_pedidos():
    """Lista pedidos recentes para o modal Vincular à Venda.
    Retorna id, label e campos para o autocomplete."""
    vendas = query_tenant(Venda).order_by(Venda.id.desc()).limit(200).all()
    seen = set()
    pedidos = []
    for v in vendas:
        cnpj = (v.cliente.cnpj or '').strip()
        is_cf = cnpj in ('0', '00000000000000', '')
        d = v.data_venda.date() if hasattr(v.data_venda, 'date') else v.data_venda
        key = (v.cliente_id, d) if is_cf else (v.cliente_id, (v.nf or '').strip(), d)
        if key in seen:
            continue
        seen.add(key)
        cliente_nome = v.cliente.nome_cliente or ''
        nf = (v.nf or '').strip() or 'S/N'
        data_formatada = d.strftime('%d/%m/%Y') if d else ''
        try:
            valor_num = float(v.calcular_total())
        except Exception:
            valor_num = 0.0
        valor = f"{valor_num:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
        label = f"{cliente_nome} | NF: {nf} | {data_formatada} | R$ {valor}"
        pedidos.append({
            'id': v.id,
            'label': label,
            'cliente_nome': cliente_nome,
            'nf': nf,
            'data_formatada': data_formatada,
            'valor': valor,
            'caminho_boleto': (v.caminho_boleto or '').strip() or None,
            'caminho_nf': (v.caminho_nf or '').strip() or None,
        })
    return jsonify(pedidos=pedidos)


def _nf_chave_doc(nf):
    """Normaliza número de NF para comparação (``0007`` ≡ ``7``)."""
    from services.faturadora import nf_normalizada
    s = (nf or '').strip()
    if not s or s == '-':
        return ''
    return nf_normalizada(s)


def _caminho_em_branco(caminho):
    """True se o campo estiver None, vazio ou só espaços."""
    return not (caminho or '').strip()


def _documento_existe_para_caminho(caminho):
    """True se existir Documento do tenant apontando para este caminho/URL."""
    c = (caminho or '').strip()
    if not c:
        return False
    return query_documentos_tenant().filter(
        or_(
            Documento.caminho_arquivo == c,
            Documento.url_arquivo == c,
        )
    ).limit(1).first() is not None


def _documento_serve_raiz_cliente(doc, venda_atual, raiz_atual):
    """True se o PDF pode ser copiado para uma venda desta raiz de CNPJ.

    Se o OCR extraiu CNPJ de destinatário/pagador e a venda alvo tem raiz
    real, exige coincidência (impede clonar NF/boleto de outro cliente).
    Documento já ligado a uma venda só serve se essa venda for do mesmo
    tenant e da mesma raiz (matriz/filial). Órfão sem CNPJ no PDF permanece
    elegível quando a faturadora já foi validada à parte.
    """
    from services.faturadora import raiz_cnpj_valida

    raiz_doc = raiz_cnpj_valida(getattr(doc, 'cnpj', None))
    raiz_alvo = (raiz_atual or '').strip()
    if raiz_doc and raiz_alvo and not raiz_alvo.startswith('SEM_CNPJ'):
        if raiz_doc != raiz_alvo:
            return False

    vid = getattr(doc, 'venda_id', None)
    if not vid:
        return True
    if vid == getattr(venda_atual, 'id', None):
        return True
    dona = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente))
        .filter_by(id=vid)
        .first()
    )
    if dona is None:
        return False
    if getattr(dona, 'empresa_id', None) != getattr(venda_atual, 'empresa_id', None):
        return False
    return obter_raiz_cnpj_cliente(dona) == raiz_atual


def _documento_serve_faturadora(doc, fat_atual, conflito_fat):
    """True se o PDF pode ser copiado para uma venda desta faturadora.

    Venda dona do arquivo manda. Sem dono, usa emitente/arquivo. Sem
    emitente e com a NF em mais de uma faturadora, recusa.
    """
    if getattr(doc, 'venda_id', None):
        dona = query_tenant(Venda).filter_by(id=doc.venda_id).first()
        if dona is not None:
            return normalizar_empresa_faturadora(dona.empresa_faturadora) == fat_atual
    fat_doc = identificar_faturadora_documento(
        razao_social=getattr(doc, 'razao_social', None),
        nome_arquivo=(getattr(doc, 'caminho_arquivo', None) or getattr(doc, 'url_arquivo', None)),
        cnpj=getattr(doc, 'cnpj', None),
    )
    if fat_doc:
        return fat_doc == fat_atual
    return not conflito_fat


def _tipo_confirmado_caminho(caminho, tipo_coluna, origem):
    """Relê o PDF e devolve BOLETO ou NOTA_FISCAL antes de copiar o caminho.

    Um boleto gravado por engano em ``caminho_nf`` não é clonado como nota.
    """
    from app import _resolver_tipo_vinculo
    c = (caminho or '').strip()
    declarado = tipo_coluna
    if c:
        doc = query_documentos_tenant().filter(
            or_(
                Documento.caminho_arquivo == c,
                Documento.url_arquivo == c,
            )
        ).first()
        if doc is not None and (doc.tipo or '').strip():
            declarado = doc.tipo
    tipo, _motivo = _resolver_tipo_vinculo(
        caminho=c or None,
        tipo_declarado=declarado,
        nome_arquivo=os.path.basename(c) if c else None,
        origem=origem,
    )
    if tipo in ('BOLETO', 'NOTA_FISCAL'):
        return tipo
    return 'BOLETO' if (declarado or '').strip().upper() == 'BOLETO' else 'NOTA_FISCAL'


def _precisa_clonar_caminho(caminho):
    """Precisa clonar se estiver em branco OU for caminho órfão (sem Documento).

    A listagem de vendas só exibe ícone ativo quando há Documento correspondente;
    caminhos órfãos aparecem como ícone cinza, mas o campo no banco não está None.
    """
    if _caminho_em_branco(caminho):
        return True
    return not _documento_existe_para_caminho(caminho)


@vendas_bp.route('/api/vendas/sincronizar_transferencias', methods=['POST'])
def sincronizar_transferencias():
    """Copia ``caminho_nf`` e ``caminho_boleto`` entre pedidos de transferência.

    Mesmo tenant, mesma NF normalizada, mesma faturadora e mesma raiz de
    CNPJ, com 2 ou 3 pedidos. Reutiliza a string já salva. Não desfaz
    desvínculo manual. Responde JSON e só grava se algum campo mudou.
    """
    vendas = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente))
        .filter(
            Venda.nf.isnot(None),
            Venda.nf != '',
            Venda.nf != '-',
        )
        .all()
    )
    try:
        alterou = sincronizar_lista_por_grupos(vendas)
        if alterou:
            db.session.commit()
            limpar_cache_dashboard()
        else:
            db.session.rollback()
    except Exception:
        db.session.rollback()
        current_app.logger.error(
            '[sincronizar_transferencias] Falha ao compartilhar NF/boleto',
            exc_info=True,
        )
        return jsonify({
            'ok': False,
            'atualizado': False,
            'mensagem': 'Não foi possível sincronizar os documentos da transferência.',
        }), 500
    return jsonify({
        'ok': True,
        'atualizado': bool(alterou),
        'mensagem': (
            'Documentos de transferência sincronizados.'
            if alterou
            else 'Nenhuma referência precisava ser copiada.'
        ),
    })


@vendas_bp.route('/api/vendas/<int:id>/clonar_documentos', methods=['POST'])
def clonar_documentos_por_nf(id):
    """Copia ``caminho_nf`` / ``caminho_boleto`` de outra venda com a mesma NF.

    Exige a mesma empresa faturadora, a mesma raiz de CNPJ do cliente
    (8 primeiros dígitos, matriz/filial) e o mesmo tenant
    (via ``query_tenant``). NF 7804 da DESTAK não copia o PDF da PATY,
    e a mesma NF de outra empresa (raiz de CNPJ diferente) também não.

    Campos reais no modelo: ``caminho_nf`` e ``caminho_boleto``
    (não existem ``arquivo_nf`` / ``arquivo_boleto``).
    """
    venda_atual = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente))
        .filter_by(id=id)
        .first()
    )
    if not venda_atual:
        return jsonify({
            'ok': False,
            'status': 'error',
            'mensagem': 'Venda não encontrada ou sem número de NF cadastrado.',
            'error': 'Venda não encontrada ou sem número de NF cadastrado.',
        }), 400

    if not _usuario_pode_gerenciar_venda(venda_atual):
        return _resposta_sem_permissao()

    nf_raw = (venda_atual.nf or '').strip()
    nf_chave = _nf_chave_doc(nf_raw)
    if not nf_chave:
        return jsonify({
            'ok': False,
            'status': 'error',
            'mensagem': 'Venda não encontrada ou sem número de NF cadastrado.',
            'error': 'Venda não encontrada ou sem número de NF cadastrado.',
        }), 400

    precisa_nf = _precisa_clonar_caminho(venda_atual.caminho_nf)
    precisa_boleto = _precisa_clonar_caminho(venda_atual.caminho_boleto)
    if not precisa_nf and not precisa_boleto:
        return jsonify({
            'ok': False,
            'status': 'warning',
            'mensagem': 'Este pedido já possui NF e Boleto válidos vinculados.',
            'error': 'Este pedido já possui NF e Boleto válidos vinculados.',
        }), 400
    # Se só um tipo já está ok, continua buscando apenas o que falta
    # (NF e boleto podem coexistir — não bloqueia o outro).

    # Busca outras vendas do tenant com NF preenchida e ao menos um caminho.
    candidatas = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente))
        .filter(
            Venda.id != venda_atual.id,
            Venda.nf.isnot(None),
            Venda.nf != '',
            Venda.nf != '-',
        )
        .order_by(desc(Venda.id))
        .all()
    )
    _fat_atual = normalizar_empresa_faturadora(venda_atual.empresa_faturadora)
    _raiz_atual = obter_raiz_cnpj_cliente(venda_atual)
    _eid_atual = getattr(venda_atual, 'empresa_id', None)
    mesmo_nf = [v for v in candidatas if _nf_chave_doc(v.nf) == nf_chave]
    conflito_fat = any(
        normalizar_empresa_faturadora(v.empresa_faturadora) != _fat_atual
        for v in mesmo_nf
    )
    outras_vendas = [
        v for v in mesmo_nf
        if normalizar_empresa_faturadora(v.empresa_faturadora) == _fat_atual
        and obter_raiz_cnpj_cliente(v) == _raiz_atual
        and getattr(v, 'empresa_id', None) == _eid_atual
    ]

    cn_fonte = None
    cb_fonte = None
    fonte_id = None
    venc_fonte = None

    for outra in outras_vendas:
        outra_cn = (outra.caminho_nf or '').strip()
        outra_cb = (outra.caminho_boleto or '').strip()

        if outra_cn and _documento_existe_para_caminho(outra_cn):
            tipo_cn = _tipo_confirmado_caminho(outra_cn, 'NOTA_FISCAL', 'clonar_documentos')
            if tipo_cn == 'BOLETO':
                if precisa_boleto and not cb_fonte:
                    cb_fonte = outra_cn
                    fonte_id = fonte_id or outra.id
                    if outra.data_vencimento and not venc_fonte:
                        venc_fonte = outra.data_vencimento
            elif precisa_nf and not cn_fonte:
                cn_fonte = outra_cn
                fonte_id = outra.id

        if outra_cb and _documento_existe_para_caminho(outra_cb):
            tipo_cb = _tipo_confirmado_caminho(outra_cb, 'BOLETO', 'clonar_documentos')
            if tipo_cb == 'NOTA_FISCAL':
                if precisa_nf and not cn_fonte:
                    cn_fonte = outra_cb
                    fonte_id = fonte_id or outra.id
            elif precisa_boleto and not cb_fonte:
                cb_fonte = outra_cb
                fonte_id = fonte_id or outra.id
                if outra.data_vencimento and not venc_fonte:
                    venc_fonte = outra.data_vencimento

        if (not precisa_nf or cn_fonte) and (not precisa_boleto or cb_fonte):
            break

    # Fallback: Documento.numero_nf (PDF já processado, mesmo sem venda fonte).
    if (precisa_nf and not cn_fonte) or (precisa_boleto and not cb_fonte):
        docs_candidatos = (
            query_documentos_tenant()
            .filter(
                Documento.numero_nf.isnot(None),
                Documento.numero_nf != '',
                or_(
                    and_(Documento.caminho_arquivo.isnot(None), Documento.caminho_arquivo != ''),
                    and_(Documento.url_arquivo.isnot(None), Documento.url_arquivo != ''),
                ),
            )
            .order_by(desc(Documento.id))
            .limit(300)
            .all()
        )
        for doc in docs_candidatos:
            if _nf_chave_doc(doc.numero_nf) != nf_chave:
                continue
            if not _documento_serve_faturadora(doc, _fat_atual, conflito_fat):
                continue
            if not _documento_serve_raiz_cliente(doc, venda_atual, _raiz_atual):
                continue
            caminho_doc = (doc.url_arquivo or doc.caminho_arquivo or '').strip()
            if not caminho_doc:
                continue
            tipo = (doc.tipo or '').strip().upper()
            tipo_real = _tipo_confirmado_caminho(
                caminho_doc,
                'BOLETO' if tipo == 'BOLETO' else 'NOTA_FISCAL',
                'clonar_documentos',
            )
            if tipo_real == 'BOLETO':
                if precisa_boleto and not cb_fonte:
                    cb_fonte = caminho_doc
                    fonte_id = fonte_id or getattr(doc, 'venda_id', None)
                    if getattr(doc, 'data_vencimento', None) and not venc_fonte:
                        venc_fonte = doc.data_vencimento
            elif precisa_nf and not cn_fonte:
                cn_fonte = caminho_doc
                fonte_id = fonte_id or getattr(doc, 'venda_id', None)
            if (not precisa_nf or cn_fonte) and (not precisa_boleto or cb_fonte):
                break

    if not cn_fonte and not cb_fonte:
        return jsonify({
            'ok': False,
            'success': False,
            'status': 'warning',
            'mensagem': (
                f'Nenhum arquivo de NF ou Boleto encontrado para a nota {nf_raw!r}'
                f' da faturadora {_fat_atual or "sem faturadora"}'
                f' no mesmo grupo de CNPJ (matriz/filial). '
                f'Verifique se outro pedido desta mesma faturadora e da mesma '
                f'raiz de CNPJ já possui documentos anexados.'
            ),
            'error': (
                f'Nenhum arquivo de NF ou Boleto encontrado para a nota {nf_raw!r}'
                f' da faturadora {_fat_atual or "sem faturadora"}'
                f' no mesmo grupo de CNPJ (matriz/filial). '
                f'Verifique se outro pedido desta mesma faturadora e da mesma '
                f'raiz de CNPJ já possui documentos anexados.'
            ),
        }), 400

    alvos = list(_vendas_do_pedido(venda_atual) or [])
    ids_alvos = {getattr(a, 'id', None) for a in alvos}
    if venda_atual.id not in ids_alvos:
        alvos.insert(0, venda_atual)

    # Cascata: outras vendas do tenant com a mesma NF, a mesma faturadora
    # e a mesma raiz de CNPJ do cliente (matriz/filial). ``outras_vendas``
    # já foi filtrada por esses três fatores e pelo ``empresa_id``.
    # Só propaga quando o grupo tem 2 ou 3 pedidos distintos.
    irmas_clone = [outra for outra in outras_vendas if outra.id not in ids_alvos]
    _grupo_clone = [venda_atual, *irmas_clone]
    if grupo_dentro_limite_transferencia(_grupo_clone):
        for outra in irmas_clone:
            alvos.append(outra)
            ids_alvos.add(outra.id)
    elif qtd_pedidos_transferencia(_grupo_clone) > 3:
        current_app.logger.info(
            "[clonar_documentos] NF %s: cascata não aplicada "
            "(grupo acima de 3 pedidos, raiz de CNPJ %s).",
            nf_raw,
            _raiz_atual,
        )

    arquivos_copiados = 0
    copiou_nf = False
    copiou_boleto = False

    from app import _gravar_caminhos_documento
    for alvo in alvos:
        if cn_fonte and _precisa_clonar_caminho(alvo.caminho_nf):
            _gravar_caminhos_documento([alvo], 'NOTA_FISCAL', cn_fonte)
            arquivos_copiados += 1
            copiou_nf = True
        if cb_fonte and _precisa_clonar_caminho(alvo.caminho_boleto):
            _gravar_caminhos_documento(
                [alvo],
                'BOLETO',
                cb_fonte,
                data_vencimento=venc_fonte if not alvo.data_vencimento else None,
                ler_vencimento=not alvo.data_vencimento and venc_fonte is None,
            )
            arquivos_copiados += 1
            copiou_boleto = True

    if arquivos_copiados <= 0:
        return jsonify({
            'ok': False,
            'success': False,
            'status': 'warning',
            'mensagem': (
                f'Documento(s) localizado(s) para a NF {nf_raw!r}, mas esta venda '
                f'já possui todos os campos preenchidos — nenhuma cópia foi necessária.'
            ),
            'error': (
                f'Documento(s) localizado(s) para a NF {nf_raw!r}, mas esta venda '
                f'já possui todos os campos preenchidos — nenhuma cópia foi necessária.'
            ),
        }), 400

    # Marca Documentos órfãos da mesma NF/path para saírem da fila de Recém-Chegados.
    if copiou_nf:
        _sincronizar_documentos_pendentes_apos_vinculo(
            venda_atual, 'NOTA_FISCAL', path=cn_fonte, numero_nf=nf_raw,
        )
    if copiou_boleto:
        _sincronizar_documentos_pendentes_apos_vinculo(
            venda_atual, 'BOLETO', path=cb_fonte, numero_nf=nf_raw,
        )

    herdar_documentos_transferencia(alvos)
    db.session.commit()
    limpar_cache_dashboard()
    mensagem = f'Sucesso! {arquivos_copiados} arquivo(s) copiado(s).'
    registrar_log(
        'EDITAR',
        'VENDAS',
        f'Clonagem de documentos por NF {nf_raw}: venda {venda_atual.id} '
        f'← fonte={fonte_id} (nf={copiou_nf}, boleto={copiou_boleto})',
    )
    return jsonify({
        'ok': True,
        'status': 'success',
        'mensagem': mensagem,
        'message': mensagem,
        'fonte_id': fonte_id,
        'copiou_nf': copiou_nf,
        'copiou_boleto': copiou_boleto,
        'arquivos_copiados': arquivos_copiados,
    })


_NF_NUMERO_VAZIO = frozenset({'', '-', 'none', 'null', '0', '0.0', 'n/a', 's/n'})


def _nf_numero_vazio(valor) -> bool:
    return str(valor or '').strip().lower() in _NF_NUMERO_VAZIO


def _tipo_declarado_upload_manual(tipo_documento):
    """``nf`` ou ``boleto`` fixam o tipo declarado; vazio segue o classificador."""
    bruto = str(tipo_documento or '').strip().lower().replace('-', '_').replace(' ', '_')
    if bruto in ('nf', 'nota', 'nota_fiscal', 'nfe', 'danfe'):
        return 'NOTA_FISCAL'
    if bruto in ('boleto', 'boletos'):
        return 'BOLETO'
    return None


@vendas_bp.route('/api/vendas/<int:id>/upload_manual_nf', methods=['POST'])
def upload_manual_nf(id):
    """Recebe um PDF na linha da venda e grava na coluna do tipo confirmado.

    ``tipo_documento=nf`` ou ``boleto`` (botão específico) entra como tipo
    declarado: evidência forte do PDF ainda corrige a coluna, e sem evidência
    forte vale o botão clicado. Sem o parâmetro, o classificador decide e
    prioriza boleto antes de DANFE. Layout não reconhecido continua como NF.

    Boleto atualiza ``caminho_boleto``, ``data_vencimento`` e ``prazo_dias``.
    Nota fiscal atualiza ``caminho_nf`` e, se a venda estiver sem número,
    preenche ``venda.nf`` com o valor lido no PDF.
    """
    from app import _gravar_caminhos_documento, _processar_pdf, _resolver_tipo_vinculo

    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()

    arquivo = request.files.get('file')
    if not arquivo or arquivo.filename == '':
        return jsonify({'status': 'error', 'mensagem': 'Nenhum arquivo enviado.'}), 400

    nome_original = secure_filename(arquivo.filename or '')
    if not nome_original.lower().endswith('.pdf'):
        return jsonify({'status': 'error', 'mensagem': 'Apenas arquivos PDF são aceitos.'}), 400

    tipo_declarado = _tipo_declarado_upload_manual(request.form.get('tipo_documento'))

    # ── Montar caminho de destino ──────────────────────────────────────────
    import shutil
    import uuid as _uuid_mod
    sufixo = _uuid_mod.uuid4().hex[:8]
    nome_base, _ = os.path.splitext(nome_original)
    nome_final = f"{nome_base}_{sufixo}.pdf"

    pasta_nfs = os.path.join(current_app.root_path, 'documentos_entrada', 'notas_fiscais')
    os.makedirs(pasta_nfs, exist_ok=True)

    caminho_absoluto = os.path.join(pasta_nfs, nome_final)
    try:
        arquivo.save(caminho_absoluto)
    except Exception as exc:
        current_app.logger.error(f'[upload_manual_nf] Erro ao salvar arquivo: {exc}')
        return jsonify({'status': 'error', 'mensagem': 'Falha ao salvar o arquivo no servidor.'}), 500

    tipo_final, motivo_tipo = _resolver_tipo_vinculo(
        caminho=caminho_absoluto,
        tipo_declarado=tipo_declarado,
        nome_arquivo=nome_final,
        origem='upload_manual_nf',
    )
    if tipo_final not in ('BOLETO', 'NOTA_FISCAL'):
        tipo_final = 'NOTA_FISCAL'
    subpasta = 'boletos' if tipo_final == 'BOLETO' else 'notas_fiscais'
    if tipo_final == 'BOLETO':
        pasta_boletos = os.path.join(current_app.root_path, 'documentos_entrada', 'boletos')
        os.makedirs(pasta_boletos, exist_ok=True)
        destino = os.path.join(pasta_boletos, nome_final)
        try:
            shutil.move(caminho_absoluto, destino)
            caminho_absoluto = destino
        except Exception as exc_move:
            current_app.logger.warning(
                '[upload_manual_nf] Não foi possível mover o boleto para a pasta de boletos: %s',
                exc_move,
            )
            subpasta = 'notas_fiscais'
    caminho_relativo = os.path.join('documentos_entrada', subpasta, nome_final)

    dados_pdf = {}
    try:
        dados_pdf = _processar_pdf(caminho_absoluto, tipo_final) or {}
    except Exception as exc_pdf:
        current_app.logger.warning(
            '[upload_manual_nf] Falha ao ler o PDF (%s): %s',
            tipo_final,
            exc_pdf,
        )
    if not isinstance(dados_pdf, dict):
        dados_pdf = {}
    data_vencimento = dados_pdf.get('data_vencimento') if tipo_final == 'BOLETO' else None
    numero_nf_ocr = str(dados_pdf.get('numero_nf') or '').strip()
    if _nf_numero_vazio(numero_nf_ocr) or len(numero_nf_ocr) > 50:
        numero_nf_ocr = None

    # ── Upload opcional para Cloudinary ───────────────────────────────────
    url_nuvem = None
    public_id_nuvem = None
    _cloudinary_ok = bool(
        os.environ.get('CLOUDINARY_URL')
        or current_app.config.get('CLOUDINARY_URL')
        or (current_app.config.get('CLOUDINARY_CLOUD_NAME') and current_app.config.get('CLOUDINARY_API_KEY'))
    )
    if _cloudinary_ok:
        try:
            import cloudinary.uploader as _cld_uploader
            _TIMEOUT = current_app.config.get('EXTERNAL_TIMEOUT', 30)
            res_cld = _cld_uploader.upload(
                caminho_absoluto,
                folder=f'menino_do_alho/{subpasta}',
                resource_type='raw',
                timeout=_TIMEOUT,
            )
            url_nuvem = res_cld.get('secure_url') or res_cld.get('url')
            public_id_nuvem = res_cld.get('public_id')
        except Exception as exc_cld:
            current_app.logger.warning(f'[upload_manual_nf] Upload Cloudinary falhou (mantendo cópia local): {exc_cld}')

    # Preferir URL da nuvem como caminho persistido; fallback para path relativo
    path_persistido = url_nuvem or caminho_relativo

    # ── Persistir Documento e vincular ao pedido ───────────────────────────
    try:
        vendas_pedido = _vendas_do_pedido(venda) or [venda]

        empresa_id = getattr(venda, 'empresa_id', None)
        usuario_id = current_user.id if current_user.is_authenticated else None

        nf_preenchida_agora = None
        if tipo_final == 'NOTA_FISCAL' and numero_nf_ocr:
            for vv in vendas_pedido:
                if _nf_numero_vazio(getattr(vv, 'nf', None)):
                    vv.nf = numero_nf_ocr
                    nf_preenchida_agora = numero_nf_ocr

        nf_venda = None if _nf_numero_vazio(getattr(venda, 'nf', None)) else str(venda.nf).strip()
        nf_documento = nf_venda or numero_nf_ocr
        documento = Documento(
            caminho_arquivo=caminho_relativo,
            url_arquivo=url_nuvem,
            public_id=public_id_nuvem,
            tipo=tipo_final,
            numero_nf=nf_documento,
            nf_extraida=numero_nf_ocr or nf_documento,
            data_vencimento=data_vencimento if tipo_final == 'BOLETO' else None,
            venda_id=venda.id,
            usuario_id=usuario_id,
            empresa_id=empresa_id,
        )
        db.session.add(documento)
        db.session.flush()  # garante documento.id antes do commit

        _gravar_caminhos_documento(
            vendas_pedido,
            tipo_final,
            path_persistido,
            data_vencimento=data_vencimento if tipo_final == 'BOLETO' else None,
            ler_vencimento=tipo_final == 'BOLETO' and data_vencimento is None,
        )
        herdar_documentos_transferencia(vendas_pedido)

        _sincronizar_documentos_pendentes_apos_vinculo(
            venda,
            tipo_final,
            path=path_persistido,
            numero_nf=nf_venda or getattr(documento, 'numero_nf', None),
        )

        db.session.commit()
        limpar_cache_dashboard()
        rotulo = 'boleto' if tipo_final == 'BOLETO' else 'NF'
        extra_nf = f' NF preenchida={nf_preenchida_agora}.' if nf_preenchida_agora else ''
        registrar_log(
            'EDITAR',
            'VENDAS',
            f'Upload manual de {rotulo} para venda#{id}: {nome_final}.{extra_nf} Motivo: {motivo_tipo}',
        )
    except Exception as exc_db:
        db.session.rollback()
        # Limpar arquivo salvo para não deixar lixo no disco
        try:
            os.remove(caminho_absoluto)
        except OSError:
            pass
        current_app.logger.error(f'[upload_manual_nf] Erro ao salvar no banco: {exc_db}')
        return jsonify({'status': 'error', 'mensagem': 'Falha ao registrar o documento no banco de dados.'}), 500

    tem_caminho_nf = any((getattr(vv, 'caminho_nf', None) or '').strip() for vv in vendas_pedido)
    tem_caminho_boleto = any((getattr(vv, 'caminho_boleto', None) or '').strip() for vv in vendas_pedido)
    tem_numero_nf = any(not _nf_numero_vazio(getattr(vv, 'nf', None)) for vv in vendas_pedido)
    pedido_resp = {
        'forma_pagamento': getattr(venda, 'forma_pagamento', None),
        'situacao': getattr(venda, 'situacao', None),
        'empresa_faturadora': getattr(venda, 'empresa_faturadora', None),
        'nf': getattr(venda, 'nf', None),
        'caminho_nf': getattr(venda, 'caminho_nf', None),
        'caminho_boleto': getattr(venda, 'caminho_boleto', None),
        'vendas': vendas_pedido,
    }
    pendencia = texto_pendencia_documental(pedido_resp)
    dv = getattr(venda, 'data_vencimento', None)
    if hasattr(dv, 'isoformat'):
        dv_iso = dv.isoformat()
    elif dv:
        dv_iso = str(dv)
    else:
        dv_iso = None

    if tipo_final == 'BOLETO':
        mensagem = 'Boleto vinculado ao pedido.'
        if hasattr(dv, 'strftime'):
            mensagem = f'Boleto vinculado ao pedido. Vencimento {dv.strftime("%d/%m/%Y")}.'
    else:
        mensagem = 'Nota fiscal vinculada ao pedido.'
        if nf_preenchida_agora:
            mensagem = f'Nota fiscal vinculada ao pedido. Número {nf_preenchida_agora} preenchido automaticamente.'
    if pendencia is None and tem_caminho_boleto and (tem_caminho_nf or tem_numero_nf):
        mensagem = mensagem.rstrip('.') + '. NF e boleto vinculados.'

    return jsonify({
        'status': 'success',
        'ok': True,
        'mensagem': mensagem,
        'arquivo': nome_final,
        'tipo': 'boleto' if tipo_final == 'BOLETO' else 'nf',
        'nf': None if _nf_numero_vazio(getattr(venda, 'nf', None)) else str(venda.nf).strip(),
        'tem_nf': bool(tem_caminho_nf or tem_numero_nf),
        'tem_caminho_nf': bool(tem_caminho_nf),
        'tem_boleto': bool(tem_caminho_boleto),
        'data_vencimento': dv_iso,
        'prazo_dias': getattr(venda, 'prazo_dias', None),
        'pendencia_documental': pendencia,
        'documentos_completos': pendencia is None,
    })


@vendas_bp.route('/api/vendas/<int:id>/desvincular/<tipo_documento>', methods=['POST'])
def desvincular_documento_rapido(id, tipo_documento):
    """Desvincula NF ou boleto de um pedido (todas as linhas do agrupamento).

    ``tipo_documento``: ``nf`` | ``boleto``.
    Limpa ``caminho_nf`` / ``caminho_boleto`` (+ ``data_vencimento`` no boleto)
    só neste pedido e marca a herança como bloqueada, para a listagem não
    recolocar o arquivo. Se outro pedido de transferência ainda aponta
    para o mesmo caminho, o ``Documento`` passa a referir esse pedido e
    o arquivo no Cloudinary/disco não é apagado. O número da NF permanece.
    """
    tipo_raw = (tipo_documento or '').strip().lower()
    if tipo_raw not in ('nf', 'boleto'):
        return jsonify({
            'status': 'error',
            'ok': False,
            'mensagem': 'Tipo inválido. Use nf ou boleto.',
        }), 400

    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()

    is_boleto = tipo_raw == 'boleto'
    tipos_doc = ['BOLETO'] if is_boleto else ['NF', 'NOTA_FISCAL']

    try:
        vendas_pedido = _vendas_do_pedido(venda)
        caminhos_alvo = set()
        for vv in vendas_pedido:
            if is_boleto:
                cb = (vv.caminho_boleto or '').strip()
                if cb:
                    caminhos_alvo.add(cb)
            else:
                cn = (vv.caminho_nf or '').strip()
                if cn:
                    caminhos_alvo.add(cn)

        venda_ids_pedido = [v.id for v in vendas_pedido]
        docs_q = query_documentos_tenant().filter(Documento.tipo.in_(tipos_doc))
        if venda_ids_pedido and caminhos_alvo:
            docs_q = docs_q.filter(or_(
                Documento.venda_id.in_(venda_ids_pedido),
                Documento.caminho_arquivo.in_(list(caminhos_alvo)),
                Documento.url_arquivo.in_(list(caminhos_alvo)),
            ))
        elif venda_ids_pedido:
            docs_q = docs_q.filter(Documento.venda_id.in_(venda_ids_pedido))
        elif caminhos_alvo:
            docs_q = docs_q.filter(or_(
                Documento.caminho_arquivo.in_(list(caminhos_alvo)),
                Documento.url_arquivo.in_(list(caminhos_alvo)),
            ))
        else:
            docs_q = docs_q.filter(False)

        documentos_afetados = docs_q.all()
        marcar_heranca_bloqueada(vendas_pedido, 'boleto' if is_boleto else 'nf')

        for vv in vendas_pedido:
            if is_boleto:
                vv.caminho_boleto = None
                vv.data_vencimento = None
            else:
                vv.caminho_nf = None

        db.session.flush()
        realocar_documentos_compartilhados(
            documentos_afetados,
            getattr(venda, 'empresa_id', None),
        )

        db.session.commit()
        limpar_cache_dashboard()
        nomes_arquivo = []
        for doc in documentos_afetados:
            bruto = (doc.caminho_arquivo or doc.url_arquivo or '').strip()
            nome_arq = os.path.basename(bruto) if bruto else f'documento #{doc.id}'
            if nome_arq and nome_arq not in nomes_arquivo:
                nomes_arquivo.append(nome_arq)
        arquivo = ', '.join(nomes_arquivo) if nomes_arquivo else 'nenhum arquivo localizado'
        nome_cli_desv = (
            venda.cliente.nome_cliente
            if venda.cliente and (venda.cliente.nome_cliente or '').strip()
            else (getattr(venda, 'cliente_avulso', None) or '—')
        )
        registrar_log(
            'DESVINCULAR',
            'DOCUMENTOS',
            (
                f"Desvinculou {'boleto' if is_boleto else 'NF'} da Venda #{venda.id}. "
                f"Arquivo: {arquivo}. Cliente: {nome_cli_desv}."
            ),
        )
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Erro ao desvincular documento.',
            chave_mensagem='mensagem',
            contexto='desvincular_documento_rapido',
        )

    return jsonify({
        'status': 'success',
        'ok': True,
        'mensagem': (
            'Boleto desvinculado do pedido.'
            if is_boleto
            else 'Nota fiscal desvinculada do pedido.'
        ),
        'tipo': tipo_raw,
        'removidos': len(documentos_afetados),
    })


@vendas_bp.route('/vendas/deletar_massa', methods=['POST'])
def vendas_deletar_massa():
    """Exclusão em massa de vendas. Recebe JSON { ids: [1,2,...] }.
    Deleta em uma transação e restaura estoque."""
    data = request.get_json(silent=True) or {}
    ids = data.get('ids', [])
    if not ids:
        return jsonify({'ok': False, 'mensagem': 'Nenhum ID informado.'}), 400
    try:
        ids = list({int(x) for x in ids if x is not None})
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'mensagem': 'IDs inválidos.'}), 400
    if not ids:
        return jsonify({'ok': False, 'mensagem': 'Nenhum ID informado.'}), 400
    vendas = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente), joinedload(Venda.produto))
        .filter(Venda.id.in_(ids))
        .all()
    )
    if not vendas:
        return jsonify({'ok': False, 'mensagem': 'Nenhum registro encontrado.'}), 404
    if len(vendas) != len(ids):
        return jsonify({'ok': False, 'mensagem': 'Alguns IDs não existem. Nenhuma exclusão realizada.'}), 400
    try:
        logs = []
        detalhes_exclusao = []
        for v in vendas:
            nome_cli = (
                v.cliente.nome_cliente
                if v.cliente and (v.cliente.nome_cliente or '').strip()
                else (v.cliente_avulso or '—')
            )
            nome_prod = v.produto.nome_produto if v.produto else '—'
            try:
                total_linha = v.calcular_total()
            except Exception:
                total_linha = Decimal(str(v.preco_venda or 0)) * Decimal(str(v.quantidade_venda or 0))
            detalhes_exclusao.append((
                v.id,
                nome_cli,
                v.quantidade_venda,
                nome_prod,
                v.nf or '-',
                total_linha,
            ))
        lancamentos_removidos = _apagar_lancamentos_caixa_por_vendas(vendas)
        for v in vendas:
            produto = v.produto if v.produto_id else None
            qty = v.quantidade_venda
            nome = produto.nome_produto if produto else 'Desconhecido'
            if _fornecedor_modo_pedido(v.empresa_faturadora, getattr(v, 'empresa_id', None)):
                logs.append(f"Venda {v.id}: {qty} un. de [{nome}] removidas sem devolver estoque.")
            else:
                _devolver_estoque_da_venda(v)
                logs.append(f"Venda {v.id}: {qty} un. devolvidas ao produto [{nome}].")
            db.session.delete(v)
        db.session.commit()
        limpar_cache_dashboard()
        for msg in logs:
            current_app.logger.info(msg)
        from app import texto_exclusao_massa
        resumo_massa = []
        for vid, nome_cli, qtd, nome_prod, nf_linha, total_linha in detalhes_exclusao:
            try:
                num = float(total_linha or 0)
            except (TypeError, ValueError):
                num = 0.0
            moeda = f'{abs(num):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
            moeda = ('-R$ ' if num < 0 else 'R$ ') + moeda
            resumo_massa.append(f"Venda #{vid} ({nome_cli}, {moeda})")
            registrar_log(
                'EXCLUIR',
                'VENDAS',
                (
                    f"Item excluído — Venda #{vid}, {qtd} un. de {nome_prod}, "
                    f"NF: {nf_linha}, Total: R$ {total_linha:.2f}. Cliente: {nome_cli}."
                ),
            )
        texto_massa = texto_exclusao_massa('pedidos', resumo_massa)
        if texto_massa:
            registrar_log('EXCLUIR', 'VENDAS', texto_massa)
        return jsonify({'ok': True, 'mensagem': f'{len(vendas)} registro(s) excluído(s). Estoque restaurado e {lancamentos_removidos} lançamento(s) de caixa removido(s).', 'excluidos': len(vendas)})
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Falha na exclusão em massa de vendas.',
            extras={'ok': False},
            chave_mensagem='mensagem',
            contexto='bulk_delete_vendas',
        )


_CAMPOS_MASSA_PROIBIDOS = frozenset({
    'cliente_id', 'cliente_avulso', 'produto_id', 'quantidade_venda', 'quantidade',
    'preco_venda', 'preco_unitario', 'nf', 'data_venda',
})
_CAMPOS_MASSA_PERMITIDOS = frozenset({
    'forma_pagamento', 'situacao', 'empresa_faturadora', 'status_entrega',
    'prazo_dias', 'data_vencimento', 'lucro_percentual',
})
_FORMAS_MASSA = frozenset({'BOLETO', 'DINHEIRO', 'PIX', 'CHEQUE', 'TRANSFERENCIA'})
_SITUACOES_MASSA = frozenset({'PENDENTE', 'PAGO', 'PARCIAL'})
_ENTREGAS_MASSA = frozenset({'PENDENTE', 'ENTREGUE'})


def _linha_perda_massa(venda):
    return str(getattr(venda, 'tipo_operacao', 'VENDA') or 'VENDA').strip().upper() == 'PERDA'


def _lancamentos_caixa_do_grupo(linhas):
    ids = sorted({int(v.id) for v in linhas if getattr(v, 'id', None) is not None})
    if not ids:
        return []
    filtros = [LancamentoCaixa.descricao.like(f"Venda #{vid} -%") for vid in ids]
    return query_tenant(LancamentoCaixa).filter(or_(*filtros)).all()


@vendas_bp.route('/vendas/editar_massa', methods=['POST'])
def vendas_editar_massa():
    """Altera em lote só campos de cabeçalho e financeiro.

    Cliente, produto, quantidade, preço, NF e data da venda são recusados.
    Cada id selecionado expande para todas as linhas do mesmo pedido
    (``_vendas_do_pedido``), na mesma transação.
    """
    data = request.get_json(silent=True) or {}
    ids_raw = data.get('ids', [])
    campos_raw = data.get('campos') if isinstance(data.get('campos'), dict) else {}
    if not ids_raw:
        return jsonify({'ok': False, 'mensagem': 'Nenhum pedido selecionado.'}), 400
    try:
        ids = list({int(x) for x in ids_raw if x is not None and str(x).strip() != ''})
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'mensagem': 'IDs inválidos.'}), 400
    if not ids:
        return jsonify({'ok': False, 'mensagem': 'Nenhum pedido selecionado.'}), 400
    if len(ids) > 500:
        return jsonify({'ok': False, 'mensagem': 'Selecione no máximo 500 registros por vez.'}), 400

    proibidos = [chave for chave in campos_raw if chave in _CAMPOS_MASSA_PROIBIDOS]
    if proibidos:
        return jsonify({
            'ok': False,
            'mensagem': (
                'A edição em massa não altera cliente, produto, quantidade, '
                'preço, nota fiscal nem data da venda.'
            ),
        }), 400
    desconhecidos = [chave for chave in campos_raw if chave not in _CAMPOS_MASSA_PERMITIDOS]
    if desconhecidos:
        return jsonify({'ok': False, 'mensagem': 'Há campos que não podem ser alterados em massa.'}), 400

    campos = {}
    for chave, valor in campos_raw.items():
        if valor is None:
            continue
        texto = str(valor).strip()
        if texto == '' or texto.lower() in ('none', 'null', 'undefined'):
            continue
        campos[chave] = texto
    if not campos:
        return jsonify({
            'ok': False,
            'mensagem': 'Escolha ao menos um campo para alterar.',
        }), 400

    if 'situacao' in campos:
        campos['situacao'] = campos['situacao'].upper()
        if campos['situacao'] not in _SITUACOES_MASSA:
            return jsonify({'ok': False, 'mensagem': 'Situação inválida.'}), 400
    if 'forma_pagamento' in campos:
        campos['forma_pagamento'] = campos['forma_pagamento'].strip().upper()
        if campos['forma_pagamento'] not in _FORMAS_MASSA:
            return jsonify({'ok': False, 'mensagem': 'Forma de pagamento inválida.'}), 400
    if 'status_entrega' in campos:
        campos['status_entrega'] = campos['status_entrega'].strip().upper()
        if campos['status_entrega'] not in _ENTREGAS_MASSA:
            return jsonify({'ok': False, 'mensagem': 'Status de entrega inválido.'}), 400

    empresa_nova = None
    if 'empresa_faturadora' in campos:
        empresa_nova, err_empresa = _validar_empresa_faturadora(campos['empresa_faturadora'])
        if err_empresa:
            return jsonify({'ok': False, 'mensagem': err_empresa}), 400

    prazo_novo = None
    if 'prazo_dias' in campos:
        prazo_novo = _parse_prazo_dias(campos['prazo_dias'])
        if prazo_novo is None:
            return jsonify({'ok': False, 'mensagem': 'Prazo em dias inválido.'}), 400
    data_venc = None
    if 'data_vencimento' in campos:
        try:
            data_venc = date.fromisoformat(campos['data_vencimento'][:10])
        except ValueError:
            return jsonify({'ok': False, 'mensagem': 'Data de vencimento inválida.'}), 400
        campos.pop('prazo_dias', None)
        prazo_novo = None

    lucro_novo = None
    if 'lucro_percentual' in campos:
        try:
            bruto = campos['lucro_percentual'].replace('.', '').replace(',', '.') if (
                ',' in campos['lucro_percentual'] and '.' in campos['lucro_percentual']
            ) else campos['lucro_percentual'].replace(',', '.')
            lucro_novo = Decimal(bruto).quantize(Decimal('0.01'))
        except Exception:
            return jsonify({'ok': False, 'mensagem': 'Lucro percentual inválido.'}), 400
        if lucro_novo < 0:
            lucro_novo = Decimal('0.00')

    try:
        try:
            db.session.rollback()
        except Exception:
            pass

        vendas = (
            query_tenant(Venda)
            .options(joinedload(Venda.cliente), joinedload(Venda.produto))
            .filter(Venda.id.in_(ids))
            .all()
        )
        if not vendas:
            return jsonify({'ok': False, 'mensagem': 'Nenhum pedido encontrado.'}), 404
        if len({v.id for v in vendas}) != len(ids):
            return jsonify({
                'ok': False,
                'mensagem': 'Alguns pedidos não foram encontrados. Nenhuma alteração foi salva.',
            }), 400

        grupos = []
        cobertos = set()
        for venda in vendas:
            if venda.id in cobertos:
                continue
            grupo = _vendas_do_pedido(venda) or [venda]
            for item in grupo:
                cobertos.add(item.id)
            grupos.append(grupo)

        for grupo in grupos:
            for item in grupo:
                if not _usuario_pode_gerenciar_venda(item):
                    return jsonify({
                        'ok': False,
                        'mensagem': 'Você não tem permissão para editar um dos pedidos selecionados.',
                    }), 403

        if 'situacao' in campos:
            financeiras_selecao = [
                item
                for grupo in grupos
                for item in grupo
                if not _linha_perda_massa(item)
            ]
            if not financeiras_selecao:
                return jsonify({
                    'ok': False,
                    'mensagem': 'Pedidos de PERDA não alteram situação nem valores financeiros.',
                }), 400
            if campos['situacao'] == 'PARCIAL':
                for item in financeiras_selecao:
                    pago = Decimal(str(getattr(item, 'valor_pago', None) or 0))
                    total = Decimal(str(item.calcular_total() or 0))
                    if not (pago > Decimal('0.01') and pago < (total - Decimal('0.01'))):
                        return jsonify({
                            'ok': False,
                            'mensagem': (
                                'Para registrar pagamento parcial, use o botão Receber Pagamento '
                                'em cada pedido. A edição em massa só mantém Parcial quando o '
                                'valor pago já está entre zero e o total.'
                            ),
                        }), 400

        for grupo in grupos:
            for item in grupo:
                _assumir_ownership_venda_orfa(item)
            financeiras = [item for item in grupo if not _linha_perda_massa(item)]

            if empresa_nova is not None:
                for item in grupo:
                    item.empresa_faturadora = empresa_nova
            if 'status_entrega' in campos:
                for item in grupo:
                    item.status_entrega = campos['status_entrega']
            if 'forma_pagamento' in campos:
                for item in financeiras:
                    item.forma_pagamento = campos['forma_pagamento']
            if 'lucro_percentual' in campos:
                for item in financeiras:
                    item.lucro_percentual = lucro_novo if lucro_novo and lucro_novo > 0 else None
            if data_venc is not None:
                for item in financeiras:
                    item.aplicar_vencimento_e_prazo(data_venc)
            elif prazo_novo is not None:
                # PIX, cheque e dinheiro: prazo > 0 grava data_venda + prazo.
                # Data digitada no campo próprio continua valendo (ramo
                # data_venc acima) e não é recalculada neste pedido.
                # Boleto só grava o prazo; o vencimento fica no PDF.
                for item in financeiras:
                    registrar_prazo_comercial(item, prazo_novo)

            if 'situacao' not in campos or not financeiras:
                continue

            nova = campos['situacao']
            for item in financeiras:
                item.situacao = nova
                if nova == 'PAGO':
                    item.valor_pago = Decimal(str(item.calcular_total() or Decimal('0.00')))
                    _garantir_valor_pago_se_pago(item)
                elif nova == 'PENDENTE':
                    item.valor_pago = Decimal('0.00')
            if nova == 'PAGO' and financeiras:
                _propagar_quitacao_para_irmas(financeiras[0])

            if nova == 'PARCIAL':
                continue

            lancamentos = _lancamentos_caixa_do_grupo(grupo)
            if nova == 'PENDENTE':
                for lanc in lancamentos:
                    db.session.delete(lanc)
                continue

            if any(str(getattr(lanc, 'tipo', '') or '').upper() == 'ENTRADA' for lanc in lancamentos):
                continue
            valor_pedido = sum(float(item.calcular_total() or 0) for item in financeiras)
            if valor_pedido <= 0:
                continue
            ancora = min(financeiras, key=lambda item: item.id)
            cliente = getattr(ancora, 'cliente', None)
            nome_cliente = cliente.nome_cliente if cliente else 'Cliente Avulso'
            forma_pgto = (
                campos.get('forma_pagamento')
                or ancora.forma_pagamento
                or 'Dinheiro'
            )
            forma_upper = str(forma_pgto or '').upper()
            data_lanc = data_venc if ('BOLETO' in forma_upper and data_venc) else None
            if data_lanc is None:
                for item in financeiras:
                    dv = getattr(item, 'data_vencimento', None)
                    if dv and 'BOLETO' in forma_upper:
                        data_lanc = dv
                        break
            if data_lanc is None:
                data_lanc = date.today()
            eh_bacalhau = any(
                (getattr(item, 'produto', None) is not None)
                and ('BACALHAU' in str(getattr(item.produto, 'tipo', '') or '').upper())
                for item in grupo
            )
            descricao = f"Venda #{ancora.id} - {nome_cliente}"
            db.session.add(LancamentoCaixa(
                data=data_lanc,
                descricao=descricao,
                tipo='ENTRADA',
                categoria='Entrada Cliente',
                forma_pagamento=forma_pgto,
                valor=valor_pedido,
                setor='BACALHAU' if eh_bacalhau else 'GERAL',
                usuario_id=current_user.id,
                empresa_id=empresa_id_atual(),
            ))
            if 'boleto' in str(forma_pgto or '').lower():
                db.session.add(LancamentoCaixa(
                    data=data_lanc,
                    descricao=f"{descricao} (Repasse Fornecedor)",
                    tipo='SAIDA',
                    categoria='Saída Fornecedor',
                    forma_pagamento=forma_pgto,
                    valor=valor_pedido,
                    setor='BACALHAU' if eh_bacalhau else 'GERAL',
                    usuario_id=current_user.id,
                    empresa_id=empresa_id_atual(),
                ))

        if 'forma_pagamento' in campos or empresa_nova is not None:
            db.session.flush()
            herdar_documentos_transferencia([grupo[0] for grupo in grupos if grupo])
        db.session.commit()
        limpar_cache_dashboard()
        n_pedidos = len(grupos)
        n_linhas = sum(len(grupo) for grupo in grupos)
        registrar_log(
            'EDITAR',
            'VENDAS',
            f"Edição em massa de {n_pedidos} pedido(s) ({n_linhas} linha(s)). "
            f"Campos: {', '.join(sorted(campos))}.",
        )
        return jsonify({
            'ok': True,
            'mensagem': f'{n_pedidos} pedido(s) atualizado(s).',
            'pedidos': n_pedidos,
            'linhas': n_linhas,
            'campos': sorted(campos),
        })
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Não foi possível salvar a edição em massa.',
            extras={'ok': False},
            chave_mensagem='mensagem',
            contexto='vendas_editar_massa',
        )


def _resposta_importar_vendas(
    *,
    sucesso_redirect=False,
    mensagem=None,
    flash_categoria='success',
    erros_detalhados=None,
    sucesso=0,
    erros=0,
    ignorados=0,
    aviso_vazio=False,
):
    """Resposta HTML (página) ou JSON (gaveta AJAX na listagem de vendas)."""
    ajax = _is_ajax() or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if ajax:
        if sucesso_redirect:
            return jsonify({'ok': True, 'mensagem': mensagem or '', 'recarregar': True})
        if aviso_vazio:
            return jsonify({
                'ok': False,
                'mensagem': mensagem or 'A planilha estava vazia ou não encontramos dados válidos.',
                'aviso': True,
            })
        return jsonify({
            'ok': False,
            'erros_detalhados': erros_detalhados or [],
            'sucesso': sucesso,
            'erros': erros,
            'ignorados': ignorados,
        })
    if sucesso_redirect:
        if mensagem:
            flash(mensagem, flash_categoria)
        return redirect(url_for('vendas.listar_vendas'))
    if aviso_vazio:
        flash(mensagem or 'A planilha estava vazia ou não encontramos dados válidos.', 'warning')
        return redirect(url_for('vendas.listar_vendas'))
    return render_template(
        'vendas/importar.html',
        erros_detalhados=erros_detalhados or [],
        sucesso=sucesso,
        erros=erros,
        ignorados=ignorados,
    )


@vendas_bp.route('/vendas/importar', methods=['GET', 'POST'])
def importar_vendas():
    """Importação de vendas via CSV/TSV/XLSX. Apenas admin do tenant."""
    @admin_required
    def _impl():
        if request.method == 'POST':
            if 'arquivo' not in request.files:
                return _resposta_importar_vendas(
                    erros_detalhados=['Nenhum arquivo selecionado. Escolha um arquivo e tente novamente.'],
                    sucesso=0,
                    erros=1,
                )
            arquivo = request.files['arquivo']
            if arquivo.filename == '':
                return _resposta_importar_vendas(
                    erros_detalhados=['Nenhum arquivo selecionado. Escolha um arquivo e tente novamente.'],
                    sucesso=0,
                    erros=1,
                )
            filepath = None
            try:
                filename = secure_filename(arquivo.filename)
                filepath = os.path.join(current_app.config['UPLOAD_FOLDER'], filename)
                arquivo.save(filepath)
                is_raw = False
                if filename.endswith('.csv'):
                    df, is_raw = _load_csv_vendas_flexible(filepath)
                    if df is None:
                        return _resposta_importar_vendas(
                            erros_detalhados=['O arquivo CSV/TSV está vazio ou não pôde ser lido.'],
                            sucesso=0,
                            erros=1,
                        )
                else:
                    df = pd.read_excel(filepath)
                if not is_raw:
                    df.columns = df.columns.str.strip().str.lower().str.replace(' ', '_')
                vendas_novas = 0
                vendas_ignoradas = 0
                erros = 0
                erros_detalhados = []
                _produtos_por_nome_normalizado = {
                    _normalizar_nome_busca(p.nome_produto): p
                    for p in query_tenant(Produto).limit(5000).all()
                }
                first_iter = True
                for idx, row in df.iterrows():
                    if first_iter:
                        first_iter = False
                    linha_num = (idx + 1) if is_raw else (idx + 2)
                    nome_cliente = _strip_quotes(row.get('cliente', row.get('nome_cliente', '')))
                    nome_produto = _strip_quotes(row.get('produto', row.get('nome_produto', '')))
                    contexto = f"{nome_cliente or '?'} / {nome_produto or '?'}"[:50]
                    try:
                        cnpj_cliente = _strip_quotes(row.get('cnpj', '')) or None
                        cliente = None
                        if cnpj_cliente:
                            cliente = query_tenant(Cliente).filter_by(cnpj=cnpj_cliente).first()
                        if not cliente and nome_cliente:
                            cliente = query_tenant(Cliente).filter(func.lower(Cliente.nome_cliente) == nome_cliente.lower()).first()
                        if not cliente:
                            erros_detalhados.append(_msg_linha(linha_num, nome_cliente or 'vazio', "O cliente não foi encontrado. Verifique se está cadastrado com esse nome exato (ou use o CNPJ)", True))
                            erros += 1
                            continue
                        if not nome_produto:
                            erros_detalhados.append(_msg_linha(linha_num, contexto, "O campo 'produto' (ou 'nome_produto') está vazio", True))
                            erros += 1
                            continue
                        nome_produto_clean = _normalizar_nome_busca(nome_produto)
                        produto_cache = _produtos_por_nome_normalizado.get(nome_produto_clean)
                        if not produto_cache:
                            erros_detalhados.append(_msg_linha(linha_num, nome_produto, "O produto não foi encontrado. Verifique se está cadastrado (o nome é comparado ignorando espaços extras e maiúsculas/minúsculas)", True))
                            erros += 1
                            continue
                        qtd_raw = row.get('quantidade', row.get('quantidade_venda', row.get('qtd', 0)))
                        quantidade_venda = _parse_quantidade(qtd_raw)
                        if quantidade_venda is None or quantidade_venda <= 0:
                            erros_detalhados.append(_msg_linha(linha_num, contexto, f"A quantidade está vazia ou inválida ({qtd_raw}). Use um número inteiro (ex: 5)", True))
                            erros += 1
                            continue
                        produto = _produto_com_lock(produto_cache.id)
                        if produto.estoque_atual < quantidade_venda:
                            erros_detalhados.append(_msg_linha(linha_num, nome_produto, f"Estoque insuficiente. Disponível: {produto.estoque_atual} unidades, solicitado: {quantidade_venda}. Ajuste a quantidade ou o estoque", True))
                            erros += 1
                            continue
                        preco_raw = row.get('preco_venda', row.get('preco', 0))
                        preco_venda = _parse_preco(preco_raw)
                        if preco_venda is None:
                            txt = f"O preço '{preco_raw}' não pôde ser convertido. Use formato brasileiro (ex: 143,00 ou -120,00 para perdas) ou use ponto como decimal" if preco_raw and str(preco_raw).strip() else "O campo 'preco_venda' (ou 'preco') está vazio"
                            erros_detalhados.append(_msg_linha(linha_num, contexto, txt, True))
                            erros += 1
                            continue
                        if preco_venda < 0:
                            preco_venda = 0.0
                        data_raw = row.get('data_venda', row.get('data', ''))
                        data_venda, raw_used = _parse_data_flex(data_raw)
                        if raw_used and raw_used.strip() and data_venda is None:
                            erros_detalhados.append(_msg_linha(linha_num, contexto, f"O formato da data '{raw_used}' é inválido. Use dd/mm/aaaa ou dd/mm/yy (ex: 01/01/2026 ou 01/01/26)", True))
                            erros += 1
                            continue
                        if data_venda is None:
                            data_venda = date.today()
                        nf_raw = _strip_quotes(row.get('nf', row.get('nota_fiscal', '')))
                        nf_val = (nf_raw or '').strip()
                        nf_sn_zero = (
                            nf_val.upper() in ('S/N', '0', '0.0') or nf_val == '' or
                            (nf_val.replace('.', '').replace(',', '').strip() == '0')
                        )
                        base_dup = query_tenant(Venda).filter(
                            Venda.cliente_id == cliente.id,
                            Venda.produto_id == produto_cache.id,
                            Venda.data_venda == data_venda,
                        )
                        if nf_sn_zero:
                            base_dup = base_dup.filter(
                                or_(
                                    Venda.nf.is_(None),
                                    Venda.nf == '',
                                    Venda.nf == '0',
                                    Venda.nf == '0.0',
                                    func.lower(Venda.nf) == 's/n',
                                )
                            )
                            base_dup = base_dup.filter(
                                Venda.preco_venda == Decimal(str(preco_venda)),
                                Venda.quantidade_venda == quantidade_venda,
                            )
                        else:
                            base_dup = base_dup.filter(
                                Venda.nf == nf_val,
                                Venda.preco_venda == Decimal(str(preco_venda)),
                                Venda.quantidade_venda == quantidade_venda,
                            )
                        if base_dup.first():
                            vendas_ignoradas += 1
                            continue
                        empresa_raw = row.get('empresa', row.get('empresa_faturadora', ''))
                        empresa_val_raw = _strip_quotes(empresa_raw).strip() if empresa_raw else ''
                        empresa_val, err_emp = _validar_empresa_faturadora(empresa_val_raw or 'NENHUM')
                        if err_emp:
                            # Import legado: se o nome não bate com cadastro, grava NENHUM
                            # em vez de forçar DESTAK (bloqueava fornecedores novos).
                            empresa_val = 'NENHUM'

                        situacao_crua = str(row.get('situacao', row.get('situação', row.get('status', 'PENDENTE')))).strip().upper()
                        situacao_crua = _strip_quotes(situacao_crua) if situacao_crua else ''
                        if 'PAGO' in situacao_crua:
                            situacao_val = 'PAGO'
                        elif 'PEND' in situacao_crua:
                            situacao_val = 'PENDENTE'
                        else:
                            situacao_val = 'PENDENTE'
                        forma_pagamento_raw = _strip_quotes(row.get('forma_pagamento', row.get('forma', '')))
                        forma_pagamento_val = (forma_pagamento_raw or '').strip() or None
                        venda = Venda(
                            cliente_id=cliente.id,
                            produto_id=produto.id,
                            nf=nf_val if nf_val else None,
                            preco_venda=Decimal(str(preco_venda)),
                            quantidade_venda=quantidade_venda,
                            data_venda=data_venda,
                            empresa_faturadora=empresa_val,
                            situacao=situacao_val,
                            forma_pagamento=forma_pagamento_val,
                            empresa_id=empresa_id_atual(),
                        )
                        if situacao_val == 'PAGO':
                            venda.valor_pago = Decimal(str(preco_venda)) * Decimal(str(quantidade_venda))
                        db.session.add(venda)
                        produto.estoque_atual -= quantidade_venda
                        db.session.commit()
                        vendas_novas += 1
                    except Exception as e:
                        db.session.rollback()
                        erros_detalhados.append(_msg_linha(linha_num, contexto, f"Erro inesperado: {str(e)}", True))
                        erros += 1
                if filepath and os.path.exists(filepath):
                    os.remove(filepath)
                if erros > 0:
                    return _resposta_importar_vendas(
                        erros_detalhados=erros_detalhados,
                        sucesso=vendas_novas,
                        erros=erros,
                        ignorados=vendas_ignoradas,
                    )
                if vendas_novas > 0 or vendas_ignoradas > 0:
                    mensagem = f'🎉 Tudo pronto! Salvamos {vendas_novas} vendas novas no sistema.'
                    if vendas_ignoradas > 0:
                        mensagem += f' Ah, e encontramos {vendas_ignoradas} vendas que já estavam cadastradas e pulamos elas para não duplicar nada! 😉'
                    return _resposta_importar_vendas(sucesso_redirect=True, mensagem=mensagem)
                return _resposta_importar_vendas(aviso_vazio=True)
            except Exception as e:
                db.session.rollback()
                if filepath and os.path.exists(filepath):
                    try:
                        os.remove(filepath)
                    except Exception:
                        pass
                return _resposta_importar_vendas(
                    erros_detalhados=[f'Erro ao processar o arquivo: {str(e)}'],
                    sucesso=0,
                    erros=1,
                )
        return render_template('vendas/importar.html')

    return _impl()
