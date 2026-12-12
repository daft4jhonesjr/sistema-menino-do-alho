"""Reparo one-off: boleto Armazém Lacerda com NF='2027' (ano do vencimento).

O fallback antigo lia os 4 primeiros dígitos do nome
``2027-01-07_ARMAZEM_LACERDA_LTDA_NF28416.pdf`` e o PDF Bradesco rasterizado
não devolvia texto ao pdfplumber, apagando valor/NF enviados pelo bot.

Dados reais:
  NF 28416 | R$ 65.850,00 | vencimento 2027-01-07 | ARMAZEM LACERDA LTDA

Uso:

    # Dry-run (default)
    python scripts_dev/corrigir_boleto_armazem_lacerda_nf28416.py

    # Aplica UPDATE + commit
    python scripts_dev/corrigir_boleto_armazem_lacerda_nf28416.py --apply
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

from app import app, db, _corrigir_boleto_armazem_lacerda_nf28416  # noqa: E402
from models import Documento  # noqa: E402


def main():
    parser = argparse.ArgumentParser(
        description='Corrige boleto Armazém Lacerda (NF 2027 -> 28416 / R$ 65.850,00).',
    )
    parser.add_argument('--apply', action='store_true', help='Persiste as alterações.')
    args = parser.parse_args()

    with app.app_context():
        marcador = 'ARMAZEM_LACERDA_LTDA_NF28416'
        docs = Documento.query.filter(
            db.or_(
                Documento.caminho_arquivo.ilike(f'%{marcador}%'),
                Documento.url_arquivo.ilike(f'%{marcador}%'),
            )
        ).all()
        if not docs:
            print('Nenhum documento com ARMAZEM_LACERDA_LTDA_NF28416 encontrado.')
            return 0

        print(f'Encontrados {len(docs)} documento(s):')
        for doc in docs:
            print(
                f'  id={doc.id} caminho={doc.caminho_arquivo!r} '
                f'numero_nf={doc.numero_nf!r} valor={doc.valor!r} '
                f'venc={doc.data_vencimento!r}'
            )

        if not args.apply:
            print('Dry-run: nenhuma alteração gravada. Use --apply para persistir.')
            return 0

        n = _corrigir_boleto_armazem_lacerda_nf28416()
        print(f'Commit OK: {n} registro(s) atualizado(s).')
        for doc in docs:
            db.session.refresh(doc)
            print(
                f'  id={doc.id} numero_nf={doc.numero_nf!r} valor={doc.valor!r} '
                f'venc={doc.data_vencimento!r}'
            )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
