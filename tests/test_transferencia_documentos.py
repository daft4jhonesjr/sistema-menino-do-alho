"""Herança da mesma referência de NF/boleto entre pedidos de transferência."""
from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace

from services.transferencia_documentos import (
    _sincronizar_documentos_grupo_transferencia,
    nfs_brutas_dos_grupos_na_pagina,
)


_CNPJ_MATRIZ = '24333585000190'
_CNPJ_FILIAL = '24333585000271'
_CNPJ_OUTRA = '11222333000181'


def _venda(
    vid,
    cliente_id,
    cnpj,
    *,
    nf='12881',
    fat='PATY',
    empresa_id=1,
    data_venda=None,
    caminho_nf=None,
    caminho_boleto=None,
    data_vencimento=None,
    prazo_dias=None,
    bloqueia_nf=False,
    bloqueia_boleto=False,
):
    venda = SimpleNamespace(
        id=vid,
        empresa_id=empresa_id,
        cliente_id=cliente_id,
        nf=nf,
        empresa_faturadora=fat,
        data_venda=data_venda or date(2026, 8, 1),
        caminho_nf=caminho_nf,
        caminho_boleto=caminho_boleto,
        data_vencimento=data_vencimento,
        prazo_dias=prazo_dias,
        heranca_nf_bloqueada=bloqueia_nf,
        heranca_boleto_bloqueada=bloqueia_boleto,
        cliente=SimpleNamespace(id=cliente_id, cnpj=cnpj),
    )

    def aplicar_vencimento_e_prazo(data_venc):
        venda.data_vencimento = data_venc
        if data_venc and venda.data_venda:
            delta = (data_venc - venda.data_venda).days
            if delta >= 0:
                venda.prazo_dias = delta

    venda.aplicar_vencimento_e_prazo = aplicar_vencimento_e_prazo
    return venda


class TestSincronizarDocumentosTransferencia(unittest.TestCase):
    def test_filial_herda_a_mesma_string_de_nf_e_boleto(self):
        caminho_nf = 'https://res.cloudinary.com/demo/nfs/12881.pdf'
        caminho_boleto = 'https://res.cloudinary.com/demo/boletos/12881.pdf'
        venc = date(2026, 8, 14)
        matriz = _venda(
            254, 10, _CNPJ_MATRIZ,
            caminho_nf=caminho_nf,
            caminho_boleto=caminho_boleto,
            data_vencimento=venc,
            prazo_dias=13,
        )
        filial = _venda(255, 11, _CNPJ_FILIAL, data_venda=date(2026, 8, 1))

        alterou = _sincronizar_documentos_grupo_transferencia([matriz, filial])

        self.assertTrue(alterou)
        self.assertIs(filial.caminho_nf, caminho_nf)
        self.assertIs(filial.caminho_boleto, caminho_boleto)
        self.assertEqual(filial.data_vencimento, venc)
        self.assertEqual(filial.prazo_dias, 13)
        self.assertEqual(matriz.caminho_boleto, caminho_boleto)

    def test_nao_sobrescreve_caminho_preenchido(self):
        matriz = _venda(
            1, 10, _CNPJ_MATRIZ,
            caminho_nf='nfs/matriz.pdf',
            caminho_boleto='boletos/matriz.pdf',
        )
        filial = _venda(
            2, 11, _CNPJ_FILIAL,
            caminho_nf='nfs/filial.pdf',
            caminho_boleto='boletos/filial.pdf',
        )

        alterou = _sincronizar_documentos_grupo_transferencia([matriz, filial])

        self.assertFalse(alterou)
        self.assertEqual(filial.caminho_nf, 'nfs/filial.pdf')
        self.assertEqual(filial.caminho_boleto, 'boletos/filial.pdf')

    def test_desvinculo_manual_nao_e_religado(self):
        matriz = _venda(
            1, 10, _CNPJ_MATRIZ,
            caminho_nf='nfs/12881.pdf',
            caminho_boleto='boletos/12881.pdf',
            data_vencimento=date(2026, 8, 14),
        )
        filial = _venda(
            2, 11, _CNPJ_FILIAL,
            caminho_nf='nfs/12881.pdf',
            bloqueia_boleto=True,
        )

        alterou = _sincronizar_documentos_grupo_transferencia([matriz, filial])

        self.assertFalse(alterou)
        self.assertIsNone(filial.caminho_boleto)
        self.assertIsNone(filial.data_vencimento)

    def test_varios_itens_no_mesmo_pedido_contam_como_um(self):
        item_a = _venda(1, 10, _CNPJ_MATRIZ, caminho_boleto='boletos/a.pdf')
        item_b = _venda(2, 10, _CNPJ_MATRIZ, data_venda=item_a.data_venda)

        self.assertFalse(_sincronizar_documentos_grupo_transferencia([item_a, item_b]))
        self.assertIsNone(item_b.caminho_boleto)

    def test_dois_pedidos_com_duas_linhas_cada_compartilham(self):
        matriz_1 = _venda(1, 10, _CNPJ_MATRIZ, caminho_boleto='boletos/a.pdf')
        matriz_2 = _venda(2, 10, _CNPJ_MATRIZ, data_venda=matriz_1.data_venda)
        filial_1 = _venda(3, 11, _CNPJ_FILIAL, data_venda=date(2026, 8, 2))
        filial_2 = _venda(4, 11, _CNPJ_FILIAL, data_venda=filial_1.data_venda)

        alterou = _sincronizar_documentos_grupo_transferencia(
            [matriz_1, matriz_2, filial_1, filial_2],
        )

        self.assertTrue(alterou)
        self.assertIs(filial_1.caminho_boleto, matriz_1.caminho_boleto)
        self.assertIs(filial_2.caminho_boleto, matriz_1.caminho_boleto)
        self.assertIs(matriz_2.caminho_boleto, matriz_1.caminho_boleto)

    def test_quatro_pedidos_nao_compartilham(self):
        vendas = [
            _venda(i, i, _CNPJ_MATRIZ, data_venda=date(2026, 8, i), caminho_boleto='boletos/a.pdf' if i == 1 else None)
            for i in range(1, 5)
        ]
        self.assertFalse(_sincronizar_documentos_grupo_transferencia(vendas))
        self.assertIsNone(vendas[1].caminho_boleto)

    def test_outra_faturadora_nao_herda(self):
        matriz = _venda(1, 10, _CNPJ_MATRIZ, fat='PATY', caminho_boleto='boletos/a.pdf')
        outra = _venda(2, 11, _CNPJ_FILIAL, fat='DESTAK')
        self.assertFalse(_sincronizar_documentos_grupo_transferencia([matriz, outra]))
        self.assertIsNone(outra.caminho_boleto)

    def test_outra_raiz_de_cnpj_nao_herda(self):
        matriz = _venda(1, 10, _CNPJ_MATRIZ, caminho_nf='nfs/a.pdf')
        outra = _venda(2, 11, _CNPJ_OUTRA)
        self.assertFalse(_sincronizar_documentos_grupo_transferencia([matriz, outra]))
        self.assertIsNone(outra.caminho_nf)

    def test_outro_tenant_nao_herda(self):
        matriz = _venda(1, 10, _CNPJ_MATRIZ, caminho_boleto='boletos/a.pdf')
        outra = _venda(2, 11, _CNPJ_FILIAL, empresa_id=2)
        self.assertFalse(_sincronizar_documentos_grupo_transferencia([matriz, outra]))
        self.assertIsNone(outra.caminho_boleto)

    def test_nf_com_zeros_a_esquerda_e_a_mesma_nota(self):
        matriz = _venda(1, 10, _CNPJ_MATRIZ, nf='012881', caminho_nf='nfs/a.pdf')
        filial = _venda(2, 11, _CNPJ_FILIAL, nf='12881')
        self.assertTrue(_sincronizar_documentos_grupo_transferencia([matriz, filial]))
        self.assertEqual(filial.caminho_nf, 'nfs/a.pdf')


class TestNfsDaPagina(unittest.TestCase):
    def test_inclui_irma_fora_da_pagina(self):
        linhas = [
            ('12881', 'PATY', 10, date(2026, 8, 1), _CNPJ_MATRIZ, 254),
            ('012881', 'PATY', 11, date(2026, 8, 2), _CNPJ_FILIAL, 255),
            ('999', 'PATY', 12, date(2026, 8, 3), _CNPJ_MATRIZ, 300),
        ]
        pagina = [{
            'nf': '12881',
            'empresa_faturadora': 'PATY',
            'cliente_cnpj': _CNPJ_MATRIZ,
            'cliente_id': 10,
            'primeira_venda_id': 254,
        }]
        nfs = nfs_brutas_dos_grupos_na_pagina(linhas, pagina)
        self.assertEqual(nfs, ['012881', '12881'])


if __name__ == '__main__':
    unittest.main()
