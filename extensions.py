"""Singletons de extensões Flask — fonte única de verdade.

Este módulo concentra a criação dos objetos das extensões usadas pelo
sistema (``db``, ``login_manager``, ``csrf``, ``cache``, ``limiter``).
Todos os objetos são criados sem aplicação associada (``unbound``) e
depois registrados na aplicação Flask através de ``init_extensions(app)``.

Esse padrão é o oficial do Flask para evitar ciclos de import quando a
aplicação cresce e é fatiada em blueprints. Antes desta fase 4, esses
singletons eram criados (ou inicializados) diretamente em ``app.py``,
forçando os blueprints (``routes/*.py``) a fazer ``from app import ...``
em todos os handlers — o que criava acoplamento e impedia reorganizações
maiores sem refatorar dezenas de imports.

Convenções:

* ``db`` continua sendo definido em ``models.py`` (porque os modelos
  precisam de ``db.Model`` em tempo de import). Aqui apenas re-exportamos.
* ``login_manager``, ``csrf``, ``limiter`` e ``cache`` são criados unbound.
* O cache **defaults** para ``SimpleCache``; quando ``REDIS_URL`` está
  disponível, ``init_extensions`` reconfigura o cache para ``RedisCache``
  antes de chamar ``init_app``.
* O ``Limiter`` usa ``get_remote_address`` como key_func e armazena em
  memória por padrão (em produção pode ser substituído por Redis).

Imports recomendados nos blueprints novos::

    from extensions import db, csrf, limiter, cache, login_manager

Backwards-compat: ``app.py`` continua expondo ``db``, ``csrf``, ``limiter``,
``cache``, ``login_manager`` no nível do módulo (são re-importados de
``extensions``), mantendo todos os ``from app import ...`` legados
funcionando enquanto a refatoração dos blueprints existentes não termina.
"""

from __future__ import annotations

import ipaddress
import os
import threading

from flask import request
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect
from flask_caching import Cache
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

# ``db`` permanece em ``models.py`` para evitar ciclos com as classes
# declarativas. Re-exportamos aqui para que blueprints importem de um único
# lugar (``from extensions import db``).
from models import db

login_manager = LoginManager()
csrf = CSRFProtect()
cache = Cache(config={'CACHE_TYPE': 'SimpleCache'})


def get_client_ip() -> str:
    """IP real do cliente, resistente a spoofing via X-Forwarded-For.

    Lógica (da mais à menos confiável):

    1. **Cloudflare** — se ``TRUST_CF_CONNECTING_IP=1``, usa o cabeçalho
       ``Cf-Connecting-Ip`` (injetado pelo edge da Cloudflare, não
       acessível ao cliente).

    2. **X-Forwarded-For da direita para a esquerda** — com ``N =
       TRUSTED_PROXY_HOPS`` (padrão ``1`` para Render com 1 proxy):
       pega ``partes[-N]``.  O proxy mais próximo da aplicação (Render)
       *acrescenta* o IP real à direita, logo o último elemento é o que
       o proxy efetivamente viu e não pode ser falsificado pelo cliente.

    3. **Fallback**: ``request.remote_addr``.

    Env vars:
        TRUST_CF_CONNECTING_IP  ``'1'`` ou ``'true'`` → prioriza Cloudflare.
        TRUSTED_PROXY_HOPS      Inteiro >= 1 (default ``1``).
        DEBUG_PROXY_HEADERS     ``'1'`` → emite log DEBUG com contagem de hops.
    """
    # ── Diagnóstico opcional ──────────────────────────────────────────────
    if os.environ.get('DEBUG_PROXY_HEADERS') == '1':
        try:
            from flask import current_app
            xff = request.headers.get('X-Forwarded-For', '')
            cf = request.headers.get('Cf-Connecting-Ip', '')
            current_app.logger.debug(
                'PROXY_HEADERS XFF=%d itens cf_ip=%s',
                len([x for x in xff.split(',') if x.strip()]),
                bool(cf),
            )
        except RuntimeError:
            pass  # fora de contexto de request

    # ── Cloudflare (Cf-Connecting-Ip) ─────────────────────────────────────
    if os.environ.get('TRUST_CF_CONNECTING_IP', '').lower() in ('1', 'true'):
        cf_ip = (request.headers.get('Cf-Connecting-Ip') or '').strip()
        if cf_ip:
            try:
                ipaddress.ip_address(cf_ip)
                return cf_ip[:45]
            except ValueError:
                pass

    # ── X-Forwarded-For: leitura da direita para a esquerda ───────────────
    try:
        hops = max(1, int(os.environ.get('TRUSTED_PROXY_HOPS', '1')))
    except (TypeError, ValueError):
        hops = 1

    xff = (request.headers.get('X-Forwarded-For') or '').strip()
    if xff:
        partes = [p.strip() for p in xff.split(',') if p.strip()]
        # O proxy mais próximo acrescenta o IP à DIREITA → tomamos o índice
        # (-hops) a contar da direita, que é o IP que o primeiro proxy
        # confiável viu e não pode ser forjado pelo cliente.
        idx = -hops
        if abs(idx) <= len(partes):
            candidato = partes[idx]
            try:
                ipaddress.ip_address(candidato)
                return candidato[:45]
            except ValueError:
                pass

    # ── Fallback: conexão TCP direta ──────────────────────────────────────
    return (request.remote_addr or '0.0.0.0')[:45]


# Alias privado preservado por compatibilidade com Limiter key_func
_get_client_ip = get_client_ip


# ── Cliente Redis lazy singleton ──────────────────────────────────────────
_redis_client = None
_redis_client_lock = threading.Lock()


def get_redis_client():
    """Retorna cliente Redis (singleton lazy) ou ``None`` se não configurado.

    Usa ``REDIS_URL`` do ambiente.  Não conecta imediatamente — redis-py
    usa pool de conexões lazy, portanto erros de rede só aparecem ao
    executar comandos.  Callers devem capturar exceções individualmente.
    """
    global _redis_client  # noqa: PLW0603
    if _redis_client is not None:
        return _redis_client
    redis_url = os.environ.get('REDIS_URL')
    if not redis_url:
        return None
    with _redis_client_lock:
        if _redis_client is not None:  # double-checked locking
            return _redis_client
        try:
            import redis as _redis_lib  # noqa: PLC0415
            _redis_client = _redis_lib.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=1.0,
                socket_connect_timeout=1.0,
            )
            return _redis_client
        except Exception:
            return None


# Rate Limiting global. Defaults: 3000/dia, 300/hora — limites largos por
# IP, suficientes para uso humano normal sem incomodar o usuário, mas que
# barram scrapers e brute-force massivos. Limites mais agressivos (ex.
# falhas de senha em /login POST) são aplicados nas próprias rotas.
# key_func usa X-Forwarded-For para não agrupar todos os usuários atrás
# do mesmo IP do proxy.
#
# NOTA: storage_uri e strategy NÃO são definidos aqui — são injetados por
# init_extensions() via app.config para permitir a escolha Redis/memória
# em runtime (sem reaproveitar o objeto em múltiplos processos/workers).
limiter = Limiter(
    key_func=get_client_ip,
    default_limits=['3000 per day', '300 per hour'],
)


def init_extensions(app):
    """Inicializa todas as extensões na aplicação Flask informada.

    Deve ser chamado UMA vez em ``app.py``, logo após ``app = Flask(...)``
    e a configuração (``app.config.from_object(Config)``).

    A lógica de escolha do backend de cache (Redis em produção,
    SimpleCache em dev/test) é feita aqui, garantindo que o objeto
    ``cache`` exposto por este módulo é o MESMO usado em runtime.
    """
    db.init_app(app)

    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Faça login para acessar esta página.'

    csrf.init_app(app)

    redis_url = os.environ.get('REDIS_URL')
    if redis_url:
        cache.init_app(app, config={
            'CACHE_TYPE': 'RedisCache',
            'CACHE_REDIS_URL': redis_url,
            'CACHE_DEFAULT_TIMEOUT': 300,
        })
        app.logger.info('🟢 Cache configurado usando Redis Unificado')
    else:
        cache.init_app(app, config={'CACHE_TYPE': 'SimpleCache'})
        app.logger.info('🟡 Cache configurado usando SimpleCache (Memória Local)')

    # ── Rate Limiter ────────────────────────────────────────────────────────
    # strategy="fixed-window" elimina o threading.Timer interno do
    # MemoryStorage (sliding-window), que causava
    #   RuntimeError: thread already started
    # em Python 3.13 + Sentry SDK em ambiente multithread/multi-worker.
    # Quando REDIS_URL está disponível, usa Redis como backend distribuído
    # (correto para múltiplos workers Gunicorn); caso contrário mantém
    # memória mas com fixed-window, que é thread-safe sem timers externos.
    #
    # RATELIMIT_SWALLOW_ERRORS=True → fail-open: se o backend de storage
    # falhar (ex.: Redis indisponível, MemoryStorage corrompido), a
    # requisição é PERMITIDA em vez de retornar HTTP 500. Impede que uma
    # falha no limiter derrube rotas críticas como /api/logistica/dados.
    app.config['RATELIMIT_STRATEGY'] = 'fixed-window'
    app.config['RATELIMIT_SWALLOW_ERRORS'] = True
    # Fallback automático para MemoryStorage quando Redis ficar indisponível,
    # evitando que uma queda temporária do Redis bloqueie todas as requisições.
    app.config['RATELIMIT_IN_MEMORY_FALLBACK_ENABLED'] = True
    if redis_url:
        app.config['RATELIMIT_STORAGE_URI'] = redis_url
        app.logger.info('🟢 Rate Limiter: Redis (fixed-window, fail-open, memory-fallback)')
    else:
        app.config['RATELIMIT_STORAGE_URI'] = 'memory://'
        app.logger.info('🟡 Rate Limiter: MemoryStorage (fixed-window, fail-open)')
    limiter.init_app(app)


__all__ = [
    'db',
    'login_manager',
    'csrf',
    'cache',
    'limiter',
    'init_extensions',
    'get_client_ip',
    'get_redis_client',
]
