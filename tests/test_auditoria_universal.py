"""Classificação do interceptor de auditoria, sem subir o Flask."""
import ast
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_FUNCOES = (
    'texto_exclusao_massa',
    '_auditoria_ignorar_path',
    '_modulo_auditoria',
    '_acao_auditoria',
    '_chave_auditoria_secreta',
    '_encurtar_auditoria',
)


def _carregar():
    src = (_ROOT / 'app.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    partes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _FUNCOES:
            partes.append(ast.get_source_segment(src, node))
    ns = {}
    exec('\n\n'.join(partes), ns)
    return ns


class TestAuditoriaUniversal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fn = _carregar()

    def test_modulo_e_acao(self):
        modulo = self.fn['_modulo_auditoria']
        acao = self.fn['_acao_auditoria']
        self.assertEqual(modulo('/vendas/deletar_massa'), 'VENDAS')
        self.assertEqual(modulo('/caixa/deletar/9'), 'CAIXA')
        self.assertEqual(modulo('/logistica/toggle'), 'LOGISTICA')
        self.assertEqual(modulo('/admin/arquivos/deletar_massa'), 'DOCUMENTOS')
        self.assertEqual(modulo('/bulk_delete_produtos'), 'PRODUTOS')
        self.assertEqual(modulo('/bulk_delete_clientes'), 'CLIENTES')
        self.assertEqual(modulo('/usuarios/novo'), 'USUARIOS')
        self.assertEqual(modulo('/configuracoes'), 'CONFIGURACOES')
        self.assertEqual(modulo('/qualquer'), 'SISTEMA')
        self.assertEqual(acao('POST', '/vendas/deletar_massa'), 'EXCLUIR')
        self.assertEqual(acao('DELETE', '/caixa/1'), 'EXCLUIR')
        self.assertEqual(acao('POST', '/add_venda'), 'CRIAR')
        self.assertEqual(acao('POST', '/clientes/importar'), 'CRIAR')
        self.assertEqual(acao('POST', '/vendas/editar_massa'), 'EDITAR')

    def test_ignora_sessao_e_busca(self):
        ignorar = self.fn['_auditoria_ignorar_path']
        self.assertTrue(ignorar('/alterar_ano/2026'))
        self.assertTrue(ignorar('/api/clientes/buscar'))
        self.assertTrue(ignorar('/api/produtos/disponiveis'))
        self.assertTrue(ignorar('/login'))
        self.assertTrue(ignorar('/logout'))
        self.assertTrue(ignorar('/sw.js'))
        self.assertTrue(ignorar('/static/app.js'))
        self.assertFalse(ignorar('/vendas/deletar_massa'))

    def test_exclusao_em_massa_lista_os_itens(self):
        texto = self.fn['texto_exclusao_massa'](
            'pedidos',
            ['Venda #2510 (CA_RIBEIRO, R$ 2.850,00)', 'Venda #2511 (GADELHA, R$ 360,00)'],
        )
        self.assertIn('Exclusão em massa (2 pedidos)', texto)
        self.assertIn('CA_RIBEIRO', texto)
        self.assertIn('R$ 2.850,00', texto)

    def test_mascara_segredo_e_encurta(self):
        self.assertTrue(self.fn['_chave_auditoria_secreta']('csrf_token'))
        self.assertTrue(self.fn['_chave_auditoria_secreta']('senha'))
        self.assertFalse(self.fn['_chave_auditoria_secreta']('cliente_id'))
        self.assertTrue(self.fn['_encurtar_auditoria']('x' * 90).endswith('...'))

    def test_historico_lista_modulos_e_acoes(self):
        html = (_ROOT / 'templates' / 'historico.html').read_text(encoding='utf-8')
        for nome in (
            'VENDAS', 'DOCUMENTOS', 'CAIXA', 'PRODUTOS', 'CLIENTES',
            'LOGISTICA', 'USUARIOS', 'SISTEMA', 'CRIAR', 'EDITAR',
            'EXCLUIR', 'GERAR_PDF', 'PAGAR', 'VINCULAR', 'DESVINCULAR', 'AUTO_VINCULO', 'BACKUP',
            '📄',
        ):
            self.assertIn(nome, html)


if __name__ == '__main__':
    unittest.main()
