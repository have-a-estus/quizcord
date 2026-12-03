"""
Conexão com o PostgreSQL migrado (migrate_sqlite.py).

Oferece helpers de conveniência para os módulos das próximas etapas
(auth, usuários, amizades, círculos, mensagens...).

Modelo de uso: uma conexão curta por operação (open -> execute -> commit/close),
o mesmo padrão de ciclo de vida do `get_db` do monólito. Isso mantém o código
das rotas quase idêntico ao original, só trocando `?` por `%s` e fechando
a conexão no final.

Partes do backend ainda não migradas continuam usando o SQLite legado;
não misture os dois dentro da mesma operação.
"""

import psycopg2
import psycopg2.extras

from backend.config import DB_CONFIG


def get_pg():
    """Abre uma conexão com o PostgreSQL."""
    return psycopg2.connect(**DB_CONFIG)


def dict_cursor(conn):
    """Cursor que retorna linhas como dicionários (equivale a
    sqlite3.Row / row_factory do monólito)."""
    return conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)


def fetchone(sql, params=None):
    """Executa um SELECT e devolve a primeira linha como dicionário (ou None)."""
    conn = get_pg()
    try:
        with dict_cursor(conn) as c:
            c.execute(sql, params or ())
            row = c.fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def fetchall(sql, params=None):
    """Executa um SELECT e devolve todas as linhas como lista de dicionários."""
    conn = get_pg()
    try:
        with dict_cursor(conn) as c:
            c.execute(sql, params or ())
            rows = c.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def execute(sql, params=None, commit=True):
    """Executa INSERT/UPDATE/DELETE.

    Retorna rowcount (útil para checar `if rowcount == 0` como o monólito
    faz com `c.rowcount` do sqlite3).
    """
    conn = get_pg()
    try:
        with conn.cursor() as c:
            c.execute(sql, params or ())
            rowcount = c.rowcount
        if commit:
            conn.commit()
        return rowcount
    finally:
        conn.close()


def executemany(sql, seq_of_params, commit=True):
    """Executa o mesmo comando para várias linhas (ex.: unread por usuário
    do room, como no broadcast de mensagens). Retorna rowcount total."""
    conn = get_pg()
    try:
        with conn.cursor() as c:
            c.executemany(sql, seq_of_params)
            rowcount = c.rowcount
        if commit:
            conn.commit()
        return rowcount
    finally:
        conn.close()