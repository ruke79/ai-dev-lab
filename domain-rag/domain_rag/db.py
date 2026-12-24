"""コネクションプールとマイグレーション — sql/<schema フォルダ>/NNN_*.sql を名前順に1回ずつ。"""
from __future__ import annotations

import logging
from pathlib import Path

from psycopg_pool import ConnectionPool

log = logging.getLogger(__name__)
SQL = Path(__file__).parent / "sql"


def pool(db_url: str, *, read_only: bool = False, size: int = 5) -> ConnectionPool:
    def configure(conn):
        # クエリサービスはアカウント権限とは別にセッションも読み取り専用にする — どちらかが欠けても書き込めない。
        conn.read_only = read_only
        conn.autocommit = False

    # timeout: DB が落ちたときにリクエストがプールで長く待たないように。check: 切れた接続を渡さないように(DB が戻れば新しく接続する)。
    return ConnectionPool(db_url, min_size=0, max_size=size, timeout=5, configure=configure,
                          check=ConnectionPool.check_connection, kwargs={"connect_timeout": 3}, open=True)


def migrate(p: ConnectionPool, schema: str, folder: str, **placeholders) -> list[str]:
    """未適用のファイルを適用する。1ファイルが1トランザクション。適用したファイル名を返す。"""
    files = sorted(f for f in (SQL / folder).glob("[0-9]*.sql"))
    done: list[str] = []
    with p.connection() as conn:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {schema}.schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        conn.commit()
        # 2つのプロセスが同時に起動しても1回だけ適用される。
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"migrate:{schema}",))
        applied = {r[0] for r in conn.execute(f"SELECT name FROM {schema}.schema_migrations")}
        for f in files:
            if f.name in applied:
                continue
            sql = f.read_text(encoding="utf-8")
            for k, v in placeholders.items():
                sql = sql.replace("{" + k + "}", str(v))
            conn.execute(sql)
            conn.execute(f"INSERT INTO {schema}.schema_migrations (name) VALUES (%s)", (f.name,))
            done.append(f.name)
            log.info("migration %s.%s", schema, f.name)
        conn.commit()
    return done


def run_file(p: ConnectionPool, folder: str, name: str) -> None:
    with p.connection() as conn:
        conn.execute((SQL / folder / name).read_text(encoding="utf-8"))
        conn.commit()


def vector_literal(v: list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in v) + "]"
