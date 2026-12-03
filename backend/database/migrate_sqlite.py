#!/usr/bin/env python3
"""
Migração transacional dos bancos SQLite do Quizcord para PostgreSQL.

Fontes padrão:
    data/quizcord_users.db
    data/quizcord_circles.db
    data/quizcord_messages.db

Destino configurado por DB_HOST, DB_PORT, DB_NAME, DB_USER e DB_PASSWORD.

O modo padrão exige tabelas de destino vazias. Caso existam dados,
--force deve ser informado explicitamente para confirmar sua substituição.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Dict, Mapping, Optional, Sequence, Tuple

try:
    import psycopg2 as postgres_driver
except ImportError:  # Compatibilidade com psycopg 3.
    try:
        import psycopg as postgres_driver  # type: ignore
    except ImportError:
        postgres_driver = None  # type: ignore


PROJECT_ROOT = Path(__file__).resolve().parents[2]

DB_ENV_KEYS = {"DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"}

# O SQLite original não possui chaves estrangeiras declaradas. Após a
# inspeção dos três arquivos, os relacionamentos lógicos foram mapeados.
TABLE_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "users": (
        "id",
        "username",
        "display_name",
        "password_hash",
        "avatar_color",
        "status",
        "last_seen",
        "created_at",
        "avatar_image",
        "bio",
    ),
    "direct_chats": (
        "id",
        "user1_id",
        "user2_id",
        "created_at",
    ),
    "blocks": (
        "id",
        "user_id",
        "blocked_id",
        "created_at",
    ),
    "friend_notes": (
        "id",
        "user_id",
        "friend_id",
        "note",
    ),
    "friend_nicknames": (
        "id",
        "user_id",
        "friend_id",
        "nickname",
    ),
    "friendships": (
        "id",
        "user_id",
        "friend_id",
        "status",
        "created_at",
    ),
    "circles": (
        "id",
        "name",
        "owner_id",
        "color",
        "icon_url",
        "invite_code",
        "created_at",
    ),
    "circle_members": (
        "id",
        "circle_id",
        "user_id",
        "role",
        "joined_at",
    ),
    "topics": (
        "id",
        "circle_id",
        "name",
        "type",
        "position",
        "created_at",
    ),
    "messages": (
        "id",
        "room_id",
        "user_id",
        "user_name",
        "user_color",
        "content",
        "msg_type",
        "file_url",
        "reply_to_id",
        "reply_to_user",
        "reply_to_content",
        "edited_at",
        "timestamp",
    ),
    "reports": (
        "id",
        "reporter_id",
        "target_id",
        "target_type",
        "room_id",
        "message_id",
        "reason",
        "details",
        "status",
        "created_at",
        "resolved_at",
        "resolved_by",
    ),
    "reactions": (
        "id",
        "message_id",
        "user_id",
        "emoji",
        "timestamp",
    ),
    "unread": (
        "id",
        "user_id",
        "room_id",
        "count",
        "last_message_id",
    ),
}

IMPORT_ORDER: Tuple[str, ...] = tuple(TABLE_COLUMNS.keys())

SOURCE_BY_TABLE = {
    "users": "users",
    "direct_chats": "users",
    "blocks": "users",
    "friend_notes": "users",
    "friend_nicknames": "users",
    "friendships": "users",
    "reports": "users",
    "circles": "circles",
    "circle_members": "circles",
    "topics": "circles",
    "messages": "messages",
    "reactions": "messages",
    "unread": "messages",
}

IDENTITY_TABLES = {"messages", "reactions", "unread"}

DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL,
        display_name TEXT,
        password_hash TEXT NOT NULL,
        avatar_color TEXT DEFAULT '#ff7b72',
        status TEXT DEFAULT 'offline',
        last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        avatar_image TEXT DEFAULT '/static/cosmic_aero/alpacas/alpaca_gray.png',
        bio TEXT DEFAULT '',
        CONSTRAINT users_username_key UNIQUE (username)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS direct_chats (
        id TEXT PRIMARY KEY,
        user1_id TEXT NOT NULL,
        user2_id TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT direct_chats_unique UNIQUE (user1_id, user2_id),
        CONSTRAINT direct_chats_user1_fkey FOREIGN KEY (user1_id)
            REFERENCES users (id),
        CONSTRAINT direct_chats_user2_fkey FOREIGN KEY (user2_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS blocks (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        blocked_id TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT blocks_unique UNIQUE (user_id, blocked_id),
        CONSTRAINT blocks_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT blocks_blocked_fkey FOREIGN KEY (blocked_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS friend_notes (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        note TEXT DEFAULT '',
        CONSTRAINT friend_notes_unique UNIQUE (user_id, friend_id),
        CONSTRAINT friend_notes_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT friend_notes_friend_fkey FOREIGN KEY (friend_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS friend_nicknames (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        nickname TEXT DEFAULT '',
        CONSTRAINT friend_nicknames_unique UNIQUE (user_id, friend_id),
        CONSTRAINT friend_nicknames_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT friend_nicknames_friend_fkey FOREIGN KEY (friend_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS friendships (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        friend_id TEXT NOT NULL,
        status TEXT DEFAULT 'pending',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT friendships_unique UNIQUE (user_id, friend_id),
        CONSTRAINT friendships_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT friendships_friend_fkey FOREIGN KEY (friend_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS circles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        owner_id TEXT NOT NULL,
        color TEXT DEFAULT '#a78bfa',
        icon_url TEXT,
        invite_code TEXT UNIQUE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT circles_owner_fkey FOREIGN KEY (owner_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS circle_members (
        id TEXT PRIMARY KEY,
        circle_id TEXT NOT NULL,
        user_id TEXT NOT NULL,
        role TEXT DEFAULT 'member',
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT circle_members_unique UNIQUE (circle_id, user_id),
        CONSTRAINT circle_members_circle_fkey FOREIGN KEY (circle_id)
            REFERENCES circles (id),
        CONSTRAINT circle_members_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS topics (
        id TEXT PRIMARY KEY,
        circle_id TEXT NOT NULL,
        name TEXT NOT NULL,
        type TEXT DEFAULT 'text',
        position INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT topics_circle_fkey FOREIGN KEY (circle_id)
            REFERENCES circles (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS messages (
        id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        room_id TEXT NOT NULL,
        user_id TEXT,
        user_name TEXT NOT NULL,
        user_color TEXT,
        content TEXT NOT NULL,
        msg_type TEXT DEFAULT 'text',
        file_url TEXT,
        reply_to_id BIGINT,
        reply_to_user TEXT,
        reply_to_content TEXT,
        edited_at TIMESTAMP,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT messages_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT messages_reply_to_fkey FOREIGN KEY (reply_to_id)
            REFERENCES messages (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY,
        reporter_id TEXT NOT NULL,
        target_id TEXT,
        target_type TEXT DEFAULT 'message',
        room_id TEXT,
        message_id BIGINT,
        reason TEXT NOT NULL,
        details TEXT DEFAULT '',
        status TEXT DEFAULT 'open',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        resolved_at TIMESTAMP,
        resolved_by TEXT,
        CONSTRAINT reports_reporter_fkey FOREIGN KEY (reporter_id)
            REFERENCES users (id),
        CONSTRAINT reports_resolver_fkey FOREIGN KEY (resolved_by)
            REFERENCES users (id),
        CONSTRAINT reports_message_fkey FOREIGN KEY (message_id)
            REFERENCES messages (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reactions (
        id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        message_id BIGINT NOT NULL,
        user_id TEXT NOT NULL,
        emoji TEXT NOT NULL,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT reactions_unique UNIQUE (message_id, user_id, emoji),
        CONSTRAINT reactions_message_fkey FOREIGN KEY (message_id)
            REFERENCES messages (id),
        CONSTRAINT reactions_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS unread (
        id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        user_id TEXT NOT NULL,
        room_id TEXT NOT NULL,
        count INTEGER DEFAULT 1,
        last_message_id BIGINT,
        CONSTRAINT unread_unique UNIQUE (user_id, room_id),
        CONSTRAINT unread_user_fkey FOREIGN KEY (user_id)
            REFERENCES users (id),
        CONSTRAINT unread_message_fkey FOREIGN KEY (last_message_id)
            REFERENCES messages (id)
    )
    """,
)


class MigrationError(RuntimeError):
    pass


def quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def load_env_file(path: Path) -> None:
    """Carrega somente variáveis de banco, sem sobrescrever o ambiente."""
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()

        if not line or line.startswith("#"):
            continue

        if line.startswith("export "):
            line = line[len("export "):].lstrip()

        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()

        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {"'", '"'}
        ):
            value = value[1:-1]

        if key in DB_ENV_KEYS and key not in os.environ:
            os.environ[key] = value


def database_settings() -> Dict[str, object]:
    missing = [
        variable
        for variable in ("DB_HOST", "DB_USER", "DB_PASSWORD")
        if os.getenv(variable) is None
    ]
    if missing:
        raise MigrationError(
            "Variáveis ausentes no ambiente/.env: " + ", ".join(missing)
        )

    try:
        port = int(os.getenv("DB_PORT", "5432"))
    except ValueError as exc:
        raise MigrationError("DB_PORT deve ser numérico.") from exc

    return {
        "host": os.environ["DB_HOST"],
        "port": port,
        "dbname": os.getenv("DB_NAME", "lumina_dev"),
        "user": os.environ["DB_USER"],
        "password": os.environ["DB_PASSWORD"],
        "connect_timeout": 10,
    }


def connect_postgres(settings: Mapping[str, object]):
    if postgres_driver is None:
        raise MigrationError(
            "Driver PostgreSQL não instalado. Instale psycopg2-binary ou psycopg."
        )

    try:
        return postgres_driver.connect(**settings)
    except Exception as exc:
        raise MigrationError(f"Falha ao conectar ao PostgreSQL: {exc}") from exc


def open_sqlite_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise MigrationError(f"Arquivo SQLite não encontrado: {path}")

    try:
        connection = sqlite3.connect(
            f"file:{path.resolve()}?mode=ro",
            uri=True,
        )
        connection.row_factory = sqlite3.Row
        return connection
    except sqlite3.Error as exc:
        raise MigrationError(f"Falha ao abrir {path}: {exc}") from exc


def read_sqlite_table(
    connection: sqlite3.Connection,
    table: str,
) -> list[Tuple[object, ...]]:
    columns = TABLE_COLUMNS[table]
    quoted_columns = ", ".join(quote_identifier(column) for column in columns)

    try:
        cursor = connection.execute(
            f"SELECT {quoted_columns} FROM {quote_identifier(table)} "
            f"ORDER BY {quote_identifier('id')}"
        )
        rows = [tuple(row) for row in cursor.fetchall()]
    except sqlite3.Error as exc:
        raise MigrationError(
            f"Falha ao ler a tabela SQLite '{table}': {exc}"
        ) from exc

    if table == "messages":
        return order_message_rows(rows)

    return rows


def order_message_rows(
    rows: Sequence[Tuple[object, ...]],
) -> list[Tuple[object, ...]]:
    """
    Ordena mensagens para que um reply_to_id sempre seja importado depois
    da mensagem referenciada.
    """
    rows_by_id = {int(row[0]): row for row in rows}
    state: Dict[int, int] = {}
    ordered: list[Tuple[object, ...]] = []

    def visit(message_id: int) -> None:
        current_state = state.get(message_id, 0)

        if current_state == 1:
            raise MigrationError(
                f"Ciclo encontrado em messages.reply_to_id na mensagem {message_id}."
            )
        if current_state == 2:
            return

        state[message_id] = 1
        row = rows_by_id[message_id]
        reply_to_id = row[8]

        if reply_to_id is not None:
            reply_id = int(reply_to_id)
            if reply_id not in rows_by_id:
                raise MigrationError(
                    f"messages.reply_to_id={reply_id} não existe nas mensagens lidas."
                )
            visit(reply_id)

        state[message_id] = 2
        ordered.append(row)

    for row in rows:
        visit(int(row[0]))

    return ordered


def sqlite_sequence_value(
    connection: sqlite3.Connection,
    table: str,
) -> Optional[int]:
    try:
        row = connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?",
            (table,),
        ).fetchone()
    except sqlite3.Error:
        return None

    return int(row[0]) if row else None


def table_exists(cursor, table: str) -> bool:
    cursor.execute("SELECT to_regclass(%s)", (table,))
    return cursor.fetchone()[0] is not None


def postgres_counts(cursor) -> Dict[str, int]:
    counts: Dict[str, int] = {}

    for table in IMPORT_ORDER:
        if table_exists(cursor, table):
            cursor.execute(
                f"SELECT COUNT(*) FROM {quote_identifier(table)}"
            )
            counts[table] = int(cursor.fetchone()[0])
        else:
            counts[table] = 0

    return counts


def clear_postgres_tables(cursor) -> None:
    for table in reversed(IMPORT_ORDER):
        cursor.execute(f"DELETE FROM {quote_identifier(table)}")


def insert_table(
    cursor,
    table: str,
    rows: Sequence[Tuple[object, ...]],
) -> None:
    if not rows:
        return

    columns = TABLE_COLUMNS[table]
    column_sql = ", ".join(quote_identifier(column) for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))

    cursor.executemany(
        f"INSERT INTO {quote_identifier(table)} ({column_sql}) "
        f"VALUES ({placeholders})",
        rows,
    )


def reset_identity(
    cursor,
    table: str,
    sqlite_value: Optional[int],
    max_imported_id: Optional[int],
) -> None:
    cursor.execute(
        "SELECT pg_get_serial_sequence(%s, 'id')",
        (table,),
    )
    sequence_name = cursor.fetchone()[0]

    if not sequence_name:
        return

    identity_value = max(
        (value for value in (sqlite_value, max_imported_id)
        if value is not None),
        default=None
    )

    if identity_value is not None:
        cursor.execute(
            "SELECT setval(%s::regclass, %s, true)",
            (sequence_name, identity_value),
        )


def compare_counts(
    sqlite_counts: Mapping[str, int],
    pg_counts: Mapping[str, int],
) -> None:
    print("\nComparação de registros:")
    print("-" * 67)
    mismatches = []

    for table in IMPORT_ORDER:
        source = sqlite_counts[table]
        target = pg_counts[table]
        difference = target - source
        status = "OK" if difference == 0 else "DIFERENÇA"

        print(
            f"{table:<18} "
            f"SQLite={source:>5} "
            f"PostgreSQL={target:>5} "
            f"Diferença={difference:>5} "
            f"{status}"
        )

        if difference != 0:
            mismatches.append((table, source, target, difference))

    print("-" * 67)

    if mismatches:
        raise MigrationError(
            "Importação com diferenças de registro; rollback executado."
        )


def migrate(args: argparse.Namespace) -> None:
    load_env_file(args.env_file)

    source_paths = {
        "users": args.users_db.resolve(),
        "circles": args.circles_db.resolve(),
        "messages": args.messages_db.resolve(),
    }

    for path in source_paths.values():
        if not path.is_file():
            raise MigrationError(f"Arquivo SQLite não encontrado: {path}")

    sqlite_connections: Dict[str, sqlite3.Connection] = {}
    pg_connection = connect_postgres(database_settings())

    try:
        sqlite_connections = {
            alias: open_sqlite_readonly(path)
            for alias, path in source_paths.items()
        }

        source_data: Dict[str, list[Tuple[object, ...]]] = {}
        source_counts: Dict[str, int] = {}
        max_ids: Dict[str, Optional[int]] = {}
        sqlite_sequences: Dict[str, Optional[int]] = {}

        for table in IMPORT_ORDER:
            source_alias = SOURCE_BY_TABLE[table]
            connection = sqlite_connections[source_alias]
            rows = read_sqlite_table(connection, table)

            source_data[table] = rows
            source_counts[table] = len(rows)

            # Somente estas tabelas têm IDs numéricos AUTOINCREMENT.
            if table in IDENTITY_TABLES:
                max_ids[table] = max(
                    (int(row[0]) for row in rows if row[0] is not None),
                    default=None,
                )
                sqlite_sequences[table] = sqlite_sequence_value(
                    connection,
                    table,
                )

        cursor = pg_connection.cursor()

        try:
            pg_connection.autocommit = False

            target_counts = postgres_counts(cursor)
            occupied = {
                table: count
                for table, count in target_counts.items()
                if count > 0
            }

            if occupied and not args.force:
                details = ", ".join(
                    f"{table}={count}"
                    for table, count in occupied.items()
                )
                raise MigrationError(
                    "O PostgreSQL já contém dados nas tabelas gerenciadas "
                    f"({details}). Nada foi alterado. Para confirmar a "
                    "substituição, execute novamente com --force."
                )

            if occupied:
                print(
                    "ATENÇÃO: --force confirmou a substituição dos dados "
                    "existentes nas tabelas gerenciadas.",
                    file=sys.stderr,
                )

            for statement in DDL_STATEMENTS:
                cursor.execute(statement)

            if occupied:
                clear_postgres_tables(cursor)

            for table in IMPORT_ORDER:
                insert_table(cursor, table, source_data[table])

            for table in sorted(IDENTITY_TABLES):
                reset_identity(
                    cursor,
                    table,
                    sqlite_sequences.get(table),
                    max_ids.get(table),
                )

            final_pg_counts = postgres_counts(cursor)
            compare_counts(source_counts, final_pg_counts)

            pg_connection.commit()
            print("\nMigração concluída e commit realizado.")

        except BaseException:
            pg_connection.rollback()
            raise
        finally:
            cursor.close()

    except MigrationError:
        raise
    except Exception as exc:
        raise MigrationError(f"Falha na migração: {exc}") from exc
    finally:
        for connection in sqlite_connections.values():
            connection.close()
        pg_connection.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Migra os três bancos SQLite para PostgreSQL."
    )

    parser.add_argument(
        "--users-db",
        type=Path,
        default=PROJECT_ROOT / "data" / "quizcord_users.db",
        help="Caminho de quizcord_users.db",
    )
    parser.add_argument(
        "--circles-db",
        type=Path,
        default=PROJECT_ROOT / "data" / "quizcord_circles.db",
        help="Caminho de quizcord_circles.db",
    )
    parser.add_argument(
        "--messages-db",
        type=Path,
        default=PROJECT_ROOT / "data" / "quizcord_messages.db",
        help="Caminho de quizcord_messages.db",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=PROJECT_ROOT / ".env",
        help="Arquivo contendo DB_HOST, DB_PORT, DB_NAME, DB_USER e DB_PASSWORD",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Confirma explicitamente a substituição de dados existentes "
            "nas tabelas gerenciadas"
        ),
    )

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        migrate(args)
    except MigrationError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
