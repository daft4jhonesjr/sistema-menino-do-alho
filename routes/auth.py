"""Blueprint ``auth`` — autenticação, perfil e gestão de usuários.

Rotas extraídas do legado ``app.py``:
    * /login, /logout, /cadastro, /perfil
    * /configuracoes (preferências do usuário + ler logs de erro)
    * /api/logs/erros, /api/logs/limpar
    * /api/configuracoes/bot/status, /api/configuracoes/bot/resetar
    * /gerenciar_usuarios/*  (CRUD de usuários do tenant)
    * /api/usuarios/<id>/reset-senha  (admin redefine senha de outro usuário)
    * /api/usuarios/<id>/forcar_logout  (invalida sessões em todos os dispositivos)
    * /api/usuarios/<id>/historico_login  (últimos acessos do usuário)
    * /api/usuarios/<id>/permissoes  (configura módulos permitidos por usuário)
    * /api/minha-empresa/atualizar  (DONO/admin atualiza nome_fantasia do próprio tenant)

Endpoints novos seguem o padrão ``auth.<nome>``. Os redirects internos
e templates já foram atualizados para o novo formato.

Não aplicamos ``before_request`` com ``tenant_required`` aqui — auth POR
DEFINIÇÃO opera fora do contexto de tenant (login/cadastro são públicos;
perfil/configurações usam só ``login_required``; gerenciar_usuarios usa
``tenant_required`` explicitamente porque é função de DONO).
"""
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
import traceback
import urllib.request
import uuid

from flask import (
    Blueprint, render_template, request, redirect, url_for,
    flash, jsonify, current_app, session,
)
from flask_login import login_user, logout_user, login_required, current_user
from sqlalchemy import func
from sqlalchemy.orm import joinedload
from werkzeug.security import generate_password_hash, check_password_hash
import cloudinary
import cloudinary.uploader
import requests

from models import (
    db, Usuario, Empresa, Configuracao, HistoricoLogin, DispositivoConfiavel,
    PERFIL_DONO, PERFIL_FUNCIONARIO, PERFIL_MASTER,
    MODULOS_PERMISSAO,
)
from extensions import limiter, get_client_ip, get_redis_client
from services.auth_utils import (
    tenant_required, admin_required,
    _pos_login_landing, _is_safe_next_url,
)
from services.db_utils import empresa_id_atual, _safe_db_commit
from services.config_helpers import (
    get_config, _logs_file, _EXTERNAL_TIMEOUT,
)
from services.error_utils import erro_json, erro_flash
from services.files_utils import _arquivo_imagem_permitido


auth_bp = Blueprint('auth', __name__)


def _nivel_hierarquia(usuario):
    """Rank de privilégio: FUNCIONARIO (1) < DONO/admin (2) < MASTER (3)."""
    if usuario is None:
        return 0
    if getattr(usuario, 'is_master', lambda: False)():
        return 3
    perfil = (getattr(usuario, 'perfil', None) or '').upper()
    if perfil == PERFIL_MASTER:
        return 3
    if perfil == PERFIL_DONO or getattr(usuario, 'role', None) == 'admin':
        return 2
    return 1


def _pode_gerenciar_bot(usuario=None):
    """True para DONO, MASTER ou admin legado (role='admin')."""
    u = usuario if usuario is not None else current_user
    if u is None or not getattr(u, 'is_authenticated', False):
        return False
    if getattr(u, 'is_admin', lambda: False)():
        return True
    if getattr(u, 'is_dono', lambda: False)():
        return True
    perfil = (getattr(u, 'perfil', None) or '').upper()
    return perfil in (PERFIL_DONO, PERFIL_MASTER, 'ADMIN')


def _bot_whatsapp_credenciais():
    """URL base e token do bot-boleto (Railway)."""
    bot_url = os.environ.get(
        'BOT_WHATSAPP_URL',
        'https://bot-menino-do-alho-production.up.railway.app',
    ).rstrip('/')
    token = os.environ.get('API_BOT_TOKEN') or os.environ.get('API_TOKEN')
    return bot_url, token


def _checar_pode_gerir_admin_json(usuario_alvo):
    """Guard atômico para rotas JSON/API: impede que usuários comuns
    alterem Administradores (DONO, MASTER ou role='admin').

    Deve ser chamado ANTES de qualquer query de atualização nas rotas API.
    Retorna ``(ok, (response, status_code))`` — quando ``ok`` é False,
    retorne imediatamente o response ao cliente.

    Formato de erro compatível com o padrão ``{success, error}`` do frontend.
    """
    if usuario_alvo is None:
        return False, (jsonify(success=False, error='Usuário não encontrado.'), 404)

    nivel_alvo = _nivel_hierarquia(usuario_alvo)
    nivel_atual = _nivel_hierarquia(current_user)

    # Regra de negócio: Admin/DONO/MASTER (nível ≥ 2) só pode ser gerenciado
    # por alguém com nível igual ou superior — jamais por um usuário comum.
    if nivel_alvo >= 2 and nivel_atual < nivel_alvo:
        return False, (jsonify(
            success=False,
            error='Acesso negado: Você não possui privilégios para alterar o perfil de um Administrador.',
        ), 403)

    return True, None


def _checar_gestao_usuario_permitida(usuario_alvo):
    """Garante tenant + hierarquia na gestão de usuários.

    Permite a operação se:
      * o usuário logado está editando a si mesmo; OU
      * o usuário logado é MASTER/admin/DONO e o alvo tem nível igual ou inferior.

    DONO só gerencia usuários da própria empresa. MASTER, quando chega
    aqui, não é filtrado por tenant (``empresa_id`` nulo). Retorna
    ``(ok, redirect_response)``.
    """
    if usuario_alvo is None:
        flash('Usuario nao encontrado.', 'error')
        return False, redirect(url_for('auth.gerenciar_usuarios'))

    eh_self = current_user.is_authenticated and current_user.id == usuario_alvo.id
    if not eh_self:
        eh_gestor = (
            getattr(current_user, 'is_master', lambda: False)()
            or getattr(current_user, 'is_admin', lambda: False)()
            or getattr(current_user, 'is_dono', lambda: False)()
        )
        if not eh_gestor or _nivel_hierarquia(current_user) < _nivel_hierarquia(usuario_alvo):
            flash('Acesso negado: você não pode editar um usuário de nível superior.', 'error')
            return False, redirect(url_for('auth.gerenciar_usuarios'))

    eid_atual = empresa_id_atual()
    alvo_eid = getattr(usuario_alvo, 'empresa_id', None)
    if eid_atual and alvo_eid and alvo_eid != eid_atual:
        flash('Acesso negado: usuario pertence a outra empresa.', 'error')
        return False, redirect(url_for('auth.gerenciar_usuarios'))
    return True, None


def _autorizar_com_senha_do_logado(senha_informada):
    """Valida a senha do usuário autenticado (nunca a do usuário alvo).

    Retorna ``True`` se a senha confere. Usado para autorizar edição de
    perfil próprio ou de terceiros a partir da conta Master/Admin logada.
    """
    senha = (senha_informada or '').strip()
    if not senha:
        return False
    hash_logado = getattr(current_user, 'password_hash', None)
    if not hash_logado:
        return False
    return check_password_hash(hash_logado, senha)


def _extrair_ip_cliente() -> str:
    """Delega para o helper centralizado em extensions (rightmost-N XFF)."""
    return get_client_ip()


def extrair_dispositivo_legivel(user_agent_str):
    """Identifica plataforma e navegador a partir do User-Agent bruto."""
    if not user_agent_str:
        return 'Desconhecido'

    ua = user_agent_str.lower()

    # 1. Identificação do aparelho/sistema
    if 'ipad' in ua or ('macintosh' in ua and 'mobile' in ua):
        dispositivo = 'iPad'
    elif 'iphone' in ua:
        dispositivo = 'iPhone'
    elif 'android' in ua:
        dispositivo = 'Android'
    elif 'macintosh' in ua or 'mac os x' in ua:
        dispositivo = 'Mac'
    elif 'windows' in ua:
        dispositivo = 'Windows PC'
    elif 'linux' in ua:
        dispositivo = 'Linux'
    else:
        dispositivo = 'Dispositivo Móvel' if 'mobile' in ua else 'Computador'

    # 2. Identificação do navegador (ordem importa — Edge/Chrome antes de Safari)
    if 'edg/' in ua or 'edge/' in ua:
        navegador = 'Edge'
    elif 'crios' in ua or 'chrome' in ua or 'chromium' in ua:
        navegador = 'Chrome'
    elif 'fxios' in ua or 'firefox' in ua:
        navegador = 'Firefox'
    elif 'safari' in ua and ('version/' in ua or 'mobile/' in ua):
        navegador = 'Safari'
    else:
        navegador = 'Navegador Web'

    return f'{dispositivo} / {navegador}'


def _extrair_dispositivo_login():
    """Descrição legível do navegador/plataforma a partir do User-Agent HTTP."""
    ua_string = request.headers.get('User-Agent', '') or ''
    if not ua_string and request.user_agent is not None:
        ua_string = request.user_agent.string or ''
    return extrair_dispositivo_legivel(ua_string)[:200]


def _extrair_coordenadas_gps():
    """Lê latitude/longitude enviadas pelo navegador (JSON ou form)."""
    dados = request.get_json(silent=True) or request.form
    lat = dados.get('latitude')
    lon = dados.get('longitude')
    if lat is None or lon is None or lat == '' or lon == '':
        return None, None
    try:
        return float(lat), float(lon)
    except (TypeError, ValueError):
        return None, None


def _resolver_localizacao_por_gps(latitude, longitude):
    """Reverse geocoding via Nominatim quando o cliente envia coordenadas GPS."""
    if latitude is None or longitude is None:
        return None

    localizacao_formatada = None
    try:
        url_geo = (
            f'https://nominatim.openstreetmap.org/reverse'
            f'?format=json&lat={latitude}&lon={longitude}&zoom=16&addressdetails=1'
        )
        req = urllib.request.Request(
            url_geo,
            headers={'User-Agent': 'SistemaMeninoAlho/1.0'},
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            if resp.status == 200:
                addr = json.loads(resp.read().decode('utf-8')).get('address', {})
                bairro = (
                    addr.get('suburb')
                    or addr.get('neighbourhood')
                    or addr.get('city_district')
                    or ''
                )
                cidade = (
                    addr.get('city')
                    or addr.get('town')
                    or addr.get('municipality')
                    or ''
                )
                estado = addr.get('state_code') or addr.get('state') or ''
                partes = [p for p in [bairro, cidade, estado] if p]
                if partes:
                    localizacao_formatada = f"{', '.join(partes)} (GPS)"
                else:
                    localizacao_formatada = f'GPS: {latitude:.4f}, {longitude:.4f}'
    except Exception as exc:
        current_app.logger.warning(f'Erro no reverse geocoding GPS: {exc}')
        localizacao_formatada = f'GPS: {latitude:.4f}, {longitude:.4f}'

    return (localizacao_formatada or None)[:150]


def _resolver_localizacao_por_ip(ip):
    """Resolve localização geográfica por IP com timeout curto e fallback seguro."""
    if not ip:
        return None

    ip_lower = ip.lower().strip()
    if ip_lower in ('127.0.0.1', '::1', 'localhost'):
        return 'Ambiente Local (Desenvolvimento)'

    partes_ip = ip_lower.split('.')
    if len(partes_ip) == 4:
        try:
            octeto_a, octeto_b = int(partes_ip[0]), int(partes_ip[1])
            if octeto_a == 10:
                return f'Rede local / privada ({ip})'
            if octeto_a == 192 and octeto_b == 168:
                return f'Rede local / privada ({ip})'
            if octeto_a == 172 and 16 <= octeto_b <= 31:
                return f'Rede local / privada ({ip})'
        except ValueError:
            pass

    localizacao_formatada = ip
    try:
        url = (
            f'http://ip-api.com/json/{urllib.request.quote(ip, safe="")}'
            f'?fields=status,city,region,regionName,country'
        )
        req = urllib.request.Request(url, headers={'User-Agent': 'MeninoDoAlho/1.0'})
        with urllib.request.urlopen(req, timeout=2) as res:
            if res.status == 200:
                dados_geo = json.loads(res.read().decode('utf-8'))
                if dados_geo.get('status') == 'success':
                    cidade = (dados_geo.get('city') or '').strip()
                    estado = (
                        (dados_geo.get('region') or dados_geo.get('regionName') or '')
                        .strip()
                    )
                    if cidade and estado:
                        localizacao_formatada = f'{cidade} - {estado} ({ip})'
                    elif cidade:
                        localizacao_formatada = f'{cidade} ({ip})'
                    elif estado:
                        localizacao_formatada = f'{estado} ({ip})'
    except Exception as exc:
        current_app.logger.warning(f'Erro ao buscar geolocalizacao para {ip}: {exc}')

    return localizacao_formatada[:150]


def _registrar_historico_login(usuario, latitude=None, longitude=None,
                              ip=None, dispositivo=None, resolver_geo=False):
    """Persiste login SEMPRE (IP/dispositivo/data). Geolocalização é best-effort.

    Importante: IP e dispositivo devem ser capturados no request thread
    (ou passados explicitamente). Nunca depender de ``request`` em thread
    background — isso era a causa dos logs sumirem após o login.

    Args:
        resolver_geo: se True, tenta geolocalização no mesmo request
            (pode atrasar ~2s). Preferir False + deferred no login.
    """
    agora_utc = datetime.utcnow()
    rotulo = getattr(usuario, 'nome', None) or getattr(usuario, 'username', '?')
    registro = None
    try:
        if not ip:
            try:
                ip = _extrair_ip_cliente()
            except Exception:
                ip = None
        if not dispositivo:
            try:
                dispositivo = _extrair_dispositivo_login()
            except Exception:
                dispositivo = 'Desconhecido'

        registro = HistoricoLogin(
            usuario_id=usuario.id,
            data_hora=agora_utc,
            ip_address=ip,
            dispositivo=(dispositivo or 'Desconhecido')[:200],
            localizacao=None,
        )
        db.session.add(registro)
        db.session.commit()
        print(f'--> [AUDITORIA LOGIN] Log registrado para {rotulo} em {agora_utc}')
        current_app.logger.info(
            'AUDITORIA LOGIN: historico_login id=%s usuario_id=%s dispositivo=%s',
            registro.id, usuario.id, registro.dispositivo,
        )
    except Exception as exc:
        db.session.rollback()
        current_app.logger.warning(f'Falha ao registrar historico de login: {exc}')
        print(f'--> [AUDITORIA LOGIN] FALHA ao gravar log de {rotulo}: {exc}')
        return None

    if not resolver_geo:
        return registro

    # Geolocalização isolada: falha aqui NÃO apaga o registro já commitado.
    try:
        localizacao_formatada = None
        if latitude is not None and longitude is not None:
            localizacao_formatada = _resolver_localizacao_por_gps(latitude, longitude)
        if not localizacao_formatada:
            localizacao_formatada = _resolver_localizacao_por_ip(ip)
        if localizacao_formatada:
            registro.localizacao = localizacao_formatada
            db.session.commit()
    except Exception as geo_exc:
        db.session.rollback()
        current_app.logger.warning(
            f'Geolocalizacao do historico de login ignorada (registro {registro.id}): {geo_exc}'
        )

    return registro


def _formatar_data_historico_login(dt):
    """Formata datetime UTC para exibição no fuso America/Sao_Paulo (UTC-3)."""
    if not dt:
        return ''
    try:
        import pytz
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        dt_br = dt.astimezone(pytz.timezone('America/Sao_Paulo'))
    except Exception:
        try:
            # Fallback UTC-3 sem pytz
            from datetime import timedelta
            dt_naive = dt.replace(tzinfo=None) if getattr(dt, 'tzinfo', None) else dt
            dt_br = dt_naive - timedelta(hours=3)
        except Exception:
            dt_br = dt
    return dt_br.strftime('%d/%m/%Y às %H:%M')


def _login_wants_json():
    """True quando o cliente espera resposta JSON (fetch/AJAX)."""
    return bool(
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )


def _login_json(success, *, redirect_url=None, error=None, status=200,
                session_token=None, user_id=None):
    payload = {'success': success}
    if redirect_url:
        payload['redirect_url'] = redirect_url
    if error:
        payload['error'] = error
    if session_token:
        payload['session_token'] = session_token
    if user_id is not None:
        payload['user_id'] = user_id
    return jsonify(payload), status


def _atualizar_localizacao_historico_deferred(registro_id, ip=None,
                                             latitude=None, longitude=None):
    """Atualiza só a localização em background (opcional, não bloqueia login)."""
    if not registro_id:
        return
    app = current_app._get_current_object()

    def _run():
        with app.app_context():
            try:
                registro = HistoricoLogin.query.get(registro_id)
                if registro is None or registro.localizacao:
                    return
                localizacao = None
                if latitude is not None and longitude is not None:
                    localizacao = _resolver_localizacao_por_gps(latitude, longitude)
                if not localizacao:
                    localizacao = _resolver_localizacao_por_ip(ip)
                if localizacao:
                    registro.localizacao = localizacao
                    db.session.commit()
            except Exception as exc:
                try:
                    db.session.rollback()
                except Exception:
                    pass
                app.logger.warning(f'Geolocalizacao deferred falhou: {exc}')

    threading.Thread(target=_run, daemon=True).start()


def _extrair_credenciais_login():
    """Lê credenciais de JSON ou form-urlencoded (login tradicional)."""
    dados = request.get_json(silent=True) or request.form
    username = (dados.get('username') or dados.get('login') or dados.get('email') or '').strip()
    password = dados.get('password') or dados.get('senha') or ''
    next_url = (dados.get('next') or request.args.get('next') or '').strip()
    return username, password, next_url


# Padrão para detectar caracteres HTML/script perigosos no username
_RE_CHARS_PERIGOSOS_USERNAME = re.compile(r'[<>"\';\\]')

_USERNAME_MAX_LEN = 80
_PASSWORD_MAX_LEN = 128


def _validar_credenciais_login(username, password):
    """Valida e sanitiza username/password antes de qualquer query.

    Retorna ``(ok, mensagem_erro)`` — quando ``ok`` é False o caller deve
    responder com erro 400 imediatamente, sem consultar o banco.
    """
    if not username:
        return False, 'Preencha o campo de usuário.'
    if not password:
        return False, 'Preencha o campo de senha.'

    # Limites de tamanho (proteção contra payloads maliciosos grandes)
    if len(username) > _USERNAME_MAX_LEN:
        return False, 'Usuário inválido.'
    if len(password) > _PASSWORD_MAX_LEN:
        return False, 'Senha inválida.'

    # Bloqueia caracteres HTML/script no username (XSS / SQLi via reflection)
    if _RE_CHARS_PERIGOSOS_USERNAME.search(username):
        return False, 'Usuário contém caracteres não permitidos.'

    return True, None


MSG_LOGIN_BLOQUEADO = (
    'Muitas tentativas incorretas. Por segurança, tente novamente em 5 minutos.'
)
_LOGIN_MAX_FALHAS = 5
_LOGIN_JANELA_SEGUNDOS = 300  # 5 minutos


# ============================================================
# _BruteForceStore — contadores de tentativas com Redis + fallback
# ============================================================

class _BruteForceStore:
    """Backend para contadores de brute-force (login e 2FA).

    Prioridade:
        1. **Redis** — compartilhado entre workers Gunicorn, usa INCR
           atômico + EXPIRE.  Chaves expiram automaticamente após a janela.
        2. **Memória local** (fallback) — dicionário protegido por
           ``threading.Lock`` com timestamps ``time.time()``.  Sem Timer
           nem threads em background (evita ``RuntimeError: thread already
           started`` no Python 3.13 + Sentry).  Limpeza passiva: expirados
           são removidos ao acessar a chave ou quando o dict ultrapassa
           ``_MEM_MAX`` entradas.

    Namespace Redis: ``mda:bf:<chave>`` (nunca colide com Flask-Limiter
    ou Flask-Caching, que usam prefixos ``FLASK_LIMITER`` / ``flask_cache``).
    """

    _REDIS_NS = 'mda:bf:'
    _MEM_MAX = 5_000           # máx. entradas em memória antes da limpeza
    _WARN_THROTTLE_S = 60.0    # intervalo mínimo (s) entre warnings de Redis

    def __init__(self):
        self._mem: dict = {}
        self._lock = threading.Lock()
        self._last_warn = 0.0  # time.monotonic()

    # ── Redis ─────────────────────────────────────────────────────────────

    def _r(self):
        """Retorna cliente Redis ou None."""
        return get_redis_client()

    def _warn(self, exc):
        agora = time.monotonic()
        if agora - self._last_warn >= self._WARN_THROTTLE_S:
            self._last_warn = agora
            try:
                from flask import current_app
                current_app.logger.warning(
                    'BruteForceStore: Redis indisponível, usando fallback em memória — %s',
                    exc,
                )
            except RuntimeError:
                pass  # fora de contexto de request/app

    # ── Fallback em memória ───────────────────────────────────────────────

    def _mem_esta_bloqueado(self, chave, max_falhas, janela_s):
        agora = time.time()
        with self._lock:
            info = self._mem.get(chave)
            if not info:
                return False
            if agora - info['t'] >= janela_s:
                self._mem.pop(chave, None)
                return False
            return info['n'] >= max_falhas

    def _mem_registrar_falha(self, chave, janela_s, max_falhas):
        agora = time.time()
        with self._lock:
            # Limpeza passiva quando o dicionário fica grande demais
            if len(self._mem) >= self._MEM_MAX:
                expirados = [
                    k for k, v in list(self._mem.items())
                    if agora - v['t'] >= janela_s
                ]
                for k in expirados[:200]:
                    self._mem.pop(k, None)
            info = self._mem.get(chave)
            if not info or agora - info['t'] >= janela_s:
                self._mem[chave] = {'n': 1, 't': agora}
                return False
            info['n'] += 1
            return info['n'] >= max_falhas

    def _mem_zerar(self, chave):
        with self._lock:
            self._mem.pop(chave, None)

    # ── API pública ───────────────────────────────────────────────────────

    def esta_bloqueado(self, chave, max_falhas, janela_s):
        """Retorna True se ``chave`` excedeu ``max_falhas`` na ``janela_s``."""
        r = self._r()
        if r is not None:
            try:
                val = r.get(f'{self._REDIS_NS}{chave}')
                return val is not None and int(val) >= max_falhas
            except Exception as exc:
                self._warn(exc)
        return self._mem_esta_bloqueado(chave, max_falhas, janela_s)

    def registrar_falha(self, chave, janela_s, max_falhas):
        """Incrementa o contador; retorna True se atingiu ``max_falhas``."""
        r = self._r()
        if r is not None:
            try:
                rkey = f'{self._REDIS_NS}{chave}'
                count = r.incr(rkey)
                if count == 1:
                    r.expire(rkey, int(janela_s))
                return count >= max_falhas
            except Exception as exc:
                self._warn(exc)
        return self._mem_registrar_falha(chave, janela_s, max_falhas)

    def zerar(self, chave):
        """Remove o contador (login/2FA bem-sucedido)."""
        r = self._r()
        if r is not None:
            try:
                r.delete(f'{self._REDIS_NS}{chave}')
                return
            except Exception as exc:
                self._warn(exc)
        self._mem_zerar(chave)


# Singleton compartilhado por todo o blueprint
_brute_store = _BruteForceStore()


def _chave_falha_login(username):
    ip = _extrair_ip_cliente() or 'unknown'
    user_norm = (username or '').strip().lower()
    return f'login:{ip}|{user_norm}'


def _login_esta_bloqueado(username):
    """True se IP+username já atingiu o limite de falhas na janela atual."""
    return _brute_store.esta_bloqueado(
        _chave_falha_login(username),
        _LOGIN_MAX_FALHAS,
        _LOGIN_JANELA_SEGUNDOS,
    )


def _registrar_falha_login(username):
    """Incrementa falhas consecutivas; retorna True se passou a estar bloqueado."""
    return _brute_store.registrar_falha(
        _chave_falha_login(username),
        _LOGIN_JANELA_SEGUNDOS,
        _LOGIN_MAX_FALHAS,
    )


def _zerar_falhas_login(username):
    """Zera o contador após login bem-sucedido (bloqueio nunca é permanente)."""
    _brute_store.zerar(_chave_falha_login(username))


def _responder_erro_login(mensagem, status=401):
    if _login_wants_json():
        return _login_json(False, error=mensagem, status=status)
    flash(mensagem, 'error')
    # 429 deve preservar o status HTTP (bloqueio temporário).
    http_status = status if status >= 500 or status == 429 else 200
    return render_template('auth/login.html'), http_status


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit(
    "30 per minute",
    methods=['POST'],
    error_message='Muitas requisições. Aguarde um momento e tente novamente.',
)
def login():
    """Login do sistema.

    Segurança (brute-force):
        * Até 5 senhas incorretas consecutivas por IP + username numa
          janela de 5 minutos. Excedeu → HTTP 429 (temporário).
        * Login bem-sucedido zera o contador imediatamente.
        * Flask-Limiter (30 POST/min por IP) cobre flood de requisições.
        * GET é livre — recarregar a página de login não consome a cota.

    Fluxo:
        * Se o usuário já estiver autenticado → redireciona para landing.
        * POST: valida credenciais, bloqueia tenants suspensos/órfãos,
          chama ``login_user`` e redireciona respeitando ``next=`` (se for
          uma URL segura interna).
        * MASTER é sempre redirecionado para ``master.master_admin``.
    """
    if current_user.is_authenticated:
        destino = _pos_login_landing(current_user)
        if _login_wants_json() and request.method == 'POST':
            return _login_json(True, redirect_url=destino or url_for('auth.login'))
        return redirect(destino or url_for('auth.login'))
    if request.method == 'POST':
        try:
            username, password, next_url = _extrair_credenciais_login()

            # ── Blindagem de entrada (XSS / SQLi) ──────────────────────────
            ok_val, msg_val = _validar_credenciais_login(username, password)
            if not ok_val:
                return _responder_erro_login(msg_val, status=400)

            if _login_esta_bloqueado(username):
                return _responder_erro_login(MSG_LOGIN_BLOQUEADO, status=429)

            user = Usuario.query.filter_by(username=username).first()
            if not user or not check_password_hash(user.password_hash, password):
                # Conta a falha; o bloqueio 429 vale nas próximas tentativas
                # (máx. 5 erros na janela). Esta resposta permanece 401.
                _registrar_falha_login(username)
                return _responder_erro_login('Usuário ou senha incorretos.', status=401)

            # Senha correta: libera imediatamente o contador de erros.
            _zerar_falhas_login(username)

            # Bloqueia login em tenants suspensos (exceto MASTER).
            if not getattr(user, 'is_master', lambda: False)():
                empresa = getattr(user, 'empresa', None)
                if empresa is not None and not empresa.ativo:
                    return _responder_erro_login(
                        'Empresa suspensa. Contate o administrador do sistema.',
                        status=403,
                    )
                if not getattr(user, 'empresa_id', None):
                    return _responder_erro_login(
                        'Seu usuário não está vinculado a nenhuma empresa. Contate o administrador.',
                        status=403,
                    )

            # ── Verificação 2FA ────────────────────────────────────────────
            if getattr(user, 'two_factor_enabled', False):
                # Checa se este dispositivo já é confiável (cookie + DB)
                token_cookie = request.cookies.get('trusted_2fa_device')
                dispositivo_confiavel = False
                if token_cookie:
                    token_hash = hashlib.sha256(token_cookie.encode()).hexdigest()
                    agora_utc = datetime.utcnow()
                    registro_dc = DispositivoConfiavel.query.filter_by(
                        usuario_id=user.id, token_hash=token_hash
                    ).first()
                    if registro_dc and registro_dc.expira_em > agora_utc:
                        dispositivo_confiavel = True

                if not dispositivo_confiavel:
                    # Salva pendência na sessão (5 minutos de janela)
                    agora_ts = datetime.now(timezone.utc).timestamp()
                    session['pending_2fa_user_id'] = user.id
                    session['pending_2fa_ts'] = agora_ts
                    session['pending_2fa_next'] = next_url
                    if _login_wants_json():
                        return jsonify({'success': True, 'requires_2fa': True}), 200
                    return render_template('auth/login.html', requires_2fa=True)

            if not getattr(user, 'session_token', None):
                user.session_token = str(uuid.uuid4())
                ok_token, err_token = _safe_db_commit()
                if not ok_token:
                    return _responder_erro_login(
                        err_token or 'Erro ao iniciar a sessão. Tente novamente.',
                        status=500,
                    )

            session['session_token'] = user.session_token
            agora_ts = datetime.now(timezone.utc).timestamp()
            session['login_time'] = agora_ts
            session['last_activity'] = agora_ts
            session.permanent = True
            login_user(user, remember=False)
            latitude, longitude = _extrair_coordenadas_gps()
            # Captura IP/UA AINDA no request context; grava histórico de forma
            # síncrona (commit explícito). Geolocalização vai em background.
            ip_login = _extrair_ip_cliente()
            dispositivo_login = _extrair_dispositivo_login()
            registro_hist = _registrar_historico_login(
                user,
                latitude=latitude,
                longitude=longitude,
                ip=ip_login,
                dispositivo=dispositivo_login,
                resolver_geo=False,
            )
            if registro_hist is not None:
                _atualizar_localizacao_historico_deferred(
                    registro_hist.id,
                    ip=ip_login,
                    latitude=latitude,
                    longitude=longitude,
                )
            # Marca presença imediatamente na tabela de usuários
            try:
                import pytz
                fuso = pytz.timezone('America/Sao_Paulo')
                user.ultimo_acesso = datetime.now(fuso).replace(tzinfo=None)
                db.session.commit()
            except Exception:
                try:
                    db.session.rollback()
                except Exception:
                    pass

            destino_padrao = _pos_login_landing(user) or url_for('auth.login')
            if not _is_safe_next_url(next_url):
                next_url = destino_padrao
            # MASTER NUNCA é redirecionado para rotas operacionais, mesmo com next=.
            if getattr(user, 'is_master', lambda: False)():
                next_url = url_for('master.master_admin')

            if _login_wants_json():
                return _login_json(
                    True,
                    redirect_url=next_url,
                    session_token=user.session_token,
                    user_id=user.id,
                )

            return redirect(next_url)

        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            traceback.print_exc()
            try:
                current_app.logger.error('login: %s', e, exc_info=True)
            except Exception:
                print(f'[login] erro inesperado: {e}')
            msg_erro = (
                'Tivemos um problema de comunicação com o servidor. '
                'O serviço pode estar ocupado.'
            )
            return _responder_erro_login(msg_erro, status=500)
    return render_template('auth/login.html')


@auth_bp.route('/logout')
@login_required
def logout():
    session.pop('session_token', None)
    logout_user()
    return redirect(url_for('auth.login'))


# ============================================================
# HELPERS 2FA
# ============================================================

_2FA_MAX_TENTATIVAS = 5
_2FA_JANELA_SEGUNDOS = 300  # 5 minutos


def _chave_2fa(usuario_id):
    return f'2fa:{usuario_id}'


def _2fa_esta_bloqueado(usuario_id):
    return _brute_store.esta_bloqueado(
        _chave_2fa(usuario_id),
        _2FA_MAX_TENTATIVAS,
        _2FA_JANELA_SEGUNDOS,
    )


def _registrar_falha_2fa(usuario_id):
    _brute_store.registrar_falha(
        _chave_2fa(usuario_id),
        _2FA_JANELA_SEGUNDOS,
        _2FA_MAX_TENTATIVAS,
    )


def _zerar_tentativas_2fa(usuario_id):
    _brute_store.zerar(_chave_2fa(usuario_id))


def _gerar_cookie_dispositivo_confiavel(response, usuario_id, dispositivo_str):
    """Gera token seguro, persiste hash no DB e define cookie no response."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    agora_utc = datetime.utcnow()
    expira = agora_utc + timedelta(days=30)
    dc = DispositivoConfiavel(
        usuario_id=usuario_id,
        token_hash=token_hash,
        dispositivo=(dispositivo_str or 'Desconhecido')[:200],
        criado_em=agora_utc,
        expira_em=expira,
    )
    db.session.add(dc)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        return  # Falha silenciosa — login prossegue sem cookie de confiança
    # Detecta HTTPS para setar Secure=True
    is_https = (
        request.is_secure
        or request.environ.get('HTTP_X_FORWARDED_PROTO', '').lower() == 'https'
    )
    response.set_cookie(
        'trusted_2fa_device',
        token,
        max_age=30 * 24 * 3600,
        httponly=True,
        secure=is_https,
        samesite='Lax',
    )


# ============================================================
# ROTA: /login/verificar-2fa
# ============================================================

@auth_bp.route('/login/verificar-2fa', methods=['POST'])
def verificar_2fa_login():
    """Segunda etapa do login: verifica o código TOTP enviado pelo usuário."""
    dados = request.get_json(silent=True) or request.form
    codigo = (dados.get('codigo') or '').strip()
    confiar = bool(dados.get('confiar_dispositivo') or dados.get('confiar'))

    # Recupera pendência da sessão
    usuario_id = session.get('pending_2fa_user_id')
    ts_pendencia = session.get('pending_2fa_ts', 0)
    next_url = session.get('pending_2fa_next', '')

    if not usuario_id:
        return jsonify(success=False, error='Sessão expirada. Faça login novamente.'), 401

    # Janela de 5 minutos para concluir o 2FA
    agora_ts = datetime.now(timezone.utc).timestamp()
    if agora_ts - ts_pendencia > 300:
        session.pop('pending_2fa_user_id', None)
        session.pop('pending_2fa_ts', None)
        session.pop('pending_2fa_next', None)
        return jsonify(success=False, error='Tempo esgotado. Faça login novamente.'), 401

    if _2fa_esta_bloqueado(usuario_id):
        return jsonify(
            success=False,
            error='Muitas tentativas incorretas. Aguarde 5 minutos.',
        ), 429

    if not codigo or len(codigo) != 6 or not codigo.isdigit():
        return jsonify(success=False, error='Informe o código de 6 dígitos.'), 400

    usuario = Usuario.query.get(usuario_id)
    if not usuario or not getattr(usuario, 'two_factor_enabled', False) or not usuario.totp_secret:
        session.pop('pending_2fa_user_id', None)
        session.pop('pending_2fa_ts', None)
        session.pop('pending_2fa_next', None)
        return jsonify(success=False, error='Configuração 2FA inválida.'), 400

    try:
        import pyotp
        totp = pyotp.TOTP(usuario.totp_secret)
        valido = totp.verify(codigo, valid_window=1)
    except Exception as exc:
        current_app.logger.error('Erro ao verificar TOTP: %s', exc)
        return jsonify(success=False, error='Erro ao verificar o código. Tente novamente.'), 500

    if not valido:
        _registrar_falha_2fa(usuario_id)
        return jsonify(success=False, error='Código incorreto. Tente novamente.'), 401

    # Código válido — limpa pendência e conclui o login
    _zerar_tentativas_2fa(usuario_id)
    session.pop('pending_2fa_user_id', None)
    session.pop('pending_2fa_ts', None)
    session.pop('pending_2fa_next', None)

    if not getattr(usuario, 'session_token', None):
        usuario.session_token = str(uuid.uuid4())
        _safe_db_commit()

    session['session_token'] = usuario.session_token
    agora_ts_novo = datetime.now(timezone.utc).timestamp()
    session['login_time'] = agora_ts_novo
    session['last_activity'] = agora_ts_novo
    session.permanent = True
    login_user(usuario, remember=False)

    # Histórico de login
    ip_login = _extrair_ip_cliente()
    dispositivo_login = _extrair_dispositivo_login()
    registro_hist = _registrar_historico_login(
        usuario,
        ip=ip_login,
        dispositivo=dispositivo_login,
        resolver_geo=False,
    )
    if registro_hist is not None:
        _atualizar_localizacao_historico_deferred(
            registro_hist.id, ip=ip_login,
        )

    # Atualiza ultimo_acesso
    try:
        import pytz
        fuso = pytz.timezone('America/Sao_Paulo')
        usuario.ultimo_acesso = datetime.now(fuso).replace(tzinfo=None)
        db.session.commit()
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass

    destino_padrao = _pos_login_landing(usuario) or url_for('auth.login')
    if not _is_safe_next_url(next_url):
        next_url = destino_padrao
    if getattr(usuario, 'is_master', lambda: False)():
        next_url = url_for('master.master_admin')

    resp = jsonify(success=True, redirect_url=next_url,
                   session_token=usuario.session_token, user_id=usuario.id)

    if confiar:
        _gerar_cookie_dispositivo_confiavel(resp, usuario.id, dispositivo_login)

    return resp, 200


# ============================================================
# ROTAS: /api/2fa/*  (configuração do TOTP)
# ============================================================

@auth_bp.route('/api/2fa/iniciar', methods=['POST'])
@login_required
def api_2fa_iniciar():
    """Gera novo secret TOTP temporário na sessão e retorna QR Code (base64)."""
    try:
        import pyotp
        import qrcode
        import base64
    except ImportError as exc:
        return jsonify(success=False, error=f'Dependência ausente: {exc}'), 500

    secret = pyotp.random_base32()
    session['pending_totp_secret'] = secret

    # Usa nome/username como label
    label = getattr(current_user, 'nome', None) or current_user.username or 'Usuario'
    uri = pyotp.totp.TOTP(secret).provisioning_uri(
        name=label,
        issuer_name='Sistema Menino do Alho',
    )

    # Gera QR code como PNG base64
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    qr_b64 = base64.b64encode(buf.read()).decode('utf-8')

    return jsonify(
        success=True,
        qr_code=f'data:image/png;base64,{qr_b64}',
        secret_manual=secret,
    )


@auth_bp.route('/api/2fa/confirmar', methods=['POST'])
@login_required
def api_2fa_confirmar():
    """Valida código e ativa o 2FA. Opcionalmente confia no dispositivo atual."""
    try:
        import pyotp
    except ImportError as exc:
        return jsonify(success=False, error=f'Dependência ausente: {exc}'), 500

    dados = request.get_json(silent=True) or request.form
    codigo = (dados.get('codigo') or '').strip()
    confiar = bool(dados.get('confiar_dispositivo') or dados.get('confiar'))

    secret = session.get('pending_totp_secret')
    if not secret:
        return jsonify(success=False, error='Sessão inválida. Reinicie o processo.'), 400

    if not codigo or len(codigo) != 6 or not codigo.isdigit():
        return jsonify(success=False, error='Informe o código de 6 dígitos.'), 400

    totp = pyotp.TOTP(secret)
    if not totp.verify(codigo, valid_window=1):
        return jsonify(success=False, error='Código incorreto. Tente novamente.'), 401

    # Salva no usuário
    current_user.totp_secret = secret
    current_user.two_factor_enabled = True
    session.pop('pending_totp_secret', None)
    ok, err = _safe_db_commit()
    if not ok:
        return jsonify(success=False, error=err or 'Erro ao salvar configuração 2FA.'), 500

    resp_data = {'success': True, 'message': 'Verificação em dois fatores ativada com sucesso!'}
    resp = jsonify(resp_data)

    if confiar:
        _gerar_cookie_dispositivo_confiavel(
            resp, current_user.id, _extrair_dispositivo_login()
        )

    return resp, 200


@auth_bp.route('/api/2fa/desativar', methods=['POST'])
@login_required
def api_2fa_desativar():
    """Desativa o 2FA após confirmar a senha atual do usuário."""
    dados = request.get_json(silent=True) or request.form
    senha_atual = (dados.get('senha_atual') or dados.get('senha') or '').strip()

    if not senha_atual:
        return jsonify(success=False, error='Informe sua senha atual para desativar o 2FA.'), 400

    if not check_password_hash(current_user.password_hash, senha_atual):
        return jsonify(success=False, error='Senha incorreta.'), 401

    try:
        # Remove dispositivos confiáveis
        DispositivoConfiavel.query.filter_by(usuario_id=current_user.id).delete()
        current_user.two_factor_enabled = False
        current_user.totp_secret = None
        ok, err = _safe_db_commit()
        if not ok:
            return jsonify(success=False, error=err or 'Erro ao desativar 2FA.'), 500
    except Exception as exc:
        db.session.rollback()
        return jsonify(success=False, error='Erro ao desativar 2FA.'), 500

    resp = jsonify(success=True, message='Verificação em dois fatores desativada.')
    # Remove o cookie de dispositivo confiável
    resp.delete_cookie('trusted_2fa_device')
    return resp, 200


@auth_bp.route('/api/2fa/revogar-dispositivos', methods=['POST'])
@login_required
def api_2fa_revogar_dispositivos():
    """Revoga todos os dispositivos confiáveis do usuário logado."""
    try:
        DispositivoConfiavel.query.filter_by(usuario_id=current_user.id).delete()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify(success=False, error='Erro ao revogar dispositivos.'), 500
    resp = jsonify(success=True, message='Todos os dispositivos confiáveis foram revogados.')
    resp.delete_cookie('trusted_2fa_device')
    return resp, 200


@auth_bp.route('/configuracoes', methods=['GET', 'POST'])
@login_required
def configuracoes():
    usuario = current_user
    if request.method == 'POST':
        secao = (request.form.get('secao') or '').strip()

        # Seção: Logística e Rotas (endereço do depósito por tenant)
        if secao == 'logistica':
            try:
                config = get_config()
                raw = (request.form.get('endereco_deposito') or '').strip()
                config.endereco_deposito = raw[:255] if raw else None
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                current_app.logger.error(
                    'Falha ao salvar endereco_deposito (usuario_id=%s): %s',
                    getattr(usuario, 'id', None), exc, exc_info=True,
                )
                flash('Erro ao salvar o endereço do depósito. Tente novamente.', 'error')
                return redirect(url_for('auth.configuracoes'))
            flash('Endereço do depósito atualizado com sucesso!', 'success')
            return redirect(url_for('auth.configuracoes'))

        if secao == 'sessao':
            try:
                config = get_config()
                raw_inat = (request.form.get('timeout_inatividade_min') or '').strip()
                raw_horas = (request.form.get('timeout_sessao_max_horas') or '').strip()
                try:
                    min_inat = int(raw_inat)
                    horas_sess = int(raw_horas)
                except (TypeError, ValueError):
                    flash(
                        'Informe valores numéricos válidos para os tempos de sessão.',
                        'error',
                    )
                    return redirect(url_for('auth.configuracoes'))
                if not (5 <= min_inat <= 120):
                    flash(
                        'Inatividade deve estar entre 5 e 120 minutos.',
                        'error',
                    )
                    return redirect(url_for('auth.configuracoes'))
                if not (1 <= horas_sess <= 24):
                    flash(
                        'Tempo máximo de uso contínuo deve estar entre 1 e 24 horas.',
                        'error',
                    )
                    return redirect(url_for('auth.configuracoes'))
                config.timeout_inatividade_min = min_inat
                config.timeout_sessao_max_horas = horas_sess
                db.session.commit()
            except Exception as exc:
                db.session.rollback()
                current_app.logger.error(
                    'Falha ao salvar tempos de sessão (usuario_id=%s): %s',
                    getattr(usuario, 'id', None), exc, exc_info=True,
                )
                flash('Erro ao salvar a segurança da sessão. Tente novamente.', 'error')
                return redirect(url_for('auth.configuracoes'))
            flash('Configurações de segurança da sessão atualizadas!', 'success')
            return redirect(url_for('auth.configuracoes'))

        from services.notificacoes_pendencias import normalizar_horario

        try:
            usuario.notifica_boletos = 'notifica_boletos' in request.form
            usuario.notifica_radar = 'notifica_radar' in request.form
            usuario.notifica_logistica = 'notifica_logistica' in request.form
            usuario.notifica_frase = 'notifica_frase' in request.form
            usuario.horario_boletos = normalizar_horario(
                request.form.get('horario_boletos'), '08:00'
            )
            usuario.horario_radar = normalizar_horario(
                request.form.get('horario_radar'), '09:00'
            )
            usuario.horario_logistica = normalizar_horario(
                request.form.get('horario_logistica'), '07:30'
            )
            usuario.horario_frase = normalizar_horario(
                request.form.get('horario_frase'), '06:00'
            )
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            current_app.logger.error(
                'Falha ao salvar configurações de notificação (usuario_id=%s): %s',
                getattr(usuario, 'id', None), exc, exc_info=True,
            )
            flash('Erro ao salvar as configurações. Tente novamente.', 'error')
            return redirect(url_for('auth.configuracoes'))

        # Invalida cache de toasts in-app para refletir os novos toggles já.
        session.pop('_alertas_pendencias_ts_v1', None)
        session.pop('_alertas_pendencias_val_v1', None)
        flash('Configurações de notificação atualizadas com sucesso!', 'success')
        return redirect(url_for('auth.configuracoes'))

    config = None
    try:
        config = get_config()
    except Exception:
        current_app.logger.exception('Falha ao carregar Configuracao em /configuracoes')

    timeout_inatividade_min = Configuracao.TIMEOUT_INATIVIDADE_PADRAO_MIN
    timeout_sessao_max_horas = Configuracao.TIMEOUT_SESSAO_PADRAO_HORAS
    if config is not None:
        timeout_inatividade_min = config.timeout_inatividade_min_efetivo()
        timeout_sessao_max_horas = config.timeout_sessao_max_horas_efetivo()

    return render_template(
        'configuracoes.html',
        usuario=usuario,
        config=config,
        timeout_inatividade_min=timeout_inatividade_min,
        timeout_sessao_max_horas=timeout_sessao_max_horas,
    )


def _sanitizar_paths_log(texto: str) -> str:
    """Remove prefixos de caminho absoluto do servidor nas entradas de log.

    O formato gravado em disco é ``… [/abs/path/to/file.py:lineno]``.
    Substituímos o caminho absoluto pelo trecho relativo à raiz do projeto
    (ou apenas ``nome_do_arquivo.py:lineno``) para não expor a árvore de
    diretórios do servidor a quem consulta os logs via API.

    Exemplo:
        ``[/opt/render/project/src/routes/auth.py:120]``
        → ``[routes/auth.py:120]``
    """
    import re as _re
    # Captura [/caminho/absoluto/arquivo.py:lineno] e mantém só a parte
    # relativa a partir do primeiro componente de diretório reconhecível
    # (services/, routes/, migrations/, etc.) ou só o basename.
    _RAIZ_PREFIXOS = (
        '/routes/', '/services/', '/migrations/', '/templates/', '/static/', '/tests/',
    )

    def _reduzir(m):
        caminho_completo = m.group(1)
        lineno = m.group(2)
        for prefixo in _RAIZ_PREFIXOS:
            idx = caminho_completo.find(prefixo)
            if idx != -1:
                return f'[{caminho_completo[idx + 1:]}:{lineno}]'
        # Fallback: só o nome do arquivo
        return f'[{caminho_completo.rsplit("/", 1)[-1]}:{lineno}]'

    return _re.sub(r'\[(/[^:\]]+\.py):(\d+)\]', _reduzir, texto)


@auth_bp.route('/api/logs/erros', methods=['GET'])
@login_required
def ler_logs_erros():
    if not current_user.is_admin():
        return jsonify({'status': 'erro', 'mensagem': 'Acesso negado.'}), 403
    try:
        with open(_logs_file, 'r', encoding='utf-8') as f:
            linhas = f.readlines()
        conteudo_bruto = ''.join(linhas[-200:]) if linhas else 'Nenhum erro registrado ainda.'
        conteudo = _sanitizar_paths_log(conteudo_bruto)
        return jsonify({'status': 'sucesso', 'logs': conteudo})
    except FileNotFoundError:
        return jsonify({'status': 'sucesso', 'logs': 'Arquivo de log não encontrado. O sistema está limpo.'})
    except Exception as e:
        current_app.logger.error(f"Erro ao ler logs: {str(e)}\n{traceback.format_exc()}")
        return jsonify({'status': 'erro', 'mensagem': 'Falha ao ler o arquivo de logs.'}), 500


@auth_bp.route('/api/logs/limpar', methods=['POST'])
@login_required
def limpar_logs_erros():
    if not current_user.is_admin():
        return jsonify({'status': 'erro', 'mensagem': 'Acesso negado.'}), 403
    try:
        with open(_logs_file, 'w', encoding='utf-8') as f:  # trunca
            pass
        return jsonify({'status': 'sucesso'})
    except Exception as e:
        return erro_json(
            e,
            'Falha ao limpar arquivo de logs.',
            extras={'status': 'erro'},
            chave_mensagem='mensagem',
            contexto='limpar_logs_erros',
        )


@auth_bp.route('/api/configuracoes/bot/status', methods=['GET'])
@login_required
def api_bot_status():
    """Proxy seguro para o status do bot-boleto (WhatsApp) no Railway."""
    if not _pode_gerenciar_bot():
        return jsonify({'status': 'erro', 'erro': 'Acesso negado.'}), 403

    bot_url, token = _bot_whatsapp_credenciais()
    if not token:
        return jsonify({
            'status': 'offline',
            'erro': 'Token do bot não configurado no servidor (API_BOT_TOKEN).',
        }), 502

    try:
        resp = requests.get(
            f'{bot_url}/api/controle/status',
            headers={'X-API-KEY': token},
            timeout=8,
        )
        try:
            payload = resp.json()
        except ValueError:
            payload = {
                'status': 'offline',
                'erro': 'Resposta inválida do servidor do bot.',
            }
        return jsonify(payload), resp.status_code
    except (requests.Timeout, requests.ConnectionError, requests.RequestException) as exc:
        current_app.logger.warning(
            'Falha ao contactar bot WhatsApp (status): %s', exc,
        )
        return jsonify({
            'status': 'offline',
            'erro': 'Não foi possível contactar o servidor do bot',
        }), 502


@auth_bp.route('/api/configuracoes/bot/resetar', methods=['POST'])
@login_required
def api_bot_resetar():
    """Proxy seguro para reiniciar / limpar sessão do bot-boleto."""
    if not _pode_gerenciar_bot():
        return jsonify({'status': 'erro', 'erro': 'Acesso negado.'}), 403

    bot_url, token = _bot_whatsapp_credenciais()
    if not token:
        return jsonify({
            'status': 'erro',
            'erro': 'Token do bot não configurado no servidor (API_BOT_TOKEN).',
        }), 502

    body = request.get_json(silent=True) or {}
    limpar_sessao = bool(body.get('limpar_sessao', False))
    payload = {'limpar_sessao': limpar_sessao}

    try:
        resp = requests.post(
            f'{bot_url}/api/controle/resetar',
            json=payload,
            headers={'X-API-KEY': token},
            timeout=10,
        )
        try:
            data = resp.json()
        except ValueError:
            data = {
                'status': 'erro',
                'erro': 'Resposta inválida do servidor do bot.',
            }
        return jsonify(data), resp.status_code
    except (requests.Timeout, requests.ConnectionError, requests.RequestException) as exc:
        current_app.logger.warning(
            'Falha ao contactar bot WhatsApp (resetar): %s', exc,
        )
        return jsonify({
            'status': 'offline',
            'erro': 'Não foi possível contactar o servidor do bot',
        }), 502


@auth_bp.route('/perfil', methods=['GET', 'POST'])
@login_required
def perfil():
    """Exibe e atualiza o perfil do usuário autenticado."""
    if request.method == 'POST':
        novo_nome_real = request.form.get('nome', '').strip()
        novo_username = request.form.get('username', '').strip()
        imagem = request.files.get('profile_image')
        current_user.nome = novo_nome_real if novo_nome_real else None
        novo_email = request.form.get('email', '').strip()
        current_user.email = novo_email if novo_email else None

        if novo_username and novo_username != current_user.username:
            if Usuario.query.filter_by(username=novo_username).first():
                flash('Este nome de usuário já está em uso.', 'error')
            else:
                current_user.username = novo_username
                flash('Nome de usuário atualizado!', 'success')

        if imagem and imagem.filename != '':
            if not _arquivo_imagem_permitido(imagem.filename):
                flash('Tipo de arquivo não permitido. Use PNG, JPG, JPEG, GIF ou WEBP.', 'error')
            elif os.environ.get('CLOUDINARY_URL') or current_app.config.get('CLOUDINARY_URL'):
                try:
                    upload_result = cloudinary.uploader.upload(
                        imagem,
                        folder="perfis_usuarios",
                        public_id=f"user_{current_user.id}_profile",
                        timeout=_EXTERNAL_TIMEOUT,
                        overwrite=True,
                        resource_type="image",
                    )
                    current_user.profile_image_url = upload_result['secure_url']
                    flash('Foto de perfil atualizada com sucesso!', 'success')
                except Exception as e:
                    erro_flash(e, 'Erro ao fazer upload da imagem de perfil.', contexto='perfil_upload_imagem')
            else:
                flash('Cloudinary não configurado. Não foi possível enviar a foto.', 'error')

        ok, err = _safe_db_commit()
        if not ok:
            flash(err or "Erro ao salvar perfil. Tente novamente.", "error")
            return redirect(url_for("auth.perfil"))
        flash('Perfil atualizado com sucesso!', 'success')
        return redirect(url_for('auth.perfil'))
    return render_template('auth/perfil.html', user=current_user)


@auth_bp.route('/cadastro', methods=['GET', 'POST'])
@limiter.limit("10 per hour", methods=['POST'])
def cadastro():
    """Cadastro público de FUNCIONARIO vinculado a um tenant existente.

    Rate-limit: 10 POST/hora por IP — suficiente para um usuário legítimo
    digitar errado várias vezes, mas trava bots que tentam descobrir
    códigos de cadastro válidos por força bruta.
    """
    if current_user.is_authenticated:
        destino = _pos_login_landing(current_user)
        return redirect(destino or url_for('auth.login'))
    erro = None
    if request.method == 'POST':
        username = (request.form.get('username') or '').strip()
        senha = request.form.get('password') or ''
        confirmar = request.form.get('confirmar') or ''
        codigo_seguranca = (request.form.get('codigo_seguranca') or '').strip()

        empresa_alvo = None
        if codigo_seguranca:
            config_match = (
                Configuracao.query
                .filter(Configuracao.codigo_cadastro == codigo_seguranca)
                .filter(Configuracao.empresa_id.isnot(None))
                .first()
            )
            if config_match:
                empresa_alvo = Empresa.query.filter_by(
                    id=config_match.empresa_id, ativo=True
                ).first()

        if not username:
            erro = 'Informe o usuário.'
        elif not senha:
            erro = 'Informe a senha.'
        elif senha != confirmar:
            erro = 'As senhas não coincidem.'
        elif not empresa_alvo:
            erro = 'Código de segurança inválido!'
        elif Usuario.query.filter_by(username=username).first():
            erro = 'Este usuário já está em uso.'
        else:
            email_cadastro = (request.form.get('email') or '').strip() or None
            u = Usuario(
                username=username,
                password_hash=generate_password_hash(senha),
                role='user',
                perfil=PERFIL_FUNCIONARIO,
                empresa_id=empresa_alvo.id,
                email=email_cadastro,
            )
            db.session.add(u)
            ok, err = _safe_db_commit()
            if not ok:
                flash(err or "Erro ao criar conta. Tente novamente.", "error")
                return render_template("auth/cadastro.html")
            flash("Cadastro realizado! Faça login.", "success")
            return redirect(url_for("auth.login"))
        if erro:
            flash(erro, 'error')
    return render_template('auth/cadastro.html')


@auth_bp.route('/gerenciar_usuarios', methods=['GET', 'POST'])
@login_required
def gerenciar_usuarios():
    @tenant_required
    @admin_required
    def _gerenciar_usuarios():
        # Auto-correção de segurança: religa a conta raiz à Empresa Matriz se órfã.
        if getattr(current_user, 'is_root', False) and current_user.empresa_id is None:
            empresa_matriz = Empresa.query.filter_by(id=1).first()
            if empresa_matriz is not None:
                current_user.empresa_id = 1
                current_user.perfil = PERFIL_DONO
                current_user.role = 'admin'
                _safe_db_commit()

        # POST: cadastro de nova Empresa + Dono. Apenas Jhones ou MASTER.
        if request.method == 'POST' and request.form.get('acao') == 'cadastrar_empresa':
            _is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

            def _json_err(msg, status=400):
                return jsonify({'success': False, 'error': msg}), status

            def _json_ok(msg):
                return jsonify({'success': True, 'message': msg}), 200

            if not (getattr(current_user, 'is_root', False) or current_user.perfil == PERFIL_MASTER):
                if _is_ajax:
                    return _json_err('Acesso negado: apenas o administrador principal pode cadastrar empresas.', 403)
                flash('Acesso negado: apenas o administrador principal pode cadastrar empresas.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))

            nome_fantasia = (request.form.get('nome_fantasia') or '').strip()
            username_dono = (request.form.get('username_dono') or '').strip()
            senha_provisoria = request.form.get('senha_provisoria') or ''

            if not nome_fantasia:
                if _is_ajax:
                    return _json_err('Informe o Nome Fantasia da empresa.')
                flash('Informe o Nome Fantasia da empresa.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            if not username_dono:
                if _is_ajax:
                    return _json_err('Informe o Username do Dono.')
                flash('Informe o Username do Dono.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            if len(senha_provisoria) < 6:
                if _is_ajax:
                    return _json_err('A senha provisória deve ter no mínimo 6 caracteres.')
                flash('A senha provisória deve ter no mínimo 6 caracteres.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            if Usuario.query.filter_by(username=username_dono).first():
                if _is_ajax:
                    return _json_err(f'O usuário "{username_dono}" já está em uso.')
                flash(f'O usuário "{username_dono}" já está em uso.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            if Empresa.query.filter(func.lower(Empresa.nome_fantasia) == nome_fantasia.lower()).first():
                if _is_ajax:
                    return _json_err(f'Já existe uma empresa cadastrada com o nome "{nome_fantasia}".')
                flash(f'Já existe uma empresa cadastrada com o nome "{nome_fantasia}".', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))

            try:
                nova_empresa = Empresa(
                    nome_fantasia=nome_fantasia,
                    ativo=True,
                    data_cadastro=datetime.utcnow(),
                )
                db.session.add(nova_empresa)
                db.session.flush()

                novo_dono = Usuario(
                    username=username_dono,
                    password_hash=generate_password_hash(senha_provisoria),
                    role='admin',
                    perfil=PERFIL_DONO,
                    empresa_id=nova_empresa.id,
                )
                db.session.add(novo_dono)
                ok, err = _safe_db_commit()
                if not ok:
                    db.session.rollback()
                    if _is_ajax:
                        return _json_err(err or 'Tivemos um problema ao registrar a empresa. Pode haver um dado duplicado ou instabilidade.', 500)
                    flash(err or 'Erro ao cadastrar empresa.', 'error')
                    return redirect(url_for('auth.gerenciar_usuarios'))
            except Exception as e:
                db.session.rollback()
                if _is_ajax:
                    return _json_err('Tivemos um problema ao registrar a empresa. Pode haver um dado duplicado ou instabilidade.', 500)
                flash(f'Erro ao cadastrar empresa: {e}', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))

            msg_ok = f'Empresa "{nome_fantasia}" e Dono "{username_dono}" criados com sucesso.'
            if _is_ajax:
                return _json_ok(msg_ok)
            flash(msg_ok, 'success')
            return redirect(url_for('auth.gerenciar_usuarios'))

        # GET: lista usuários do tenant atual com empresa em eager loading.
        usuarios = (
            Usuario.query
            .options(joinedload(Usuario.empresa))
            .filter_by(empresa_id=empresa_id_atual())
            .order_by(Usuario.username)
            .all()
        )
        config = get_config()
        # Relógio do Brasil para calcular status Online (<= 10 min) no template.
        try:
            import pytz
            agora_brasil = datetime.now(pytz.timezone('America/Recife')).replace(tzinfo=None)
        except Exception:
            agora_brasil = datetime.now()
        return render_template(
            'auth/gerenciar_usuarios.html',
            usuarios=usuarios,
            config=config,
            agora_brasil=agora_brasil,
        )

    return _gerenciar_usuarios()


@auth_bp.route('/gerenciar_usuarios/atualizar_codigo', methods=['POST'])
@login_required
def atualizar_codigo_cadastro():
    """Atualiza o código de segurança exigido no cadastro de novos usuários."""
    @tenant_required
    @admin_required
    def _atualizar():
        novo_codigo = (request.form.get('codigo_cadastro') or '').strip()
        confirmar = (request.form.get('confirmar_codigo') or '').strip()
        if not novo_codigo:
            flash('Informe o novo código de segurança.', 'error')
            return redirect(url_for('auth.gerenciar_usuarios'))
        if novo_codigo != confirmar:
            flash('Os códigos não conferem!', 'error')
            return redirect(url_for('auth.gerenciar_usuarios'))
        config = get_config()
        config.codigo_cadastro = novo_codigo
        ok, err = _safe_db_commit()
        if not ok:
            flash(err or "Erro ao atualizar código de cadastro.", "error")
            return redirect(url_for("auth.gerenciar_usuarios"))
        flash("Código de cadastro atualizado com sucesso.", "success")
        return redirect(url_for("auth.gerenciar_usuarios"))

    return _atualizar()


@auth_bp.route('/gerenciar_usuarios/trocar_minha_senha', methods=['POST'])
@login_required
def trocar_minha_senha():
    """Troca a senha do próprio usuário logado a partir do painel de
    gerenciamento de usuários.

    Exige ``senha_atual`` para confirmar que o dono da sessão é o titular
    legítimo da conta — impede que uma sessão roubada/XSS trave o usuário
    real de forma permanente. Aceita multipart/form-data e JSON/AJAX.

    Esta rota só altera a senha do ``current_user`` — nunca de outra conta.
    Resets administrativos de outras contas usam ``api_reset_senha_usuario``,
    que exige autorização de nível hierárquico própria.
    """
    # Lê campos tanto de form-data quanto de JSON (fetch/AJAX)
    dados = request.get_json(silent=True) or request.form
    is_ajax = bool(
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    )

    def _erro(msg, status=400):
        if is_ajax:
            return jsonify(success=False, error=msg), status
        flash(msg, 'error')
        return redirect(url_for('auth.gerenciar_usuarios'))

    senha_atual = (dados.get('senha_atual') or '').strip()
    nova_senha  = (dados.get('nova_senha')  or '')
    confirmar   = (dados.get('confirmar_senha') or '')

    # 1. Senha atual obrigatória
    if not senha_atual:
        return _erro('Informe sua senha atual para confirmar a alteração.')

    # 2. Validação da senha atual contra o hash do usuário logado
    if not check_password_hash(current_user.password_hash, senha_atual):
        return _erro('Senha atual incorreta.', 401)

    # 3. Nova senha e confirmação
    if not nova_senha or not confirmar:
        return _erro('Informe a nova senha e a confirmação.')

    if nova_senha != confirmar:
        return _erro('A nova senha e a confirmação não conferem.')

    if len(nova_senha) < 6:
        return _erro('A nova senha deve ter no mínimo 6 caracteres.')

    try:
        current_user.password_hash = generate_password_hash(nova_senha)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        erro_flash(exc, 'Erro ao atualizar a senha. Tente novamente.', contexto='trocar_minha_senha')
        if is_ajax:
            return jsonify(success=False, error='Erro ao atualizar a senha. Tente novamente.'), 500
        return redirect(url_for('auth.gerenciar_usuarios'))

    if is_ajax:
        return jsonify(success=True, message='Senha atualizada com sucesso.')
    flash('Senha atualizada com sucesso.', 'success')
    return redirect(url_for('auth.gerenciar_usuarios'))


@auth_bp.route('/api/minha-empresa/atualizar', methods=['POST'])
@login_required
def api_atualizar_minha_empresa():
    """Atualiza estritamente ``nome_fantasia`` da Empresa do usuário logado.

    Isolamento multi-tenant: só altera ``Empresa`` cujo ``id`` é
    ``current_user.empresa_id``. O ``id`` da empresa NUNCA é alterado
    (preserva FKs em vendas, clientes, produtos, etc.). Qualquer
    ``empresa_id``/``id`` enviado pelo cliente é ignorado.
    Restrito a DONO / admin (role legado) do próprio tenant.
    """
    @tenant_required
    def _atualizar():
        eh_gestor = (
            getattr(current_user, 'is_dono', lambda: False)()
            or getattr(current_user, 'is_admin', lambda: False)()
            or (getattr(current_user, 'perfil', None) or '').upper() == PERFIL_DONO
            or getattr(current_user, 'role', None) == 'admin'
        )
        if not eh_gestor:
            return jsonify(
                success=False,
                error='Acesso negado: apenas o Dono/Administrador pode alterar os dados da empresa.',
            ), 403

        empresa_id = getattr(current_user, 'empresa_id', None)
        if not empresa_id:
            return jsonify(
                success=False,
                error='Seu usuário não está vinculado a nenhuma empresa.',
            ), 400

        # Fail-closed: carrega exclusivamente pelo FK do login — sem ID externo.
        empresa = Empresa.query.get(empresa_id)
        if empresa is None:
            return jsonify(
                success=False,
                error='Empresa vinculada ao seu login não foi encontrada.',
            ), 404

        # Snapshot defensivo: o id nunca deve mudar neste endpoint.
        empresa_id_protegido = empresa.id

        payload = request.get_json(silent=True) or {}
        nome_fantasia = (
            payload.get('nome_fantasia')
            if 'nome_fantasia' in payload
            else request.form.get('nome_fantasia')
        )
        nome_fantasia = (nome_fantasia or '').strip()
        if not nome_fantasia:
            return jsonify(
                success=False,
                error='Informe o Nome Fantasia da empresa.',
            ), 400
        if len(nome_fantasia) > 150:
            return jsonify(
                success=False,
                error='O Nome Fantasia deve ter no máximo 150 caracteres.',
            ), 400

        conflito = (
            Empresa.query
            .filter(
                func.lower(Empresa.nome_fantasia) == nome_fantasia.lower(),
                Empresa.id != empresa.id,
            )
            .first()
        )
        if conflito:
            return jsonify(
                success=False,
                error=f'Já existe outra empresa com o nome "{nome_fantasia}".',
            ), 400

        try:
            # Atualiza APENAS nome_fantasia — nunca id, cnpj ou outros campos.
            empresa.nome_fantasia = nome_fantasia
            if empresa.id != empresa_id_protegido:
                db.session.rollback()
                return jsonify(
                    success=False,
                    error='Erro ao atualizar nome da empresa.',
                ), 500
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(
                'Erro ao atualizar nome_fantasia da empresa id=%s: %s',
                empresa_id_protegido,
                e,
                exc_info=True,
            )
            return jsonify(
                success=False,
                error='Erro ao atualizar nome da empresa.',
            ), 500

        return jsonify(
            success=True,
            message='Nome da empresa atualizado com sucesso!',
            novo_nome=empresa.nome_fantasia,
        )

    return _atualizar()


@auth_bp.route('/gerenciar_usuarios/editar_completo/<int:id>', methods=['POST'])
@login_required
def editar_usuario_completo(id):
    @tenant_required
    @admin_required
    def _editar():
        u = Usuario.query.get_or_404(id)
        ok_perm, resp = _checar_gestao_usuario_permitida(u)
        if not ok_perm:
            return resp
        novo_nome = request.form.get('username', '').strip()
        senha_atual = (request.form.get('senha_atual') or '').strip()
        nova_senha = (request.form.get('nova_senha') or '').strip()
        confirmar_senha = (request.form.get('confirmar_senha') or '').strip()
        novo_role = request.form.get('role')
        senha_alterada = False
        editando_terceiro = current_user.id != u.id
        alterando_senha = bool(nova_senha or confirmar_senha)
        # Qualquer edição de terceiro (ou troca de senha) é autorizada com a
        # senha do usuário LOGADO — nunca com a senha do usuário alvo.
        if alterando_senha or editando_terceiro:
            if not senha_atual:
                flash('Informe a sua senha atual para autorizar a alteração.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            if not _autorizar_com_senha_do_logado(senha_atual):
                flash('A senha informada está incorreta. Use a senha da sua conta para autorizar a alteração.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
        if novo_nome and novo_nome != u.username:
            existe = Usuario.query.filter_by(username=novo_nome).first()
            if existe:
                flash(f'Erro: O nome {novo_nome} já está em uso por outro usuário.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            u.username = novo_nome
        if alterando_senha:
            if nova_senha != confirmar_senha:
                flash('As novas senhas não coincidem. Tente novamente.', 'error')
                return redirect(url_for('auth.gerenciar_usuarios'))
            u.password_hash = generate_password_hash(nova_senha)
            senha_alterada = True
        if novo_role in ('admin', 'user'):
            if getattr(u, 'is_root', False) and novo_role == 'user':
                flash('Atenção: A conta raiz do sistema não pode ser alterada para usuário comum.', 'warning')
            else:
                u.role = novo_role
        ok, err = _safe_db_commit()
        if not ok:
            flash(err or "Erro ao atualizar usuário. Tente novamente.", "error")
            return redirect(url_for("auth.gerenciar_usuarios"))
        if senha_alterada:
            flash(f'Usuário {u.username} atualizado com sucesso! A senha foi redefinida.', 'success')
        else:
            flash(f'Usuário {u.username} atualizado com sucesso!', 'success')
        return redirect(url_for('auth.gerenciar_usuarios'))

    return _editar()


@auth_bp.route('/api/usuarios/<int:usuario_id>/reset-senha', methods=['POST'])
@login_required
def api_reset_senha_usuario(usuario_id):
    """Admin redefine a senha de outro usuário do mesmo tenant.

    Recebe JSON ``{"nova_senha": "..."}``, aplica ``generate_password_hash``
    e grava em ``password_hash``. Nunca lê nem devolve a senha anterior.
    """
    @tenant_required
    @admin_required
    def _reset():
        u = Usuario.query.get_or_404(usuario_id)

        # ── Trava de hierarquia: usuário comum nunca reseta senha de Admin ──
        ok_admin, err_admin = _checar_pode_gerir_admin_json(u)
        if not ok_admin:
            return err_admin

        ok_perm, _resp = _checar_gestao_usuario_permitida(u)
        if not ok_perm:
            return jsonify(ok=False, mensagem='Acesso negado: você não pode redefinir a senha deste usuário.'), 403

        data = request.get_json(silent=True) or {}
        nova_senha = (data.get('nova_senha') or data.get('senha') or '').strip()
        confirmar = (data.get('confirmar_senha') or '').strip()

        if not nova_senha:
            return jsonify(ok=False, mensagem='Informe a nova senha.'), 400
        if len(nova_senha) < 6:
            return jsonify(ok=False, mensagem='A nova senha deve ter no mínimo 6 caracteres.'), 400
        if confirmar and confirmar != nova_senha:
            return jsonify(ok=False, mensagem='A nova senha e a confirmação não conferem.'), 400

        try:
            u.password_hash = generate_password_hash(nova_senha)
            ok, err = _safe_db_commit()
            if not ok:
                return jsonify(ok=False, mensagem=err or 'Erro ao salvar a nova senha.'), 500
        except Exception as exc:
            db.session.rollback()
            return erro_json(exc, 'Erro ao redefinir a senha.', contexto='api_reset_senha_usuario')

        return jsonify(
            ok=True,
            mensagem=f'Senha do usuário "{u.username}" atualizada com sucesso!',
        )

    return _reset()


@auth_bp.route('/api/usuarios/<int:id>/forcar_logout', methods=['POST'])
@login_required
def api_forcar_logout_usuario(id):
    """Invalida todas as sessões ativas do usuário alvo.

    Rotaciona ``session_token``. Na próxima requisição, o ``user_loader``
    deixa de reconhecer o cookie antigo e o Flask-Login desloga o usuário
    em todos os dispositivos.
    """
    eh_gestor = (
        getattr(current_user, 'is_master', lambda: False)()
        or getattr(current_user, 'is_admin', lambda: False)()
        or getattr(current_user, 'is_dono', lambda: False)()
        or getattr(current_user, 'role', None) == 'admin'
    )
    if not eh_gestor:
        return jsonify(
            ok=False,
            mensagem='Acesso negado: apenas Master, Admin ou Executivo podem desconectar usuários.',
        ), 403

    usuario = Usuario.query.get(id)
    if usuario is None:
        return jsonify(ok=False, mensagem='Usuário não encontrado.'), 404

    # ── Trava de hierarquia: usuário comum nunca desconecta um Admin ──
    ok_admin, err_admin = _checar_pode_gerir_admin_json(usuario)
    if not ok_admin:
        return err_admin

    eh_self = current_user.is_authenticated and current_user.id == usuario.id
    if not eh_self:
        if _nivel_hierarquia(current_user) < _nivel_hierarquia(usuario):
            return jsonify(
                ok=False,
                mensagem='Acesso negado: você não pode desconectar um usuário de nível superior.',
            ), 403
        eid_atual = empresa_id_atual()
        alvo_eid = getattr(usuario, 'empresa_id', None)
        if eid_atual and alvo_eid and alvo_eid != eid_atual:
            return jsonify(
                ok=False,
                mensagem='Acesso negado: usuário pertence a outra empresa.',
            ), 403

    try:
        usuario.rotacionar_session_token()
        ok, err = _safe_db_commit()
        if not ok:
            return jsonify(ok=False, mensagem=err or 'Erro ao invalidar as sessões.'), 500
    except Exception as exc:
        db.session.rollback()
        return erro_json(exc, 'Erro ao forçar logout.', contexto='api_forcar_logout_usuario')

    return jsonify(
        ok=True,
        mensagem=f'Usuário "{usuario.username}" foi desconectado de todos os dispositivos.',
        usuario_id=usuario.id,
    )


@auth_bp.route('/api/usuarios/<int:id>/historico_login', methods=['GET'])
@login_required
def api_historico_login_usuario(id):
    """Retorna os últimos 30 logins bem-sucedidos do usuário alvo."""
    eh_gestor = (
        getattr(current_user, 'is_master', lambda: False)()
        or getattr(current_user, 'is_admin', lambda: False)()
        or getattr(current_user, 'is_dono', lambda: False)()
        or getattr(current_user, 'role', None) == 'admin'
    )
    if not eh_gestor:
        return jsonify(
            ok=False,
            mensagem='Acesso negado: apenas Master, Admin ou Executivo podem consultar o histórico.',
        ), 403

    usuario = Usuario.query.get(id)
    if usuario is None:
        return jsonify(ok=False, mensagem='Usuário não encontrado.'), 404

    eh_self = current_user.is_authenticated and current_user.id == usuario.id
    if not eh_self:
        if _nivel_hierarquia(current_user) < _nivel_hierarquia(usuario):
            return jsonify(
                ok=False,
                mensagem='Acesso negado: você não pode consultar um usuário de nível superior.',
            ), 403
        eid_atual = empresa_id_atual()
        alvo_eid = getattr(usuario, 'empresa_id', None)
        if eid_atual and alvo_eid and alvo_eid != eid_atual:
            return jsonify(
                ok=False,
                mensagem='Acesso negado: usuário pertence a outra empresa.',
            ), 403

    registros = (
        HistoricoLogin.query
        .filter_by(usuario_id=usuario.id)
        .order_by(HistoricoLogin.data_hora.desc(), HistoricoLogin.id.desc())
        .limit(30)
        .all()
    )

    historico = []
    for reg in registros:
        ip = reg.ip_address or '-'
        loc = (reg.localizacao or '').strip()
        historico.append({
            'id': reg.id,
            'data_hora': _formatar_data_historico_login(reg.data_hora),
            'dispositivo': reg.dispositivo or 'Desconhecido',
            'ip_address': ip,
            'localizacao': loc or None,
            'ip_local': loc or ip,
        })

    return jsonify(
        ok=True,
        usuario_id=usuario.id,
        username=usuario.username,
        total=len(historico),
        historico=historico,
    )


@auth_bp.route('/api/usuarios/<int:id>/permissoes', methods=['GET', 'POST'])
@login_required
def api_permissoes_usuario(id):
    """Consulta ou atualiza os módulos permitidos para um usuário comum."""
    @tenant_required
    @admin_required
    def _permissoes():
        u = Usuario.query.get_or_404(id)
        ok_perm, resp = _checar_gestao_usuario_permitida(u)
        if not ok_perm:
            if request.method == 'GET':
                return jsonify(ok=False, mensagem='Acesso negado.'), 403
            return resp

        if (u.role or '').lower() != 'user':
            return jsonify(
                ok=False,
                mensagem='Permissões granulares aplicam-se apenas a usuários de nível "user".',
            ), 400

        if request.method == 'GET':
            return jsonify(
                ok=True,
                usuario_id=u.id,
                username=u.username,
                permissoes=u.get_permissoes(),
                modulos_disponiveis=list(MODULOS_PERMISSAO),
            )

        data = request.get_json(silent=True) or {}
        modulos = data.get('permissoes') or data.get('modulos') or []
        if not isinstance(modulos, list):
            return jsonify(ok=False, mensagem='Informe um array de módulos.'), 400

        u.set_permissoes(modulos)
        ok, err = _safe_db_commit()
        if not ok:
            return jsonify(ok=False, mensagem=err or 'Erro ao salvar permissões.'), 500

        return jsonify(
            ok=True,
            mensagem=f'Permissões de "{u.username}" atualizadas com sucesso.',
            permissoes=u.get_permissoes(),
        )

    return _permissoes()


@auth_bp.route('/gerenciar_usuarios/excluir/<int:id>', methods=['POST'])
@login_required
def excluir_usuario(id):
    @tenant_required
    @admin_required
    def _excluir():
        if current_user.id == id:
            flash('Você não pode excluir a sua própria conta!', 'error')
            return redirect(url_for('auth.gerenciar_usuarios'))
        u = Usuario.query.get_or_404(id)
        ok_perm, resp = _checar_gestao_usuario_permitida(u)
        if not ok_perm:
            return resp
        if getattr(u, 'is_root', False):
            flash('A conta raiz do sistema não pode ser excluída.', 'warning')
            return redirect(url_for('auth.gerenciar_usuarios'))
        try:
            nome = u.username
            db.session.delete(u)
            db.session.commit()
            flash(f'Usuário "{nome}" excluído com sucesso.', 'success')
        except Exception:
            current_app.logger.error(
                'Erro ao excluir usuário id=%s', id, exc_info=True,
            )
            db.session.rollback()
            flash('Erro ao excluir usuário.', 'error')
        return redirect(url_for('auth.gerenciar_usuarios'))

    return _excluir()


@auth_bp.route('/gerenciar_usuarios/alterar_role/<int:id>', methods=['POST'])
@login_required
def alterar_role_usuario(id):
    @tenant_required
    @admin_required
    def _alterar():
        u = Usuario.query.get_or_404(id)
        ok_perm, resp = _checar_gestao_usuario_permitida(u)
        if not ok_perm:
            return resp
        novo_role = request.form.get('role')
        if novo_role not in ('admin', 'user'):
            flash('Nível inválido.', 'error')
            return redirect(url_for('auth.gerenciar_usuarios'))
        if getattr(u, 'is_root', False):
            flash('A conta raiz do sistema não pode ter o nível alterado.', 'warning')
            return redirect(url_for('auth.gerenciar_usuarios'))
        u.role = novo_role
        ok, err = _safe_db_commit()
        if not ok:
            flash(err or "Erro ao alterar nível do usuário.", "error")
            return redirect(url_for("auth.gerenciar_usuarios"))
        flash(f'Nível de "{u.username}" alterado para {novo_role}.', 'success')
        return redirect(url_for('auth.gerenciar_usuarios'))

    return _alterar()
