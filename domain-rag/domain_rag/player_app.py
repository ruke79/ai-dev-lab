"""player サービス — プレイヤー 1 人のデータを、決められた照会(lookups.CATALOG)でのみ返す。

    uvicorn domain_rag.player_app:app --port 8103

内部呼び出し専用である(質問サービスが呼ぶ)。呼び出し側が要求者の User-Role をそのまま渡し、ここでもう一度確認する —
質問サービスの検査が抜けても、ロールがなければデータは出ていかない。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

import hashlib

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from . import db
from .config import Settings, audit_logger, roles_from_header
from .lookups import CATALOG, MAX_ROWS, RESOLUTIONS, ROLES, USERNAME
from . import purchase
from .screenshot import decodes, sniff
from .terms import like_pattern
from .upstream import PaymentGateway

audit = audit_logger("audit.player")


KNOWN_TITLE = ("SELECT 1 FROM player.titles WHERE title_name ILIKE %(title)s"
               " UNION ALL SELECT 1 FROM player.store_items WHERE item_name ILIKE %(title)s LIMIT 1")

GENRES = "SELECT DISTINCT genre FROM player.titles WHERE genre IS NOT NULL ORDER BY genre"


class LookupRequest(BaseModel):
    # 全体で一致させる。pydantic の pattern は部分一致で判定するので、^ $ がないと形式に合う 3 文字を含むだけの値が通る。
    username: str = Field(pattern=f"^{USERNAME.pattern}$")
    title: str | None = Field(default=None, min_length=1, max_length=100)
    # 質問に一緒に書かれていた名前の候補。1 つでも実在するプレイヤーなら、誰のことか決められないので照会しない。
    others: list[Annotated[str, Field(pattern=f"^{USERNAME.pattern}$")]] = Field(default_factory=list, max_length=20)
    # title が一般名詞(「音楽ゲーム」)だったときに、クエリサービスが登録済みの一覧から選んだジャンル。title の代わりに絞り込む。
    genres: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=20)


class PurchaseRequest(BaseModel):
    storeItemId: int = Field(ge=1)
    paymentMethod: str = Field(pattern="^[a-z_]{3,32}$")     # 金額は受け取らない — 商品の価格で請求する


class RefundRequest(BaseModel):
    reason: str = Field(min_length=10, max_length=500)


KEY = __import__("re").compile(r"[A-Za-z0-9_-]{8,64}")
HTTP_STATUS = {"completed": 201, "failed": 402, "pending": 202, "refunded": 200}


class DecisionRequest(BaseModel):
    decision: str = Field(pattern="^(actioned|dismissed)$")
    resolution: str | None = None
    note: str = Field(min_length=10, max_length=2000)   # 判定は次の審査の事例になる — 根拠なしに閉じない


class DeleteRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=200)   # 担当者は必須


def _plain(v):
    if isinstance(v, Decimal):
        return format(v.normalize(), "f") if v == v.to_integral() else str(v)
    if isinstance(v, datetime):
        return v.isoformat(timespec="minutes")
    if isinstance(v, date):
        return v.isoformat()
    return v


def create_app(settings: Settings | None = None, *, pool=None, gateway=None) -> FastAPI:
    s = settings or Settings()
    state = {"pool": pool, "gateway": gateway or PaymentGateway(s.payment_url, timeout_s=s.payment_timeout_s)}

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        own = None
        if state["pool"] is None:
            # 書き込むのは通報の判定 · 決済 · 所有権だけである(アカウントの権限もその範囲 — sql/player_service_role.sql)。
            own = state["pool"] = db.pool(s.db_url)
        yield
        if own is not None:
            own.close()

    app = FastAPI(title="domain-rag player", lifespan=lifespan)

    @app.post("/api/player/lookups/{name}")
    def lookup(name: str, req: LookupRequest, user_role: Annotated[str | None, Header()] = None,
               user_id: Annotated[str | None, Header()] = None):
        spec = CATALOG.get(name)
        if spec is None:
            raise HTTPException(status_code=404)
        if not set(spec.roles) & set(roles_from_header(user_role)):
            raise HTTPException(status_code=403)
        params = {"username": req.username, "title": like_pattern(req.title) if req.title else None, "genres": None}
        extra = {}
        with state["pool"].connection() as conn:
            try:
                found = conn.execute("SELECT 1 FROM player.players WHERE username = %s", (req.username,)).fetchone() is not None
                players = conn.execute("SELECT username FROM player.players WHERE username = ANY(%s) ORDER BY username",
                                       ([n for n in req.others if n != req.username],)).fetchall()
                if players:
                    audit.info("lookup=%s refused=multiple-players by=%s", name, (user_id or "-").replace("\n", " ")[:64])
                    return {"found": found, "columns": list(spec.columns), "rows": [], "truncated": False,
                            "otherPlayers": [r[0] for r in players]}
                # 「レースゲーム」のような一般名詞で絞ると、データがあるのに 0 件になる。実在する名前のときだけ絞り込む。
                if req.genres and "ジャンル" in spec.columns:
                    params["title"], params["genres"] = None, req.genres
                elif req.title and conn.execute(KNOWN_TITLE, params).fetchone() is None:
                    params["title"], extra = None, {"titleIgnored": True}
                    if "ジャンル" in spec.columns:             # 選び直すための一覧(個人のデータではない)
                        extra["genres"] = [r[0] for r in conn.execute(GENRES).fetchall()]
                rows = conn.execute(spec.sql, params).fetchmany(MAX_ROWS + 1) if found else []
            finally:
                conn.rollback()
        # 誰が誰の何を見たか — 個人データの閲覧記録。
        audit.info("lookup=%s target=%s by=%s rows=%d", name, req.username, (user_id or "-").replace("\n", " ")[:64], len(rows))
        return {"found": found, "columns": list(spec.columns), "rows": [[_plain(v) for v in r] for r in rows[:MAX_ROWS]],
                "truncated": len(rows) > MAX_ROWS, **extra}

    def cs(role: str | None) -> None:
        if not set(ROLES) & set(roles_from_header(role)):
            raise HTTPException(status_code=403)

    REPORT = ("SELECT r.id, r.reason, r.detail, r.status, r.created_at, t.title_name, r.resolution, r.resolution_note,"
              " r.reviewed_at, r.reviewed_by, r.reported_id, rp.username, pr.username"
              " FROM player.reports r JOIN player.players rp ON rp.id = r.reporter_id JOIN player.players pr ON pr.id = r.reported_id"
              " LEFT JOIN player.titles t ON t.id = r.title_id")

    def report_row(r) -> dict:
        return {"id": r[0], "reason": r[1], "detail": r[2], "status": r[3], "createdAt": _plain(r[4]), "title": r[5],
                "resolution": r[6], "resolutionNote": r[7], "reviewedAt": _plain(r[8]), "reviewedBy": r[9],
                "reporter": r[11], "reported": r[12]}

    @app.get("/api/player/reports")
    def reports(status: str = "open", limit: int = 50, user_role: Annotated[str | None, Header()] = None):
        cs(user_role)
        if status not in ("open", "reviewing", "actioned", "dismissed"):
            raise HTTPException(status_code=422)
        with state["pool"].connection() as conn:
            try:
                rows = conn.execute(REPORT + " WHERE r.status = %s ORDER BY r.created_at, r.id LIMIT %s",
                                    (status, max(1, min(limit, 200)))).fetchall()
            finally:
                conn.rollback()
        return {"reports": [report_row(r) for r in rows]}

    @app.get("/api/player/reports/{report_id}")
    def report(report_id: int, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        """通報 1 件 + 被通報者がそれ以前に受けた通報(加重判断の材料)。"""
        cs(user_role)
        with state["pool"].connection() as conn:
            try:
                r = conn.execute(REPORT + " WHERE r.id = %s", (report_id,)).fetchone()
                # 措置のあった通報を先に — 通報が多いプレイヤーで、古い措置が上限から押し出されて「措置歴なし」に見えないように。
                prior = [] if r is None else conn.execute(
                    "SELECT r.id, r.reason, r.status, r.resolution, r.created_at FROM player.reports r"
                    " WHERE r.reported_id = %s AND r.id <> %s ORDER BY (r.status = 'actioned') DESC, r.created_at DESC, r.id DESC LIMIT %s",
                    (r[10], report_id, MAX_ROWS)).fetchall()
                # 措置の回数は、上の一覧(件数の上限がある)からではなく、ここで全部を数える。違反の種類が違っても数え、却下 · 審査中は数えない。
                actions = 0 if r is None else conn.execute(
                    "SELECT count(*) FROM player.reports WHERE reported_id = %s AND id <> %s AND status = 'actioned'", (r[10], report_id)).fetchone()[0]
                files = [] if r is None else conn.execute(ATTACHMENTS + " WHERE report_id = %s AND deleted_at IS NULL ORDER BY id",
                                                          (report_id,)).fetchall()
                gone = [] if r is None else conn.execute(
                    "SELECT id, deleted_at, deleted_by, delete_reason FROM player.report_attachments"
                    " WHERE report_id = %s AND deleted_at IS NOT NULL ORDER BY id", (report_id,)).fetchall()
            finally:
                conn.rollback()
        if r is None:
            raise HTTPException(status_code=404)
        audit.info("report=%d by=%s", report_id, (user_id or "-").replace("\n", " ")[:64])
        return {**report_row(r), "prior": [{"id": p[0], "reason": p[1], "status": p[2], "resolution": p[3],
                                            "createdAt": _plain(p[4])} for p in prior],
                "priorActions": actions,
                "attachments": [attachment_row(f) for f in files],
                "deletedAttachments": [{"id": g[0], "deletedAt": _plain(g[1]), "deletedBy": g[2], "reason": g[3]} for g in gone]}

    ATTACHMENTS = "SELECT id, content_type, byte_size, sha256, created_at FROM player.report_attachments"

    def attachment_row(f) -> dict:
        return {"id": f[0], "contentType": f[1], "bytes": f[2], "sha256": f[3], "createdAt": _plain(f[4])}

    def save_attachment(report_id: int, data: bytes, kind: str, staff: bool, uid: str) -> tuple[dict, bool]:
        digest = hashlib.sha256(data).hexdigest()
        with state["pool"].connection() as conn:
            # 通報の行をロックする — 同時に送られても、枚数の上限を超えない。
            r = conn.execute("SELECT reporter_id, status FROM player.reports WHERE id = %s FOR UPDATE", (report_id,)).fetchone()
            if r is None or (not staff and r[0] != int(uid)):      # 他人の通報には「存在しない」と答える
                raise HTTPException(status_code=404)
            if r[1] not in ("open", "reviewing"):
                raise HTTPException(status_code=409, detail="report is already decided")
            same = conn.execute(ATTACHMENTS + " WHERE report_id = %s AND sha256 = %s AND deleted_at IS NULL", (report_id, digest)).fetchone()
            if same:                                               # 同じ画像の再送 — 増やさない
                return attachment_row(same), False
            n = conn.execute("SELECT count(*) FROM player.report_attachments WHERE report_id = %s AND deleted_at IS NULL",
                             (report_id,)).fetchone()[0]
            if n >= s.attachment_max_per_report:
                raise HTTPException(status_code=409, detail=f"at most {s.attachment_max_per_report} attachments per report")
            row = conn.execute(
                "INSERT INTO player.report_attachments (report_id, content_type, byte_size, sha256, content, uploaded_by)"
                " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, content_type, byte_size, sha256, created_at",
                (report_id, kind, len(data), digest, data, ("staff:" if staff else "player:") + uid)).fetchone()
            conn.commit()
        return attachment_row(row), True

    @app.post("/api/player/reports/{report_id}/attachments")
    async def attach(report_id: int, request: Request, user_role: Annotated[str | None, Header()] = None,
                     user_id: Annotated[str | None, Header()] = None):
        """通報に証拠画像(PNG · JPEG)を添付する。本文がそのまま画像。通報した本人か CS · ADMIN、判定前の通報にだけ。"""
        roles, uid = roles_from_header(user_role), (user_id or "").strip()
        staff = bool(set(ROLES) & set(roles))
        if not uid.isdigit() or not (staff or "PLAYER" in roles):
            raise HTTPException(status_code=403)
        data = bytearray()
        async for chunk in request.stream():                       # 上限を超えたら、読み切る前にやめる
            data += chunk
            if len(data) > s.attachment_max_bytes:
                raise HTTPException(status_code=413, detail=f"at most {s.attachment_max_bytes} bytes")
        kind = sniff(bytes(data))
        # 中身が PNG · JPEG で、名乗った種類とも合っていること。
        if kind is None or kind != (request.headers.get("content-type") or "").split(";")[0].strip().lower():
            raise HTTPException(status_code=415, detail="image/png or image/jpeg only")
        if not await run_in_threadpool(decodes, bytes(data), s.attachment_max_pixels):       # 先頭だけが本物の壊れた画像
            raise HTTPException(status_code=415, detail="image is broken or has too many pixels")
        row, created = await run_in_threadpool(save_attachment, report_id, bytes(data), kind, staff, uid)
        if created:
            audit.info("attachment report=%d id=%d bytes=%d by=%s", report_id, row["id"], row["bytes"], ("staff:" if staff else "player:") + uid)
        return JSONResponse(row, status_code=201 if created else 200)

    @app.get("/api/player/reports/{report_id}/attachments/{attachment_id}")
    def attachment(report_id: int, attachment_id: int, user_role: Annotated[str | None, Header()] = None,
                   user_id: Annotated[str | None, Header()] = None):
        """証拠画像そのもの(CS · ADMIN)。"""
        cs(user_role)
        with state["pool"].connection() as conn:
            try:
                r = conn.execute("SELECT content_type, content FROM player.report_attachments"
                                 " WHERE id = %s AND report_id = %s AND deleted_at IS NULL", (attachment_id, report_id)).fetchone()
            finally:
                conn.rollback()
        if r is None:
            raise HTTPException(status_code=404)
        audit.info("attachment-view report=%d id=%d by=%s", report_id, attachment_id, (user_id or "-").replace("\n", " ")[:64])
        # プレイヤーが送ったバイト列である — ブラウザーに種類を推測させず、保存もさせない。
        return Response(bytes(r[1]), media_type=r[0], headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Content-Security-Policy": "default-src 'none'; sandbox"})

    @app.post("/api/player/reports/{report_id}/attachments/{attachment_id}/delete")
    def delete_attachment(report_id: int, attachment_id: int, req: DeleteRequest, user_role: Annotated[str | None, Header()] = None,
                          user_id: Annotated[str | None, Header()] = None):
        """証拠画像の中身を消す。CS · ADMIN は理由を付けていつでも、通報した本人は自分が送った画像を判定前だけ。

        消した記録は残る。もう消えている画像には同じ結果を返す — 呼び出し側が途中で失敗しても、やり直せるように。
        """
        roles, uid = roles_from_header(user_role), (user_id or "").strip()
        staff = bool(set(ROLES) & set(roles))
        if not uid.isdigit() or not (staff or "PLAYER" in roles):
            raise HTTPException(status_code=403)
        reason = " ".join((req.reason or "").split())
        if staff and len(reason) < 5:
            raise HTTPException(status_code=422, detail="reason is required")
        by = ("staff:" if staff else "player:") + uid
        with state["pool"].connection() as conn:
            # 判定 · 添付と同じく、通報の行をロックする — 判定と同時に本人が消せないように。
            r = conn.execute("SELECT reporter_id, status FROM player.reports WHERE id = %s FOR UPDATE", (report_id,)).fetchone()
            a = r and conn.execute("SELECT uploaded_by, sha256, deleted_at FROM player.report_attachments WHERE id = %s AND report_id = %s",
                                   (attachment_id, report_id)).fetchone()
            if not a or (not staff and (r[0] != int(uid) or a[0] != by)):       # 他人のものには「存在しない」と答える
                raise HTTPException(status_code=404)
            deleted_at = a[2]
            if deleted_at is None:
                if not staff and r[1] not in ("open", "reviewing"):
                    raise HTTPException(status_code=409, detail="report is already decided")
                deleted_at = conn.execute(
                    "UPDATE player.report_attachments SET content = NULL, deleted_at = now(), deleted_by = %s, delete_reason = %s"
                    " WHERE id = %s RETURNING deleted_at", (by, reason or None, attachment_id)).fetchone()[0]
                conn.commit()
                audit.info("attachment-delete report=%d id=%d by=%s reason=%s", report_id, attachment_id, by, reason or "-")
        return {"id": attachment_id, "sha256": a[1], "deletedAt": _plain(deleted_at)}

    @app.post("/api/player/reports/{report_id}/decision")
    def decide(report_id: int, req: DecisionRequest, user_role: Annotated[str | None, Header()] = None,
               user_id: Annotated[str | None, Header()] = None):
        """人の判定を書き込む。まだ open のときだけ — 担当者 2 人が同時に押しても 1 人しか通らない。"""
        cs(user_role)
        # reviewed_by は社内 OLTP の employees を指す(設計ポイント ③) — 誰が判定したか分からなければ受け付けない。
        if not (user_id or "").strip().isdigit():
            raise HTTPException(status_code=400, detail="User-Id must be an employee id")
        # 「is not None」で比べる — 「req.resolution and …」だと空文字が偽になり、措置ありの判定が空の措置のまま通ってしまう。
        if (req.decision == "actioned") != (req.resolution is not None) or (req.resolution is not None and req.resolution not in RESOLUTIONS):
            raise HTTPException(status_code=422, detail="resolution does not match decision")
        with state["pool"].connection() as conn:
            n = conn.execute(
                "UPDATE player.reports SET status = %s, resolution = %s, resolution_note = %s, reviewed_by = %s, reviewed_at = now()"
                " WHERE id = %s AND status IN ('open', 'reviewing')",
                (req.decision, req.resolution, req.note.strip(), int(user_id.strip()), report_id)).rowcount
            exists = n or conn.execute("SELECT 1 FROM player.reports WHERE id = %s", (report_id,)).fetchone()
            conn.commit()
        if not n:
            raise HTTPException(status_code=409 if exists else 404)
        audit.info("decision report=%d status=%s resolution=%s by=%s", report_id, req.decision, req.resolution, user_id.strip())
        return {"id": report_id, "status": req.decision, "resolution": req.resolution}

    app.add_exception_handler(purchase.PurchaseError, lambda _, e: JSONResponse({"code": e.code}, status_code=e.status))
    app.add_exception_handler(purchase.GatewayUnavailable, lambda _, e: JSONResponse({"code": "GATEWAY_UNAVAILABLE"}, status_code=503))

    def player_of(role: str | None, user_id: str | None) -> int:
        """購入はプレイヤー本人のみ — ゲートウェイがログインしたプレイヤーの ID を User-Id として、ロール PLAYER を User-Role として渡す。"""
        if "PLAYER" not in roles_from_header(role) or not (user_id or "").strip().isdigit():
            raise HTTPException(status_code=403)
        return int(user_id.strip())

    def respond(tx: purchase.Tx) -> JSONResponse:
        return JSONResponse(tx.body(), status_code=HTTP_STATUS[tx.status])

    @app.post("/api/player/purchases")
    def buy(req: PurchaseRequest, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None,
            idempotency_key: Annotated[str | None, Header()] = None):
        """購入。201 完了(所有権が付与された) · 402 決済拒否 · 202 まだ不明(しばらくして confirm) · 409 所有済み/処理中。"""
        player_id = player_of(user_role, user_id)
        if not idempotency_key or not KEY.fullmatch(idempotency_key):
            raise HTTPException(status_code=400, detail="Idempotency-Key header is required")
        tx, created = purchase.begin(state["pool"], player_id, req.storeItemId, req.paymentMethod, idempotency_key)
        if created:
            tx = purchase.charge(state["pool"], state["gateway"], tx)
            audit.info("purchase tx=%d player=%d item=%d status=%s", tx.id, player_id, req.storeItemId, tx.status)
        return respond(tx)                      # 同じキーの再リクエストには現在の状態をそのまま返す — 再請求しない

    def own(tx_id: int, player_id: int) -> purchase.Tx:
        tx = purchase.get(state["pool"], tx_id)
        if tx is None or tx.player_id != player_id:        # 他人の決済には「存在しない」と答える
            raise HTTPException(status_code=404)
        return tx

    @app.get("/api/player/purchases/{tx_id}")
    def purchase_status(tx_id: int, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        return JSONResponse(own(tx_id, player_of(user_role, user_id)).body())

    @app.post("/api/player/purchases/{tx_id}/confirm")
    def purchase_confirm(tx_id: int, user_role: Annotated[str | None, Header()] = None, user_id: Annotated[str | None, Header()] = None):
        """pending の決済をゲートウェイに問い合わせて確定する。"""
        tx = purchase.confirm(state["pool"], state["gateway"], own(tx_id, player_of(user_role, user_id)))
        audit.info("confirm tx=%d status=%s", tx.id, tx.status)
        return respond(tx)

    @app.post("/api/player/transactions/{tx_id}/refund")
    def refund(tx_id: int, req: RefundRequest, user_role: Annotated[str | None, Header()] = None,
               user_id: Annotated[str | None, Header()] = None):
        """返金(CS · ADMIN、社員番号が必要)。所有権は削除せず revoked_at を埋める。"""
        cs(user_role)
        if not (user_id or "").strip().isdigit():
            raise HTTPException(status_code=400, detail="User-Id must be an employee id")
        tx = purchase.refund(state["pool"], state["gateway"], tx_id)
        audit.info("refund tx=%d by=%s reason=%s", tx_id, user_id.strip(), req.reason.replace("\n", " ")[:200])
        return JSONResponse(tx.body())

    @app.get("/health")
    def health():
        return {"status": "UP"}

    return app


app = create_app()
