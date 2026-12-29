#!/usr/bin/env python3
"""閲覧権限フィルターとベクトル検索(HNSW)の測定 — 権限のある文書が少ないとき、検索結果はどれだけ欠けるか。

domain-rag の検索(domain_rag/search.py)と同じ形のスキーマ · 同じ形の SQL(chunk JOIN document、WHERE で allowed_roles を絞る)を
合成データで再現し、方式ごとに「正確な検索(インデックスなし)の結果」と比べる。

  load    スキーマ aclbench を作り直し、合成データを入れて HNSW インデックスを張る
  run     方式 × シナリオを測り、results/ に JSON と Markdown の表を書く
  all     load → run

環境変数: BENCH_DB_URL(postgresql://postgres:postgres@127.0.0.1:5432/rag_smoke) · DOCS(25000) · CHUNKS_PER_DOC(4) · DIM(128) ·
          CLUSTERS(100) · QUERIES(200) · K(30) · SEED(7)
必要: psycopg 3、pgvector 0.8 以上(iterative scan を測るため)。データは乱数で作った合成ベクトルで、文章も実在の情報も含まない。
"""
from __future__ import annotations

import io
import json
import math
import os
import random
import statistics
import sys
import time
from pathlib import Path

import psycopg

ENV = os.environ
URL = ENV.get("BENCH_DB_URL", "postgresql://postgres:postgres@127.0.0.1:5432/rag_smoke")
DOCS = int(ENV.get("DOCS", "25000"))
CHUNKS_PER_DOC = int(ENV.get("CHUNKS_PER_DOC", "4"))
DIM = int(ENV.get("DIM", "128"))
CLUSTERS = int(ENV.get("CLUSTERS", "100"))
QUERIES = int(ENV.get("QUERIES", "200"))
K = int(ENV.get("K", "30"))          # domain-rag の vector_candidates と同じ
SEED = int(ENV.get("SEED", "7"))
SPREAD = 0.6                          # クラスター中心からのばらつき(中心は単位ベクトル)
HERE = Path(__file__).parent

# 権限の付け方。random = 話題と無関係に一定の割合の文書が見える。topic = 特定の話題(クラスター)の文書だけが見える。
RANDOM_ROLES = {"rand_50": 0.5, "rand_10": 0.1, "rand_1": 0.01, "rand_01": 0.001}
TOPIC_ROLES = {"topic_10": 10, "topic_1": 1}   # 見えるクラスターの数(全 100 クラスター中)

# search.py の SCOPE と同じ条件(sources の絞り込みは測定に関係しないので省く)。
SCOPE = "(cardinality(d.allowed_roles) = 0 OR d.allowed_roles && %(roles)s::text[])"
FILTERED = (f"SELECT c.id FROM aclbench.chunk c JOIN aclbench.document d ON d.id = c.document_id"
            f" WHERE {SCOPE} ORDER BY c.embedding <=> %(q)s::public.vector LIMIT %(n)s")
# ORDER BY を式にして HNSW を使えなくする(ほかのインデックスは使える) — 計画は PostgreSQL が選ぶ。
FILTERED_NO_HNSW = FILTERED.replace("ORDER BY c.embedding <=> %(q)s::public.vector", "ORDER BY (c.embedding <=> %(q)s::public.vector) + 0")
UNFILTERED = ("SELECT c.id, d.allowed_roles && %(roles)s::text[] FROM aclbench.chunk c JOIN aclbench.document d"
              " ON d.id = c.document_id ORDER BY c.embedding <=> %(q)s::public.vector LIMIT %(n)s")

# 方式: (名前, 説明, セッション設定, SQL, 取得件数)
STRATEGIES = [
    ("where_hnsw", "WHERE + HNSW(既定 ef_search=40)— 現在の実装", {"hnsw.ef_search": "40"}, FILTERED, K),
    ("where_hnsw_ef400", "WHERE + HNSW(ef_search=400)", {"hnsw.ef_search": "400"}, FILTERED, K),
    ("where_hnsw_iter", "WHERE + HNSW + iterative_scan=strict_order", {"hnsw.ef_search": "40", "hnsw.iterative_scan": "strict_order"}, FILTERED, K),
    ("where_hnsw_iter_all", "WHERE + HNSW + iterative_scan(max_scan_tuples=全件)",
     {"hnsw.ef_search": "40", "hnsw.iterative_scan": "strict_order", "hnsw.max_scan_tuples": "10000000"}, FILTERED, K),
    ("iter_then_exact", "iterative_scan → 件数が足りなければ正確な検索でやり直す",
     {"hnsw.ef_search": "40", "hnsw.iterative_scan": "strict_order"}, FILTERED, K),
    ("hnsw_then_exact", "HNSW → 件数が足りなければ正確な検索でやり直す — 採用した対策(search.py)",
     {"hnsw.ef_search": "40"}, FILTERED, K),
    ("post_filter_30", "フィルターなしで 30 件取得 → アプリで絞る", {"hnsw.ef_search": "40"}, UNFILTERED, K),
    ("post_filter_300", "フィルターなしで 300 件取得 → アプリで絞る", {"hnsw.ef_search": "300"}, UNFILTERED, K * 10),
    ("exact_planner", "WHERE + 正確な検索(HNSW だけ使わせない — 計画は任せる)", {}, FILTERED_NO_HNSW, K),
    ("exact", "WHERE + 正確な検索(全件を走査)", {"enable_indexscan": "off", "enable_bitmapscan": "off"}, FILTERED, K),
]
RESET = ["hnsw.ef_search", "hnsw.iterative_scan", "hnsw.max_scan_tuples", "enable_indexscan", "enable_bitmapscan"]
EXACT = {"enable_indexscan": "off", "enable_bitmapscan": "off"}


def unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def near(rng: random.Random, center: list[float]) -> list[float]:
    s = SPREAD / math.sqrt(DIM)
    return unit([c + rng.gauss(0, s) for c in center])


def lit(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.5f}" for x in v) + "]"


def centers() -> list[list[float]]:
    rng = random.Random(SEED)
    return [unit([rng.gauss(0, 1) for _ in range(DIM)]) for _ in range(CLUSTERS)]


def load() -> None:
    rng = random.Random(SEED + 1)
    cs = centers()
    t = time.monotonic()
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        conn.execute("ALTER EXTENSION vector UPDATE")
        conn.execute("DROP SCHEMA IF EXISTS aclbench CASCADE")
        conn.execute("CREATE SCHEMA aclbench")
        conn.execute("CREATE TABLE aclbench.document (id BIGINT PRIMARY KEY, cluster INT NOT NULL,"
                     " allowed_roles TEXT[] NOT NULL DEFAULT '{}')")
        conn.execute(f"CREATE TABLE aclbench.chunk (id BIGINT PRIMARY KEY, document_id BIGINT NOT NULL"
                     f" REFERENCES aclbench.document (id), embedding public.vector({DIM}) NOT NULL)")
        docs, chunks = io.StringIO(), io.StringIO()
        cid = 0
        for d in range(1, DOCS + 1):
            cl = rng.randrange(CLUSTERS)
            roles = ["staff"]  # 全員公開ではない(空配列にしない) — 測るロールを持つ人だけに見える
            roles += [r for r, p in RANDOM_ROLES.items() if rng.random() < p]
            roles += [r for r, n in TOPIC_ROLES.items() if cl < n]
            docs.write(f"{d}\t{cl}\t{{{','.join(roles)}}}\n")
            for _ in range(CHUNKS_PER_DOC):
                cid += 1
                chunks.write(f"{cid}\t{d}\t{lit(near(rng, cs[cl]))}\n")
        with conn.cursor() as cur:
            with cur.copy("COPY aclbench.document FROM STDIN") as cp:
                cp.write(docs.getvalue())
            with cur.copy("COPY aclbench.chunk FROM STDIN") as cp:
                cp.write(chunks.getvalue())
        print(f"データ {DOCS} 文書 · {cid} チャンク · {DIM} 次元 — {time.monotonic() - t:.0f}s", flush=True)
        t = time.monotonic()
        conn.execute("SET maintenance_work_mem = '1GB'")
        # domain-rag の drag.chunk と同じパラメーター。
        conn.execute("CREATE INDEX chunk_embedding_hnsw ON aclbench.chunk USING hnsw (embedding public.vector_cosine_ops)"
                     " WITH (m = 16, ef_construction = 64)")
        conn.execute("CREATE INDEX ON aclbench.chunk (document_id)")
        conn.execute("ANALYZE aclbench.document")
        conn.execute("ANALYZE aclbench.chunk")
        print(f"HNSW インデックス — {time.monotonic() - t:.0f}s", flush=True)


def scenarios() -> list[dict]:
    """(名前, ロール, 質問ベクトル)。topic では、見える話題についての質問と、見えない話題についての質問を分ける。"""
    cs = centers()
    rng = random.Random(SEED + 2)
    out = []
    for role in RANDOM_ROLES:
        out.append({"name": role, "role": role, "layout": "random", "about": "any",
                    "queries": [near(rng, cs[rng.randrange(CLUSTERS)]) for _ in range(QUERIES)]})
    for role, n in TOPIC_ROLES.items():
        out.append({"name": f"{role}/on", "role": role, "layout": "topic", "about": "見える話題",
                    "queries": [near(rng, cs[rng.randrange(n)]) for _ in range(QUERIES)]})
        out.append({"name": f"{role}/off", "role": role, "layout": "topic", "about": "見えない話題",
                    "queries": [near(rng, cs[rng.randrange(n, CLUSTERS)]) for _ in range(QUERIES)]})
    return out


def apply(conn: psycopg.Connection, settings: dict[str, str]) -> None:
    for name in RESET:
        conn.execute(f"RESET {name}")
    for name, value in settings.items():
        conn.execute(f"SET {name} = '{value}'")


def plan(conn: psycopg.Connection, sql: str, params: dict) -> str:
    rows = conn.execute("EXPLAIN (COSTS OFF) " + sql, params).fetchall()
    text = " ".join(r[0] for r in rows)
    if "chunk_embedding_hnsw" in text:
        return "HNSW"
    return "全件走査 → ソート" if "Seq Scan on chunk" in text else "権限のある文書 → そのチャンク → ソート"


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))]


def run() -> None:
    results = []
    # prepare_threshold=None: psycopg は同じ SQL を 5 回実行するとサーバー側のプリペアドステートメントに切り替え、PostgreSQL は
    # キャッシュした実行計画を使い回す。設定(enable_indexscan · hnsw.*)を変えても前の方式の計画のまま測ってしまうので、切る。
    with psycopg.connect(URL, autocommit=True, prepare_threshold=None) as conn:
        version = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()[0]
        pg = conn.execute("SHOW server_version").fetchone()[0]
        total = conn.execute("SELECT count(*) FROM aclbench.chunk").fetchone()[0]
        for sc in scenarios():
            roles = [sc["role"]]
            visible = conn.execute(f"SELECT count(*) FROM aclbench.chunk c JOIN aclbench.document d ON d.id = c.document_id"
                                   f" WHERE {SCOPE}", {"roles": roles}).fetchone()[0]
            want = min(K, visible)
            apply(conn, dict(STRATEGIES[-1][2]))
            truth = [[r[0] for r in conn.execute(FILTERED, {"roles": roles, "q": lit(q), "n": K}).fetchall()]
                     for q in sc["queries"]]
            for name, label, settings, sql, n in STRATEGIES:
                apply(conn, settings)
                used = plan(conn, sql, {"roles": roles, "q": lit(sc["queries"][0]), "n": n})
                recalls, returned, fetched_denied, ms, retried = [], [], [], [], 0
                for q, t in zip(sc["queries"], truth):
                    params = {"roles": roles, "q": lit(q), "n": n}
                    start = time.perf_counter()
                    rows = conn.execute(sql, params).fetchall()
                    if name.endswith("_then_exact") and len(rows) < (want if name == "iter_then_exact" else K):
                        # やり直しの時間も測る。hnsw_then_exact は search.py と同じ — 取得件数に満たなければ HNSW を使わない SQL で再実行。
                        retried += 1
                        if name == "iter_then_exact":
                            apply(conn, EXACT)
                            rows = conn.execute(sql, params).fetchall()
                            apply(conn, settings)
                        else:
                            rows = conn.execute(FILTERED_NO_HNSW, params).fetchall()
                    ms.append((time.perf_counter() - start) * 1000)
                    if sql is UNFILTERED:
                        fetched_denied.append(sum(1 for r in rows if not r[1]))
                        ids = [r[0] for r in rows if r[1]][:K]
                    else:
                        fetched_denied.append(0)
                        ids = [r[0] for r in rows]
                    returned.append(len(ids))
                    recalls.append(len(set(ids) & set(t)) / len(t) if t else 1.0)
                row = {"scenario": sc["name"], "layout": sc["layout"], "about": sc["about"], "strategy": name, "label": label,
                       "visible_chunks": visible, "visible_pct": round(100 * visible / total, 2), "plan": used,
                       "recall": round(statistics.fmean(recalls), 4),
                       "returned_mean": round(statistics.fmean(returned), 1), "wanted": want,
                       "short_pct": round(100 * sum(1 for r in returned if r < want) / len(returned), 1),
                       "empty_pct": round(100 * sum(1 for r in returned if r == 0) / len(returned), 1),
                       "denied_fetched_mean": round(statistics.fmean(fetched_denied), 1),
                       "retried_pct": round(100 * retried / len(returned), 1),
                       "p50_ms": round(pct(ms, 50), 2), "p95_ms": round(pct(ms, 95), 2)}
                results.append(row)
                print(f"{row['scenario']:<12} {name:<18} {used:<16} recall={row['recall']:.3f} 件数={row['returned_mean']:>5}/{want}"
                      f" 不足={row['short_pct']:>5}% p50={row['p50_ms']:>7}ms p95={row['p95_ms']:>7}ms", flush=True)
        apply(conn, {})
    meta = {"pgvector": version, "postgres": pg, "chunks": total, "docs": DOCS, "dim": DIM, "clusters": CLUSTERS,
            "queries_per_scenario": QUERIES, "k": K, "seed": SEED, "cpu_count": os.cpu_count()}
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "run.json").write_text(json.dumps({"meta": meta, "results": results}, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    (HERE / "results" / "tables.md").write_text(tables(meta, results), encoding="utf-8")
    print(f"→ {HERE / 'results'}")


def tables(meta: dict, results: list[dict]) -> str:
    out = [f"<!-- bench.py が生成 — 手で編集しない。{json.dumps(meta, ensure_ascii=False)} -->", ""]
    by_scenario: dict[str, list[dict]] = {}
    for r in results:
        by_scenario.setdefault(r["scenario"], []).append(r)
    for name, rows in by_scenario.items():
        r0 = rows[0]
        about = "" if r0["about"] == "any" else f" · 質問は{r0['about']}について"
        out.append(f"### {name} — 見えるチャンク {r0['visible_chunks']}({r0['visible_pct']}%){about}")
        out.append("")
        out.append("| 方式 | 実行計画 | recall@30 | 返った件数(平均) | 件数が足りない質問 | 0 件の質問 | やり直した質問 | DB から出た権限外(平均) | p50 ms | p95 ms |")
        out.append("|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            out.append(f"| {r['label']} | {r['plan']} | {r['recall']:.3f} | {r['returned_mean']} / {r['wanted']} | {r['short_pct']}% |"
                       f" {r['empty_pct']}% | {r['retried_pct']}% | {r['denied_fetched_mean']} | {r['p50_ms']} | {r['p95_ms']} |")
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd in ("load", "all"):
        load()
    if cmd in ("run", "all"):
        run()
    if cmd not in ("load", "run", "all"):
        sys.exit(__doc__)
