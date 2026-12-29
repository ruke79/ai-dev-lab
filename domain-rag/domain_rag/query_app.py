"""クエリサービス(読み取り専用) — POST /api/rag/search · /api/rag/ask · 画面(/)。

    DR_DB_URL=postgresql://rag_reader:...@localhost:5432/rag uvicorn domain_rag.query_app:app --port 8102

ロールはゲートウェイが付ける User-Role ヘッダーから読む。ヘッダーがなければ全員に公開されたドキュメントのみ — このヘッダーはゲートウェイの背後でのみ信頼できる。
"""
from __future__ import annotations

import logging
import re
import threading
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from . import db
from .answer import Answerer, snippet
from .config import Settings, roles_from_header, audit_logger
from .search import Retriever, Scope, SearchUnavailable
from .router import Router
from .upstream import CircuitBreaker, ModelServing, Ollama, PlayerData

audit = audit_logger("audit.rag")
STATIC = Path(__file__).parent / "static"
SOURCE_NAME = re.compile(r"[^:,\s]{1,100}")
UNAVAILABLE = "現在、検索できません。しばらくしてから再度お試しください。"


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    topK: int | None = Field(default=None, ge=1, le=50)
    sources: list[str] | None = Field(default=None, max_length=20)
    includeContent: bool = False

    @field_validator("question")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("must not be blank")
        return v

    @field_validator("sources")
    @classmethod
    def names(cls, v):
        if v is not None and any(not SOURCE_NAME.fullmatch(s) for s in v):
            raise ValueError("invalid source name")
        return v


def create_app(settings: Settings | None = None, *, retriever: Retriever | None = None, answerer: Answerer | None = None) -> FastAPI:
    s = settings or Settings()
    state: dict = {"retriever": retriever, "answerer": answerer, "llm": "off"}

    def preload(llm: Ollama) -> None:
        # 起動は待たせない — LLM がなくても検索は使えるべきなので、載せられなくても警告だけにする。
        try:
            llm.load()
            state["llm"] = "loaded"
        except Exception as e:  # noqa: BLE001
            state["llm"] = "failed"
            logging.getLogger(__name__).warning("LLM を載せられない — 最初の回答のときに読み込む: %r", e)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        pool = keep = None
        if state["retriever"] is None:
            pool = db.pool(s.db_url, read_only=True)
            ms = ModelServing(s.model_serving_url)
            state["retriever"] = Retriever(s, pool, ms, CircuitBreaker("embedding"), CircuitBreaker("rerank"))
            llm = Ollama(s.ollama_url, s.llm_model, num_ctx=s.llm_num_ctx, timeout_s=s.llm_timeout_s, num_gpu=s.llm_num_gpu,
                         num_thread=s.llm_num_thread, keep_loaded=s.llm_keep_loaded)
            llm_breaker = CircuitBreaker("ollama", max_concurrent=s.llm_max_concurrent)
            structured = {"router": Router(llm, llm_breaker), "player": PlayerData(s.player_url),
                          "player_breaker": CircuitBreaker("player")} if s.player_url else {}
            state["answerer"] = Answerer(s, state["retriever"], llm, llm_breaker, **structured)
            if s.llm_keep_loaded:
                keep, state["llm"] = llm, "loading"
                threading.Thread(target=preload, args=(llm,), daemon=True).start()
        yield
        if keep is not None:
            try:
                keep.unload()
            except Exception as e:  # noqa: BLE001
                logging.getLogger(__name__).warning("LLM を下ろせない — GPU メモリが残っているかもしれない(ollama ps): %r", e)
        if pool is not None:
            pool.close()

    app = FastAPI(title="domain-rag query", lifespan=lifespan)

    def scope_of(role: str | None, req: AskRequest, user_id: str | None = None) -> Scope:
        return Scope(tuple(roles_from_header(role)), tuple(req.sources) if req.sources is not None else None,
                     (user_id or "").strip()[:64] or None)

    @app.exception_handler(SearchUnavailable)
    async def unavailable(request, _):
        return JSONResponse({"message": UNAVAILABLE}, status_code=503)

    # def(同期)ハンドラー — DB · HTTP 呼び出しはブロッキングなので、FastAPI のスレッドプールで動く。
    @app.post("/api/rag/search")
    def search(req: AskRequest, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        scope = scope_of(user_role, req)
        r = state["retriever"].retrieve(req.question, req.topK or 10, scope)
        hits = []
        for h in r.hits:
            item = {"source": h.source, "path": h.path, "title": h.title, "heading": h.heading, "score": round(h.score, 4),
                    "snippet": snippet(h.content)}
            if req.includeContent:
                item["content"] = h.content
            hits.append(item)
        _audit("search", user_id, scope, [f"{h.source}:{h.path}" for h in r.hits])
        return {"hits": hits, "terms": r.terms, "vectorHits": r.vector_hits, "keywordHits": r.keyword_hits,
                "reranked": r.reranked, "degraded": r.degraded, "timings": r.timings}

    @app.post("/api/rag/ask")
    def ask(req: AskRequest, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        scope = scope_of(user_role, req, user_id)
        a = state["answerer"].ask(req.question, req.topK, scope)
        _audit("ask", user_id, scope, [f"{x['source']}:{x['path']}" for x in a.sources])
        return asdict(a)

    @app.get("/health")
    def health():
        return {"status": "UP", "llm": state["llm"]}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    return app


def _audit(kind: str, user_id: str | None, scope: Scope, documents: list[str]) -> None:
    # 誰が · どのロールで · どのドキュメントを受け取ったか。質問の本文は残さない。
    audit.info("%s user=%s roles=%s sources=%s documents=%s", kind, (user_id or "-").replace("\n", " ")[:64],
               ",".join(scope.roles) or "-", ",".join(scope.sources) if scope.sources is not None else "*", sorted(set(documents)))


app = create_app()
