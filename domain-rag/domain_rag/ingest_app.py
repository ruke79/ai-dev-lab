"""インデックスサービス(drag スキーマの所有者) — POST /api/admin/ingest[?source=] · GET /api/admin/index/stats.

    DR_DOMAIN_ANALYSIS_DIR=/path/to/domain-analysis uvicorn domain_rag.ingest_app:app --port 8101

起動時にインデックススキーマのマイグレーションを実行する。管理 API は内部呼び出し専用 — ゲートウェイ経由のリクエスト(ID ヘッダーが付いている)は ADMIN のみ。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException

from . import db
from .config import Settings, load_sources, roles_from_header
from .ingest import AlreadyRunning, Ingestor, UnknownSource, ModelServingDown
from .upstream import ModelServing

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")


def create_app(settings: Settings | None = None, *, ingestor: Ingestor | None = None) -> FastAPI:
    s = settings or Settings()
    state: dict = {"ingestor": ingestor}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        pool = None
        if state["ingestor"] is None:
            pool = db.pool(s.db_url)
            db.migrate(pool, "drag", "rag", embedding_dim=s.embed_dim)
            # 埋め込みは最初のリクエストがモデルのロード時間まで負うことがある — 読み取りタイムアウトは余裕を持たせる。
            state["ingestor"] = Ingestor(s, pool, ModelServing(s.model_serving_url, timeout_s=120), load_sources(s.sources_file))
        yield
        if pool is not None:
            pool.close()

    app = FastAPI(title="domain-rag ingest", lifespan=lifespan)

    def guard(role: str | None, user_id: str | None, email: str | None) -> None:
        if (role or user_id or email) and "ADMIN" not in roles_from_header(role):
            raise HTTPException(status_code=403)

    @app.post("/api/admin/ingest")
    def ingest(source: str | None = None, user_role: Annotated[str | None, Header()] = None,
               user_id: Annotated[str | None, Header()] = None, user_email: Annotated[str | None, Header()] = None):
        guard(user_role, user_id, user_email)
        try:
            return {"sources": state["ingestor"].run(source)}
        except AlreadyRunning:
            raise HTTPException(status_code=409, detail="ingest already running") from None
        except UnknownSource:
            raise HTTPException(status_code=404, detail="unknown source") from None
        except ModelServingDown:
            raise HTTPException(status_code=503, detail="model-serving に接続できない。起動しているか、DR_MODEL_SERVING_URL を確認する") from None

    @app.get("/api/admin/index/stats")
    def stats(user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None,
              user_email: Annotated[str | None, Header()] = None):
        guard(user_role, user_id, user_email)
        return {"sources": state["ingestor"].stats()}

    @app.get("/health")
    def health():
        return {"status": "UP"}

    return app


app = create_app()
