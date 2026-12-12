"""Fornecedores com operação PEDIDO (intermediação, sem recebimento próprio).

O usuário não recebe o valor da venda: o cliente paga direto à empresa
fornecedora. Essas vendas continuam na listagem, na entrega, na NF e no
lucro, mas ficam fora de qualquer total de "a receber" / saldo devedor.

A lista é sempre lida da tabela ``fornecedores`` da empresa logada
(``modelo_operacao == 'PEDIDO'``). Nenhum nome de fornecedor é fixo.
"""
from __future__ import annotations

import re

from flask import g, has_request_context
from sqlalchemy import false, func, or_

from models import Fornecedor, db
from services.faturadora import normalizar_empresa_faturadora

# Mesmos sentinelas de "sem faturadora". Um fornecedor com esse nome não
# pode marcar toda venda avulsa como pedido.
_VAZIOS = frozenset({
    '', 'NENHUM', 'NONE', 'NULL', '-', 'S/N', 'SN', 'N/A', 'NA',
})


def _chave_sql(valor) -> str:
    """Forma que ``upper(trim(coluna))`` produz no banco."""
    return str(valor or '').strip().upper()


def _chave_colapsada(valor) -> str:
    return re.sub(r'\s+', ' ', _chave_sql(valor)).strip()


def chaves_faturadora(valor) -> frozenset:
    """Chaves de comparação de um nome de fornecedor ou de ``empresa_faturadora``.

    Inclui o texto em maiúsculas (como o SQL compara), a versão com
    espaços internos colapsados e o nome curto de
    ``normalizar_empresa_faturadora`` (PATY/DESTAK e equivalentes).
    """
    chaves = set()
    for bruto in (_chave_sql(valor), _chave_colapsada(valor), normalizar_empresa_faturadora(valor)):
        if bruto and bruto not in _VAZIOS:
            chaves.add(bruto)
    return frozenset(chaves)


def faturadora_eh_pedido(empresa_faturadora, nomes) -> bool:
    """True se a faturadora da venda está no conjunto de fornecedores PEDIDO."""
    if not nomes:
        return False
    return bool(chaves_faturadora(empresa_faturadora) & set(nomes))


def _coluna_normalizada_sql(coluna):
    return func.upper(func.trim(func.coalesce(coluna, '')))


def _casa_token_sql(coluna_bruta, token):
    """Token inteiro (PATY / DESTAK), no mesmo espírito do normalizador."""
    return or_(
        coluna_bruta == token,
        coluna_bruta.like(token + ' %'),
        coluna_bruta.like('% ' + token),
        coluna_bruta.like('% ' + token + ' %'),
    )


def expr_eh_fornecedor_pedido(coluna, nomes):
    """Expressão SQL verdadeira quando a coluna casa com um fornecedor PEDIDO.

    Conjunto vazio vira ``false()``: o filtro não altera o resultado das
    empresas que só têm fornecedor ESTOQUE. Se o conjunto já contém o
    nome curto PATY ou DESTAK (porque algum fornecedor PEDIDO normalizou
    para ele), a coluna longa equivalente também entra.
    """
    if not nomes:
        return false()
    bruto = _coluna_normalizada_sql(coluna)
    partes = [bruto.in_(tuple(nomes))]
    for token in ('PATY', 'DESTAK'):
        if token in nomes:
            partes.append(_casa_token_sql(bruto, token))
    if len(partes) == 1:
        return partes[0]
    return or_(*partes)


def nomes_fornecedores_pedido(empresa_id=None) -> frozenset:
    """Nomes normalizados dos fornecedores PEDIDO da empresa.

    Sem ``empresa_id`` usa a empresa da sessão. Sem tenant (MASTER, anônimo
    ou id inválido) devolve conjunto vazio — não lê fornecedor de outra
    empresa. O resultado é memoizado no request.
    """
    if empresa_id is None:
        from services.db_utils import empresa_id_atual
        empresa_id = empresa_id_atual()
    try:
        empresa_id = int(empresa_id)
    except (TypeError, ValueError):
        return frozenset()
    if empresa_id <= 0:
        return frozenset()

    bucket = None
    if has_request_context():
        bucket = getattr(g, '_nomes_fornecedores_pedido', None)
        if bucket is None:
            bucket = {}
            g._nomes_fornecedores_pedido = bucket
        else:
            cached = bucket.get(empresa_id)
            if cached is not None:
                return cached

    rows = (
        db.session.query(Fornecedor.nome)
        .filter(Fornecedor.empresa_id == empresa_id)
        .filter(
            func.upper(func.trim(func.coalesce(Fornecedor.modelo_operacao, ''))) == 'PEDIDO'
        )
        .all()
    )
    chaves = set()
    for (nome,) in rows:
        chaves.update(chaves_faturadora(nome))
    resultado = frozenset(chaves)
    if bucket is not None:
        bucket[empresa_id] = resultado
    return resultado
