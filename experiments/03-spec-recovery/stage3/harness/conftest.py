"""段階 3 のテスト用の土台 — 実際の PostgreSQL + pgvector に player · drag · review スキーマを作り直し、架空のサンプルデータを入れる。

DR_TEST_DB_URL が指すデータベースのスキーマを**テストのたびに削除して作り直す**。捨ててよいデータベースだけを指定すること。
上流(決済ゲートウェイ · LLM · 埋め込み)は fakes.py の代役で、落としたり戻したりできる。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import domain_rag
from domain_rag import db
from domain_rag.answer import Answerer
from domain_rag.config import Settings, Source
from domain_rag.ingest import Ingestor
from domain_rag.player_app import create_app as player_app
from domain_rag.query_app import create_app as query_app
from domain_rag.review import Reviewer
from domain_rag.review_app import create_app as review_app
from domain_rag.router import Router
from domain_rag.search import Retriever
from domain_rag.upstream import CircuitBreaker, PlayerData, RagSearch

from fakes import DIM, Clock, FakeGateway, FakeModelServing, FakeOllama

URL = os.environ["DR_TEST_DB_URL"]
SQL = Path(domain_rag.__file__).parent / "sql"
SERVICE_PASSWORD = "player_service"

# よく使うヘッダー。ゲートウェイが認証のあとに付ける値を模倣する。
PLAYER4 = {"User-Role": "PLAYER", "User-Id": "4"}      # sample_player_04(active · 所有権なし)
STAFF = {"User-Role": "ROLE_CS", "User-Id": "9003"}    # CS 担当者(社員番号 9003)
ADMIN = {"User-Role": "ADMIN", "User-Id": "9001"}


class Env:
    pass


@pytest.fixture()
def env(tmp_path):
    """player · drag スキーマを作り直し、サンプルデータを入れる。env.player は player サービスの TestClient(実際の SQL を実行する)。"""
    pool = db.pool(URL)
    with pool.connection() as c:
        for schema in ("drag", "player", "review"):
            c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        c.commit()
    db.migrate(pool, "drag", "rag", embedding_dim=DIM)
    db.migrate(pool, "player", "player")
    db.run_file(pool, "player", "sample_data.sql")
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "README.md").write_text("# サンプル\n\n設計ドキュメントの代わりの 1 件。\n", encoding="utf-8")
    e = Env()
    e.pool = pool
    e.s = Settings(db_url=URL, embed_dim=DIM, vector_candidates=10, keyword_candidates=10, rerank_candidates=10)
    e.sources = [Source("domain-analysis", root=str(docs)),
                 Source("gns-titles", query="SELECT doc_key, title, body FROM player.rag_title_docs"),
                 Source("gns-store", query="SELECT doc_key, title, body FROM player.rag_store_docs"),
                 Source("gns-reports", query="SELECT doc_key, title, body FROM player.rag_report_docs", allowed_roles=("CS",))]
    e.ms, e.llm, e.clock, e.gateway = FakeModelServing(), FakeOllama(), Clock(), FakeGateway()
    e.ms_breaker, e.llm_breaker = CircuitBreaker("ms", clock=e.clock), CircuitBreaker("llm", clock=e.clock)
    e.player_breaker = CircuitBreaker("player", clock=e.clock)
    e.ingestor = Ingestor(e.s, pool, e.ms, e.sources)
    e.retriever = Retriever(e.s, pool, e.ms, e.ms_breaker)
    e.player = TestClient(player_app(e.s, pool=pool, gateway=e.gateway))
    e.answerer = Answerer(e.s, e.retriever, e.llm, e.llm_breaker, router=Router(e.llm, e.llm_breaker),
                          player=PlayerData(http=e.player), player_breaker=e.player_breaker)
    yield e
    pool.close()


@pytest.fixture()
def review(env):
    """env + review スキーマ + インデックス作成済み。env.review は審査アシストの TestClient、env.reviewer は Reviewer。"""
    db.migrate(env.pool, "review", "review")
    env.ingestor.run()
    env.search = TestClient(query_app(env.s, retriever=env.retriever, answerer=env.answerer), raise_server_exceptions=False)
    env.search_breaker = CircuitBreaker("rag-query", clock=env.clock)
    env.reviewer = Reviewer(env.s, env.pool, PlayerData(http=env.player), RagSearch(http=env.search), env.llm,
                            search_breaker=env.search_breaker, llm_breaker=env.llm_breaker)
    env.review = TestClient(review_app(env.s, reviewer=env.reviewer))
    return env


@pytest.fixture()
def service_conn(env):
    """player サービスの DB アカウント(player_service)としての接続 — 権限の規則を確かめるため。自動コミットではない。"""
    # ロールはクラスター全体で 1 つ。別のデータベースで同じスクリプトが同時に走ると「tuple concurrently updated」で落ちることがあるので、やり直す。
    for attempt in range(6):
        p = subprocess.run(["psql", URL, "-q", "-v", f"service_password={SERVICE_PASSWORD}", "-f", str(SQL / "player_service_role.sql")],
                           capture_output=True, text=True)
        if p.returncode == 0:
            break
        __import__("time").sleep(0.3 * (attempt + 1))
    else:
        raise RuntimeError(p.stderr)
    info = psycopg.conninfo.conninfo_to_dict(URL)
    conn = psycopg.connect(host=info.get("host"), port=info.get("port"), dbname=info.get("dbname"),
                           user="player_service", password=SERVICE_PASSWORD)
    yield conn
    conn.rollback()
    conn.close()


def rows(env, sql, *args):
    """所有者のアカウントで SQL を実行して行を返す(状態の確認用)。"""
    with env.pool.connection() as c:
        r = c.execute(sql, args).fetchall()
        c.rollback()
    return r


def execute(env, sql, *args):
    """所有者のアカウントで SQL を実行してコミットする(前提の状態を作る用)。制約に違反すれば例外になる。"""
    with env.pool.connection() as c:
        try:
            c.execute(sql, args)
            c.commit()
        finally:
            c.rollback()
