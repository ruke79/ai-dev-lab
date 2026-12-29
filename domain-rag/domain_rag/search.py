"""ハイブリッド検索 — ベクトル(pgvector) + キーワード(ILIKE) → RRF → リランク。閲覧権限は SQL の WHERE で絞り込む。"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace

from psycopg_pool import ConnectionPool

from . import terms as terms_mod
from .config import Settings
from .db import vector_literal
from .upstream import CircuitBreaker, ModelServing

log = logging.getLogger(__name__)
RRF_K = 60


class SearchUnavailable(RuntimeError):
    """ベクトルもキーワードもインデックスを読めなかった — 「ドキュメントがない」とは違う。空の結果で答えない。"""


@dataclass(frozen=True)
class Scope:
    """roles: 要求者のロール(なければ全員に公開されたドキュメントのみ)。sources: 範囲を絞るだけ — 権限を広げることはできない。"""
    roles: tuple[str, ...] = ()
    sources: tuple[str, ...] | None = None
    user_id: str | None = None


@dataclass(frozen=True)
class Hit:
    id: int
    source: str
    path: str
    title: str | None
    heading: str | None
    content: str
    score: float


@dataclass
class Result:
    hits: list[Hit]
    terms: list[str]
    vector_hits: int
    keyword_hits: int
    reranked: bool
    degraded: list[str]
    timings: dict[str, int]


COLUMNS = "c.id, d.source, d.path, d.title, c.heading, c.content"
SCOPE = ("(cardinality(d.allowed_roles) = 0 OR d.allowed_roles && %(roles)s::text[])"
         " AND (%(sources)s::text[] IS NULL OR d.source = ANY(%(sources)s::text[]))")


VECTOR_ORDER = "c.embedding <=> %(q)s::public.vector"
# order を式(… + 0)にすると PostgreSQL は HNSW インデックスを使えず、権限で絞ってから全件を距離順に並べる(正確な検索)。
VECTOR_SQL = (f"SELECT {COLUMNS}, 1 - ({VECTOR_ORDER}) FROM drag.chunk c JOIN drag.document d ON d.id = c.document_id"
              f" WHERE {SCOPE} ORDER BY {{order}} LIMIT %(n)s")


def rrf(*rankings: list[Hit]) -> list[Hit]:
    """順位融合 — スコアの尺度が異なる2つの検索を、順位だけで統合する。"""
    score: dict[int, float] = {}
    seen: dict[int, Hit] = {}
    for ranking in rankings:
        for rank, h in enumerate(ranking, 1):
            score[h.id] = score.get(h.id, 0.0) + 1.0 / (RRF_K + rank)
            seen.setdefault(h.id, h)
    return [replace(seen[i], score=s) for i, s in sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))]


class Retriever:
    def __init__(self, settings: Settings, pool: ConnectionPool, ms: ModelServing, breaker: CircuitBreaker,
                 rerank_breaker: CircuitBreaker | None = None):
        """rerank_breaker: リランク専用のブレーカー。同じサーバーでも、リランクは GPU · 埋め込みは Ollama と壊れ方が違う —
        1 つを共有すると、リランクが GPU メモリ不足で失敗しただけで埋め込みまで止まり、キーワード検索だけになる。"""
        self._s, self._pool, self._ms, self._breaker = settings, pool, ms, breaker
        self._rerank_breaker = rerank_breaker or breaker

    def _query(self, sql: str, params: dict) -> list[Hit]:
        with self._pool.connection() as conn:
            try:
                return [Hit(*r) for r in conn.execute(sql, params).fetchall()]
            finally:
                conn.rollback()

    def retrieve(self, question: str, top_k: int, scope: Scope) -> Result:
        timings: dict[str, int] = {}
        degraded: list[str] = []
        scope_params = {"roles": list(scope.roles), "sources": list(scope.sources) if scope.sources is not None else None}
        searched = False

        vector: list[Hit] = []
        t = time.monotonic()
        qvec = None
        try:
            _, vs = self._breaker.call(lambda: self._ms.embed([question], "query"))
            qvec = vs[0]
        except Exception as e:  # noqa: BLE001
            log.warning("埋め込みに失敗 — キーワード検索のみ: %r", e)
            degraded.append("embedding")
        timings["embedMs"] = _ms(t)
        if qvec is not None:
            t = time.monotonic()
            try:
                params = {"q": vector_literal(qvec), "n": self._s.vector_candidates, **scope_params}
                vector = self._query(VECTOR_SQL.format(order=VECTOR_ORDER), params)
                if len(vector) < self._s.vector_candidates:
                    # HNSW は近い順に ef_search 件を取り出してから WHERE を当てるので、質問の近くが見えない文書で埋まっていると
                    # 見える文書があっても件数が足りなくなる(0 件にもなる)。足りないときは HNSW を使わない正確な検索でやり直す。
                    # 見える文書がもともと少ないだけの場合もここを通るが、そのときの正確な検索は速い(experiments/01-acl-filter)。
                    t_exact = time.monotonic()
                    vector = self._query(VECTOR_SQL.format(order=f"({VECTOR_ORDER}) + 0"), params)
                    timings["vectorExactMs"] = _ms(t_exact)
                searched = True
            except Exception as e:  # noqa: BLE001
                log.warning("ベクトル検索に失敗: %r", e)
                degraded.append("vector")
            timings["vectorMs"] = _ms(t)

        words = terms_mod.extract(question)
        keyword: list[Hit] = []
        if words:
            t = time.monotonic()
            try:
                keyword = self._query(
                    f"SELECT {COLUMNS}, (SELECT count(*) FROM unnest(%(p)s::text[]) x WHERE c.content ILIKE x)::float8 AS hits"
                    f" FROM drag.chunk c JOIN drag.document d ON d.id = c.document_id"
                    f" WHERE c.content ILIKE ANY(%(p)s::text[]) AND {SCOPE} ORDER BY hits DESC, c.id LIMIT %(n)s",
                    {"p": [terms_mod.like_pattern(w) for w in words], "n": self._s.keyword_candidates, **scope_params})
                searched = True
            except Exception as e:  # noqa: BLE001
                log.warning("キーワード検索に失敗: %r", e)
                degraded.append("keyword")
            timings["keywordMs"] = _ms(t)
        if not searched:
            raise SearchUnavailable()

        fused = rrf(vector, keyword)[: self._s.rerank_candidates]
        reranked = False
        if len(fused) > 1:
            t = time.monotonic()
            try:
                order = self._rerank_breaker.call(lambda: self._ms.rerank(question, [h.content for h in fused]))
                fused = [replace(fused[i], score=s) for i, s in sorted(order, key=lambda x: -x[1]) if 0 <= i < len(fused)]
                reranked = True
            except Exception as e:  # noqa: BLE001
                log.warning("リランクに失敗 — 融合順位のまま: %r", e)
                degraded.append("rerank")
            timings["rerankMs"] = _ms(t)
        return Result(fused[:top_k], words, len(vector), len(keyword), reranked, degraded, timings)


def _ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
