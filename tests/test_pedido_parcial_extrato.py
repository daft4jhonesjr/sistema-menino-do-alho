"""Regressão: pedido PARCIAL multi-linha não some do extrato/a receber."""
from __future__ import annotations

import os
import re
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from sqlalchemy.dialects import postgresql, sqlite

from services.pendencias_financeiras import (
    expr_pedido_quitado_por_soma,
    expr_tem_irma_pago,
    filtros_linha_pendente_cobravel,
)
from models import Venda


def _carregar_helpers_clientes():
    """Extrai helpers puros de routes/clientes.py sem importar o blueprint."""
    src = Path(__file__).resolve().parents[1] / 'routes' / 'clientes.py'
    texto = src.read_text(encoding='utf-8')
    # Captura de _pedido_financeiro_quitado e _saldo_aberto_venda (defs consecutivas).
    m = re.search(
        r'(def _pedido_financeiro_quitado\(.*?\n)'
        r'(def _saldo_aberto_venda\(.*?\n)'
        r'(?=def _vendas_pendentes_e_total)',
        texto,
        flags=re.S,
    )
    if not m:
        raise RuntimeError('Helpers de extrato não encontrados em routes/clientes.py')
    ns = {'Decimal': Decimal}
    exec(m.group(0), ns)  # noqa: S102 — trecho local versionado
    return ns['_pedido_financeiro_quitado'], ns['_saldo_aberto_venda']


_pedido_financeiro_quitado, _saldo_aberto_venda = _carregar_helpers_clientes()


def _linha(situacao, face, pago, nf='', tipo='VENDA'):
    venda = SimpleNamespace(
        situacao=situacao,
        valor_pago=Decimal(str(pago)),
        tipo_operacao=tipo,
        nf=nf,
    )
    venda.calcular_total = MagicMock(return_value=Decimal(str(face)))
    return venda


class TestPedidoFinanceiroQuitado(unittest.TestCase):
    def test_parcial_com_irma_pago_nao_quita(self):
        """Caso PAULO_HIPPER 31/08/2026: uma linha PAGO + saldo em aberto."""
        linhas = [
            _linha('PAGO', 9160, 9160),
            _linha('PARCIAL', 4000, 0),
            _linha('PENDENTE', 2840, 0),
        ]
        self.assertFalse(_pedido_financeiro_quitado(linhas))
        saldo = sum(
            (_saldo_aberto_venda(v) for v in linhas if str(v.situacao).upper() != 'PAGO'),
            Decimal('0.00'),
        )
        self.assertEqual(saldo, Decimal('6840.00'))

    def test_todas_pago_quita(self):
        linhas = [
            _linha('PAGO', 8000, 8000, nf='12456'),
            _linha('PAGO', 8000, 8000, nf='12456'),
        ]
        self.assertTrue(_pedido_financeiro_quitado(linhas))

    def test_soma_valor_pago_cobre_face_quita(self):
        # Pagamento concentrado numa irmã (fantasma JNS): soma cobre.
        linhas = [
            _linha('PAGO', 10000, 16000, nf='12456'),
            _linha('PENDENTE', 6000, 0, nf='12456'),
        ]
        self.assertTrue(_pedido_financeiro_quitado(linhas))

    def test_fonte_nao_usa_any_pago(self):
        src = (Path(__file__).resolve().parents[1] / 'routes' / 'clientes.py').read_text(
            encoding='utf-8'
        )
        m = re.search(
            r'def _pedido_financeiro_quitado\(.*?\n(?=def )',
            src,
            flags=re.S,
        )
        self.assertIsNotNone(m)
        corpo = m.group(0)
        self.assertNotIn("any(s == 'PAGO'", corpo)
        self.assertIn("all(s == 'PAGO'", corpo)


class TestSaldoAberto(unittest.TestCase):
    def test_saldo_aberto_linha(self):
        v = _linha('PARCIAL', 4000, 1000)
        self.assertEqual(_saldo_aberto_venda(v), Decimal('3000.00'))
        v2 = _linha('PAGO', 1000, 1500)
        self.assertEqual(_saldo_aberto_venda(v2), Decimal('0.00'))


class TestFiltrosPendenciaSql(unittest.TestCase):
    def test_filtros_excluem_por_soma_do_pedido(self):
        from sqlalchemy import select

        filtros = filtros_linha_pendente_cobravel(Venda)
        self.assertEqual(len(filtros), 5)
        stmt = select(Venda.id).where(*filtros)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        self.assertIn('valor_pago', sql)
        self.assertIn('in (', sql)  # situacao IN ('PENDENTE','PARCIAL') via binds
        # Subquery correlacionada correta (sem cross-join do outer na FROM).
        self.assertIn('from vendas as vendas_1', sql)
        self.assertNotIn('from vendas as vendas_1, vendas', sql)

    def test_expr_pedido_quitado_compila_sqlite_e_pg(self):
        from sqlalchemy import select

        for dialect in (sqlite.dialect(), postgresql.dialect()):
            stmt = select(Venda.id).where(~expr_pedido_quitado_por_soma(Venda))
            sql = str(stmt.compile(dialect=dialect)).lower()
            self.assertIn('valor_pago', sql)
            self.assertIn('nf', sql)
            self.assertIn('from vendas as vendas_1', sql)
            self.assertNotIn('from vendas as vendas_1, vendas', sql)

    def test_expr_tem_irma_pago_ainda_existe_para_compat(self):
        from sqlalchemy import select

        stmt = select(Venda.id).where(expr_tem_irma_pago(Venda))
        sql = str(stmt.compile(dialect=sqlite.dialect())).lower()
        self.assertIn('exists', sql)
        self.assertIn('situacao', sql)

    def test_propagar_nao_usa_alguma_pago(self):
        src = (Path(__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8')
        m = re.search(
            r'def _propagar_quitacao_para_irmas\(.*?\n(?=def )',
            src,
            flags=re.S,
        )
        self.assertIsNotNone(m)
        corpo = m.group(0)
        self.assertNotIn('alguma_pago', corpo)
        self.assertIn('todas_pagas', corpo)


if __name__ == '__main__':
    unittest.main()
