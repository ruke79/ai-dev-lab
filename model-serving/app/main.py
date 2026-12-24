"""model-serving — 埋め込み · リランクの HTTP API。

元データを持たない(派生物のみ) — 消えても起動し直せば済むため、バックアップ対象ではない。
GPU のあるホストで直接動く。

    POST /embed   {"texts": [...], "kind": "query" | "passage"} → {"model", "dim", "vectors"}
    POST /rerank  {"query": "...", "documents": [...], "top_n": 10}  → {"model", "results": [{"index", "score"}]}
    GET  /health
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .backends import make_embedder, make_reranker
from .config import Settings, settings

log = logging.getLogger("model-serving")


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    kind: Literal["query", "passage"] = "passage"


class EmbedResponse(BaseModel):
    model: str
    dim: int
    vectors: list[list[float]]


class RerankRequest(BaseModel):
    query: str = Field(min_length=1)
    documents: list[str] = Field(min_length=1)
    top_n: int | None = Field(default=None, ge=1)


class RerankResult(BaseModel):
    index: int
    score: float


class RerankResponse(BaseModel):
    model: str
    results: list[RerankResult]


def create_app(s: Settings = settings) -> FastAPI:
    state: dict = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # モデルは起動時に一度だけロードする — 最初のリクエストがモデルのロード時間(数秒 〜 数十秒)を負担しないようにする。
        state["embedder"] = make_embedder(s)
        state["reranker"] = make_reranker(s)
        log.info("model-serving up — embed=%s rerank=%s", state["embedder"].name, state["reranker"].name)
        yield
        state.clear()

    app = FastAPI(title="model-serving", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "UP",
            "embed": state["embedder"].name,
            "dim": state["embedder"].dim,
            "rerank": state["reranker"].name,
        }

    @app.post("/embed", response_model=EmbedResponse)
    def embed(req: EmbedRequest) -> EmbedResponse:
        if len(req.texts) > s.max_batch:
            raise HTTPException(413, f"一度に {s.max_batch} 件まで — 分割して送ること")
        prefix = s.query_prefix if req.kind == "query" else s.passage_prefix
        started = time.perf_counter()
        vectors = state["embedder"].embed([prefix + t for t in req.texts])
        dim = len(vectors[0])
        if dim != s.embed_dim:
            # インデックスのスキーマの vector(N) と異なると、保存 · 検索がどちらも壊れる — 黙って返すことはしない。
            raise HTTPException(500, f"モデルの次元 {dim} ≠ 設定 MS_EMBED_DIM {s.embed_dim}")
        log.debug("embed n=%d kind=%s %.1fms", len(req.texts), req.kind, (time.perf_counter() - started) * 1000)
        return EmbedResponse(model=state["embedder"].name, dim=dim, vectors=vectors)

    @app.post("/rerank", response_model=RerankResponse)
    def rerank(req: RerankRequest) -> RerankResponse:
        if len(req.documents) > s.max_batch:
            raise HTTPException(413, f"一度に {s.max_batch} 件まで — 候補を減らすこと")
        scores = state["reranker"].score(req.query, req.documents)
        ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        if req.top_n is not None:
            ranked = ranked[: req.top_n]
        return RerankResponse(
            model=state["reranker"].name,
            results=[RerankResult(index=i, score=scores[i]) for i in ranked],
        )

    return app


app = create_app()
