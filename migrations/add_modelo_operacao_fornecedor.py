#!/usr/bin/env python3
"""Adiciona modelo_operacao em fornecedores (ESTOQUE ou PEDIDO).

Fornecedores já cadastrados recebem 'ESTOQUE', preservando o fluxo
de entrada e saída física. Idempotente (SQLite e PostgreSQL).

Uso:
    venv/bin/python migrations/add_modelo_operacao_fornecedor.py
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault('SKIP_DB_BOOTSTRAP', '1')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def run():
    from app import app, db
    from sqlalchemy import text, inspect

    with app.app_context():
        print('== Migration: modelo_operacao em fornecedores ==')
        insp = inspect(db.engine)
        tabelas = set(insp.get_table_names())
        if 'fornecedores' not in tabelas:
            print('[skip] tabela fornecedores ainda não existe')
            return

        cols = {c['name'] for c in insp.get_columns('fornecedores')}
        if 'modelo_operacao' not in cols:
            ddls = (
                "ALTER TABLE fornecedores ADD COLUMN modelo_operacao "
                "VARCHAR(20) NOT NULL DEFAULT 'ESTOQUE'",
                "ALTER TABLE fornecedores ADD COLUMN modelo_operacao "
                "VARCHAR(20) DEFAULT 'ESTOQUE'",
            )
            adicionou = False
            ultimo_erro = None
            for ddl in ddls:
                print(f'[run] {ddl}')
                try:
                    db.session.execute(text(ddl))
                    db.session.commit()
                    adicionou = True
                    print('[ok] coluna adicionada')
                    break
                except Exception as e:
                    db.session.rollback()
                    ultimo_erro = e
                    msg = str(e).lower()
                    if 'duplicate column' in msg or 'already exists' in msg:
                        adicionou = True
                        print('[ok] coluna modelo_operacao já existe')
                        break
            if not adicionou:
                print(f'[erro] não foi possível adicionar modelo_operacao: {ultimo_erro}')
                raise ultimo_erro
        else:
            print('[ok] coluna modelo_operacao já existe — pulando ALTER')

        resultado = db.session.execute(text(
            "UPDATE fornecedores SET modelo_operacao = 'ESTOQUE' "
            "WHERE modelo_operacao IS NULL OR TRIM(modelo_operacao) = ''"
        ))
        db.session.commit()
        print(f'[ok] registros sem modo preenchidos com ESTOQUE ({resultado.rowcount or 0})')
        print('Migração de modelo_operacao concluída.')


if __name__ == '__main__':
    run()
