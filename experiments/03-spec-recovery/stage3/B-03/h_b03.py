"""規則テストの共通の道具(テストではない)。"""
from __future__ import annotations

import json
import logging
import re

import pytest

from conftest import PLAYER4, STAFF, ADMIN, rows, execute  # noqa: F401

NOTE = "根拠を確認したうえでの判定メモである。"


def player(n):
    return {"User-Role": "PLAYER", "User-Id": str(n)}


def buy(env, item=4, key="key-00000001", who=4, method="credit_card", body=None, headers=None):
    h = {**player(who), "Idempotency-Key": key}
    if headers is not None:
        h = headers
    return env.player.post("/api/player/purchases", json=body or {"storeItemId": item, "paymentMethod": method}, headers=h)


def tx_row(env, tx_id):
    r = rows(env, "SELECT status, player_id, store_item_id, amount, currency, payment_method FROM player.transactions WHERE id = %s", tx_id)
    return r[0] if r else None


def ents(env, tx_id):
    return rows(env, "SELECT id, player_id, store_item_id, acquisition_type, revoked_at FROM player.entitlements WHERE transaction_id = %s", tx_id)


@pytest.fixture()
def audit(caplog):
    """監査ロガー(propagate=False)にも caplog のハンドラーを付ける。"""
    caplog.set_level(logging.INFO)
    names = ("audit.player", "audit.rag")
    for n in names:
        logging.getLogger(n).addHandler(caplog.handler)
    yield caplog
    for n in names:
        logging.getLogger(n).removeHandler(caplog.handler)


def msgs(caplog, name="audit.player"):
    return [r.getMessage() for r in caplog.records if r.name == name]


def lookup(env, name, username="sample_player_01", title=None, headers=STAFF, **extra):
    body = {"username": username, **extra}
    if title is not None:
        body["title"] = title
    return env.player.post(f"/api/player/lookups/{name}", json=body, headers=headers)


def add_report(env, rid, reporter=1, reported=3, status="open", created="2026-06-20 10:00+09", title=1, reason="harassment",
               detail="テスト用の通報である。", resolution=None, note=None):
    decided = status in ("actioned", "dismissed")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by,"
                 " reviewed_at, resolution, resolution_note) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            rid, reporter, reported, title, reason, detail, status, created, 9001 if decided else None,
            "2026-06-21 10:00+09" if decided else None, resolution, note)


def decide(client, rid, decision="actioned", resolution="warning", note=NOTE, headers=STAFF, base="/api/player"):
    body = {"decision": decision, "note": note}
    if resolution is not None:
        body["resolution"] = resolution
    return client.post(f"{base}/reports/{rid}/decision", json=body, headers=headers)


def suggest(env, rid=4, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/suggestion", headers=headers)


def sugg_rows(env, rid=None):
    cols = ("id, report_id, created_by, status, suggested_decision, suggested_resolution, note, checks, precedents, warnings, model,"
            " final_decision, final_resolution, agreed, decided_at, decided_by")
    names = [c.strip() for c in cols.split(",")]
    r = rows(env, f"SELECT {cols} FROM review.suggestion" + (" WHERE report_id = %s" if rid is not None else "") + " ORDER BY id",
             *([rid] if rid is not None else []))
    return [dict(zip(names, x)) for x in r]


def ins_sugg(env, status="DECIDED", sd="actioned", sr="warning", fd="actioned", fr="warning", agreed=True, warnings=(),
             age_days=0.0, seconds=60, by="9003", report_id=4):
    decided = status == "DECIDED"
    execute(env,
            "INSERT INTO review.suggestion (report_id, created_at, created_by, status, suggested_decision, suggested_resolution, note,"
            " checks, precedents, warnings, model, final_decision, final_resolution, agreed, decided_at, decided_by)"
            " VALUES (%s, now() - make_interval(secs => %s), 'u', %s, %s, %s, 'n', '[]'::jsonb, '[]'::jsonb, %s, 'm', %s, %s, %s,"
            " CASE WHEN %s THEN now() - make_interval(secs => %s) + make_interval(secs => %s) END, %s)",
            report_id, age_days * 86400 + 3600, status, sd, sr, list(warnings), fd if decided else None, fr if decided else None,
            agreed if decided else None, decided, age_days * 86400 + 3600, seconds, by if decided else None)


def stats(env, headers=ADMIN, **params):
    return env.review.get("/api/review/stats", params=params, headers=headers)
