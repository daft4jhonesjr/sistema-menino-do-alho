"""Blueprint ``documentos`` — Upload, OCR e gestão de Boletos/Notas Fiscais.

Rotas extraídas do legado ``app.py`` (Fase 3 da refatoração):
    * GET  /documento/visualizar/<id>            visualizar_documento
    * GET  /arquivos/<id>/debug_texto            debug_texto_arquivo  (master)
    * POST /arquivo/<id>/deletar                 deletar_arquivo_dashboard
    * POST /arquivos/deletar_em_massa            deletar_arquivos_massa
    * GET  /venda/<id>/ver_boleto                ver_boleto_venda
    * GET  /venda/<id>/whatsapp                  enviar_whatsapp_boleto
    * GET  /venda/<id>/ver_nf                    ver_nf_venda
    * POST /upload                               upload_documento     (csrf-exempt + token)
    * POST /api/receber_automatico               api_receber_automatico (público + token)
    * POST /api/bot/upload                       api_bot_upload       (público + token)
    * POST /processar_documentos                 processar_documentos
    * POST /reprocessar_boletos                  reprocessar_boletos
    * GET  /admin/arquivos                       admin_arquivos
    * POST /arquivos/upload_massa                upload_massa_arquivos
    * POST /admin/arquivos/deletar_massa         admin_arquivos_deletar_massa
    * POST /admin/arquivos/desvincular-massa     admin_arquivos_desvincular_massa
    * GET/POST /admin/reprocessar-vencimentos    admin_reprocessar_vencimentos (master)
    * POST /documento/<id>/vincular              vincular_documento_venda
    * POST /api/documentos/<id>/editar           editar_documento
    * POST /venda/<id>/desvincular_documento     desvincular_documento_venda
    * GET  /admin/raio_x                         raio_x               (master)
    * POST /admin/resgatar_orfaos                resgatar_orfaos      (master)
    * POST /admin/forcar_leitura_pasta           forcar_leitura_pasta (master)
    * POST /admin/limpar_fantasmas               limpar_fantasmas     (master)
    * POST /admin/limpar_vinculos_quebrados      limpar_vinculos_quebrados (master)
    * POST /debug/testar_log                     debug_testar_log     (master)
    * GET  /debug-vincular                       debug_vincular       (admin)

Endpoints novos: prefixo ``documentos.`` (ex.: ``documentos.upload_documento``).

Proteção automática de tenant
-----------------------------
Toda rota deste blueprint exige ``login_required`` + ``tenant_required``,
EXCETO as rotas públicas marcadas explicitamente no ``before_request``:
    * ``api_receber_automatico`` — token em Authorization (bot externo)
    * ``api_bot_upload``         — token em X-API-KEY (bot externo)

Auditoria P0: TODAS as queries usam ``query_documentos_tenant()`` ou
``query_tenant(Venda)``, garantindo isolamento cross-tenant. Mantemos o
``@master_required`` nas rotas administrativas que tocam dados de outros
tenants (debug de OCR, raio-x, limpeza global).
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hmac
import html
import io
import os
import re
import threading
import urllib.parse
import urllib.request
import uuid

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, jsonify, send_file, current_app, Response,
)
from flask_login import current_user, login_required
from flask_wtf.csrf import generate_csrf
from sqlalchemy import or_
from sqlalchemy.orm import joinedload, contains_eager
from werkzeug.utils import secure_filename

import cloudinary  # noqa: F401
import cloudinary.uploader
import pdfplumber

from models import db, Documento, Venda, Cliente, Usuario, Empresa, PERFIL_DONO
from extensions import limiter
from services.auth_utils import (
    tenant_required, admin_required, master_required,
    _e_admin_tenant, _usuario_pode_gerenciar_documento,
    _usuario_pode_gerenciar_venda, _resposta_sem_permissao,
)
from services.db_utils import query_tenant, query_documentos_tenant, empresa_id_atual
from services.cache_utils import limpar_cache_dashboard
from services.error_utils import erro_json, erro_flash
from services.config_helpers import _EXTERNAL_TIMEOUT
from services.pdf_embed import (
    PdfEmbedError,
    baixar_pdf_remoto,
    html_embed_erro,
    nome_pdf_de_url,
    nome_pdf_seguro,
    quer_visualizacao_embutida,
)
from services.files_utils import _deletar_cloudinary_seguro
from services.vendas_services import _vendas_do_pedido
from services.faturadora import (
    grupo_dentro_limite_transferencia,
    mesma_chave_composta_venda,
    nf_normalizada,
    normalizar_empresa_faturadora,
    obter_raiz_cnpj_cliente,
    qtd_pedidos_transferencia,
    raiz_cnpj_valida,
    raiz_cnpj_valida_da_venda,
)
from services.transferencia_documentos import (
    herdar_documentos_transferencia,
    marcar_heranca_bloqueada,
    realocar_documentos_compartilhados,
)
from services.documentos_services import (
    _processar_documento, _processar_pdf,
    _processar_documentos_pendentes,
    _empresa_id_para_documento, _resolver_caminho_documento_seguro,
    _reprocessar_boletos_atualizar_extracao,
    _reprocessar_vencimentos_vendas,
    _sincronizar_documentos_pendentes_apos_vinculo,
    _venda_referencia_arquivo_documento,
    _doc_processing_lock,
)


documentos_bp = Blueprint('documentos', __name__)


# ============================================================
# Proteção automática de tenant para todo o blueprint
# ============================================================
# Endpoints públicos (autenticados via token, sem sessão):
_ENDPOINTS_PUBLICOS = {
    'documentos.api_receber_automatico',
    'documentos.api_bot_upload',
}


@documentos_bp.before_request
def _exigir_tenant_em_todas_rotas():
    """Equivale a aplicar ``@login_required`` + ``@tenant_required`` em
    todas as rotas, exceto as públicas (token-based).

    Reusa o decorator ``tenant_required`` definido em ``app.py`` para
    centralizar as regras (MASTER → /master-admin, sem empresa_id →
    /login com flash).
    """
    if request.endpoint in _ENDPOINTS_PUBLICOS:
        return None

    @tenant_required
    def _ok():
        return None

    return _ok()


# ============================================================
# Helpers exclusivos de documentos
# ============================================================

def _debug_routes_habilitadas() -> bool:
    """Endpoints de debug só ficam ativos quando ``ENABLE_DEBUG_ROUTES=1``."""
    return os.environ.get('ENABLE_DEBUG_ROUTES') == '1'


def _resposta_debug_desabilitado():
    return jsonify({'erro': 'Endpoint de debug desabilitado neste ambiente.'}), 404


def _extrair_texto_raw_pdfplumber(arquivo_pdf):
    """Extrai texto com a mesma abordagem usada no processamento:
    pdfplumber + crop superior (75%)."""
    texto_completo = ""
    with pdfplumber.open(arquivo_pdf) as pdf:
        for pagina in pdf.pages:
            h = float(pagina.height) or 842
            w = float(pagina.width) or 595
            crop_bottom = max(0, h * 0.75)
            cropped = pagina.crop((0, 0, w, crop_bottom)) if crop_bottom > 0 else pagina
            texto_pagina = cropped.extract_text()
            if texto_pagina:
                texto_completo += texto_pagina + "\n"
    return texto_completo


def _valor_verdadeiro(valor) -> bool:
    """Interpreta flag de formulário ou JSON (``forcar_divergencia``)."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return valor == 1
    return str(valor or '').strip().lower() in {'1', 'true', 'on', 'yes', 'sim'}


def _formatar_raiz_cnpj(raiz: str) -> str:
    """Exibe a raiz de 8 dígitos como ``42.900.326``."""
    raiz = (raiz or '').strip()
    if len(raiz) == 8 and raiz.isdigit():
        return f'{raiz[:2]}.{raiz[2:5]}.{raiz[5:8]}'
    return raiz


def _mensagem_divergencia_cnpj(documento, venda):
    """Mensagem de bloqueio quando documento e cliente têm raízes válidas e diferentes.

    CNPJ ausente ou inválido em qualquer um dos lados não bloqueia: não há
    sinal cruzado para recusar o vínculo.
    """
    raiz_doc = raiz_cnpj_valida(getattr(documento, 'cnpj', None))
    raiz_venda = raiz_cnpj_valida_da_venda(venda)
    if not raiz_doc or not raiz_venda or raiz_doc == raiz_venda:
        return None
    return (
        f"CNPJ do documento ({_formatar_raiz_cnpj(raiz_doc)}) diverge do "
        f"cliente da venda ({_formatar_raiz_cnpj(raiz_venda)}). "
        "Confirme se deseja forçar o vínculo."
    )


def _resolver_tenant_bot():
    """Resolve ``(empresa_id, usuario_id, origem, erro)`` para documentos do bot.

    O bot não tem sessão, então o tenant precisa ser explícito. Ordem:
        1. campo ``empresa_id`` enviado no formulário pelo bot;
        2. variável de ambiente ``API_BOT_EMPRESA_ID``;
        3. Empresa do primeiro DONO cadastrado (fallback com warning).
    ``Usuario.query.first()`` não serve: o primeiro usuário costuma ser o
    MASTER, que não pertence a nenhuma Empresa.

    Um valor informado mas inválido NÃO cai para o próximo nível (isso
    gravaria o documento em outra empresa): devolve ``erro=(status, msg)``
    com 400 para o payload e 503 para a variável de ambiente.
    """
    candidatos = (
        ('payload', request.form.get('empresa_id'), 400),
        ('env', os.environ.get('API_BOT_EMPRESA_ID'), 503),
    )
    for origem, valor, status_erro in candidatos:
        valor = (valor or '').strip()
        if not valor:
            continue
        try:
            eid = int(valor)
        except ValueError:
            eid = None
        if eid is None or not Empresa.query.filter_by(id=eid, ativo=True).first():
            msg = f"empresa_id '{valor}' ({origem}) inválido, inexistente ou inativo."
            current_app.logger.error("[api_bot_upload] ❌ %s", msg)
            return None, None, origem, (status_erro, msg)
        dono = (
            Usuario.query.filter_by(empresa_id=eid)
            .order_by((Usuario.perfil == PERFIL_DONO).desc(), Usuario.id.asc())
            .first()
        )
        return eid, (dono.id if dono else None), origem, None

    dono = (
        Usuario.query.filter(Usuario.perfil == PERFIL_DONO, Usuario.empresa_id.isnot(None))
        .order_by(Usuario.id.asc())
        .first()
    )
    if dono:
        current_app.logger.warning(
            "[api_bot_upload] API_BOT_EMPRESA_ID não configurado — usando empresa do primeiro "
            "DONO (usuario_id=%s, empresa_id=%s). Configure API_BOT_EMPRESA_ID no Render.",
            dono.id, dono.empresa_id,
        )
        return int(dono.empresa_id), dono.id, 'fallback_dono', None
    return None, None, 'indefinido', None


def _log_estado_final_documento_bot(app_obj, documento_id):
    """Linha final de monitoramento do upload do bot (buscar por ``doc_id=``)."""
    doc = db.session.get(Documento, documento_id)
    if doc is None:
        app_obj.logger.error(
            '[api_bot_upload] doc_id=%s REMOVIDO após o processamento '
            '(bonificação ou exclusão) — não aparece na fila.', documento_id,
        )
    elif doc.venda_id:
        app_obj.logger.info(
            '[api_bot_upload] doc_id=%s vinculado automaticamente à venda_id=%s '
            '(empresa_id=%s, NF=%s)', doc.id, doc.venda_id, doc.empresa_id, doc.numero_nf,
        )
    else:
        app_obj.logger.info(
            '[api_bot_upload] doc_id=%s PENDENTE na fila (empresa_id=%s, NF=%s)',
            doc.id, doc.empresa_id, doc.numero_nf,
        )


def _classificar_upload(caminho, tipo_declarado, nome, origem):
    """Relê o PDF e devolve BOLETO ou NOTA_FISCAL antes de gravar o documento.

    Evidência forte do conteúdo vence o tipo enviado pelo bot ou pelo nome
    do arquivo. Sem texto, mantém o tipo declarado.
    """
    declarado = tipo_declarado if tipo_declarado in ('BOLETO', 'NOTA_FISCAL') else 'NOTA_FISCAL'
    try:
        from app import _resolver_tipo_vinculo
        tipo, _motivo = _resolver_tipo_vinculo(
            caminho=caminho,
            tipo_declarado=declarado,
            nome_arquivo=nome,
            origem=origem,
        )
        if tipo in ('BOLETO', 'NOTA_FISCAL'):
            return tipo
    except Exception:
        current_app.logger.warning(
            "[classificacao-pdf] Falha ao classificar '%s' em %s; mantido %s.",
            nome,
            origem,
            declarado,
            exc_info=True,
        )
    return declarado


def _nome_arquivo_disponivel(pasta, subpasta, nome_arquivo):
    """Evita sobrescrever um PDF anterior com o mesmo nome (comum em envios
    do WhatsApp). Sem isso, o documento novo reaproveita o registro antigo
    (já vinculado) e é descartado silenciosamente."""
    base, ext = os.path.splitext(nome_arquivo)
    nome = nome_arquivo
    while True:
        caminho_rel = f'documentos_entrada/{subpasta}/{nome}'
        if (not os.path.exists(os.path.join(pasta, nome))
                and not Documento.query.filter_by(caminho_arquivo=caminho_rel).first()):
            return nome
        nome = f'{base}_bot{uuid.uuid4().hex[:8]}{ext}'


def _quer_visualizacao_embutida():
    """Iframe do modal (``?embed=1`` ou ``Sec-Fetch-Dest: iframe``)."""
    return quer_visualizacao_embutida(
        request.args.get('embed'),
        request.headers.get('Sec-Fetch-Dest'),
    )


def _headers_pdf_inline(resp, nome):
    """Garante PDF embutível no iframe (Safari/iOS e same-origin)."""
    nome_seguro = nome_pdf_seguro(nome)
    resp.headers['Content-Disposition'] = f'inline; filename="{nome_seguro}"'
    resp.headers['X-Frame-Options'] = 'SAMEORIGIN'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, max-age=120'
    return resp


def _resposta_pdf_bytes(dados, nome):
    resp = Response(dados, mimetype='application/pdf')
    return _headers_pdf_inline(resp, nome)


def _resposta_pdf_arquivo(caminho, nome=None):
    """Serve PDF local com Content-Disposition inline para o modal."""
    nome_arquivo = nome_pdf_seguro(nome or os.path.basename(caminho))
    resp = send_file(
        caminho,
        mimetype='application/pdf',
        as_attachment=False,
        download_name=nome_arquivo,
    )
    return _headers_pdf_inline(resp, nome_arquivo)


def _responder_ausencia_pdf(mensagem, destino=None, status=404):
    """Erro legível dentro do iframe; flash + redirect na navegação normal."""
    if _quer_visualizacao_embutida():
        return html_embed_erro(mensagem, status)
    flash(mensagem, 'error')
    return redirect(destino or request.referrer or url_for('vendas.listar_vendas'))


def _entregar_pdf_nuvem_ou_redirect(url, nome):
    """Nova aba segue o redirect; o modal recebe o PDF inline, same-origin."""
    if not _quer_visualizacao_embutida():
        return redirect(url)
    try:
        dados = baixar_pdf_remoto(url, timeout=_EXTERNAL_TIMEOUT)
    except PdfEmbedError as exc:
        return html_embed_erro(exc.mensagem, exc.status)
    return _resposta_pdf_bytes(dados, nome)


def _token_igual(enviado: str, esperado: str) -> bool:
    """Compara dois tokens em tempo constante (mitiga timing attacks).

    Ambos os lados são coercidos para str e codificados em UTF-8 antes da
    comparação, evitando TypeError quando um dos valores é None.
    Retorna False se qualquer um deles for vazio.
    """
    a = (enviado or '').encode('utf-8')
    b = (esperado or '').encode('utf-8')
    if not a or not b:
        return False
    return hmac.compare_digest(a, b)


def _token_upload_required(f):
    """Permite autenticação via token no header Authorization (para robô)."""
    from functools import wraps

    @wraps(f)
    def decorated(*args, **kwargs):
        token_esperado = os.environ.get('API_TOKEN')
        if not token_esperado:
            return jsonify({'mensagem': 'API_TOKEN não configurado no ambiente.'}), 503
        auth = request.headers.get('Authorization', '') or ''
        # Aceita token puro ou com prefixo "Bearer " — comparação em tempo constante.
        token_ok = (
            _token_igual(auth, token_esperado)
            or _token_igual(auth, f'Bearer {token_esperado}')
        )
        if token_ok:
            return f(*args, **kwargs)
        return jsonify({'mensagem': 'Token inválido ou ausente.'}), 403
    return decorated


# ============================================================
# Rotas
# ============================================================

@documentos_bp.route('/documento/visualizar/<int:id>')
def visualizar_documento(id):
    """Abre o PDF na nuvem. Com ``embed=1``, entrega o arquivo inline para o modal."""
    documento = query_documentos_tenant().filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_documento(documento):
        return _resposta_sem_permissao()
    if documento.url_arquivo:
        return _entregar_pdf_nuvem_ou_redirect(
            documento.url_arquivo,
            nome_pdf_de_url(documento.url_arquivo, f'documento-{documento.id}.pdf'),
        )
    return _responder_ausencia_pdf(
        'Link do arquivo não encontrado na nuvem. Faça o upload novamente.',
        destino=request.referrer or url_for('dashboard.dashboard'),
    )


@documentos_bp.route('/arquivos/<int:id>/debug_texto', methods=['GET'])
@master_required
def debug_texto_arquivo(id):
    """Raio-X: exibe o texto bruto extraído do PDF para depuração de regex.

    MASTER-only por design: a ferramenta acessa qualquer documento do SaaS
    para debug de OCR/regex; abrir para DONO reabriria a brecha cross-tenant.

    Só responde quando ``ENABLE_DEBUG_ROUTES=1`` no ambiente.
    """
    if not _debug_routes_habilitadas():
        return _resposta_debug_desabilitado()

    documento = Documento.query.get_or_404(id)
    try:
        texto_extraido = ""
        if documento.url_arquivo:
            with urllib.request.urlopen(documento.url_arquivo, timeout=_EXTERNAL_TIMEOUT) as resp:
                conteudo_pdf = resp.read()
            pdf_buffer = io.BytesIO(conteudo_pdf)
            try:
                texto_extraido = _extrair_texto_raw_pdfplumber(pdf_buffer)
            finally:
                pdf_buffer.close()
        else:
            path = (documento.caminho_arquivo or '').strip()
            if not path:
                return "<html><body><h3>Debug</h3><p>Documento sem URL/Caminho de arquivo.</p></body></html>", 404
            nome_seguro = os.path.basename(path)
            if os.path.isfile(path):
                caminho_local = path
            else:
                base_dir = os.path.join(current_app.root_path, 'documentos_entrada')
                candidatos = [
                    os.path.join(base_dir, 'boletos', nome_seguro),
                    os.path.join(base_dir, 'notas_fiscais', nome_seguro),
                    os.path.join(base_dir, 'bonificacoes', nome_seguro),
                ]
                caminho_local = next((c for c in candidatos if os.path.isfile(c)), None)
            if not caminho_local:
                return "<html><body><h3>Debug</h3><p>Arquivo PDF não encontrado localmente.</p></body></html>", 404
            texto_extraido = _extrair_texto_raw_pdfplumber(caminho_local)

        texto_escapado = html.escape(texto_extraido or "(sem texto extraído)")
        return (
            "<html><body>"
            "<h3>Texto Extraído (Raio-X)</h3>"
            f"<p><strong>Documento ID:</strong> {documento.id}</p>"
            f"<p><strong>Tipo:</strong> {html.escape(str(documento.tipo or '-'))}</p>"
            f"<pre style='white-space: pre-wrap; word-break: break-word;'>{texto_escapado}</pre>"
            "</body></html>"
        )
    except Exception:
        current_app.logger.error('Erro em debug_texto_arquivo', exc_info=True)
        return (
            "<html><body>"
            "<h3>Erro no Debug de Texto</h3>"
            "<p>Falha interna ao extrair texto do PDF. Verifique os logs do servidor.</p>"
            "</body></html>"
        ), 500


@documentos_bp.route('/arquivo/<int:id>/deletar', methods=['POST'])
def deletar_arquivo_dashboard(id):
    """Exclui documento com tolerância a falhas na remoção física.

    Proteção: se alguma ``Venda`` já referencia ``url_arquivo``/``caminho_arquivo``
    em ``caminho_nf`` ou ``caminho_boleto``, NÃO apaga o arquivo no Cloudinary
    nem limpa a venda — remove apenas o registro órfão/duplicado em ``Documento``.
    """
    doc_id = int(id)
    documento = query_documentos_tenant().filter_by(id=doc_id).first_or_404()
    if not _usuario_pode_gerenciar_documento(documento):
        return jsonify(ok=False, mensagem='Acesso negado.'), 403

    venda_em_uso = _venda_referencia_arquivo_documento(
        documento, empresa_id_fallback=empresa_id_atual(),
    )
    if venda_em_uso is not None:
        try:
            # Venda já referencia o arquivo OU já tem NF/boleto da mesma NF:
            # NÃO apaga Cloudinary/disco, NÃO limpa a venda, NÃO remove o
            # Documento (ícone da listagem pode depender dele).
            # Apenas marca venda_id para sair da fila de Recém-Chegados.
            if not documento.venda_id:
                documento.venda_id = venda_em_uso.id
            if not documento.empresa_id and venda_em_uso.empresa_id:
                documento.empresa_id = venda_em_uso.empresa_id
            db.session.commit()
            limpar_cache_dashboard()
            current_app.logger.info(
                f"[deletar_arquivo_dashboard] Doc {doc_id} reconciliado com "
                f"venda {venda_em_uso.id} (arquivo preservado)."
            )
            return jsonify(
                ok=True,
                mensagem='Documento já estava em uso na venda e foi removido da fila. O arquivo foi preservado.',
            )
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f"Erro ao proteger exclusão do documento {doc_id}: {e}")
            return jsonify(ok=False, mensagem='Erro ao excluir documento no banco de dados.'), 500

    try:
        if documento.public_id or documento.url_arquivo:
            _deletar_cloudinary_seguro(
                public_id=documento.public_id,
                url=documento.url_arquivo,
                resource_type='raw',
            )
        caminho_rel = (documento.caminho_arquivo or '').strip()
        if caminho_rel:
            base_path = current_app.root_path
            caminho_abs = os.path.join(base_path, caminho_rel)
            if os.path.isfile(caminho_abs):
                os.remove(caminho_abs)
    except Exception as e:
        current_app.logger.warning(f"Não foi possível excluir fisicamente o documento {doc_id}: {e}")

    try:
        db.session.delete(documento)
        db.session.commit()
        limpar_cache_dashboard()
        return jsonify(ok=True, mensagem='Documento removido.')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Erro ao excluir documento {doc_id} do banco: {e}")
        return jsonify(ok=False, mensagem='Erro ao excluir documento no banco de dados.'), 500


@documentos_bp.route('/arquivos/deletar_em_massa', methods=['POST'])
def deletar_arquivos_massa():
    """Exclui múltiplos documentos (Cloudinary + banco) da seção de documentos recentes."""
    data = request.get_json(silent=True) or {}
    ids_para_deletar = data.get('ids', [])

    if not isinstance(ids_para_deletar, list) or not ids_para_deletar:
        return jsonify(ok=False, status='erro', mensagem='Nenhum ID fornecido.'), 400

    try:
        ids = list({int(x) for x in ids_para_deletar if x is not None and str(x).strip()})
    except (TypeError, ValueError):
        return jsonify(ok=False, status='erro', mensagem='IDs inválidos.'), 400

    if not ids:
        return jsonify(ok=False, status='erro', mensagem='Nenhum ID válido informado.'), 400

    documentos = query_documentos_tenant().filter(Documento.id.in_(ids)).all()
    if not documentos:
        return jsonify(ok=False, status='erro', mensagem='Nenhum documento encontrado para exclusão.'), 404
    if any(not _usuario_pode_gerenciar_documento(doc) for doc in documentos):
        return jsonify(ok=False, status='erro', mensagem='Acesso negado para um ou mais documentos.'), 403

    try:
        eid_fb = empresa_id_atual()
        apagados = []
        for documento in documentos:
            venda_em_uso = _venda_referencia_arquivo_documento(
                documento, empresa_id_fallback=eid_fb,
            )
            if venda_em_uso is not None:
                # Não apaga Cloudinary/disco nem o Documento: só marca venda_id.
                if not documento.venda_id:
                    documento.venda_id = venda_em_uso.id
                if not documento.empresa_id and venda_em_uso.empresa_id:
                    documento.empresa_id = venda_em_uso.empresa_id
                continue

            if documento.public_id and (os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL')):
                try:
                    cloudinary.uploader.destroy(documento.public_id, resource_type='raw', timeout=_EXTERNAL_TIMEOUT)
                except Exception as ex:
                    current_app.logger.error(f"Erro ao excluir do Cloudinary {documento.public_id}: {ex}")
            caminho_rel = (documento.caminho_arquivo or '').strip()
            if caminho_rel:
                caminho_abs = os.path.join(current_app.root_path, caminho_rel)
                if os.path.isfile(caminho_abs):
                    try:
                        os.remove(caminho_abs)
                    except OSError as ex:
                        current_app.logger.warning(
                            f"Não foi possível remover arquivo local {caminho_abs}: {ex}"
                        )
            nome_arq = os.path.basename(
                (documento.caminho_arquivo or documento.url_arquivo or '').strip()
            ) or 'arquivo'
            apagados.append(
                f"Documento #{documento.id} (NF: {documento.numero_nf or 'S/N'}, {nome_arq})"
            )
            db.session.delete(documento)

        db.session.commit()
        limpar_cache_dashboard()
        if apagados:
            from app import registrar_log, texto_exclusao_massa
            registrar_log('EXCLUIR', 'DOCUMENTOS', texto_exclusao_massa('documentos', apagados))
        return jsonify(ok=True, status='sucesso', mensagem='Documentos excluídos com sucesso.', total=len(documentos))
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Erro ao excluir documentos em massa: {e}")
        return jsonify(ok=False, status='erro', mensagem='Erro ao excluir documentos em massa.'), 500


@documentos_bp.route('/venda/<int:id>/ver_boleto')
def ver_boleto_venda(id):
    """Entrega o PDF do boleto. No modal (``embed=1``) serve inline; senão redireciona à nuvem.

    Prioriza URL Cloudinary; fallback para arquivo local com guarda contra path traversal.
    """
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    path = (venda.caminho_boleto or '').strip()
    if not path:
        return _responder_ausencia_pdf(
            'Boleto não vinculado a este pedido.',
            destino=url_for('vendas.listar_vendas'),
        )
    doc = query_documentos_tenant().filter(
        or_(Documento.caminho_arquivo == path, Documento.url_arquivo == path)
    ).first()
    if doc and doc.url_arquivo:
        return _entregar_pdf_nuvem_ou_redirect(
            doc.url_arquivo,
            nome_pdf_de_url(doc.url_arquivo, f'boleto-{venda.id}.pdf'),
        )
    nome_seguro = os.path.basename(path)
    full = _resolver_caminho_documento_seguro('boletos', nome_seguro)
    if not full:
        if _quer_visualizacao_embutida():
            return html_embed_erro('Acesso ao arquivo do boleto foi negado.', 403)
        return "Forbidden", 403
    if not os.path.isfile(full):
        return _responder_ausencia_pdf('Arquivo do boleto não encontrado no servidor.')
    try:
        return _resposta_pdf_arquivo(full, f'boleto-{venda.id}.pdf')
    except FileNotFoundError:
        return _responder_ausencia_pdf('Arquivo do boleto não encontrado no disco do servidor.')
    except Exception as e:
        current_app.logger.error(f"Erro ao servir boleto (venda {id}): {e}")
        if _quer_visualizacao_embutida():
            return html_embed_erro('Erro ao acessar o arquivo do boleto.', 500)
        flash(f'Erro ao acessar o arquivo: {e}', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))


@documentos_bp.route('/venda/<int:id>/whatsapp')
def enviar_whatsapp_boleto(id):
    """Abre o WhatsApp com a cobrança do boleto, no app Business, no iOS ou no WhatsApp Web."""
    venda = query_tenant(Venda).options(joinedload(Venda.cliente)).filter_by(id=id).first_or_404()
    if not (venda.caminho_boleto or '').strip():
        flash('Boleto não vinculado a este pedido. Vincule um boleto antes de enviar cobrança.', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))
    if not venda.cliente:
        flash('Cliente não encontrado para esta venda.', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))
    telefone = getattr(venda.cliente, 'telefone', None) or ''
    telefone = (telefone or '').strip()
    if not telefone:
        flash('Este cliente não possui um telefone cadastrado.', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))
    telefone_limpo = re.sub(r'\D', '', telefone)
    if len(telefone_limpo) <= 11:
        telefone_limpo = '55' + telefone_limpo
    link_boleto = url_for('documentos.ver_boleto_venda', id=venda.id, _external=True)
    vendas_pedido = query_tenant(Venda).filter_by(
        cliente_id=venda.cliente_id,
        data_venda=venda.data_venda,
        nf=venda.nf,
    ).all()
    valor_total = sum(float(v.calcular_total()) for v in vendas_pedido)
    mensagem = (
        f"Olá, tudo bem? 🧄\n\n"
        f"Segue o link do seu boleto referente à NF {venda.nf or 'S/N'} "
        f"no valor de R$ {valor_total:,.2f}.\n\n"
        f"📄 Acesse ou baixe seu boleto aqui:\n{link_boleto}\n\n"
        f"Qualquer dúvida, estamos à disposição!"
    )
    return render_template(
        'whatsapp_abrir.html',
        telefone=telefone_limpo,
        mensagem=mensagem,
    )


@documentos_bp.route('/venda/<int:id>/ver_nf')
def ver_nf_venda(id):
    """Entrega o PDF da nota fiscal. No modal (``embed=1``) serve inline; senão redireciona à nuvem."""
    venda = query_tenant(Venda).filter_by(id=id).first_or_404()
    path = (venda.caminho_nf or '').strip()
    if not path:
        return _responder_ausencia_pdf(
            'Nota fiscal não vinculada a este pedido.',
            destino=url_for('vendas.listar_vendas'),
        )

    doc = query_documentos_tenant().filter(
        or_(Documento.caminho_arquivo == path, Documento.url_arquivo == path)
    ).first()
    if not doc:
        venda.caminho_nf = None
        db.session.commit()
        return _responder_ausencia_pdf(
            'Nota fiscal não encontrada no banco de dados. Vínculo removido.',
            destino=url_for('vendas.listar_vendas'),
        )
    if doc.url_arquivo:
        return _entregar_pdf_nuvem_ou_redirect(
            doc.url_arquivo,
            nome_pdf_de_url(doc.url_arquivo, f'nf-{venda.id}.pdf'),
        )
    nome_seguro = os.path.basename(path)
    full = _resolver_caminho_documento_seguro('notas_fiscais', nome_seguro)
    if not full:
        if _quer_visualizacao_embutida():
            return html_embed_erro('Acesso ao arquivo da nota fiscal foi negado.', 403)
        return "Forbidden", 403
    if not os.path.isfile(full):
        return _responder_ausencia_pdf('Arquivo da nota fiscal não encontrado no servidor.')
    try:
        return _resposta_pdf_arquivo(full, f'nf-{venda.id}.pdf')
    except FileNotFoundError:
        if _quer_visualizacao_embutida():
            return html_embed_erro(
                'Arquivo da Nota Fiscal não encontrado no servidor. Pode ter sido removido.',
                404,
            )
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({
                'error': 'Arquivo da Nota Fiscal não encontrado no servidor. Pode ter sido removido.'
            }), 404
        flash('Arquivo da Nota Fiscal não encontrado no disco do servidor.', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))
    except Exception as e:
        current_app.logger.error(f"Erro ao servir NF (venda {id}): {e}")
        if _quer_visualizacao_embutida():
            return html_embed_erro('Erro ao acessar o arquivo da nota fiscal.', 500)
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'error': f'Erro ao acessar o arquivo: {e}'}), 500
        flash(f'Erro ao acessar o arquivo: {e}', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))


@documentos_bp.route('/upload', methods=['POST'])
@_token_upload_required
def upload_documento():
    """
    Rota para o bot enviar arquivos. Salva na sala de espera (documentos_entrada).
    O upload para Cloudinary e criação do Documento ocorrem em
    ``_processar_documentos_pendentes`` (Organizar).
    Campo ``tipo``: 'boleto' -> boletos ; 'nfe' -> notas_fiscais
    """
    # ── LOG DE DIAGNÓSTICO OBRIGATÓRIO — primeira linha, antes de qualquer validação ──
    current_app.logger.info(
        "[upload_documento] ► DUMP BRUTO DA REQUISIÇÃO\n"
        "  IP: %s\n"
        "  Content-Type: %s | Content-Length: %s bytes\n"
        "  Authorization presente: %s\n"
        "  request.files keys: %s\n"
        "  request.form keys: %s | form data: %s\n"
        "  Filename (file/arquivo/documento): %s",
        request.remote_addr,
        request.content_type,
        request.content_length,
        bool(request.headers.get('Authorization')),
        list(request.files.keys()),
        list(request.form.keys()),
        {k: v for k, v in request.form.items()},
        next(
            (request.files.get(k).filename for k in ('file', 'arquivo', 'documento')
             if request.files.get(k) and request.files.get(k).filename),
            '(nenhum arquivo detectado)'
        ),
    )
    # ──────────────────────────────────────────────────────────────────────────────────

    # CSRF está exempt para esta rota — exemption aplicada no app.py após
    # ``register_blueprint(documentos_bp)`` via ``csrf.exempt(view_func)``.
    # Bot externo se autentica via header Authorization (token).

    arquivo = request.files.get('file') or request.files.get('arquivo') or request.files.get('documento')
    if not arquivo or not arquivo.filename:
        current_app.logger.warning("[upload_documento] ❌ Nenhum arquivo recebido. Files dict: %s", dict(request.files))
        return jsonify({'mensagem': 'Nenhum arquivo enviado.'}), 400

    nome_arquivo = secure_filename(arquivo.filename or '')
    extensao = os.path.splitext(nome_arquivo)[1].lower()

    # Extensões permitidas — inclui variações de case (secure_filename já normaliza)
    extensoes_permitidas = {'.pdf', '.png', '.jpg', '.jpeg', '.xml'}
    # MIME types permitidos — inclui 'application/octet-stream' para bots que não
    # definem Content-Type explicitamente no FormData.
    mimes_permitidos = {
        'application/pdf',
        'application/octet-stream',
        'binary/octet-stream',
        'image/png',
        'image/jpeg',
        'text/xml',
        'application/xml',
    }
    mime = (getattr(arquivo, 'mimetype', '') or '').lower().strip()

    current_app.logger.info(
        "[upload_documento] Arquivo: '%s' | Extensão: '%s' | MIME: '%s'",
        nome_arquivo, extensao, mime,
    )

    if extensao not in extensoes_permitidas:
        current_app.logger.warning("[upload_documento] ❌ Extensão não permitida: '%s'", extensao)
        return jsonify({'mensagem': f"Extensão '{extensao}' não permitida. Use .pdf, .png, .jpg ou .xml."}), 400

    # Se MIME veio em branco (alguns clientes não enviam) ou é octet-stream, aceita pela extensão
    if mime and mime not in mimes_permitidos:
        current_app.logger.warning("[upload_documento] ❌ MIME inválido: '%s'", mime)
        return jsonify({'mensagem': f"Tipo MIME '{mime}' inválido para upload."}), 400

    tipo = (request.form.get('tipo') or request.form.get('type') or '').strip().lower()
    if tipo == 'boleto':
        subpasta = 'boletos'
    elif tipo in ('nfe', 'nf', 'nota_fiscal'):
        subpasta = 'notas_fiscais'
    else:
        current_app.logger.warning("[upload_documento] ❌ Campo 'tipo' inválido: '%s'", tipo)
        return jsonify({'mensagem': "Campo 'tipo' inválido. Use 'boleto' ou 'nfe'."}), 400

    # ── 1. Salva arquivo em disco (síncrono, rápido) ─────────────────────
    try:
        base_dir = os.path.join(current_app.root_path, 'documentos_entrada')
        caminho_final = os.path.join(base_dir, subpasta)
        os.makedirs(caminho_final, exist_ok=True)
        caminho_completo = os.path.join(caminho_final, nome_arquivo)
        arquivo.stream.seek(0)
        arquivo.save(caminho_completo)
        tamanho = os.path.getsize(caminho_completo) if os.path.exists(caminho_completo) else 0
        current_app.logger.info(
            "[upload_documento] ✅ Arquivo salvo: %s (%d bytes)", caminho_completo, tamanho,
        )
    except Exception as e:
        db.session.rollback()
        current_app.logger.error("[upload_documento] ❌ EXCEÇÃO ao salvar arquivo: %s", str(e), exc_info=True)
        return erro_json(
            e,
            'Falha ao guardar arquivo. Verifique os logs do servidor.',
            chave_mensagem='mensagem',
            contexto=f'upload_documento({subpasta}):salvar',
        )

    # ── 2. Captura contexto de request ANTES de sair da thread principal ─
    uid = current_user.id if current_user.is_authenticated else None
    app_obj = current_app._get_current_object()
    _subpasta = subpasta
    _nome = nome_arquivo

    # ── 3. OCR e criação do Documento rodam em background ────────────────
    # CORRECÇÃO: O arquivo já está em documentos_entrada/<subpasta>/ — não chamamos
    # _processar_documento() que o moveria para a raiz e poderia reclassificá-lo
    # incorretamente como 'nao_identificados'. Chamamos _processar_documentos_pendentes()
    # diretamente, que processa o arquivo na pasta correta.
    def _processar_bg(caminho, user_id, subpasta_nome, nome):
        with app_obj.app_context():
            try:
                app_obj.logger.info(
                    '[OCR-BG] upload_documento: iniciando processamento de %s (subpasta=%s)',
                    nome, subpasta_nome,
                )
                # Processa diretamente os pendentes nas pastas corretas (sem mover para raiz)
                _processar_documentos_pendentes(user_id_forcado=user_id)

                # Verifica se o Documento foi criado pelo processamento
                caminho_rel = os.path.join(
                    'documentos_entrada', subpasta_nome, nome
                ).replace('\\', '/')
                doc = (
                    Documento.query
                    .filter_by(caminho_arquivo=caminho_rel)
                    .order_by(Documento.id.desc())
                    .first()
                )
                if not doc:
                    # Fallback: cria registo mínimo para que o documento apareça no painel
                    app_obj.logger.warning(
                        '[OCR-BG] upload_documento: _processar_documentos_pendentes não criou '
                        'registo para %s — criando manualmente como fallback.', nome,
                    )
                    tipo_doc = 'BOLETO' if subpasta_nome == 'boletos' else 'NOTA_FISCAL'
                    if nome.lower().endswith('.pdf'):
                        tipo_doc = _classificar_upload(
                            caminho, tipo_doc, nome, 'upload_documento_fallback',
                        )
                    doc = Documento(
                        caminho_arquivo=caminho_rel,
                        tipo=tipo_doc,
                        usuario_id=user_id,
                        empresa_id=_empresa_id_para_documento(fallback_user_id=user_id),
                        venda_id=None,
                        data_processamento=date.today(),
                    )
                    db.session.add(doc)
                    db.session.commit()
                    app_obj.logger.info('[OCR-BG] upload_documento: Documento fallback criado. ID: %s', doc.id)
                else:
                    app_obj.logger.info(
                        '[OCR-BG] upload_documento: Documento encontrado/criado. ID: %s | empresa_id: %s',
                        doc.id, doc.empresa_id,
                    )
                limpar_cache_dashboard()
            except Exception as err:
                try:
                    db.session.rollback()
                except Exception:
                    pass
                app_obj.logger.error(
                    '[OCR-BG] upload_documento(%s): %s', subpasta_nome, err,
                    exc_info=True,
                )

    threading.Thread(
        target=_processar_bg,
        args=(caminho_completo, uid, _subpasta, _nome),
        daemon=True,
    ).start()

    return jsonify({'mensagem': 'Documento recebido. Processamento em segundo plano.'}), 200


@documentos_bp.route('/api/receber_automatico', methods=['POST'])
def api_receber_automatico():
    """API para receber arquivos automaticamente. Requer token em Authorization.

    Endpoint público (token-based). O ``before_request`` deste blueprint
    está configurado para NÃO exigir login_required nesta rota.
    """
    @limiter.limit("10 per minute")
    def _impl():
        # ── LOG DE DIAGNÓSTICO OBRIGATÓRIO — primeira linha, antes de qualquer validação ──
        current_app.logger.info(
            "[api_receber_automatico] ► DUMP BRUTO DA REQUISIÇÃO\n"
            "  IP: %s\n"
            "  Content-Type: %s | Content-Length: %s bytes\n"
            "  Authorization presente: %s\n"
            "  request.files keys: %s\n"
            "  request.form keys: %s | form data: %s\n"
            "  Filename (file/arquivo/documento): %s",
            request.remote_addr,
            request.content_type,
            request.content_length,
            bool(request.headers.get('Authorization')),
            list(request.files.keys()),
            list(request.form.keys()),
            {k: v for k, v in request.form.items()},
            next(
                (request.files.get(k).filename for k in ('file', 'arquivo', 'documento')
                 if request.files.get(k) and request.files.get(k).filename),
                '(nenhum arquivo detectado)'
            ),
        )
        # ──────────────────────────────────────────────────────────────────────────────────

        token_esperado = os.environ.get('API_RECEBER_AUTOMATICO_TOKEN')
        if not token_esperado:
            return jsonify({'status': 'erro', 'mensagem': 'API_RECEBER_AUTOMATICO_TOKEN não configurado no ambiente.'}), 503
        auth = request.headers.get('Authorization', '') or ''
        # Comparação em tempo constante — mitiga timing attack.
        token_ok = (
            _token_igual(auth, token_esperado)
            or _token_igual(auth, f'Bearer {token_esperado}')
        )
        if not token_ok:
            return jsonify({'status': 'erro', 'mensagem': 'Token inválido ou ausente.'}), 403

        arquivo = request.files.get('file') or request.files.get('arquivo') or request.files.get('documento')
        if not arquivo or not arquivo.filename:
            return jsonify({'status': 'erro', 'mensagem': 'Arquivo vazio ou inexistente.'}), 400

        try:
            filename = secure_filename(arquivo.filename)
            if not filename:
                return jsonify({'status': 'erro', 'mensagem': 'Nome de arquivo inválido.'}), 400

            extensao = os.path.splitext(filename)[1].lower()
            if extensao not in {'.pdf', '.png', '.jpg', '.jpeg'}:
                return jsonify({'status': 'erro', 'mensagem': 'Extensão de arquivo não permitida.'}), 400

            tipo_bruto = (request.form.get('tipo') or request.form.get('type') or '').strip().lower()
            if tipo_bruto in ('boleto', 'boletos'):
                tipo_documento = 'BOLETO'
            elif tipo_bruto in ('nfe', 'nf', 'nota_fiscal', 'nota fiscal', 'notas_fiscais'):
                tipo_documento = 'NOTA_FISCAL'
            else:
                tipo_documento = 'NOTA_FISCAL' if ('nfe' in filename.lower() or 'nota' in filename.lower()) else 'BOLETO'

            user_id = None
            if current_user.is_authenticated:
                user_id = current_user.id
            else:
                primeiro_user = Usuario.query.first()
                if primeiro_user:
                    user_id = primeiro_user.id

            # ── 1. Salva em disco sempre (síncrono, rápido) ──────────────
            pasta = current_app.config['UPLOAD_FOLDER']
            os.makedirs(pasta, exist_ok=True)
            caminho_local = os.path.join(pasta, filename)
            arquivo.stream.seek(0)
            arquivo.save(caminho_local)
            caminho_relativo = os.path.relpath(caminho_local, current_app.root_path)
            if extensao == '.pdf':
                tipo_documento = _classificar_upload(
                    caminho_local, tipo_documento, filename, 'api_receber_automatico',
                )

            # ── 2. Processa valor do formulário ───────────────────────────
            valor_raw = (
                request.form.get('valor')
                or request.form.get('valor_boleto')
                or request.form.get('valor_total')
                or None
            )
            valor_doc = None
            if valor_raw is not None and str(valor_raw).strip() != '':
                try:
                    from routes.caixa import _limpar_valor_moeda
                    valor_doc = _limpar_valor_moeda(valor_raw)
                except Exception:
                    try:
                        valor_doc = float(str(valor_raw).replace('.', '').replace(',', '.'))
                    except Exception:
                        valor_doc = None

            # ── 3. Cria Documento imediatamente (sem esperar Cloudinary) ─
            novo_documento = Documento(
                url_arquivo=None,      # preenchido pela thread de Cloudinary
                public_id=None,
                caminho_arquivo=caminho_relativo,
                tipo=tipo_documento,
                numero_nf=(request.form.get('numero_nf') or request.form.get('nf') or None),
                razao_social=(request.form.get('razao_social') or request.form.get('pagador') or None),
                valor=valor_doc,
                usuario_id=user_id,
                empresa_id=_empresa_id_para_documento(fallback_user_id=user_id),
                venda_id=None,
                data_processamento=date.today(),
            )
            db.session.add(novo_documento)
            db.session.commit()
            doc_id = novo_documento.id
            limpar_cache_dashboard()

            # ── 4. Upload Cloudinary em background (não bloqueia o worker) ─
            tem_cloudinary = bool(
                os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL')
            )
            if tem_cloudinary:
                app_obj = current_app._get_current_object()
                _caminho_local = caminho_local
                _doc_id = doc_id

                def _upload_cloudinary_bg(caminho, documento_id):
                    with app_obj.app_context():
                        # Upload Cloudinary (não precisa de lock — não acessa o BD)
                        try:
                            with open(caminho, 'rb') as f:
                                resultado_nuvem = cloudinary.uploader.upload(
                                    f, resource_type='raw', timeout=_EXTERNAL_TIMEOUT,
                                )
                        except Exception as err:
                            app_obj.logger.error(
                                '[CLOUDINARY-BG] api_receber_automatico: falha no upload: %s',
                                err, exc_info=True,
                            )
                            return

                        url_nuvem = resultado_nuvem.get('secure_url')
                        pub_id = resultado_nuvem.get('public_id')
                        if not url_nuvem:
                            return

                        # Atualização no BD: serializada com o mesmo lock do pipeline
                        # OCR para evitar deadlock (DeadlockDetected) na tabela documentos.
                        # Retry com backoff exponencial como camada extra de segurança.
                        _MAX_RETRIES = 3
                        for _tentativa in range(_MAX_RETRIES):
                            # Aguarda a vez: libera ao final de cada iteração
                            _doc_processing_lock.acquire(blocking=True)
                            try:
                                doc = (
                                    Documento.query
                                    .filter_by(id=documento_id)
                                    .first()
                                )
                                if doc:
                                    doc.url_arquivo = url_nuvem
                                    doc.public_id = pub_id
                                    db.session.commit()
                                    app_obj.logger.info(
                                        '[CLOUDINARY-BG] api_receber_automatico:'
                                        ' doc_id=%s → %s', documento_id, url_nuvem,
                                    )
                                break  # sucesso
                            except Exception as err:
                                import psycopg2.errors as _pg_errors
                                try:
                                    db.session.rollback()
                                except Exception:
                                    pass
                                _is_deadlock = isinstance(
                                    getattr(err, 'orig', None),
                                    _pg_errors.DeadlockDetected,
                                )
                                if _is_deadlock and _tentativa < _MAX_RETRIES - 1:
                                    _wait = 0.2 * (2 ** _tentativa)  # 0.2 s, 0.4 s, 0.8 s
                                    app_obj.logger.warning(
                                        '[CLOUDINARY-BG] Deadlock detectado (tentativa %d/%d).'
                                        ' Aguardando %.1fs antes de retry.',
                                        _tentativa + 1, _MAX_RETRIES, _wait,
                                    )
                                    import time as _time
                                    _time.sleep(_wait)
                                else:
                                    app_obj.logger.error(
                                        '[CLOUDINARY-BG] api_receber_automatico: %s',
                                        err, exc_info=True,
                                    )
                                    break
                            finally:
                                _doc_processing_lock.release()

                threading.Thread(
                    target=_upload_cloudinary_bg,
                    args=(_caminho_local, _doc_id),
                    daemon=True,
                ).start()

            return jsonify({
                'status': 'success',
                'mensagem': 'Arquivo recebido',
                'documento_id': doc_id,
                'url_arquivo': None,   # Cloudinary populará em background
            }), 200
        except Exception as e:
            db.session.rollback()
            return erro_json(
                e,
                'Falha ao registrar arquivo recebido.',
                extras={'status': 'erro'},
                chave_mensagem='mensagem',
                contexto='api_receber_automatico:registrar',
            )

    return _impl()


@documentos_bp.route('/api/bot/upload', methods=['POST'])
def api_bot_upload():
    """Rota dedicada para o bot externo (Node.js / entregador.py) enviar boletos/NFes.

    Autenticação via header X-API-KEY validado contra a variável de ambiente
    API_BOT_TOKEN. Aceita campos: file/arquivo/documento (arquivo),
    tipo (boleto|nfe), numero_nf/nf, razao_social/emitente/beneficiario,
    valor/valor_total, data_vencimento/vencimento e empresa_id (opcional;
    padrão ``API_BOT_EMPRESA_ID``).

    O ``Documento`` é gravado no banco ANTES da resposta 200 com os metadados
    do bot; a resposta traz ``documento_id``/``empresa_id``. O OCR em background
    NÃO sobrescreve NF/valor/vencimento válidos quando o PDF é rasterizado.
    """
    @limiter.limit("10 per minute")
    def _impl():
        # ── LOG DE DIAGNÓSTICO OBRIGATÓRIO — PRIMEIRA LINHA, antes de qualquer validação ──
        # Este bloco regista TODO o conteúdo bruto do pedido para permitir diagnóstico
        # de documentos que "desaparecem" silenciosamente (ex.: cliente JNS).
        try:
            _filename_debug = next(
                (request.files.get(k).filename for k in ('file', 'arquivo', 'documento')
                 if request.files.get(k) and request.files.get(k).filename),
                '(nenhum arquivo detectado)'
            )
            _mime_debug = next(
                (getattr(request.files.get(k), 'mimetype', '') for k in ('file', 'arquivo', 'documento')
                 if request.files.get(k)),
                ''
            )
        except Exception:
            _filename_debug = '(erro ao inspecionar files)'
            _mime_debug = '(erro)'

        current_app.logger.info(
            "[api_bot_upload] ► DUMP BRUTO DA REQUISIÇÃO\n"
            "  IP: %s\n"
            "  Content-Type: %s | Content-Length: %s bytes\n"
            "  X-API-KEY presente: %s\n"
            "  request.files keys: %s\n"
            "  request.form keys: %s\n"
            "  form data (todos os campos): %s\n"
            "  Filename detectado: %s\n"
            "  MIME detectado: %s",
            request.remote_addr,
            request.content_type,
            request.content_length,
            bool(request.headers.get('X-API-KEY')),
            list(request.files.keys()),
            list(request.form.keys()),
            {k: v for k, v in request.form.items()},
            _filename_debug,
            _mime_debug,
        )
        # ──────────────────────────────────────────────────────────────────────────────────

        token_enviado = request.headers.get('X-API-KEY') or ''
        token_verdadeiro = os.environ.get('API_BOT_TOKEN')

        if not token_verdadeiro:
            current_app.logger.error(
                "[api_bot_upload] ❌ API_BOT_TOKEN não está configurado no ambiente do Render!"
            )
            return jsonify({'erro': 'Servidor mal configurado: API_BOT_TOKEN ausente.'}), 503

        # Comparação em tempo constante — mitiga timing attack.
        if not _token_igual(token_enviado, token_verdadeiro):
            current_app.logger.warning(
                "[api_bot_upload] ❌ Token inválido recebido. Token enviado: '%s...'",
                token_enviado[:8],
            )
            return jsonify({'erro': 'Acesso negado. Token inválido ou ausente.'}), 403

        arquivo = request.files.get('file') or request.files.get('arquivo') or request.files.get('documento')
        if not arquivo or not arquivo.filename:
            current_app.logger.warning("[api_bot_upload] ❌ Nenhum arquivo recebido na requisição.")
            return jsonify({'erro': 'Nenhum arquivo enviado.'}), 400

        nome_arquivo = secure_filename(arquivo.filename or '')
        if not nome_arquivo:
            return jsonify({'erro': 'Nome de arquivo inválido.'}), 400

        extensao = os.path.splitext(nome_arquivo)[1].lower()
        extensoes_permitidas = {'.pdf', '.png', '.jpg', '.jpeg'}
        # MIME types permitidos — inclui 'application/octet-stream' para compatibilidade
        # com clientes que não definem o Content-Type explicitamente no FormData.
        mimes_permitidos = {
            'application/pdf',
            'application/octet-stream',
            'binary/octet-stream',
            'image/png',
            'image/jpeg',
        }
        mime = (getattr(arquivo, 'mimetype', '') or '').lower().strip()

        current_app.logger.info(
            "[api_bot_upload] Arquivo: '%s' | Extensão: '%s' | MIME: '%s'",
            nome_arquivo, extensao, mime,
        )

        if extensao not in extensoes_permitidas:
            current_app.logger.warning("[api_bot_upload] ❌ Extensão não permitida: '%s'", extensao)
            return jsonify({'erro': f"Extensão '{extensao}' não permitida. Use .pdf"}), 400

        # Se a extensão é .pdf mas o MIME veio como octet-stream, aceita (bot sem MIME explícito)
        if mime and mime not in mimes_permitidos:
            current_app.logger.warning("[api_bot_upload] ❌ MIME inválido: '%s'", mime)
            return jsonify({'erro': f"Tipo MIME '{mime}' inválido para upload."}), 400

        tipo = (request.form.get('tipo') or request.form.get('type') or '').strip().lower()
        if tipo == 'boleto':
            subpasta = 'boletos'
        elif tipo == 'nfe':
            subpasta = 'notas_fiscais'
        else:
            current_app.logger.warning("[api_bot_upload] ❌ Campo 'tipo' inválido: '%s'", tipo)
            return jsonify({'erro': "Campo 'tipo' inválido. Use 'boleto' ou 'nfe'."}), 400

        empresa_id, user_id, origem_tenant, erro_tenant = _resolver_tenant_bot()
        if erro_tenant:
            status_erro, msg_erro = erro_tenant
            return jsonify({'erro': msg_erro}), status_erro
        if empresa_id is None:
            current_app.logger.error(
                "[api_bot_upload] ❌ Nenhum tenant resolvido (sem empresa_id no form, sem "
                "API_BOT_EMPRESA_ID e sem usuário DONO). Documento '%s' recusado.", nome_arquivo,
            )
            return jsonify({
                'erro': 'Empresa de destino indefinida. Configure API_BOT_EMPRESA_ID no servidor.',
            }), 503

        numero_nf = (request.form.get('numero_nf') or request.form.get('nf') or '').strip() or None
        # Nunca aceitar ano 202x (prefixo de vencimento no nome) como NF do bot
        from app import _nf_parece_ano_calendario, _parse_data_flex
        if numero_nf and _nf_parece_ano_calendario(numero_nf):
            current_app.logger.warning(
                "[api_bot_upload] numero_nf='%s' parece ano — ignorando (usar NF do nome/OCR).",
                numero_nf,
            )
            numero_nf = None
        razao_social = (
            request.form.get('razao_social')
            or request.form.get('emitente')
            or request.form.get('beneficiario')
            or ''
        ).strip() or None
        valor_raw = (
            request.form.get('valor')
            or request.form.get('valor_total')
            or request.form.get('valor_boleto')
            or ''
        ).strip()
        valor_doc = None
        if valor_raw:
            try:
                from routes.caixa import _limpar_valor_moeda
                from decimal import Decimal
                parsed = _limpar_valor_moeda(valor_raw)
                # 0.00 após parse de string não-vazia costuma ser falha; ainda assim
                # valores reais zero são raros em boleto — só aceita > 0 aqui.
                if isinstance(parsed, Decimal) and parsed > 0:
                    valor_doc = parsed
                elif parsed and float(parsed) > 0:
                    valor_doc = parsed
            except Exception:
                valor_doc = None
            if valor_doc is None:
                current_app.logger.warning("[api_bot_upload] Valor ignorado (formato inválido): '%s'", valor_raw)

        venc_raw = (
            request.form.get('data_vencimento')
            or request.form.get('vencimento')
            or ''
        ).strip()
        data_vencimento_doc = None
        if venc_raw:
            data_vencimento_doc, _ = _parse_data_flex(venc_raw)
            if data_vencimento_doc is None:
                current_app.logger.warning(
                    "[api_bot_upload] Vencimento ignorado (formato inválido): '%s'", venc_raw,
                )

        base_dir = os.path.join(current_app.root_path, 'documentos_entrada')
        caminho_final = os.path.join(base_dir, subpasta)
        os.makedirs(caminho_final, exist_ok=True)
        nome_original = nome_arquivo
        nome_arquivo = _nome_arquivo_disponivel(caminho_final, subpasta, nome_arquivo)
        if nome_arquivo != nome_original:
            current_app.logger.warning(
                "[api_bot_upload] Nome '%s' já usado por outro documento — salvando como '%s'.",
                nome_original, nome_arquivo,
            )
        # Se o bot não mandou NF, tenta pelo nome padronizado (..._NF28416.pdf)
        if not numero_nf:
            from app import _extrair_nf_do_nome_arquivo
            numero_nf = _extrair_nf_do_nome_arquivo(nome_arquivo)
        caminho_completo = os.path.join(caminho_final, nome_arquivo)
        caminho_rel = f'documentos_entrada/{subpasta}/{nome_arquivo}'

        current_app.logger.info(
            "[api_bot_upload] Processando: arquivo='%s' | subpasta='%s' | empresa_id=%s (origem=%s) "
            "| user_id=%s | numero_nf=%s | razao_social=%s | valor=%s | vencimento=%s",
            nome_arquivo, subpasta, empresa_id, origem_tenant, user_id,
            numero_nf, razao_social, valor_doc, data_vencimento_doc,
        )

        # ── 1. Salva arquivo e grava o Documento ANTES de responder ──────
        # Se o worker do Render reiniciar durante o OCR em background, o
        # registro já existe no banco e continua visível na fila.
        try:
            arquivo.stream.seek(0)
            arquivo.save(caminho_completo)
            tipo_doc = 'BOLETO' if subpasta == 'boletos' else 'NOTA_FISCAL'
            if extensao == '.pdf':
                tipo_doc = _classificar_upload(
                    caminho_completo, tipo_doc, nome_arquivo, 'api_bot_upload',
                )
                subpasta_lida = 'boletos' if tipo_doc == 'BOLETO' else 'notas_fiscais'
                if subpasta_lida != subpasta:
                    import shutil
                    novo_dir = os.path.join(base_dir, subpasta_lida)
                    os.makedirs(novo_dir, exist_ok=True)
                    nome_destino = _nome_arquivo_disponivel(novo_dir, subpasta_lida, nome_arquivo)
                    novo_caminho = os.path.join(novo_dir, nome_destino)
                    shutil.move(caminho_completo, novo_caminho)
                    current_app.logger.info(
                        "[classificacao-pdf] '%s' movido de %s para %s antes do vínculo.",
                        nome_arquivo,
                        subpasta,
                        subpasta_lida,
                    )
                    caminho_completo = novo_caminho
                    nome_arquivo = nome_destino
                    subpasta = subpasta_lida
                    caminho_rel = f'documentos_entrada/{subpasta}/{nome_arquivo}'
            documento = Documento(
                caminho_arquivo=caminho_rel,
                tipo=tipo_doc,
                numero_nf=numero_nf,
                nf_extraida=numero_nf,
                razao_social=razao_social,
                valor=valor_doc,
                data_vencimento=data_vencimento_doc,
                usuario_id=user_id,
                empresa_id=empresa_id,
                venda_id=None,
                data_processamento=date.today(),
            )
            db.session.add(documento)
            db.session.commit()
            doc_id = documento.id
            limpar_cache_dashboard()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(
                "[api_bot_upload] ❌ EXCEÇÃO ao salvar/registrar '%s': %s", nome_arquivo, e, exc_info=True,
            )
            return erro_json(e, 'Falha ao salvar arquivo do bot.', contexto='api_bot_upload:salvar')

        current_app.logger.info(
            "[api_bot_upload] ✅ Documento ID=%s gravado (empresa_id=%s, venda_id=NULL) — "
            "visível na fila até o vínculo automático.", doc_id, empresa_id,
        )

        app_obj = current_app._get_current_object()

        # ── 2. OCR + upload Cloudinary + vínculo por NF em background ────
        # Não chamamos _processar_documento(): ele move o arquivo para a raiz
        # de documentos_entrada/ e pode reclassificá-lo como 'nao_identificados'.
        def _processar_bg_bot(documento_id, uid):
            with app_obj.app_context():
                try:
                    resultado_ocr = _processar_documentos_pendentes(user_id_forcado=uid)
                    app_obj.logger.info(
                        '[OCR-BG] api_bot_upload: doc_id=%s | processados=%s | vinculos=%s | '
                        'erros=%s | msgs=%s',
                        documento_id,
                        resultado_ocr.get('processados', 0),
                        resultado_ocr.get('vinculos_novos', 0),
                        resultado_ocr.get('erros', 0),
                        resultado_ocr.get('mensagens', []),
                    )
                except Exception as err:
                    try:
                        db.session.rollback()
                    except Exception:
                        pass
                    app_obj.logger.error(
                        '[OCR-BG] api_bot_upload: doc_id=%s EXCEÇÃO no OCR/vínculo: %s',
                        documento_id, err, exc_info=True,
                    )
                try:
                    _log_estado_final_documento_bot(app_obj, documento_id)
                    limpar_cache_dashboard()
                except Exception as err:
                    app_obj.logger.error(
                        '[api_bot_upload] doc_id=%s falha ao consultar estado final: %s',
                        documento_id, err, exc_info=True,
                    )

        threading.Thread(
            target=_processar_bg_bot,
            args=(doc_id, user_id),
            daemon=True,
        ).start()

        return jsonify({
            'status': 'success',
            'mensagem': 'Documento recebido. Processamento OCR em segundo plano.',
            'documento_id': doc_id,
            'empresa_id': empresa_id,
            'arquivo': nome_arquivo,
        }), 200

    return _impl()


@documentos_bp.route('/processar_documentos', methods=['POST'])
def processar_documentos():
    """Rota para processar documentos manualmente (opcional, via AJAX)."""
    resultado = _processar_documentos_pendentes()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(ok=True, **resultado)
    flash(f"Processados {resultado['processados']} documento(s).", 'success')
    if resultado['erros'] > 0:
        flash(f"Erros: {resultado['erros']}.", 'error')
    return redirect(url_for('dashboard.dashboard'))


@documentos_bp.route('/reprocessar_boletos', methods=['POST'])
def reprocessar_boletos():
    """Re-lê os PDFs em documentos_entrada/boletos e atualiza numero_nf
    (e demais campos) nos Documentos."""
    r = _reprocessar_boletos_atualizar_extracao()
    flash(f"Boletos reprocessados: {r['atualizados']} atualizado(s).", 'success')
    if r['erros'] > 0:
        flash(f"Erros ao reprocessar: {r['erros']}.", 'error')
    return redirect(url_for('dashboard.dashboard'))


@documentos_bp.route('/admin/arquivos')
def admin_arquivos():
    """Lista os documentos do tenant atual, ordenados pelos mais recentes.

    Restrito a admins do tenant (DONO/MASTER) — funcionário comum vê apenas
    a fila do dashboard com os documentos atribuídos a ele.
    """
    if not _e_admin_tenant():
        flash('Acesso negado. Apenas administradores podem gerenciar arquivos.', 'error')
        return redirect(url_for('dashboard.dashboard'))
    busca = (request.args.get('busca') or '').strip()
    query = query_documentos_tenant()
    if busca:
        termo = f"%{busca}%"
        filtros = [
            Documento.numero_nf.ilike(termo),
            Documento.razao_social.ilike(termo),
            Venda.nf.ilike(termo),
            Cliente.nome_cliente.ilike(termo),
        ]
        if busca.isdigit():
            busca_id = int(busca)
            filtros.extend([
                Documento.id == busca_id,
                Documento.venda_id == busca_id,
                Venda.id == busca_id,
            ])
        query = query.outerjoin(Documento.venda)\
                     .outerjoin(Venda.cliente)\
                     .options(
                         contains_eager(Documento.venda).contains_eager(Venda.cliente)
                     )\
                     .filter(or_(*filtros))\
                     .distinct()
    else:
        query = query.options(
            joinedload(Documento.venda).joinedload(Venda.cliente)
        )
    documentos = query.order_by(Documento.data_processamento.desc(), Documento.id.desc()).all()
    return render_template('gerenciar_arquivos.html', documentos=documentos, busca=busca)


@documentos_bp.route('/arquivos/upload_massa', methods=['POST'])
def upload_massa_arquivos():
    if not _e_admin_tenant():
        return jsonify({'success': False, 'error': 'Apenas administradores podem importar arquivos.'}), 403

    arquivos = request.files.getlist('arquivos[]')
    if not arquivos or all((not arq) or (not arq.filename) for arq in arquivos):
        return jsonify({'success': False, 'error': 'Nenhum arquivo selecionado.'}), 400

    if len(arquivos) > 20:
        return jsonify({'success': False, 'error': 'Selecione no máximo 20 arquivos por envio.'}), 400

    arquivos_salvos = 0
    arquivos_processados = 0
    erros_processamento = []
    documentos_ids = []
    try:
        for arquivo in arquivos:
            if not arquivo or not arquivo.filename:
                continue

            nome_seguro = secure_filename(arquivo.filename)
            if not nome_seguro:
                continue

            pasta_upload = current_app.config['UPLOAD_FOLDER']
            os.makedirs(pasta_upload, exist_ok=True)
            caminho_temporario = os.path.join(pasta_upload, nome_seguro)
            arquivo.save(caminho_temporario)

            try:
                _processar_documento(caminho_temporario, user_id_forcado=current_user.id)
                arquivos_processados += 1
                doc_criado = Documento.query.filter(
                    Documento.caminho_arquivo.ilike(f"%/{nome_seguro}")
                ).order_by(Documento.id.desc()).first()
                if doc_criado:
                    documentos_ids.append(doc_criado.id)
            except Exception as e:
                erros_processamento.append(f'{nome_seguro}: {str(e)}')
            arquivos_salvos += 1

        if arquivos_salvos == 0:
            return jsonify({'success': False, 'error': 'Nenhum arquivo válido foi enviado.'}), 400

        if arquivos_processados == 0 and erros_processamento:
            return jsonify({'success': False, 'error': 'Nenhum arquivo pôde ser processado. Verifique o formato dos documentos.'}), 500

        msg = f'{arquivos_processados} arquivo(s) importado(s) e enviado(s) para extração automática.'
        if erros_processamento:
            msg += f' {len(erros_processamento)} arquivo(s) com falha foram ignorados.'
        limpar_cache_dashboard()
        return jsonify({'success': True, 'mensagem': msg, 'erros': erros_processamento})
    except Exception as e:
        return erro_json(
            e,
            'Falha ao processar upload em massa.',
            extras={'success': False},
            chave_mensagem='error',
            contexto='upload_massa_arquivos',
        )


@documentos_bp.route('/admin/arquivos/deletar_massa', methods=['POST'])
def admin_arquivos_deletar_massa():
    """Exclusão em massa de documentos do tenant. Recebe lista de IDs via form ou JSON.

    Pós-auditoria P0: filtra exclusivamente pelo tenant do usuário (DONO/MASTER).
    Funcionário comum não tem permissão administrativa de massa.
    """
    if not _e_admin_tenant():
        flash('Acesso negado. Apenas administradores podem gerenciar arquivos.', 'error')
        return redirect(url_for('dashboard.dashboard'))
    ids_raw = request.form.getlist('ids[]') or request.form.getlist('ids') or (request.get_json(silent=True) or {}).get('ids', [])
    if not ids_raw:
        flash('Nenhum arquivo selecionado.', 'warning')
        return redirect(url_for('documentos.admin_arquivos'))
    try:
        ids = list({int(x) for x in ids_raw if x is not None and str(x).strip()})
    except (TypeError, ValueError):
        flash('IDs inválidos.', 'error')
        return redirect(url_for('documentos.admin_arquivos'))
    if not ids:
        flash('Nenhum arquivo selecionado.', 'warning')
        return redirect(url_for('documentos.admin_arquivos'))
    try:
        docs = query_documentos_tenant().filter(Documento.id.in_(ids)).all()
        removidos = 0
        preservados = 0
        apagados = []
        eid_fb = empresa_id_atual()
        for d in docs:
            venda_em_uso = _venda_referencia_arquivo_documento(
                d, empresa_id_fallback=eid_fb,
            )
            if venda_em_uso is not None:
                # Arquivo/NF já em uso na venda: não apaga Cloudinary nem o Documento.
                if not d.venda_id:
                    d.venda_id = venda_em_uso.id
                if not d.empresa_id and venda_em_uso.empresa_id:
                    d.empresa_id = venda_em_uso.empresa_id
                preservados += 1
                continue
            if d.public_id and (os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL')):
                try:
                    cloudinary.uploader.destroy(d.public_id, resource_type='raw', timeout=_EXTERNAL_TIMEOUT)
                except Exception as ex:
                    current_app.logger.error(f"Erro ao excluir do Cloudinary {d.public_id}: {ex}")
            nome_arq = os.path.basename((d.caminho_arquivo or d.url_arquivo or '').strip()) or 'arquivo'
            apagados.append(f"Documento #{d.id} (NF: {d.numero_nf or 'S/N'}, {nome_arq})")
            db.session.delete(d)
            removidos += 1
        db.session.commit()
        if apagados:
            from app import registrar_log, texto_exclusao_massa
            registrar_log('EXCLUIR', 'DOCUMENTOS', texto_exclusao_massa('documentos', apagados))
        if preservados and removidos:
            flash(
                f'{removidos} documento(s) excluído(s); {preservados} preservado(s) '
                f'por estarem vinculados a vendas.',
                'success',
            )
        elif preservados:
            flash(
                f'{preservados} documento(s) já estavam em uso em vendas e foram '
                f'removidos da fila sem apagar o arquivo.',
                'success',
            )
        else:
            flash(f'{removidos} documento(s) excluído(s) com sucesso!', 'success')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Erro ao deletar documentos em massa: {e}")
        flash('Erro ao excluir documentos. Tente novamente.', 'error')
    return redirect(url_for('documentos.admin_arquivos'))


@documentos_bp.route('/admin/arquivos/desvincular-massa', methods=['POST'])
@login_required
def admin_arquivos_desvincular_massa():
    """Tira o vínculo dos documentos selecionados sem apagar o PDF.

    ``venda_id`` volta a nulo para a fila de Recém-Chegados. Se o caminho da
    venda aponta para o arquivo, o campo é limpo. Se a venda ficar sem
    nenhum documento, ``caminho_nf`` e ``caminho_boleto`` são limpos.
    """
    if not _e_admin_tenant():
        flash('Acesso negado. Apenas administradores podem gerenciar arquivos.', 'error')
        return redirect(url_for('dashboard.dashboard'))

    payload = request.get_json(silent=True) or {}
    ids_raw = (
        request.form.getlist('documento_ids')
        or request.form.getlist('documento_ids[]')
        or request.form.getlist('ids')
        or request.form.getlist('ids[]')
        or payload.get('documento_ids')
        or payload.get('ids')
        or []
    )
    if not ids_raw:
        flash('Nenhum arquivo selecionado.', 'warning')
        return redirect(url_for('documentos.admin_arquivos'))
    try:
        ids = list({int(x) for x in ids_raw if x is not None and str(x).strip()})
    except (TypeError, ValueError):
        flash('IDs inválidos.', 'error')
        return redirect(url_for('documentos.admin_arquivos'))
    if not ids:
        flash('Nenhum arquivo selecionado.', 'warning')
        return redirect(url_for('documentos.admin_arquivos'))

    try:
        from app import _caminho_venda_casa_com_paths, _paths_do_documento, registrar_log

        docs = (
            query_documentos_tenant()
            .filter(Documento.id.in_(ids))
            .order_by(Documento.id.asc())
            .all()
        )
        vendas_cache = {}
        logs = []
        devolvidos = 0
        for doc in docs:
            venda_id_anterior = doc.venda_id
            doc.venda_id = None
            venda = None
            if venda_id_anterior:
                venda = vendas_cache.get(venda_id_anterior)
                if venda is None and venda_id_anterior not in vendas_cache:
                    venda = (
                        query_tenant(Venda)
                        .options(joinedload(Venda.cliente))
                        .filter_by(id=venda_id_anterior)
                        .first()
                    )
                    vendas_cache[venda_id_anterior] = venda
                else:
                    venda = vendas_cache.get(venda_id_anterior)
            if venda is not None:
                paths = _paths_do_documento(doc)
                limpou_nf = False
                limpou_boleto = False
                if _caminho_venda_casa_com_paths(venda.caminho_nf, paths):
                    venda.caminho_nf = None
                    limpou_nf = True
                if _caminho_venda_casa_com_paths(venda.caminho_boleto, paths):
                    venda.caminho_boleto = None
                    venda.data_vencimento = None
                    limpou_boleto = True
                db.session.flush()
                restantes = query_documentos_tenant().filter(
                    Documento.venda_id == venda.id,
                ).count()
                if restantes == 0:
                    venda.caminho_nf = None
                    venda.caminho_boleto = None
                    venda.data_vencimento = None
                    limpou_nf = True
                    limpou_boleto = True
                if limpou_nf:
                    marcar_heranca_bloqueada([venda], 'nf')
                if limpou_boleto:
                    marcar_heranca_bloqueada([venda], 'boleto')
            nome_cliente = '—'
            if venda is not None and venda.cliente and (venda.cliente.nome_cliente or '').strip():
                nome_cliente = venda.cliente.nome_cliente.strip()
            if venda_id_anterior:
                logs.append(
                    f"Desvinculou documento #{doc.id} (NF: {doc.numero_nf or 'S/N'}) "
                    f"da Venda #{venda_id_anterior} (Cliente: {nome_cliente})."
                )
                devolvidos += 1
            else:
                logs.append(
                    f"Desvinculou documento #{doc.id} (NF: {doc.numero_nf or 'S/N'}). "
                    f"Já estava sem venda."
                )
        db.session.commit()
        limpar_cache_dashboard()
        for descricao in logs:
            registrar_log('DESVINCULAR', 'DOCUMENTOS', descricao)
        if devolvidos:
            flash(
                f'{devolvidos} documento(s) desvinculado(s) e devolvido(s) à fila '
                f'de Documentos Recém-Chegados. Os PDFs não foram apagados.',
                'success',
            )
        else:
            flash('Nenhum dos documentos selecionados estava vinculado a uma venda.', 'warning')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Erro ao desvincular documentos em massa: {e}")
        flash('Erro ao desvincular documentos. Tente novamente.', 'error')
    return redirect(url_for('documentos.admin_arquivos'))


@documentos_bp.route('/admin/reprocessar-vencimentos', methods=['GET', 'POST'])
def admin_reprocessar_vencimentos():
    """Reprocessa todos os PDFs de boletos vinculados às vendas para
    extrair/atualizar data_vencimento.

    MASTER-only: a operação varre TODOS os boletos do SaaS para extrair
    data_vencimento; abrir para DONO reabriria a brecha cross-tenant.
    GET: exibe página de confirmação com preview
    POST: executa o reprocessamento
    """
    @master_required
    def _impl():
        if request.method == 'GET':
            total_com_boleto = Venda.query.filter(Venda.caminho_boleto.isnot(None)).count()
            total_sem_vencimento = Venda.query.filter(
                Venda.caminho_boleto.isnot(None),
                Venda.data_vencimento.is_(None),
            ).count()
            return f'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Reprocessar Vencimentos</title>
    <link rel="stylesheet" href="/static/css/output.css">
</head>
<body class="bg-gray-100 min-h-screen flex items-center justify-center">
    <div class="bg-white rounded-xl shadow-lg p-8 max-w-lg w-full">
        <h1 class="text-2xl font-bold text-emerald-700 mb-4">Reprocessar Vencimentos</h1>
        <p class="text-gray-700 mb-4">
            Esta ação irá re-ler todos os PDFs de boletos vinculados às vendas e extrair a <strong>data de vencimento</strong> de cada um.
        </p>
        <div class="bg-emerald-50 border border-emerald-200 rounded-lg p-4 mb-6">
            <p class="text-sm text-emerald-800"><strong>Total de vendas com boleto:</strong> {total_com_boleto}</p>
            <p class="text-sm text-emerald-800"><strong>Vendas sem data de vencimento:</strong> {total_sem_vencimento}</p>
        </div>
        <form method="POST" class="flex gap-3">
            <input type="hidden" name="csrf_token" value="{generate_csrf()}"/>
            <button type="submit" class="bg-emerald-700 text-white px-6 py-3 rounded-xl hover:bg-emerald-600 transition font-semibold">
                Executar Reprocessamento
            </button>
            <a href="/vendas" class="bg-gray-200 text-gray-700 px-6 py-3 rounded-xl hover:bg-gray-300 transition font-medium">
                Cancelar
            </a>
        </form>
    </div>
</body>
</html>'''

        resultado = _reprocessar_vencimentos_vendas()

        return f'''<!DOCTYPE html>
<html lang="pt-BR">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Resultado do Reprocessamento</title>
    <link rel="stylesheet" href="/static/css/output.css">
</head>
<body class="bg-gray-100 min-h-screen flex items-center justify-center p-4">
    <div class="bg-white rounded-xl shadow-lg p-8 max-w-2xl w-full">
        <h1 class="text-2xl font-bold text-emerald-700 mb-4">Reprocessamento Concluído</h1>
        <div class="grid grid-cols-2 gap-4 mb-6">
            <div class="bg-blue-50 border border-blue-200 rounded-lg p-4 text-center">
                <p class="text-3xl font-bold text-blue-700">{resultado['total']}</p>
                <p class="text-sm text-blue-600">Total com boleto</p>
            </div>
            <div class="bg-emerald-50 border border-emerald-200 rounded-lg p-4 text-center">
                <p class="text-3xl font-bold text-emerald-700">{resultado['atualizados']}</p>
                <p class="text-sm text-emerald-600">Atualizados</p>
            </div>
            <div class="bg-amber-50 border border-amber-200 rounded-lg p-4 text-center">
                <p class="text-3xl font-bold text-amber-700">{resultado['sem_data']}</p>
                <p class="text-sm text-amber-600">Sem data no PDF</p>
            </div>
            <div class="bg-red-50 border border-red-200 rounded-lg p-4 text-center">
                <p class="text-3xl font-bold text-red-700">{resultado['erros']}</p>
                <p class="text-sm text-red-600">Erros</p>
            </div>
        </div>
        <details class="mb-6">
            <summary class="cursor-pointer text-sm font-medium text-gray-700 hover:text-emerald-700">Ver detalhes ({len(resultado['detalhes'])} registros)</summary>
            <div class="mt-2 bg-gray-50 rounded-lg p-4 max-h-64 overflow-y-auto text-xs font-mono">
                {"<br>".join(resultado['detalhes']) if resultado['detalhes'] else "Nenhum detalhe disponível."}
            </div>
        </details>
        <a href="/vendas" class="inline-block bg-emerald-700 text-white px-6 py-3 rounded-xl hover:bg-emerald-600 transition font-semibold">
            Voltar para Vendas
        </a>
    </div>
</body>
</html>'''

    return _impl()


def _parse_valor_edicao_documento(valor_raw):
    """Aceita float/int/Decimal ou string BR ('1.800,00', 'R$ 1.800,00').

    Retorna ``(Decimal|None, mensagem_erro|None)``. ``None`` no valor
    significa "campo omitido / limpar" — o caller decide se limpa ou ignora.
    """
    if valor_raw is None:
        return None, None
    if isinstance(valor_raw, bool):
        return None, 'Valor inválido.'
    if isinstance(valor_raw, Decimal):
        return valor_raw, None
    if isinstance(valor_raw, (int, float)):
        try:
            return Decimal(str(valor_raw)), None
        except (InvalidOperation, ValueError):
            return None, 'Valor inválido.'

    s = str(valor_raw).strip()
    if not s:
        return None, None
    s = re.sub(r'R\$\s*', '', s, flags=re.IGNORECASE).replace(' ', '')
    if ',' in s:
        s = s.replace('.', '').replace(',', '.')
    try:
        return Decimal(s), None
    except (InvalidOperation, ValueError):
        return None, 'Valor inválido. Use formato como 1800.00 ou 1.800,00.'


@documentos_bp.route('/api/documentos/<int:id>/editar', methods=['POST', 'PUT'])
def editar_documento(id):
    """Corrige dados OCR do documento (NF, razão social, valor) antes do vínculo.

    Body JSON esperado:
        - numero_nf: string
        - razao_social: string
        - valor: float ou string monetária BR ('1.800,00')
    """
    documento = query_documentos_tenant().filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_documento(documento):
        return _resposta_sem_permissao()

    dados = request.get_json(silent=True) or {}
    if not isinstance(dados, dict):
        return jsonify(status='error', mensagem='JSON inválido.'), 400

    numero_nf = dados.get('numero_nf', documento.numero_nf)
    razao_social = dados.get('razao_social', documento.razao_social)
    valor_raw = dados.get('valor', documento.valor)

    if numero_nf is not None:
        numero_nf = str(numero_nf).strip() or None
    if razao_social is not None:
        razao_social = str(razao_social).strip() or None
        if razao_social and len(razao_social) > 200:
            return jsonify(
                status='error',
                mensagem='Razão social muito longa (máx. 200 caracteres).',
            ), 400
    if numero_nf and len(numero_nf) > 50:
        return jsonify(
            status='error',
            mensagem='Número da NF muito longo (máx. 50 caracteres).',
        ), 400

    valor, erro_valor = _parse_valor_edicao_documento(valor_raw)
    if erro_valor:
        return jsonify(status='error', mensagem=erro_valor), 400
    if valor is not None and valor < 0:
        return jsonify(status='error', mensagem='Valor não pode ser negativo.'), 400

    try:
        documento.numero_nf = numero_nf
        # Mantém o cache OCR alinhado com a correção manual (auto-vínculo
        # e diagnósticos leem nf_extraida || numero_nf).
        documento.nf_extraida = numero_nf
        documento.razao_social = razao_social
        if 'valor' in dados:
            documento.valor = valor
        db.session.commit()
        limpar_cache_dashboard()
    except Exception as e:
        db.session.rollback()
        return erro_json(
            e,
            'Erro ao atualizar o documento.',
            status=500,
            chave_mensagem='mensagem',
            extras={'status': 'error'},
            contexto='editar_documento',
        )

    valor_out = float(documento.valor) if documento.valor is not None else None
    return jsonify(
        status='success',
        mensagem='Documento atualizado com sucesso!',
        dados={
            'id': documento.id,
            'numero_nf': documento.numero_nf,
            'razao_social': documento.razao_social,
            'valor': valor_out,
        },
    )


@documentos_bp.route('/documento/<int:id>/vincular', methods=['POST'])
def vincular_documento_venda(id):
    """Associa o documento a um pedido (venda). Espera venda_id (primeira_venda_id do pedido)."""
    documento = query_documentos_tenant().filter_by(id=id).first_or_404()
    if not _usuario_pode_gerenciar_documento(documento):
        return _resposta_sem_permissao()
    venda_id = request.form.get('venda_id') or (request.get_json(silent=True) or {}).get('venda_id')
    if not venda_id:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='Informe o pedido (venda_id).'), 400
        flash('Informe o pedido para vincular.', 'error')
        return redirect(url_for('dashboard.dashboard'))
    try:
        venda_id = int(venda_id)
    except (TypeError, ValueError):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='venda_id inválido.'), 400
        flash('Pedido inválido.', 'error')
        return redirect(url_for('dashboard.dashboard'))
    venda = (
        query_tenant(Venda)
        .options(joinedload(Venda.cliente))
        .filter_by(id=venda_id)
        .first()
    )
    if not venda:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='Pedido não encontrado.'), 404
        flash('Pedido não encontrado.', 'error')
        return redirect(url_for('dashboard.dashboard'))
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()

    payload_vinculo = request.get_json(silent=True) or {}
    forcar_divergencia = _valor_verdadeiro(
        request.form.get('forcar_divergencia', payload_vinculo.get('forcar_divergencia'))
    )
    msg_cnpj = _mensagem_divergencia_cnpj(documento, venda)
    if msg_cnpj and not forcar_divergencia:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify(
                ok=False,
                mensagem=msg_cnpj,
                error=msg_cnpj,
                divergencia_cnpj=True,
            ), 400
        flash(msg_cnpj, 'error')
        return redirect(url_for('dashboard.dashboard'))

    path = (documento.caminho_arquivo or '').strip() or (documento.url_arquivo or '').strip()
    if not path:
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='Documento sem arquivo para vincular.'), 400
        flash('Documento sem arquivo para vincular.', 'error')
        return redirect(url_for('dashboard.dashboard'))

    from app import _gravar_caminhos_documento, _resolver_tipo_vinculo
    tipo_resolvido, motivo_tipo = _resolver_tipo_vinculo(
        caminho=path,
        tipo_declarado=documento.tipo,
        nome_arquivo=os.path.basename(path),
        origem='vincular_documento_venda',
    )
    if tipo_resolvido not in ('BOLETO', 'NOTA_FISCAL'):
        tipo_resolvido = 'BOLETO' if (documento.tipo or '').upper() == 'BOLETO' else 'NOTA_FISCAL'
        current_app.logger.info(
            "[classificacao-pdf] Documento %s sem classificação conclusiva antes do vínculo. "
            "Mantido %s. Motivo: %s",
            documento.id,
            tipo_resolvido,
            motivo_tipo,
        )
    is_boleto = tipo_resolvido == 'BOLETO'
    # Bloqueia apenas se ESTE tipo de documento já estiver vinculado.
    # NF e boleto podem coexistir no mesmo pedido.
    if is_boleto and (venda.caminho_boleto or '').strip():
        msg_bloqueio = 'Este pedido já possui boleto vinculado.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem=msg_bloqueio, error=msg_bloqueio), 400
        flash(msg_bloqueio, 'error')
        return redirect(url_for('dashboard.dashboard'))
    if (not is_boleto) and (venda.caminho_nf or '').strip():
        msg_bloqueio = 'Este pedido já possui NF vinculada.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem=msg_bloqueio, error=msg_bloqueio), 400
        flash(msg_bloqueio, 'error')
        return redirect(url_for('dashboard.dashboard'))

    try:
        if (documento.tipo or '').upper() != tipo_resolvido:
            documento.tipo = tipo_resolvido
        documento.venda_id = venda_id
        vendas_pedido = _vendas_do_pedido(venda)

        data_venc_boleto = None
        if is_boleto and documento.data_vencimento:
            data_venc_boleto = documento.data_vencimento
        elif is_boleto:
            path_full = os.path.join(current_app.root_path, path)
            if os.path.isfile(path_full):
                dados_pdf = _processar_pdf(path_full, 'BOLETO')
                if dados_pdf and dados_pdf.get('data_vencimento'):
                    data_venc_boleto = dados_pdf['data_vencimento']
                    documento.data_vencimento = data_venc_boleto

        _gravar_caminhos_documento(
            vendas_pedido,
            tipo_resolvido,
            path,
            data_vencimento=data_venc_boleto if is_boleto else None,
            ler_vencimento=is_boleto and data_venc_boleto is None,
        )

        # Cascata por chave composta: NF normalizada + empresa faturadora
        # + raiz do CNPJ do cliente (matriz/filial). NF igual de outra
        # faturadora ou de outro cliente fica de fora. No máximo 3 pedidos
        # distintos (origem + filiais).
        nf_venda = (venda.nf or '').strip()
        fat_origem = normalizar_empresa_faturadora(venda.empresa_faturadora)
        raiz_origem = obter_raiz_cnpj_cliente(venda)
        eid_origem = getattr(venda, 'empresa_id', None)
        ignoradas_faturadora = 0
        ignoradas_raiz = 0
        if nf_venda and nf_venda != '-':
            candidatas = (
                query_tenant(Venda)
                .options(joinedload(Venda.cliente))
                .filter(
                    Venda.id != venda.id,
                    Venda.nf.isnot(None),
                    Venda.nf != '',
                    Venda.nf != '-',
                )
                .all()
            )
            ids_pedido = {getattr(v, 'id', None) for v in vendas_pedido}
            nf_origem_norm = nf_normalizada(nf_venda)
            irmas = []
            for outra in candidatas:
                if outra.id in ids_pedido:
                    continue
                if getattr(outra, 'empresa_id', None) != eid_origem:
                    continue
                if mesma_chave_composta_venda(venda, outra):
                    irmas.append(outra)
                    continue
                # Auditoria: mesma NF normalizada, mas faturadora ou raiz diverge.
                if nf_normalizada(outra.nf) != nf_origem_norm:
                    continue
                if normalizar_empresa_faturadora(outra.empresa_faturadora) != fat_origem:
                    ignoradas_faturadora += 1
                elif obter_raiz_cnpj_cliente(outra) != raiz_origem:
                    ignoradas_raiz += 1

            # 2 ou 3 pedidos: transferência. Acima disso não propaga.
            _grupo_irmaos = [venda, *irmas]
            if grupo_dentro_limite_transferencia(_grupo_irmaos):
                for outra in irmas:
                    _gravar_caminhos_documento(
                        [outra],
                        tipo_resolvido,
                        path,
                        data_vencimento=(
                            data_venc_boleto if is_boleto and not outra.data_vencimento else None
                        ),
                        somente_se_vazio=True,
                        ler_vencimento=is_boleto and not outra.data_vencimento and data_venc_boleto is None,
                    )
            elif qtd_pedidos_transferencia(_grupo_irmaos) > 3:
                current_app.logger.info(
                    "[vincular_documento_venda] NF %s: cascata não aplicada "
                    "(grupo acima de 3 pedidos com a mesma faturadora e raiz de CNPJ).",
                    nf_venda,
                )

        if ignoradas_faturadora:
            current_app.logger.info(
                "[vincular_documento_venda] NF %s: %s venda(s) ignorada(s) "
                "por empresa faturadora diferente de '%s'.",
                nf_venda,
                ignoradas_faturadora,
                fat_origem or 'SEM FATURADORA',
            )
        if ignoradas_raiz:
            current_app.logger.info(
                "[vincular_documento_venda] NF %s: %s venda(s) ignorada(s) "
                "por raiz de CNPJ diferente de '%s'.",
                nf_venda,
                ignoradas_raiz,
                raiz_origem,
            )

        _sincronizar_documentos_pendentes_apos_vinculo(
            venda,
            documento.tipo,
            path=path,
            numero_nf=documento.numero_nf or documento.nf_extraida or venda.nf,
        )
        herdar_documentos_transferencia(vendas_pedido)

        db.session.commit()
        limpar_cache_dashboard()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"[vincular_documento_venda] Erro ao vincular documento ID {id} na venda {venda_id}: {e}")
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='Erro ao salvar vínculo do documento.'), 500
        flash('Erro ao salvar vínculo do documento.', 'error')
        return redirect(url_for('dashboard.dashboard'))

    from app import registrar_log
    nome_cliente = (venda.cliente.nome_cliente if venda.cliente else None) or '—'
    registrar_log(
        'VINCULAR',
        'DOCUMENTOS',
        (
            f"Vinculou documento #{documento.id} (NF: {documento.numero_nf or 'S/N'}) "
            f"à Venda #{venda.id} (Cliente: {nome_cliente})."
        ),
    )

    c = venda.cliente
    if c is None:
        # Cliente removido ou vínculo órfão: responde com sucesso genérico
        # em vez de quebrar com AttributeError no acesso a c.nome_cliente.
        current_app.logger.warning(
            '[vincular_documento_venda] venda_id=%s não tem cliente vinculado '
            '— respondendo com mensagem genérica.',
            venda_id,
        )
        tipo_doc = (documento.tipo or '').upper()
        msg = 'Boleto vinculado ao pedido.' if tipo_doc == 'BOLETO' else 'Documento vinculado ao pedido.'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=True, sucesso=True, mensagem=msg, doc_id=documento.id)
        flash(msg, 'success')
        return redirect(url_for('dashboard.dashboard'))

    rs = (c.razao_social or '').strip()
    label_cliente = f"{c.nome_cliente} ({rs})" if rs else c.nome_cliente
    tipo_doc = (documento.tipo or '').upper()
    if tipo_doc == 'BOLETO':
        msg = f'Boleto vinculado ao cliente: {label_cliente}.'
    else:
        msg = f'Documento vinculado ao pedido (Cliente: {label_cliente}, NF: {venda.nf or "-"}).'
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(ok=True, sucesso=True, mensagem=msg, doc_id=documento.id)
    flash(msg, 'success')
    return redirect(url_for('dashboard.dashboard'))


@documentos_bp.route('/venda/<int:venda_id>/desvincular_documento', methods=['POST'])
def desvincular_documento_venda(venda_id):
    """Quebra o vínculo entre um documento (boleto ou NF) e um pedido.

    Não exclui o ``Documento`` em si — apenas:
      * limpa ``caminho_boleto`` / ``caminho_nf`` neste pedido e bloqueia
        a herança automática, para a listagem não recolocar o arquivo;
      * se outro pedido de transferência ainda usa o mesmo caminho, aponta
        ``Documento.venda_id`` para ele e não apaga o arquivo;
      * zera ``Venda.data_vencimento`` quando o boleto é desvinculado.

    Espera ``tipo`` no corpo (form ou JSON) com um de: ``BOLETO`` | ``NF``.
    Resposta: JSON quando AJAX, redirect+flash em fluxo navegado.
    """
    venda = query_tenant(Venda).filter_by(id=venda_id).first_or_404()
    if not _usuario_pode_gerenciar_venda(venda):
        return _resposta_sem_permissao()

    payload = request.get_json(silent=True) or {}
    tipo = (request.form.get('tipo') or payload.get('tipo') or '').strip().upper()
    if tipo not in ('BOLETO', 'NF'):
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(ok=False, mensagem='Tipo inválido (use BOLETO ou NF).'), 400
        flash('Tipo de documento inválido.', 'error')
        return redirect(request.referrer or url_for('vendas.listar_vendas'))

    try:
        vendas_pedido = _vendas_do_pedido(venda)
        # Coleta caminhos atuais antes de limpar — usados para localizar o
        # Documento no banco (a FK Documento.venda_id pode estar NULL em
        # vínculos órfãos, então casamos por caminho_arquivo também).
        caminhos_alvo = set()
        for vv in vendas_pedido:
            if tipo == 'BOLETO':
                cb = (vv.caminho_boleto or '').strip()
                if cb:
                    caminhos_alvo.add(cb)
            else:
                cn = (vv.caminho_nf or '').strip()
                if cn:
                    caminhos_alvo.add(cn)

        # 1) Quebra a FK Documento.venda_id em todos os docs ligados ao pedido
        #    (filtra por tipo + venda_id explícito + caminhos coletados).
        docs_q = query_documentos_tenant().filter(
            Documento.tipo == tipo,
        )
        venda_ids_pedido = [v.id for v in vendas_pedido]
        if venda_ids_pedido and caminhos_alvo:
            docs_q = docs_q.filter(or_(
                Documento.venda_id.in_(venda_ids_pedido),
                Documento.caminho_arquivo.in_(list(caminhos_alvo)),
            ))
        elif venda_ids_pedido:
            docs_q = docs_q.filter(Documento.venda_id.in_(venda_ids_pedido))
        elif caminhos_alvo:
            docs_q = docs_q.filter(Documento.caminho_arquivo.in_(list(caminhos_alvo)))
        else:
            docs_q = docs_q.filter(False)

        documentos_afetados = docs_q.all()
        marcar_heranca_bloqueada(vendas_pedido, 'boleto' if tipo == 'BOLETO' else 'nf')

        # Limpa só este pedido. Irmãs de transferência conservam o caminho.
        for vv in vendas_pedido:
            if tipo == 'BOLETO':
                vv.caminho_boleto = None
                # data_vencimento herdada do boleto: zerar para evitar que
                # um boleto antigo mantenha o pedido aparentando vencido.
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
    except Exception as e:
        db.session.rollback()
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return erro_json(
                e,
                'Erro ao desvincular documento.',
                chave_mensagem='mensagem',
                contexto='desvincular_documento_venda',
            )
        erro_flash(
            e,
            'Erro ao desvincular documento.',
            contexto='desvincular_documento_venda',
        )
        return redirect(request.referrer or url_for('vendas.listar_vendas'))

    nomes_arquivo = []
    for doc in documentos_afetados:
        bruto = (doc.caminho_arquivo or doc.url_arquivo or '').strip()
        nome = os.path.basename(bruto) if bruto else f'documento #{doc.id}'
        if nome and nome not in nomes_arquivo:
            nomes_arquivo.append(nome)
    arquivo = ', '.join(nomes_arquivo) if nomes_arquivo else 'nenhum arquivo localizado'
    nome_cli_desv = (
        venda.cliente.nome_cliente
        if venda.cliente and (venda.cliente.nome_cliente or '').strip()
        else '—'
    )
    from app import registrar_log
    registrar_log(
        'DESVINCULAR',
        'DOCUMENTOS',
        (
            f"Desvinculou {tipo} da Venda #{venda.id}. Arquivo: {arquivo}. "
            f"Cliente: {nome_cli_desv}."
        ),
    )

    msg = 'Boleto desvinculado do pedido.' if tipo == 'BOLETO' else 'Nota fiscal desvinculada do pedido.'
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(ok=True, sucesso=True, mensagem=msg, tipo=tipo, removidos=len(documentos_afetados))
    flash(msg, 'success')
    return redirect(request.referrer or url_for('vendas.listar_vendas'))


@documentos_bp.route('/admin/raio_x', methods=['GET'])
def raio_x():
    """Diagnóstico: últimos 5 documentos cadastrados e ID do usuário atual.

    MASTER-only: a query lê documentos cross-tenant para diagnóstico.
    """
    @master_required
    def _impl():
        docs = Documento.query.order_by(Documento.id.desc()).limit(5).all()
        page = '''<!DOCTYPE html>
<html lang="pt-BR">
<head><meta charset="UTF-8"><title>Raio-X Documentos</title>
<style>body{font-family:system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:1rem;background:#f5f5f5;}h1{color:#0d9488;}table{border-collapse:collapse;width:100%;background:white;box-shadow:0 1px 3px rgba(0,0,0,.1);}th,td{padding:.75rem;text-align:left;border-bottom:1px solid #e5e7eb;}th{background:#0d9488;color:white;}tr:hover{background:#f0fdfa;}p.info{background:#e0f2fe;padding:1rem;border-radius:8px;margin-bottom:1.5rem;}</style>
</head>
<body>
<h1>🔍 Raio-X Documentos</h1>
<p class="info"><strong>Seu ID atual:</strong> ''' + str(current_user.id) + ''' (usuário: ''' + str(current_user.username) + ''')</p>
<h2>Últimos 5 documentos</h2>
<table>
<tr><th>ID</th><th>Nome do Arquivo</th><th>ID Dono (usuario_id)</th><th>Status</th><th>Data de Upload</th></tr>'''
        for d in docs:
            nome = os.path.basename(d.caminho_arquivo or '')
            status = 'Vinculado' if d.venda_id else 'Sem vínculo'
            usuario_id_str = str(d.usuario_id) if d.usuario_id is not None else '<em>NULL</em>'
            data_str = d.data_processamento.strftime('%d/%m/%Y') if d.data_processamento else '-'
            page += f'<tr><td>{d.id}</td><td>{nome}</td><td>{usuario_id_str}</td><td>{status}</td><td>{data_str}</td></tr>'
        page += '''</table>
</body></html>'''
        return page

    return _impl()


@documentos_bp.route('/admin/resgatar_orfaos', methods=['POST'])
def resgatar_orfaos():
    """Atribui ao usuário atual (MASTER) todos os documentos com usuario_id NULL.

    MASTER-only: ação varre documentos sem owner em todo o SaaS.
    """
    @master_required
    def _impl():
        db.session.rollback()
        try:
            orfaos = Documento.query.filter(Documento.usuario_id.is_(None)).all()
            count = len(orfaos)
            for doc in orfaos:
                doc.usuario_id = current_user.id
            db.session.commit()
            flash(f'Recuperados {count} documento(s) órfão(s).', 'success')
        except Exception as e:
            db.session.rollback()
            erro_flash(e, 'Erro ao resgatar documentos órfãos.', contexto='resgatar_orfaos')
        return redirect(url_for('dashboard.dashboard'))

    return _impl()


@documentos_bp.route('/admin/forcar_leitura_pasta', methods=['POST'])
def forcar_leitura_pasta():
    """Rota de emergência: lê PDFs em boletos e notas_fiscais, cria registros
    Documento para os que não existem no banco.

    MASTER-only: opera diretamente sobre o filesystem do servidor.
    """
    @master_required
    def _impl():
        db.session.rollback()
        base_dir = os.path.join(current_app.root_path, 'documentos_entrada')
        pastas = {
            'BOLETO': os.path.join(base_dir, 'boletos'),
            'NOTA_FISCAL': os.path.join(base_dir, 'notas_fiscais'),
        }
        ressuscitados = 0
        try:
            for tipo, pasta in pastas.items():
                if not os.path.exists(pasta):
                    continue
                for nome in os.listdir(pasta):
                    if not nome.lower().endswith('.pdf'):
                        continue
                    caminho_relativo = os.path.join(
                        'documentos_entrada',
                        'boletos' if tipo == 'BOLETO' else 'notas_fiscais',
                        nome,
                    ).replace(os.sep, '/')
                    doc_existente = Documento.query.filter_by(caminho_arquivo=caminho_relativo).first()
                    if not doc_existente:
                        caminho_full = os.path.join(
                            base_dir,
                            'boletos' if tipo == 'BOLETO' else 'notas_fiscais',
                            nome,
                        )
                        url_arquivo = None
                        public_id = None
                        if os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL'):
                            try:
                                resultado_nuvem = cloudinary.uploader.upload(
                                    caminho_full, resource_type='raw', timeout=_EXTERNAL_TIMEOUT,
                                )
                                url_arquivo = resultado_nuvem.get('secure_url')
                                public_id = resultado_nuvem.get('public_id')
                            except Exception as ex:
                                current_app.logger.error(f"Erro Cloudinary (forcar_leitura): {ex}")
                        doc = Documento(
                            caminho_arquivo=caminho_relativo,
                            url_arquivo=url_arquivo,
                            public_id=public_id,
                            tipo=tipo,
                            usuario_id=current_user.id,
                            empresa_id=_empresa_id_para_documento(fallback_user_id=current_user.id),
                            data_processamento=date.today(),
                        )
                        db.session.add(doc)
                        ressuscitados += 1
            db.session.commit()
            for tipo, pasta in pastas.items():
                if not os.path.exists(pasta):
                    continue
                for nome in os.listdir(pasta):
                    if not nome.lower().endswith('.pdf'):
                        continue
                    caminho_full = os.path.join(pasta, nome)
                    doc = Documento.query.filter_by(
                        caminho_arquivo=os.path.join(
                            'documentos_entrada',
                            'boletos' if tipo == 'BOLETO' else 'notas_fiscais',
                            nome,
                        ).replace(os.sep, '/')
                    ).first()
                    if doc and doc.url_arquivo and os.path.exists(caminho_full):
                        try:
                            os.remove(caminho_full)
                        except Exception as rm_err:
                            current_app.logger.warning(f"Aviso: não foi possível remover {caminho_full}: {rm_err}")
        except Exception as e:
            db.session.rollback()
            return erro_json(
                e,
                'Falha ao ressuscitar arquivos da pasta.',
                extras={'ressuscitados': 0},
                contexto='forcar_leitura_pasta',
            )
        return jsonify({
            'ressuscitados': ressuscitados,
            'mensagem': f'{ressuscitados} arquivo(s) ressuscitado(s) e inserido(s) no banco.',
        })

    return _impl()


@documentos_bp.route('/admin/limpar_fantasmas', methods=['POST'])
def limpar_fantasmas():
    """Remove da tabela Documento os registros cujo arquivo físico não existe mais.

    MASTER-only: limpeza global do banco/filesystem.
    """
    @master_required
    def _impl():
        db.session.rollback()
        base_path = current_app.root_path
        removidos = 0
        try:
            docs = Documento.query.filter(Documento.url_arquivo.is_(None)).limit(2000).all()
            for doc in docs:
                caminho_full = os.path.join(base_path, doc.caminho_arquivo or '')
                if doc.caminho_arquivo and not os.path.exists(caminho_full):
                    db.session.delete(doc)
                    removidos += 1
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            return erro_json(
                e,
                'Falha ao limpar documentos fantasmas.',
                extras={'removidos': 0},
                contexto='limpar_fantasmas',
            )
        return jsonify({'removidos': removidos, 'mensagem': f'{removidos} fantasma(s) removido(s) do banco.'})

    return _impl()


@documentos_bp.route('/admin/limpar_vinculos_quebrados', methods=['POST'])
def limpar_vinculos_quebrados():
    """Limpa todos os vínculos quebrados:
    1. caminho_boleto/caminho_nf que apontam para documentos inexistentes
    2. Documentos com venda_id apontando para vendas inexistentes

    MASTER-only: operação de manutenção global.
    """
    @master_required
    def _impl():
        try:
            limpos_boleto = 0
            limpos_nf = 0
            limpos_docs = 0

            # ── Boletos: batch query em vez de N+1 ──────────────────────────────
            # Carrega todos os caminhos de boleto em uma query; depois resolve
            # quais existem no banco com um único IN(...) sobre Documento.
            vendas_com_boleto = Venda.query.filter(Venda.caminho_boleto.isnot(None)).all()
            caminhos_boleto = {
                (v.caminho_boleto or '').strip()
                for v in vendas_com_boleto
                if (v.caminho_boleto or '').strip()
            }
            if caminhos_boleto:
                docs_boleto = Documento.query.filter(
                    or_(
                        Documento.caminho_arquivo.in_(caminhos_boleto),
                        Documento.url_arquivo.in_(caminhos_boleto),
                    )
                ).with_entities(Documento.caminho_arquivo, Documento.url_arquivo).all()
                caminhos_boleto_com_doc = set()
                for cam, url in docs_boleto:
                    if cam:
                        caminhos_boleto_com_doc.add(cam.strip())
                    if url:
                        caminhos_boleto_com_doc.add(url.strip())
            else:
                caminhos_boleto_com_doc = set()

            for v in vendas_com_boleto:
                caminho = (v.caminho_boleto or '').strip()
                if caminho and caminho not in caminhos_boleto_com_doc:
                    v.caminho_boleto = None
                    limpos_boleto += 1

            # ── NFs: mesma abordagem batch ────────────────────────────────────
            vendas_com_nf = Venda.query.filter(Venda.caminho_nf.isnot(None)).all()
            caminhos_nf = {
                (v.caminho_nf or '').strip()
                for v in vendas_com_nf
                if (v.caminho_nf or '').strip()
            }
            if caminhos_nf:
                docs_nf = Documento.query.filter(
                    or_(
                        Documento.caminho_arquivo.in_(caminhos_nf),
                        Documento.url_arquivo.in_(caminhos_nf),
                    )
                ).with_entities(Documento.caminho_arquivo, Documento.url_arquivo).all()
                caminhos_nf_com_doc = set()
                for cam, url in docs_nf:
                    if cam:
                        caminhos_nf_com_doc.add(cam.strip())
                    if url:
                        caminhos_nf_com_doc.add(url.strip())
            else:
                caminhos_nf_com_doc = set()

            for v in vendas_com_nf:
                caminho = (v.caminho_nf or '').strip()
                if caminho and caminho not in caminhos_nf_com_doc:
                    v.caminho_nf = None
                    limpos_nf += 1

            # ── Documentos órfãos: batch query para checar venda_ids ─────────
            # Carrega todos os venda_id referenciados em Documento e verifica
            # quais ainda existem em Venda com um único IN(...).
            documentos_com_venda = Documento.query.filter(Documento.venda_id.isnot(None)).all()
            venda_ids_usados = {doc.venda_id for doc in documentos_com_venda if doc.venda_id is not None}
            if venda_ids_usados:
                vendas_existentes_ids = {
                    vid for (vid,) in
                    Venda.query.filter(Venda.id.in_(venda_ids_usados)).with_entities(Venda.id).all()
                }
            else:
                vendas_existentes_ids = set()

            for doc in documentos_com_venda:
                if doc.venda_id is not None and doc.venda_id not in vendas_existentes_ids:
                    doc.venda_id = None
                    limpos_docs += 1

            db.session.commit()
            total = limpos_boleto + limpos_nf + limpos_docs
            flash(f'✅ Limpeza concluída: {limpos_boleto} vínculo(s) de boleto, {limpos_nf} vínculo(s) de NF e {limpos_docs} documento(s) órfão(s) removidos ({total} total).', 'success')
            current_app.logger.debug(f"DEBUG LIMPEZA: {limpos_boleto} boletos, {limpos_nf} NFs e {limpos_docs} documentos órfãos limpos")
        except Exception as e:
            db.session.rollback()
            erro_flash(e, 'Erro ao limpar vínculos quebrados.', contexto='limpar_vinculos_quebrados')

        return redirect(url_for('dashboard.dashboard'))

    return _impl()


@documentos_bp.route('/debug/testar_log', methods=['POST'])
def debug_testar_log():
    """Endpoint de debug para testar criação de arquivo de log.

    MASTER-only: escreve arquivo no filesystem do servidor.
    Só responde quando ``ENABLE_DEBUG_ROUTES=1`` no ambiente.
    """
    if not _debug_routes_habilitadas():
        return _resposta_debug_desabilitado()

    @master_required
    def _impl():
        try:
            log_path = os.path.join(current_app.root_path, 'vinculo_detalhado.log')
            with open(log_path, 'w', encoding='utf-8') as f:
                f.write(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} - TESTE DE CRIAÇÃO DE ARQUIVO\n")
            return jsonify({
                'sucesso': True,
                'arquivo_criado': os.path.exists(log_path),
                'caminho': log_path,
                'tamanho': os.path.getsize(log_path) if os.path.exists(log_path) else 0,
            })
        except Exception as e:
            current_app.logger.error('Erro em debug_testar_log', exc_info=True)
            return jsonify({'sucesso': False, 'erro': 'Falha interna ao testar log. Verifique os logs do servidor.'}), 500

    return _impl()


@documentos_bp.route('/debug-vincular')
def debug_vincular():
    """Endpoint de debug para diagnóstico de vínculos - retorna todos os logs em JSON.

    Restrito a admin do tenant (decorator ``admin_required`` aplicado dinamicamente).
    Só responde quando ``ENABLE_DEBUG_ROUTES=1`` no ambiente.
    """
    if not _debug_routes_habilitadas():
        return _resposta_debug_desabilitado()

    @admin_required
    def _impl():
        try:
            resultado = _processar_documentos_pendentes(capturar_logs_memoria=True)
            resposta = {
                'sucesso': True,
                'timestamp': datetime.now().isoformat(),
                'estatisticas': {
                    'processados': resultado.get('processados', 0),
                    'vinculos_novos': resultado.get('vinculos_novos', 0),
                    'erros': resultado.get('erros', 0),
                },
                'mensagens': resultado.get('mensagens', []),
                'logs_completos': resultado.get('logs', []),
            }
            return jsonify(resposta)
        except Exception:
            db.session.rollback()
            current_app.logger.error('Erro em debug_vincular', exc_info=True)
            return jsonify({
                'sucesso': False,
                'erro': 'Falha ao processar diagnóstico. Verifique os logs do servidor.',
                'timestamp': datetime.now().isoformat(),
            }), 500

    return _impl()
