"""NF repetida entre faturadoras não pode virar transferência nem vínculo cruzado."""
from __future__ import annotations

import unittest
from datetime import date, datetime
from types import SimpleNamespace

from services.faturadora import (
    identificar_faturadora_documento,
    montar_chaves_transferencia,
    mesma_faturadora,
    normalizar_empresa_faturadora,
    resolver_candidatas_por_faturadora,
)

TEXTO_PATY = """
Beneficiário
COMERCIAL PATY IMPORTACAO LTDA
CNPJ 03.553.665/0002-00
NF: 7804
"""

TEXTO_DESTAK = """
Beneficiário
DESTAK EMBALAGEM LTDA
CNPJ 30.820.528/0001-78
NF: 7804
"""


def _venda(fat):
    return SimpleNamespace(empresa_faturadora=fat)


class TestNormalizarFaturadora(unittest.TestCase):
    def test_apelidos_da_razao_social(self):
        self.assertEqual(normalizar_empresa_faturadora('  comercial   paty  '), 'PATY')
        self.assertEqual(
            normalizar_empresa_faturadora('COMERCIAL PATY IMPORTACAO LTDA'),
            'PATY',
        )
        self.assertEqual(normalizar_empresa_faturadora('Destak'), 'DESTAK')
        self.assertEqual(
            normalizar_empresa_faturadora('DESTAK EMBALAGEM LTDA'),
            'DESTAK',
        )

    def test_vazio_e_nenhum_sao_a_mesma_chave(self):
        self.assertEqual(normalizar_empresa_faturadora(None), '')
        self.assertEqual(normalizar_empresa_faturadora('  '), '')
        self.assertEqual(normalizar_empresa_faturadora('NENHUM'), '')
        self.assertTrue(mesma_faturadora('NENHUM', None))
        self.assertTrue(mesma_faturadora('NENHUM', ''))
        self.assertFalse(mesma_faturadora('NENHUM', 'PATY'))
        self.assertFalse(mesma_faturadora('DESTAK', 'PATY'))

    def test_outro_fornecedor_nao_vira_paty(self):
        self.assertEqual(normalizar_empresa_faturadora('ACME ALIMENTOS'), 'ACME ALIMENTOS')


class TestIdentificarDocumento(unittest.TestCase):
    def test_paty_e_destak_pelo_emitente(self):
        self.assertEqual(
            identificar_faturadora_documento(texto=TEXTO_PATY, nome_arquivo='boleto_7804.pdf'),
            'PATY',
        )
        self.assertEqual(
            identificar_faturadora_documento(texto=TEXTO_DESTAK),
            'DESTAK',
        )

    def test_nome_de_arquivo(self):
        self.assertEqual(
            identificar_faturadora_documento(nome_arquivo='NF_7804_DESTAK.pdf'),
            'DESTAK',
        )
        self.assertEqual(
            identificar_faturadora_documento(nome_arquivo='paty7804.pdf'),
            'PATY',
        )

    def test_pagador_sem_emitente_nao_inventa_faturadora(self):
        self.assertEqual(
            identificar_faturadora_documento(
                razao_social='J E COMERCIO DE PRODUTOS ALIMENTICIOS LTDA',
                nome_arquivo='boleto_7804.pdf',
            ),
            '',
        )

    def test_dois_sinais_nao_escolhe(self):
        self.assertEqual(
            identificar_faturadora_documento(texto=TEXTO_PATY + TEXTO_DESTAK),
            '',
        )

    def test_flag_destak_false_nao_vira_paty(self):
        self.assertEqual(
            identificar_faturadora_documento(empresa_destak=False, razao_social='CLIENTE X'),
            '',
        )
        self.assertEqual(
            identificar_faturadora_documento(empresa_destak=True),
            'DESTAK',
        )


class TestTransferencia(unittest.TestCase):
    def test_nf_7804_destak_nao_agrupa_com_paty(self):
        linhas = [
            ('7804', 'DESTAK', 1, date(2026, 12, 1)),
            ('7804', 'PATY', 2, date(2026, 12, 2)),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_duas_paty_marcam_transferencia_e_destak_fica_de_fora(self):
        linhas = [
            ('7804', 'PATY', 1, date(2026, 12, 1)),
            ('NF-7804', 'COMERCIAL PATY', 2, date(2026, 12, 3)),
            ('7804', 'DESTAK', 3, date(2026, 12, 4)),
        ]
        chaves = montar_chaves_transferencia(linhas)
        self.assertIn(('7804', 'PATY'), chaves)
        self.assertNotIn(('7804', 'DESTAK'), chaves)

    def test_pedido_com_varios_itens_nao_e_transferencia(self):
        dia = date(2026, 12, 1)
        linhas = [
            ('7804', 'DESTAK', 1, dia),
            ('7804', 'DESTAK', 1, datetime(2026, 12, 1, 15, 0)),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_sem_faturadora_so_agrupa_com_vazia(self):
        linhas = [
            ('7804', 'NENHUM', 1, date(2026, 12, 1)),
            ('7804', None, 2, date(2026, 12, 2)),
            ('7804', 'PATY', 3, date(2026, 12, 3)),
        ]
        chaves = montar_chaves_transferencia(linhas)
        self.assertEqual(chaves, {('7804', '')})


class TestResolverVinculo(unittest.TestCase):
    def test_identificada_filtra_a_faturadora(self):
        vendas = [_venda('DESTAK'), _venda('PATY'), _venda('COMERCIAL PATY')]
        filtradas, ambiguo, msg = resolver_candidatas_por_faturadora(vendas, 'PATY')
        self.assertFalse(ambiguo)
        self.assertEqual(msg, '')
        self.assertEqual(
            [v.empresa_faturadora for v in filtradas],
            ['PATY', 'COMERCIAL PATY'],
        )

    def test_sem_emitente_e_faturadoras_diferentes_bloqueia(self):
        vendas = [_venda('DESTAK'), _venda('PATY')]
        filtradas, ambiguo, msg = resolver_candidatas_por_faturadora(vendas, '')
        self.assertEqual(filtradas, [])
        self.assertTrue(ambiguo)
        self.assertIn('Documentos Recém-Chegados', msg)
        self.assertIn('DESTAK', msg)
        self.assertIn('PATY', msg)

    def test_sem_conflito_mantem_o_vinculo_antigo(self):
        vendas = [_venda('DESTAK'), _venda('DESTAK EMBALAGEM LTDA')]
        filtradas, ambiguo, msg = resolver_candidatas_por_faturadora(vendas, '')
        self.assertFalse(ambiguo)
        self.assertEqual(msg, '')
        self.assertEqual(len(filtradas), 2)

    def test_emitente_paty_nao_cai_na_destak(self):
        vendas = [_venda('DESTAK')]
        filtradas, ambiguo, msg = resolver_candidatas_por_faturadora(vendas, 'PATY')
        self.assertEqual(filtradas, [])
        self.assertFalse(ambiguo)
        self.assertIn('PATY', msg)
        self.assertIn('DESTAK', msg)


if __name__ == '__main__':
    unittest.main()
