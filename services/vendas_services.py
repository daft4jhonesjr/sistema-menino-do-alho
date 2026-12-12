"""Serviços de domínio de Vendas/Pedidos compartilhados entre blueprints.

Estas funções são **inerentemente cross-blueprint** — usadas por
``vendas``, ``documentos`` (vincular boleto/NF) e processamento global
(``_auto_vincular_documentos_pendentes_por_nf`` no scheduler).

* ``_vendas_do_pedido(venda)`` — agrupa as vendas do mesmo pedido
  identificado por (cliente, NF, data, empresa faturadora) ou
  (cliente, data, empresa faturadora) para consumidor final. Usado
  para aplicar uma operação em massa nos itens do mesmo pedido
  (excluir, estornar, reabrir) sem cruzar PATY e DESTAK.
* ``_apagar_lancamentos_caixa_por_vendas(vendas)`` — varre o livro
  caixa e remove os lançamentos de ENTRADA cuja descrição contém o
  marcador ``Venda #<id>`` para qualquer ``venda`` da lista. Mantém
  multi-tenant filtrando por ``empresa_id``.
* ``_produto_com_lock(produto_id)`` — carrega um Produto com
  ``SELECT ... FOR UPDATE`` para serializar atualizações de estoque
  concorrentes (importante em finalização de carrinho e edição de
  vendas).
* ``_resincronizar_pagamento_venda(venda)`` — recalcula
  ``valor_pago`` (somando todos os ``LancamentoCaixa`` ENTRADA
  remanescentes da venda) e reclassifica ``situacao`` para PENDENTE/
  PARCIAL/PAGO. **Use sempre** após criar/editar/deletar lançamentos
  de caixa que afetam vendas — substitui a lógica frágil de
  delta-a-delta. Não faz commit; o chamador agrupa a transação.
* ``_resincronizar_pagamento_venda_seguro(venda)`` — variante MÃO
  ÚNICA do anterior: só promove (PENDENTE → PARCIAL → PAGO), nunca
  rebaixa. Use em rotas administrativas de recuperação de saldos
  sobre histórico legado (vendas marcadas como PAGO via badge/CSV
  que não geraram lançamento no caixa).
* ``_garantir_valor_pago_se_pago(venda)`` — se ``situacao == 'PAGO'``
  e ``valor_pago`` está abaixo da face, sobe ``valor_pago`` para
  ``calcular_total()``. Use após rotas que consolidam quitação.
* ``_promover_venda_se_quitada(venda)`` — se ``valor_pago`` cobre a
  face, promove ``situacao`` para ``PAGO``.
* ``_propagar_quitacao_para_irmas(venda)`` — se o pedido (NF) está
  quitado de fato (todas ``PAGO`` ou soma ``valor_pago`` cobre a
  face), marca todas as linhas financeiras do grupo como ``PAGO``
  com ``valor_pago = face``. Uma irmã ``PAGO`` isolada NÃO propaga.
"""

from app import (
    _vendas_do_pedido,
    _apagar_lancamentos_caixa_por_vendas,
    _produto_com_lock,
    _resincronizar_pagamento_venda,
    _resincronizar_pagamento_venda_seguro,
    _garantir_valor_pago_se_pago,
    _promover_venda_se_quitada,
    _propagar_quitacao_para_irmas,
)

__all__ = [
    '_vendas_do_pedido',
    '_apagar_lancamentos_caixa_por_vendas',
    '_produto_com_lock',
    '_resincronizar_pagamento_venda',
    '_resincronizar_pagamento_venda_seguro',
    '_garantir_valor_pago_se_pago',
    '_promover_venda_se_quitada',
    '_propagar_quitacao_para_irmas',
]
