"""Compartilha a referência de NF e boleto entre pedidos de transferência.

Matriz e filial (até 3 pedidos) com a mesma NF normalizada, a mesma
empresa faturadora e a mesma raiz de CNPJ do cliente reutilizam a string
já gravada em ``caminho_nf`` / ``caminho_boleto``. Nenhum arquivo é
copiado no Cloudinary nem no disco.

O limite é de pedidos distintos (cliente + data), não de linhas de item:
um pedido com vários produtos continua sendo um só. Acima de 3 pedidos
a NF repetida é ambiguidade e nada é propagado.

Desvínculo manual (botão X) marca ``heranca_nf_bloqueada`` ou
``heranca_boleto_bloqueada`` naquele pedido. A listagem não preenche de
novo esse campo. Um vínculo explícito (upload, fila, clone, bot) limpa
a flag ao gravar o caminho.
"""
from __future__ import annotations

import logging

from services.faturadora import (
    chave_pedido_transferencia,
    grupo_dentro_limite_transferencia,
    nf_normalizada,
    normalizar_empresa_faturadora,
    obter_raiz_cnpj_cliente,
)

logger = logging.getLogger(__name__)


def _texto(valor) -> str:
    return str(valor or '').strip()


def _caminho_preenchido(valor) -> bool:
    return bool(_texto(valor))


def chave_documentos_transferencia(venda):
    """``(empresa_id, nf_normalizada, faturadora, raiz_cnpj)`` ou None.

    NF vazia ou sem ``empresa_id`` não entra em grupo nenhum: o
    isolamento por tenant não pode cair num balde ``None``.
    """
    if venda is None:
        return None
    eid = getattr(venda, 'empresa_id', None)
    if eid is None:
        return None
    nk = nf_normalizada(getattr(venda, 'nf', None))
    if not nk:
        return None
    fat = normalizar_empresa_faturadora(getattr(venda, 'empresa_faturadora', None))
    raiz = obter_raiz_cnpj_cliente(venda)
    return (eid, nk, fat, raiz)


def _deduplicar_vendas(vendas):
    unicas = []
    vistos = set()
    for venda in vendas or []:
        if venda is None:
            continue
        vid = getattr(venda, 'id', None)
        marca = ('id', vid) if vid is not None else ('obj', id(venda))
        if marca in vistos:
            continue
        vistos.add(marca)
        unicas.append(venda)
    return unicas


def _heranca_bloqueada(venda, campo) -> bool:
    attr = (
        'heranca_boleto_bloqueada' if campo == 'boleto' else 'heranca_nf_bloqueada'
    )
    return bool(getattr(venda, attr, False))


def _fonte_com_caminho(vendas, campo):
    """Venda de menor id que já tem o caminho. Prefere quem também tem vencimento."""
    attr = 'caminho_boleto' if campo == 'boleto' else 'caminho_nf'
    candidatas = [v for v in vendas if _caminho_preenchido(getattr(v, attr, None))]
    if not candidatas:
        return None

    def _ordem(venda):
        tem_data = 0 if getattr(venda, 'data_vencimento', None) else 1
        vid = getattr(venda, 'id', None)
        return (tem_data, vid if isinstance(vid, int) else 10**12)

    return min(candidatas, key=_ordem)


def _copiar_vencimento_se_vazio(alvo, fonte) -> bool:
    """Copia ``data_vencimento`` e ``prazo_dias`` só quando o alvo está vazio."""
    if fonte is None:
        return False
    alterou = False
    if not getattr(alvo, 'data_vencimento', None) and getattr(fonte, 'data_vencimento', None):
        aplicar = getattr(alvo, 'aplicar_vencimento_e_prazo', None)
        if callable(aplicar):
            aplicar(fonte.data_vencimento)
        else:
            alvo.data_vencimento = fonte.data_vencimento
        alterou = True
    if getattr(alvo, 'prazo_dias', None) is None and getattr(fonte, 'prazo_dias', None) is not None:
        alvo.prazo_dias = fonte.prazo_dias
        alterou = True
    return alterou


def _sincronizar_documentos_grupo_transferencia(vendas_grupo) -> bool:
    """Preenche caminhos vazios com a mesma string já salva no grupo.

    Exige o mesmo ``empresa_id``, a mesma NF normalizada, a mesma
    faturadora e a mesma raiz de CNPJ, com 2 ou 3 pedidos distintos
    (``1 < pedidos <= 3``). Não cria arquivo e não sobrescreve caminho
    preenchido. Respeita desvínculo manual.

    Retorna True se algum campo foi atualizado.
    """
    vendas = _deduplicar_vendas(vendas_grupo)
    if not vendas:
        return False
    chaves = {chave_documentos_transferencia(v) for v in vendas}
    if len(chaves) != 1 or None in chaves:
        return False
    if not grupo_dentro_limite_transferencia(vendas):
        return False

    fonte_nf = _fonte_com_caminho(vendas, 'nf')
    fonte_boleto = _fonte_com_caminho(vendas, 'boleto')
    caminho_nf = getattr(fonte_nf, 'caminho_nf', None) if fonte_nf is not None else None
    caminho_boleto = (
        getattr(fonte_boleto, 'caminho_boleto', None) if fonte_boleto is not None else None
    )
    alterou = False

    for venda in vendas:
        if _caminho_preenchido(caminho_nf) and not _caminho_preenchido(getattr(venda, 'caminho_nf', None)):
            if not _heranca_bloqueada(venda, 'nf'):
                venda.caminho_nf = caminho_nf
                alterou = True
        if _caminho_preenchido(caminho_boleto) and not _caminho_preenchido(
            getattr(venda, 'caminho_boleto', None)
        ):
            if _heranca_bloqueada(venda, 'boleto'):
                continue
            venda.caminho_boleto = caminho_boleto
            alterou = True
            if _copiar_vencimento_se_vazio(venda, fonte_boleto):
                alterou = True
    return alterou


def sincronizar_lista_por_grupos(vendas) -> bool:
    """Agrupa vendas já carregadas e sincroniza cada transferência válida."""
    grupos = {}
    for venda in _deduplicar_vendas(vendas):
        chave = chave_documentos_transferencia(venda)
        if chave is None:
            continue
        grupos.setdefault(chave, []).append(venda)
    alterou = False
    for grupo in grupos.values():
        if _sincronizar_documentos_grupo_transferencia(grupo):
            alterou = True
    return alterou


def nfs_brutas_dos_grupos_na_pagina(linhas, pedidos) -> list:
    """NFs brutas dos grupos de transferência que aparecem na página.

    ``linhas`` é o mesmo formato de ``montar_chaves_transferencia``:
    ``(nf, faturadora, cliente_id, data[, cnpj[, venda_id]])``, já
    restrito ao tenant. A chave usa NF normalizada (sem zeros à
    esquerda). Só entram grupos com 2 ou 3 pedidos, e só se algum
    pedido da página pertence ao grupo — a consulta seguinte traz as
    irmãs que ficaram fora do filtro de ano ou da página.
    """
    from types import SimpleNamespace

    grupos = {}
    for linha in linhas or []:
        nf, fat, cliente_id, data_venda = linha[0], linha[1], linha[2], linha[3]
        cnpj = linha[4] if len(linha) > 4 else None
        venda_id = linha[5] if len(linha) > 5 else None
        nk = nf_normalizada(nf)
        if not nk:
            continue
        leve = SimpleNamespace(
            id=venda_id,
            nf=nf,
            empresa_faturadora=fat,
            cliente_id=cliente_id,
            data_venda=data_venda,
            empresa_id=0,
            cliente=SimpleNamespace(id=cliente_id, cnpj=cnpj),
        )
        chave = (
            nk,
            normalizar_empresa_faturadora(fat),
            obter_raiz_cnpj_cliente(leve),
        )
        bucket = grupos.setdefault(chave, {'pedidos': set(), 'nfs': set()})
        bucket['pedidos'].add(chave_pedido_transferencia(leve))
        bruto = str(nf or '').strip()
        if bruto:
            bucket['nfs'].add(bruto)

    chaves_ok = {
        chave
        for chave, bucket in grupos.items()
        if 1 < len(bucket['pedidos']) <= 3
    }
    nfs = set()
    for pedido in pedidos or []:
        if isinstance(pedido, dict):
            nk = nf_normalizada(pedido.get('nf'))
            fat = normalizar_empresa_faturadora(pedido.get('empresa_faturadora'))
            raiz = obter_raiz_cnpj_cliente(pedido)
        else:
            nk = nf_normalizada(getattr(pedido, 'nf', None))
            fat = normalizar_empresa_faturadora(getattr(pedido, 'empresa_faturadora', None))
            raiz = obter_raiz_cnpj_cliente(pedido)
        chave = (nk, fat, raiz)
        if chave in chaves_ok:
            nfs.update(grupos[chave]['nfs'])
    return sorted(nfs)


def buscar_vendas_grupo_transferencia(venda):
    """Linhas do mesmo tenant, NF, faturadora e raiz. Vazio se não for transferência."""
    from sqlalchemy.orm import joinedload

    from models import Venda

    chave = chave_documentos_transferencia(venda)
    if chave is None:
        return []
    eid, nk, fat, raiz = chave
    candidatas = (
        Venda.query.options(joinedload(Venda.cliente))
        .filter(
            Venda.empresa_id == eid,
            Venda.nf.isnot(None),
            Venda.nf != '',
            Venda.nf != '-',
        )
        .all()
    )
    grupo = []
    for outra in candidatas:
        if chave_documentos_transferencia(outra) != chave:
            continue
        if nf_normalizada(outra.nf) != nk:
            continue
        if normalizar_empresa_faturadora(outra.empresa_faturadora) != fat:
            continue
        if obter_raiz_cnpj_cliente(outra) != raiz:
            continue
        grupo.append(outra)
    if not grupo_dentro_limite_transferencia(grupo):
        return []
    return grupo


def herdar_documentos_transferencia(vendas) -> bool:
    """Busca irmãs de cada venda e sincroniza. Não faz commit.

    Vendas sem NF, ou cujo grupo não tem 2 ou 3 pedidos, são ignoradas.
    """
    alterou = False
    vistos = set()
    for venda in vendas or []:
        chave = chave_documentos_transferencia(venda)
        if chave is None or chave in vistos:
            continue
        vistos.add(chave)
        grupo = buscar_vendas_grupo_transferencia(venda)
        if _sincronizar_documentos_grupo_transferencia(grupo):
            logger.info(
                '[transferencia] Referência de NF/boleto compartilhada no grupo %s (%s pedidos).',
                chave[1:],
                len({chave_pedido_transferencia(v) for v in grupo}),
            )
            alterou = True
    return alterou


def marcar_heranca_bloqueada(vendas, tipo_documento) -> None:
    """Impede a listagem de recolocar o arquivo desvinculado de propósito."""
    tipo = str(tipo_documento or '').strip().lower().replace('-', '_')
    if tipo in ('boleto', 'boletos'):
        attr = 'heranca_boleto_bloqueada'
    elif tipo in ('nf', 'nota', 'nota_fiscal', 'nfe', 'danfe'):
        attr = 'heranca_nf_bloqueada'
    else:
        return
    for venda in vendas or []:
        if venda is None:
            continue
        try:
            setattr(venda, attr, True)
        except Exception:
            logger.warning(
                '[transferencia] Não foi possível marcar desvínculo manual em venda %s.',
                getattr(venda, 'id', None),
                exc_info=True,
            )


def limpar_bloqueio_heranca(venda, tipo_documento) -> None:
    """Vínculo explícito volta a permitir herança desse tipo."""
    tipo = str(tipo_documento or '').strip().upper().replace('-', '_').replace(' ', '_')
    if tipo in ('BOLETO', 'BOLETOS'):
        attr = 'heranca_boleto_bloqueada'
    elif tipo in ('NOTA_FISCAL', 'NOTA', 'NFE', 'NF', 'DANFE'):
        attr = 'heranca_nf_bloqueada'
    else:
        return
    try:
        setattr(venda, attr, False)
    except Exception:
        logger.warning(
            '[transferencia] Não foi possível limpar bloqueio de herança na venda %s.',
            getattr(venda, 'id', None),
            exc_info=True,
        )


def realocar_documentos_compartilhados(documentos, empresa_id) -> int:
    """Aponta ``Documento.venda_id`` para outra venda que ainda usa o arquivo.

    Chamado depois de limpar o caminho do pedido desvinculado. Se ninguém
    mais aponta para o caminho, ``venda_id`` fica nulo e o PDF permanece
    na fila. O arquivo no Cloudinary/disco não é apagado aqui.
    """
    from sqlalchemy import or_

    from models import Venda

    documentos = list(documentos or [])
    if empresa_id is None:
        for doc in documentos:
            doc.venda_id = None
        return 0

    cache = {}

    def _dona(caminho):
        caminho = _texto(caminho)
        if not caminho:
            return None
        if caminho not in cache:
            cache[caminho] = (
                Venda.query.filter(
                    Venda.empresa_id == empresa_id,
                    or_(
                        Venda.caminho_nf == caminho,
                        Venda.caminho_boleto == caminho,
                    ),
                ).first()
            )
        return cache[caminho]

    realocados = 0
    for doc in documentos:
        dona = None
        for bruto in (
            getattr(doc, 'url_arquivo', None),
            getattr(doc, 'caminho_arquivo', None),
        ):
            dona = _dona(bruto)
            if dona is not None:
                break
        if dona is not None:
            doc.venda_id = dona.id
            if not getattr(doc, 'empresa_id', None):
                doc.empresa_id = empresa_id
            realocados += 1
        else:
            doc.venda_id = None
    return realocados
