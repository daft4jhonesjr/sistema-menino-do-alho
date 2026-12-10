"""Boleto não pode ser classificado como nota fiscal por causa de 'NF:'."""
from __future__ import annotations

import os
import unittest
from datetime import date

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from app import (  # noqa: E402
    _classificar_pdf,
    _classificar_pdf_com_motivo,
    _gravar_caminhos_documento,
    _resolver_tipo_vinculo,
)


LINHA = '23790.12345 67890.123456 78901.234567 8 16490000190000'

TEXTO_BOLETO_PATY = f"""
Bradesco 237-2 {LINHA}
Local de Pagamento Vencimento
Beneficiário
COMERCIAL PATY IMPORTACAO LTDA
(=) Valor do Documento
2.400,00
Instruções
NF: 7805
Ref. Nota Fiscal 7805
Pagador J E COMERCIO DE PRODUTOS ALIMENTICIOS LTDA
"""

TEXTO_DANFE = """
DANFE
Documento Auxiliar da Nota Fiscal Eletrônica
Natureza da Operação VENDA
Vencimento 03/12/2026
NF: 7805
COMERCIAL MF LTDA
"""


class _VendaFalsa:
    def __init__(self):
        self.caminho_nf = 'nfs/ja-existe.pdf'
        self.caminho_boleto = None
        self.data_vencimento = None
        self.prazo_dias = None
        self.data_venda = date(2026, 11, 1)

    def aplicar_vencimento_e_prazo(self, data_vencimento):
        self.data_vencimento = data_vencimento
        if data_vencimento and self.data_venda:
            self.prazo_dias = (data_vencimento - self.data_venda).days


class TestClassificarPdf(unittest.TestCase):
    def test_boleto_com_nf_na_instrucao_nao_vira_nota(self):
        tipo, motivo, forte = _classificar_pdf_com_motivo(TEXTO_BOLETO_PATY)
        self.assertEqual(tipo, 'BOLETO')
        self.assertTrue(forte)
        self.assertNotIn('nota fiscal', motivo.lower())
        self.assertEqual(_classificar_pdf(TEXTO_BOLETO_PATY), 'BOLETO')

    def test_mencao_solta_de_nf_nao_e_nota_fiscal(self):
        self.assertNotEqual(_classificar_pdf('NF: 7805'), 'NOTA_FISCAL')
        self.assertNotEqual(
            _classificar_pdf('Ref. Nota Fiscal 7805. Pagar este titulo.'),
            'NOTA_FISCAL',
        )
        self.assertNotEqual(_classificar_pdf('COMERCIAL MF LTDA'), 'NOTA_FISCAL')

    def test_danfe_com_vencimento_continua_nota(self):
        tipo, motivo, forte = _classificar_pdf_com_motivo(TEXTO_DANFE)
        self.assertEqual(tipo, 'NOTA_FISCAL')
        self.assertTrue(forte)
        self.assertIn('DANFE', motivo)
        self.assertEqual(_classificar_pdf(TEXTO_DANFE), 'NOTA_FISCAL')

    def test_chave_de_acesso_e_nota_e_codigo_de_barras_e_boleto(self):
        chave = '26260112345678000190550010000002441123456789'
        self.assertEqual(len(chave), 44)
        texto_chave = f'CHAVE DE ACESSO\n{chave}\n'
        self.assertEqual(_classificar_pdf(texto_chave), 'NOTA_FISCAL')

        barras = '23791' + '1649' + '0000190000' + '1' * 25
        self.assertEqual(len(barras), 44)
        self.assertNotEqual(barras[20:22], '55')
        self.assertEqual(_classificar_pdf(f'Codigo de barras\n{barras}\n'), 'BOLETO')

    def test_resolver_nao_grava_boleto_como_nota_declarada(self):
        tipo, motivo = _resolver_tipo_vinculo(
            texto=TEXTO_BOLETO_PATY,
            tipo_declarado='NOTA_FISCAL',
            nome_arquivo='boleto_7805.pdf',
            origem='teste',
            logar=False,
        )
        self.assertEqual(tipo, 'BOLETO')
        self.assertIn('NOTA_FISCAL', motivo)

        tipo_nf, _motivo_nf = _resolver_tipo_vinculo(
            texto=TEXTO_DANFE,
            tipo_declarado='BOLETO',
            nome_arquivo='danfe_7805.pdf',
            origem='teste',
            logar=False,
        )
        self.assertEqual(tipo_nf, 'NOTA_FISCAL')

    def test_gravar_boleto_nao_mexe_em_caminho_nf(self):
        venda = _VendaFalsa()
        gravados = _gravar_caminhos_documento(
            [venda],
            'BOLETO',
            'boletos/7805.pdf',
            data_vencimento=date(2026, 12, 3),
        )
        self.assertEqual(gravados, 1)
        self.assertEqual(venda.caminho_boleto, 'boletos/7805.pdf')
        self.assertEqual(venda.caminho_nf, 'nfs/ja-existe.pdf')
        self.assertEqual(venda.data_vencimento, date(2026, 12, 3))
        self.assertEqual(venda.prazo_dias, 32)

    def test_gravar_nota_nao_mexe_em_caminho_boleto(self):
        venda = _VendaFalsa()
        venda.caminho_boleto = 'boletos/antigo.pdf'
        venda.caminho_nf = None
        _gravar_caminhos_documento([venda], 'NOTA_FISCAL', 'nfs/7805.pdf')
        self.assertEqual(venda.caminho_nf, 'nfs/7805.pdf')
        self.assertEqual(venda.caminho_boleto, 'boletos/antigo.pdf')
        self.assertIsNone(venda.data_vencimento)


if __name__ == '__main__':
    unittest.main()
