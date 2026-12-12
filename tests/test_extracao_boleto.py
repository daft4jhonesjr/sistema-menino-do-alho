"""Testes da extração de NF e valor em boletos (caso Comercial Paty, NF 13084)."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from app import (  # noqa: E402
    _detectar_armazem_lacerda,
    _extrair_nf_boleto,
    _extrair_nf_do_nome_arquivo,
    _extrair_valor_boleto,
    _nf_parece_ano_calendario,
    _parse_valor_boleto_seguro,
    _preservar_metadados_documento_existente,
    _valor_da_linha_digitavel,
)
from types import SimpleNamespace  # noqa: E402

LINHA_DIGITAVEL = '23790.12345 67890.123456 78901.234567 8 16490000190000'

TEXTO_PATY = f"""
Bradesco 237-2 {LINHA_DIGITAVEL}
Local de Pagamento Vencimento
Pagável preferencialmente na Rede Bradesco 03/12/2026
Beneficiário Agência/Código Beneficiário
COMERCIAL PATY IMPORTACAO LTDA 1234-5/0012345-6
Data do Documento Numero Documento Espécie Doc. Aceite Data Processamento
03/11/2026 13084/1 DM N 03/11/2026
(=) Valor do Documento
1.900,00
Instruções (Texto de responsabilidade do beneficiário)
NF: 13084
Após o vencimento cobrar juros de R$ 0,63 ao dia
Pagador J E COMERCIO DE PRODUTOS ALIMENTICIOS LTDA
"""


class TestNfBoleto(unittest.TestCase):
    def test_instrucao_nf_tem_prioridade(self):
        self.assertEqual(_extrair_nf_boleto(TEXTO_PATY), '13084')

    def test_numero_documento_com_parcela(self):
        texto = (
            "Data do Documento Numero Documento Espécie Doc. Aceite\n"
            "03/11/2026 13084/1 DM N 03/11/2026\n"
        )
        self.assertEqual(_extrair_nf_boleto(texto), '13084')

    def test_numero_documento_mesma_linha_hifen(self):
        self.assertEqual(_extrair_nf_boleto('Nº Documento: 13084-1'), '13084')

    def test_nota_fiscal_por_extenso(self):
        self.assertEqual(_extrair_nf_boleto('Ref. Nota Fiscal 13084'), '13084')

    def test_dia_da_data_nao_vira_nf(self):
        texto = (
            "Data do Documento Numero Documento Espécie\n"
            "03/11/2026 DM N\n"
        )
        self.assertIsNone(_extrair_nf_boleto(texto))

    def test_nf_curta_descartada(self):
        self.assertIsNone(_extrair_nf_boleto('NF: 3'))


class TestValorBoleto(unittest.TestCase):
    def test_rotulo_valor_do_documento(self):
        self.assertEqual(_extrair_valor_boleto(TEXTO_PATY), 1900.0)

    def test_ignora_juros_sem_rotulo_nem_linha_digitavel(self):
        texto = "Instruções\nApós o vencimento cobrar juros de R$ 0,63 ao dia\n"
        self.assertIsNone(_extrair_valor_boleto(texto))

    def test_linha_digitavel_quando_sem_rotulo(self):
        texto = f"{LINHA_DIGITAVEL}\nCobrar juros de R$ 0,63 ao dia\n"
        self.assertEqual(_extrair_valor_boleto(texto), 1900.0)

    def test_valor_da_linha_digitavel(self):
        self.assertEqual(_valor_da_linha_digitavel(LINHA_DIGITAVEL), 1900.0)

    def test_valor_do_codigo_de_barras_44(self):
        barras = '23791' + '1649' + '0000190000' + '0' * 25
        self.assertEqual(len(barras), 44)
        self.assertEqual(_valor_da_linha_digitavel(barras), 1900.0)

    def test_parse_seguro(self):
        self.assertEqual(_parse_valor_boleto_seguro('1.900,00'), 1900.0)
        self.assertEqual(_parse_valor_boleto_seguro('1900.00'), 1900.0)
        self.assertEqual(_parse_valor_boleto_seguro('1.900'), 1900.0)
        self.assertEqual(_parse_valor_boleto_seguro('0,63'), 0.63)
        self.assertIsNone(_parse_valor_boleto_seguro('abc'))


class TestNfDoNomeArquivo(unittest.TestCase):
    def test_armazem_lacerda_nao_captura_ano(self):
        nome = '2027-01-07_ARMAZEM_LACERDA_LTDA_NF28416.pdf'
        self.assertEqual(_extrair_nf_do_nome_arquivo(nome), '28416')

    def test_nf_com_underscore(self):
        self.assertEqual(
            _extrair_nf_do_nome_arquivo('boleto_NF_13084_paty.pdf'),
            '13084',
        )

    def test_nf_colada(self):
        self.assertEqual(_extrair_nf_do_nome_arquivo('NF3439.pdf'), '3439')

    def test_ano_solto_rejeitado(self):
        self.assertTrue(_nf_parece_ano_calendario('2027'))
        self.assertFalse(_nf_parece_ano_calendario('28416'))
        self.assertFalse(_nf_parece_ano_calendario('202'))


class TestPreservarMetadadosBot(unittest.TestCase):
    def test_ocr_vazio_mantem_nf_e_valor_do_bot(self):
        doc = SimpleNamespace(
            numero_nf='28416',
            nf_extraida='28416',
            valor=65850.00,
            data_vencimento=None,
            razao_social='ARMAZEM LACERDA LTDA',
            cnpj=None,
        )
        out = _preservar_metadados_documento_existente(
            doc,
            {'numero_nf': '2027', 'valor_boleto': None, 'razao_social': None},
        )
        self.assertEqual(out['numero_nf'], '28416')
        self.assertEqual(out['valor_boleto'], 65850.00)
        self.assertEqual(out['razao_social'], 'ARMAZEM LACERDA LTDA')

    def test_ocr_bom_nao_e_sobrescrito_por_existente_ruim(self):
        doc = SimpleNamespace(
            numero_nf='2027',
            nf_extraida='2027',
            valor=None,
            data_vencimento=None,
            razao_social=None,
            cnpj=None,
        )
        out = _preservar_metadados_documento_existente(
            doc,
            {'numero_nf': '28416', 'valor_boleto': 65850.00},
        )
        self.assertEqual(out['numero_nf'], '28416')
        self.assertEqual(out['valor_boleto'], 65850.00)


class TestArmazemLacerda(unittest.TestCase):
    def test_detecta_pelo_nome_arquivo(self):
        self.assertTrue(
            _detectar_armazem_lacerda(
                nome_arquivo='2027-01-07_ARMAZEM_LACERDA_LTDA_NF28416.pdf',
            )
        )

    def test_detecta_cnpj_e_variante_ocr(self):
        self.assertTrue(_detectar_armazem_lacerda(cnpj='10.018.117/0001-56'))
        self.assertTrue(_detectar_armazem_lacerda(cnpj='010.018.117/0001-56'))

    def test_detecta_corel(self):
        self.assertTrue(
            _detectar_armazem_lacerda(razao='COREL COM REPRESENTACOES LTDA')
        )

    def test_nao_confunde_com_paty(self):
        self.assertFalse(
            _detectar_armazem_lacerda(
                texto='COMERCIAL PATY IMPORTACAO LTDA',
                nome_arquivo='boleto_paty_13084.pdf',
            )
        )


if __name__ == '__main__':
    unittest.main()
