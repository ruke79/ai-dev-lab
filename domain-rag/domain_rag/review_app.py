"""通報審査アシスト — 提案は AI、判定は人。

    uvicorn domain_rag.review_app:app --port 8104

    GET  /api/review/reports[?status=open]            審査する通報
    POST /api/review/reports/{id}/suggestion          判定事例 · 履歴を集めて提案を作る(何も判定しない)
    POST /api/review/reports/{id}/decision            人の判定 {decision, resolution, note}
    GET  /api/review/reports/{id}/attachments/{n}     通報の証拠画像(元の画像)
    POST /api/review/reports/{id}/attachments/{n}/delete   証拠画像とその読み取りを消す {reason}
    GET  /api/review/stats[?days=30]                  提案と人の判定の突き合わせ(一致率 · 食い違いの向き · 判定までの時間 · 警告ごと。
                                                      担当者ごとの内訳は ADMIN のみ)

すべての API は CS · ADMIN ロールのみ(User-Role)。判定には社員番号(User-Id、数値)が必要である。画面は /。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import db
from .config import Settings, roles_from_header
from .lookups import RESOLUTIONS, ROLES
from .review import AlreadyDecided, Forbidden, Invalid, NotFound, Reviewer, Unavailable
from .screenshot import ScreenshotReader, sniff
from .upstream import CircuitBreaker, Ollama, PlayerData, RagSearch

STATIC = Path(__file__).parent / "static"


class Decision(BaseModel):
    decision: str = Field(pattern="^(actioned|dismissed)$")
    resolution: str | None = None
    note: str = Field(min_length=10, max_length=2000)


class Deletion(BaseModel):
    reason: str = Field(min_length=5, max_length=200)


def create_app(settings: Settings | None = None, *, reviewer: Reviewer | None = None) -> FastAPI:
    s = settings or Settings()
    state = {"reviewer": reviewer}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        pool = None
        if state["reviewer"] is None:
            pool = db.pool(s.db_url)
            db.migrate(pool, "review", "review")
            player, vision_model = PlayerData(s.player_url), s.vision_model or s.llm_model
            # 画像の読み取りは別のブレーカーで — 画像を読めないことが、文章だけの提案まで止めないように。
            reader = ScreenshotReader(
                s, pool, player, Ollama(
                    s.ollama_url, vision_model, num_ctx=s.llm_num_ctx, timeout_s=s.llm_timeout_s,
                    # 同じモデルを違う設定で呼ぶと、Ollama はそのたびに載せ直す(そのあいだ検索も止まる)。別のモデルなら層の数が違うので渡さない。
                    num_gpu=s.llm_num_gpu if vision_model == s.llm_model else None,
                    num_thread=s.llm_num_thread if vision_model == s.llm_model else None,
                    keep_loaded=s.llm_keep_loaded and vision_model == s.llm_model), vision_model,
                breaker=CircuitBreaker("ollama-vision"))
            state["reviewer"] = Reviewer(
                s, pool, player, RagSearch(s.query_url),
                Ollama(s.ollama_url, s.llm_model, num_ctx=s.llm_num_ctx, timeout_s=s.llm_timeout_s, num_gpu=s.llm_num_gpu,
                       num_thread=s.llm_num_thread, keep_loaded=s.llm_keep_loaded),
                search_breaker=CircuitBreaker("rag-query"), llm_breaker=CircuitBreaker("ollama"), screenshots=reader)
        yield
        if pool is not None:
            pool.close()

    app = FastAPI(title="domain-rag review", lifespan=lifespan)
    for exc, code in ((NotFound, 404), (AlreadyDecided, 409), (Invalid, 422), (Unavailable, 503), (Forbidden, 403)):
        app.add_exception_handler(exc, lambda _, __, code=code: JSONResponse({"status": code}, status_code=code))

    def staff(role: str | None) -> list[str]:
        roles = [r for r in roles_from_header(role) if r in ROLES]
        if not roles:
            raise HTTPException(status_code=403)
        return roles

    @app.get("/api/review/reports")
    def reports(status: str = Query("open", pattern="^(open|reviewing|actioned|dismissed)$"),
                user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        return {"reports": state["reviewer"].queue(status, staff(user_role), user_id)}

    @app.post("/api/review/reports/{report_id}/suggestion")
    def suggestion(report_id: int, user_role: Annotated[str | None, Header()] = None,
                   user_id: Annotated[str | None, Header()] = None):
        return state["reviewer"].suggest(report_id, staff(user_role), (user_id or "unknown").strip()[:64])

    @app.post("/api/review/reports/{report_id}/decision")
    def decision(report_id: int, req: Decision, user_role: Annotated[str | None, Header()] = None,
                 user_id: Annotated[str | None, Header()] = None):
        roles = staff(user_role)
        if not (user_id or "").strip().isdigit():
            raise HTTPException(status_code=400, detail="User-Id must be an employee id")
        if (req.decision == "actioned") != (req.resolution is not None) or (req.resolution is not None and req.resolution not in RESOLUTIONS):
            raise HTTPException(status_code=422, detail="resolution does not match decision")
        return state["reviewer"].decide(report_id, req.decision, req.resolution, req.note, roles, user_id.strip())

    @app.get("/api/review/reports/{report_id}/attachments/{attachment_id}")
    def attachment(report_id: int, attachment_id: int, user_role: Annotated[str | None, Header()] = None,
                   user_id: Annotated[str | None, Header()] = None):
        _, data = state["reviewer"].attachment(report_id, attachment_id, staff(user_role), (user_id or "unknown").strip()[:64])
        kind = sniff(data)
        if kind is None:                        # 画像でないものは画面に出さない
            raise HTTPException(status_code=502)
        return Response(data, media_type=kind, headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Content-Security-Policy": "default-src 'none'; sandbox"})

    @app.post("/api/review/reports/{report_id}/attachments/{attachment_id}/delete")
    def delete_attachment(report_id: int, attachment_id: int, req: Deletion, user_role: Annotated[str | None, Header()] = None,
                          user_id: Annotated[str | None, Header()] = None):
        roles = staff(user_role)
        if not (user_id or "").strip().isdigit():
            raise HTTPException(status_code=400, detail="User-Id must be an employee id")
        if len(" ".join(req.reason.split())) < 5:
            raise HTTPException(status_code=422, detail="reason is required")
        return state["reviewer"].delete_attachment(report_id, attachment_id, req.reason, roles, user_id.strip())

    @app.get("/api/review/stats")
    def stats(days: int = Query(30, ge=1, le=365), user_role: Annotated[str | None, Header()] = None):
        roles = staff(user_role)
        # 担当者ごとの内訳は個人の評価につながる — 管理者にだけ出す。
        return state["reviewer"].stats(days, by_reviewer="ADMIN" in roles)

    @app.get("/health")
    def health():
        return {"status": "UP"}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "review.html")

    return app


app = create_app()
