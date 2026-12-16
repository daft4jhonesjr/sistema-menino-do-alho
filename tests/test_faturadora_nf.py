"""NF repetida entre faturadoras não pode virar transferência nem vínculo cruzado."""
from __future__ import annotations

import unittest
from datetime import date, datetime
from types import SimpleNamespace

from services.faturadora import (
    cnpj_documento_compativel_com_venda,
    explicar_bloqueio_documento_na_venda,
    grupo_dentro_limite_transferencia,
    identificar_faturadora_documento,
    mesma_chave_composta_venda,
    montar_chaves_transferencia,
    mesma_faturadora,
    normalizar_empresa_faturadora,
    obter_raiz_cnpj_cliente,
    raiz_cnpj_valida,
    resolver_candidatas_por_cnpj_documento,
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


_CNPJ_JNS = '24.333.585/0001-10'
_CNPJ_JNS_FILIAL = '24333585000200'
_CNPJ_OUTRA = '11.222.333/0001-81'


class TestRaizCnpjCliente(unittest.TestCase):
    def test_devolve_oito_primeiros_digitos_sem_pontuacao(self):
        venda = SimpleNamespace(
            id=4,
            cliente_id=9,
            cliente=SimpleNamespace(id=9, cnpj=_CNPJ_JNS),
        )
        self.assertEqual(obter_raiz_cnpj_cliente(venda), '24333585')
        filial = SimpleNamespace(
            id=5,
            cliente_id=10,
            cliente=SimpleNamespace(id=10, cnpj=_CNPJ_JNS_FILIAL),
        )
        self.assertEqual(obter_raiz_cnpj_cliente(filial), '24333585')

    def test_cnpj_curto_ou_zerado_isola_o_cliente(self):
        sem = SimpleNamespace(
            id=1,
            cliente_id=7,
            cliente=SimpleNamespace(id=7, cnpj='0'),
        )
        zeros = SimpleNamespace(
            id=2,
            cliente_id=8,
            cliente=SimpleNamespace(id=8, cnpj='00.000.000/0000-00'),
        )
        self.assertEqual(obter_raiz_cnpj_cliente(sem), 'SEM_CNPJ_CLIENTE_7')
        self.assertEqual(obter_raiz_cnpj_cliente(zeros), 'SEM_CNPJ_CLIENTE_8')
        self.assertNotEqual(obter_raiz_cnpj_cliente(sem), obter_raiz_cnpj_cliente(zeros))

    def test_sem_cliente_isola_a_venda(self):
        venda = SimpleNamespace(id=15, cliente_id=None, cliente=None)
        self.assertEqual(obter_raiz_cnpj_cliente(venda), 'SEM_CNPJ_VENDA_15')

    def test_dict_da_listagem_usa_cliente_cnpj(self):
        pedido = {
            'cliente_cnpj': _CNPJ_OUTRA,
            'cliente_id': 3,
            'primeira_venda_id': 8,
        }
        self.assertEqual(obter_raiz_cnpj_cliente(pedido), '11222333')


class TestTransferencia(unittest.TestCase):
    def test_nf_7804_destak_nao_agrupa_com_paty(self):
        linhas = [
            ('7804', 'DESTAK', 1, date(2026, 12, 1), _CNPJ_JNS),
            ('7804', 'PATY', 2, date(2026, 12, 2), _CNPJ_JNS_FILIAL),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_duas_paty_marcam_transferencia_e_destak_fica_de_fora(self):
        linhas = [
            ('7804', 'PATY', 1, date(2026, 12, 1), _CNPJ_JNS),
            ('NF-7804', 'COMERCIAL PATY', 2, date(2026, 12, 3), _CNPJ_JNS_FILIAL),
            ('7804', 'DESTAK', 3, date(2026, 12, 4), _CNPJ_JNS),
        ]
        chaves = montar_chaves_transferencia(linhas)
        self.assertIn(('7804', 'PATY', '24333585'), chaves)
        self.assertNotIn(('7804', 'DESTAK', '24333585'), chaves)

    def test_mesma_nf_e_faturadora_com_raizes_diferentes_nao_agrupa(self):
        linhas = [
            ('7818', 'PATY', 1, date(2026, 12, 1), _CNPJ_JNS),
            ('7818', 'PATY', 2, date(2026, 12, 2), _CNPJ_OUTRA),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_matriz_e_filial_mesma_raiz_marcam_transferencia(self):
        linhas = [
            ('7818', 'PATY', 10, date(2026, 12, 1), _CNPJ_JNS),
            ('7818', 'PATY', 11, date(2026, 12, 2), _CNPJ_JNS_FILIAL),
        ]
        self.assertEqual(
            montar_chaves_transferencia(linhas),
            {('7818', 'PATY', '24333585')},
        )

    def test_sem_cnpj_nao_agrupa_clientes_diferentes(self):
        linhas = [
            ('7818', 'PATY', 1, date(2026, 12, 1), ''),
            ('7818', 'PATY', 2, date(2026, 12, 2), None),
            ('7818', 'PATY', 3, date(2026, 12, 3), '00000000000000'),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_mesmo_cliente_sem_cnpj_em_duas_datas_agrupa(self):
        linhas = [
            ('7818', 'PATY', 1, date(2026, 12, 1), ''),
            ('7818', 'PATY', 1, date(2026, 12, 2), None),
        ]
        self.assertEqual(
            montar_chaves_transferencia(linhas),
            {('7818', 'PATY', 'SEM_CNPJ_CLIENTE_1')},
        )

    def test_quatro_pedidos_nao_marcam_transferencia(self):
        linhas = [
            ('7818', 'PATY', i, date(2026, 12, i), _CNPJ_JNS)
            for i in range(1, 5)
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_tres_pedidos_mesma_raiz_marcam_transferencia(self):
        linhas = [
            ('7818', 'PATY', i, date(2026, 12, i), _CNPJ_JNS_FILIAL)
            for i in range(1, 4)
        ]
        self.assertEqual(
            montar_chaves_transferencia(linhas),
            {('7818', 'PATY', '24333585')},
        )

    def test_pedido_com_varios_itens_nao_e_transferencia(self):
        dia = date(2026, 12, 1)
        linhas = [
            ('7804', 'DESTAK', 1, dia, _CNPJ_JNS),
            ('7804', 'DESTAK', 1, datetime(2026, 12, 1, 15, 0), _CNPJ_JNS),
        ]
        self.assertEqual(montar_chaves_transferencia(linhas), set())

    def test_sem_faturadora_so_agrupa_com_vazia(self):
        linhas = [
            ('7804', 'NENHUM', 1, date(2026, 12, 1), _CNPJ_JNS),
            ('7804', None, 2, date(2026, 12, 2), _CNPJ_JNS_FILIAL),
            ('7804', 'PATY', 3, date(2026, 12, 3), _CNPJ_JNS),
        ]
        chaves = montar_chaves_transferencia(linhas)
        self.assertEqual(chaves, {('7804', '', '24333585')})

    def test_limite_de_tres_pedidos_na_propagacao(self):
        def _pedido(cid, dia):
            return SimpleNamespace(cliente_id=cid, data_venda=date(2026, 12, dia))

        self.assertFalse(grupo_dentro_limite_transferencia([_pedido(1, 1)]))
        self.assertTrue(grupo_dentro_limite_transferencia([
            _pedido(1, 1), _pedido(1, 1), _pedido(2, 2),
        ]))
        self.assertTrue(grupo_dentro_limite_transferencia([
            _pedido(i, i) for i in range(1, 4)
        ]))
        self.assertFalse(grupo_dentro_limite_transferencia([
            _pedido(i, i) for i in range(1, 5)
        ]))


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

    def test_sem_emitente_soberana_e_paty_bloqueia(self):
        vendas = [_venda('SOBERANA'), _venda('PATY')]
        filtradas, ambiguo, msg = resolver_candidatas_por_faturadora(vendas, '')
        self.assertEqual(filtradas, [])
        self.assertTrue(ambiguo)
        self.assertIn('SOBERANA', msg)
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


def _venda_com_cliente(fat, cnpj, venda_id=1, cliente_id=1, nf='0007'):
    return SimpleNamespace(
        id=venda_id,
        nf=nf,
        empresa_faturadora=fat,
        cliente_id=cliente_id,
        cliente=SimpleNamespace(id=cliente_id, cnpj=cnpj),
    )


_CNPJ_BONTEMPO = '12.345.678/0001-90'
_CNPJ_CA_RIBEIRO = '98.765.432/0001-10'


class TestChaveCompostaCnpj(unittest.TestCase):
    def test_raiz_cnpj_valida(self):
        self.assertEqual(raiz_cnpj_valida(_CNPJ_CA_RIBEIRO), '98765432')
        self.assertEqual(raiz_cnpj_valida('00000000000000'), '')
        self.assertEqual(raiz_cnpj_valida(None), '')

    def test_paty_c_a_ribeiro_nao_cai_na_soberana_bontempo(self):
        bontempo = _venda_com_cliente('SOBERANA', _CNPJ_BONTEMPO, 1, 10, '0007')
        ca_ribeiro = _venda_com_cliente('PATY', _CNPJ_CA_RIBEIRO, 2, 20, '7')
        vendas = [bontempo, ca_ribeiro]

        por_fat, amb, _ = resolver_candidatas_por_faturadora(vendas, 'PATY')
        self.assertFalse(amb)
        self.assertEqual(por_fat, [ca_ribeiro])

        por_cnpj, _, msg = resolver_candidatas_por_cnpj_documento(
            vendas, _CNPJ_CA_RIBEIRO,
        )
        self.assertEqual(por_cnpj, [ca_ribeiro])
        self.assertEqual(msg, '')

        # Mesmo se a faturadora falhar e sobrar só a SOBERANA, o CNPJ bloqueia.
        so_soberana, _, msg_bloq = resolver_candidatas_por_cnpj_documento(
            [bontempo], _CNPJ_CA_RIBEIRO,
        )
        self.assertEqual(so_soberana, [])
        self.assertIn('Documentos Recém-Chegados', msg_bloq)

        ok, motivo = cnpj_documento_compativel_com_venda(_CNPJ_CA_RIBEIRO, bontempo)
        self.assertFalse(ok)
        self.assertIn('98765432', motivo)
        self.assertIn('12345678', motivo)

    def test_sem_cnpj_no_documento_nao_filtra(self):
        vendas = [
            _venda_com_cliente('SOBERANA', _CNPJ_BONTEMPO, 1, 10),
            _venda_com_cliente('PATY', _CNPJ_CA_RIBEIRO, 2, 20),
        ]
        filtradas, ambiguo, msg = resolver_candidatas_por_cnpj_documento(vendas, None)
        self.assertEqual(filtradas, vendas)
        self.assertFalse(ambiguo)
        self.assertEqual(msg, '')

    def test_mesma_chave_composta_exige_nf_fat_e_raiz(self):
        a = _venda_com_cliente('PATY', _CNPJ_JNS, 1, 1, '0007')
        b = _venda_com_cliente('PATY', _CNPJ_JNS_FILIAL, 2, 2, '7')
        c = _venda_com_cliente('SOBERANA', _CNPJ_JNS, 3, 3, '0007')
        d = _venda_com_cliente('PATY', _CNPJ_OUTRA, 4, 4, '0007')
        self.assertTrue(mesma_chave_composta_venda(a, b))
        self.assertFalse(mesma_chave_composta_venda(a, c))
        self.assertFalse(mesma_chave_composta_venda(a, d))


class TestAvisoDivergenciaNf(unittest.TestCase):
    def test_cliente_sem_cnpj_bloqueia_e_explica(self):
        texto = explicar_bloqueio_documento_na_venda(
            numero_nf='13070',
            cnpj_documento='42.900.326/0001-15',
            razao_documento='C A RIBEIRO',
            faturadora_documento='PATY',
            cnpj_cliente='',
            faturadora_venda='PATY',
        )
        self.assertIn('NF 13070', texto)
        self.assertIn('42.900.326/0001-15', texto)
        self.assertIn('C A RIBEIRO', texto)
        self.assertIn('sem CNPJ cadastrado', texto)
        self.assertIn('vínculo automático foi bloqueado', texto)

    def test_cnpj_divergente_cita_a_raiz_do_pedido(self):
        texto = explicar_bloqueio_documento_na_venda(
            numero_nf='13070',
            cnpj_documento='42900326000115',
            razao_documento='C A RIBEIRO',
            faturadora_documento='',
            cnpj_cliente='09.590.382/0001-10',
            faturadora_venda='',
        )
        self.assertIn('possui CNPJ diferente', texto)
        self.assertIn('09.590.382', texto)

    def test_mesmo_cnpj_e_mesma_faturadora_nao_avisa(self):
        self.assertEqual(explicar_bloqueio_documento_na_venda(
            numero_nf='13070',
            cnpj_documento='42.900.326/0001-15',
            razao_documento='C A RIBEIRO',
            faturadora_documento='PATY',
            cnpj_cliente='42.900.326/0002-80',
            faturadora_venda='PATY',
        ), '')

    def test_faturadora_divergente_com_cnpj_igual(self):
        texto = explicar_bloqueio_documento_na_venda(
            numero_nf='13070',
            cnpj_documento='42.900.326/0001-15',
            razao_documento='C A RIBEIRO',
            faturadora_documento='PATY',
            cnpj_cliente='42900326000115',
            faturadora_venda='DESTAK',
            curto=True,
        )
        self.assertIn('faturadora PATY', texto)
        self.assertIn('DESTAK', texto)
        self.assertNotIn('sem CNPJ', texto)

    def test_documento_sem_cnpj_nao_inventa_divergencia(self):
        self.assertEqual(explicar_bloqueio_documento_na_venda(
            numero_nf='13070',
            cnpj_documento='',
            razao_documento='',
            faturadora_documento='',
            cnpj_cliente='',
            faturadora_venda='PATY',
        ), '')


if __name__ == '__main__':
    unittest.main()
