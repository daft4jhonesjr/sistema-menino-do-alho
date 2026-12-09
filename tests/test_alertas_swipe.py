"""Swipe da esquerda para a direita fecha todos os avisos no mobile."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ler(*partes):
    return (ROOT.joinpath(*partes)).read_text(encoding='utf-8')


def test_container_de_alertas_tem_touch_action_pan_y():
    base = _ler('templates', 'base.html')
    css = _ler('static', 'css', 'input.css')
    compiled = _ler('static', 'css', 'output.css')
    bloco = base.split('id="alertas-sistema-container"', 1)[1].split('>', 1)[0]
    assert 'touch-action: pan-y' in bloco
    assert 'touch-pan-y' in bloco
    assert 'touch-action: pan-y' in css
    assert '#alertas-sistema-container' in css
    rule = compiled.split('#alertas-sistema-container{', 1)[1].split('}', 1)[0]
    assert 'touch-action:pan-y' in rule


def test_swipe_horizontal_fecha_todos_os_avisos():
    js = _ler('templates', 'base.html').split('id="alertas-sistema-container"', 1)[1]
    assert "addEventListener('touchstart'" in js
    assert "addEventListener('touchmove'" in js
    assert "addEventListener('touchend'" in js
    assert 'isSwipingHorizontal' in js
    assert 'translateX(' in js
    assert 'translateX(100%)' in js
    assert 'SWIPE_DISMISS_PX = 75' in js
    assert 'SWIPE_LOCK_PX = 15' in js
    assert 'fecharTodosAlertas' in js
    assert 'silenciar_' in js
    assert 'localStorage.setItem' in js


def test_swipe_nao_dispara_expandir_recolher():
    js = _ler('templates', 'base.html').split('function alternarAlertas', 1)[1]
    trecho = js[:800]
    assert 'swipeAtivo()' in trecho
    assert "closest('a, button')" in trecho
    assert 'bloquearCliquePosSwipe' in js
    assert "addEventListener('click', bloquearCliquePosSwipe, true)" in js
    assert "onclick=\"event.stopPropagation(); fecharAlerta(" in _ler('templates', 'base.html')
    assert 'Ver detalhes' in _ler('templates', 'base.html')
    assert 'group-hover:space-y-3' in _ler('templates', 'base.html')
