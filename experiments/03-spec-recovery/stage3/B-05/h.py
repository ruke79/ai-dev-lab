"""規則テストの共通の道具(土台の fixture · fakes だけを使う)。"""
from __future__ import annotations

import logging
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN, PLAYER4, STAFF, URL, execute, rows  # noqa: F401

PLAYER1 = {"User-Role": "PLAYER", "User-Id": "1"}
PLAYER2 = {"User-Role": "PLAYER", "User-Id": "2"}
NOTE = "証拠を確認したうえで判定した(テスト用の根拠)。"
REASON = "お客様からの申請による返金(テスト)"
TX_KEYS = {"transactionId", "storeItemId", "amount", "currency", "status", "entitlementId"}


def key() -> str:
    return "k-" + uuid.uuid4().hex


def buy(env, item=3, k=None, method="credit_card", headers=PLAYER4, extra=None, client=None):
    h = dict(headers)
    if k is not False:
        h["Idempotency-Key"] = k or key()
    body = {"storeItemId": item, "paymentMethod": method}
    body.update(extra or {})
    return (client or env.player).post("/api/player/purchases", json=body, headers=h)


def tx_status(env, tx_id):
    return rows(env, "SELECT status FROM player.transactions WHERE id = %s", tx_id)[0][0]


def tx_count(env):
    return rows(env, "SELECT count(*) FROM player.transactions")[0][0]


def ents(env, tx_id):
    return rows(env, "SELECT id, player_id, store_item_id, acquisition_type, revoked_at FROM player.entitlements"
                     " WHERE transaction_id = %s ORDER BY id", tx_id)


def refund(env, tx_id, headers=STAFF, reason=REASON, client=None):
    return (client or env.player).post(f"/api/player/transactions/{tx_id}/refund", json={"reason": reason}, headers=headers)


def confirm(env, tx_id, headers=PLAYER4):
    return env.player.post(f"/api/player/purchases/{tx_id}/confirm", headers=headers)


def add_report(env, reported=2, reporter=1, status="open", reason="harassment", detail="対戦中に暴言を繰り返された。",
               title_id=1, created_at=None, resolution=None, note=None, reviewed_by=None):
    decided = status in ("actioned", "dismissed")
    with env.pool.connection() as c:
        rid = c.execute(
            "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by,"
            " reviewed_at, resolution, resolution_note) VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s::timestamptz, now()), %s,"
            " CASE WHEN %s THEN now() ELSE NULL END, %s, %s) RETURNING id",
            (reporter, reported, title_id, reason, detail, status, created_at, reviewed_by, decided, resolution, note)).fetchone()[0]
        c.commit()
    return rid


def lookup(env, name, username, headers=STAFF, **extra):
    return env.player.post(f"/api/player/lookups/{name}", json={"username": username, **extra}, headers=headers)


def decide_player(env, rid, decision="actioned", resolution="warning", note=NOTE, headers=STAFF, client=None):
    return (client or env.player).post(f"/api/player/reports/{rid}/decision",
                                       json={"decision": decision, "resolution": resolution, "note": note}, headers=headers)


def suggest(env, rid=4, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/suggestion", headers=headers)


def decide_review(env, rid, decision="actioned", resolution="warning", note=NOTE, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/decision",
                           json={"decision": decision, "resolution": resolution, "note": note}, headers=headers)


def sug(env, status="DECIDED", sd="actioned", sr="warning", fd=None, fr=None, agreed=None, age_days=0, secs=0.0,
        warnings=(), by="9003", report_id=4):
    """review.suggestion に 1 行を直接入れる(統計の前提)。created_at = now - age_days - secs、decided_at = now - age_days。"""
    decided = status == "DECIDED"
    execute(env,
            "INSERT INTO review.suggestion (report_id, created_at, created_by, status, suggested_decision, suggested_resolution,"
            " checks, precedents, warnings, final_decision, final_resolution, agreed, decided_at, decided_by)"
            " VALUES (%s, now() - make_interval(days => %s::int) - make_interval(secs => %s::float8), 'u', %s, %s, %s, '[]', '[]',"
            " %s::text[], %s, %s, %s, CASE WHEN %s THEN now() - make_interval(days => %s::int) ELSE NULL END, %s)",
            report_id, age_days, secs, status, sd, sr, list(warnings), fd, fr, agreed, decided, age_days, by if decided else None)


def stats(env, headers=STAFF, **params):
    return env.review.get("/api/review/stats", params=params, headers=headers)


def owner_conn():
    return psycopg.connect(URL)


def new_client(client):
    return TestClient(client.app)


@pytest.fixture()
def audit_log(caplog):
    """audit.player は propagate=False なので、caplog のハンドラーを直接付けて記録を読む。"""
    loggers = [logging.getLogger("audit.player"), logging.getLogger("audit.rag")]
    for lg in loggers:
        lg.addHandler(caplog.handler)
    caplog.set_level(logging.INFO)
    yield lambda name="audit.player": [r.getMessage() for r in caplog.records if r.name == name]
    for lg in loggers:
        lg.removeHandler(caplog.handler)
