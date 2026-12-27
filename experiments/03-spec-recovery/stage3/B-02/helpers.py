"""規則テストの共通の道具(土台は書き換えない)。"""
from __future__ import annotations

import logging

import pytest

from conftest import PLAYER4, STAFF, execute, rows

NOTE = "十分な長さのある判定メモです。"


@pytest.fixture()
def audit(caplog):
    """監査ロガー(propagate=False)の記録を caplog で受ける。"""
    caplog.set_level(logging.INFO)
    names = ("audit.player", "audit.rag")
    for n in names:
        logging.getLogger(n).addHandler(caplog.handler)
    yield caplog
    for n in names:
        logging.getLogger(n).removeHandler(caplog.handler)


def audit_msgs(caplog, name="audit.player"):
    return [r.getMessage() for r in caplog.records if r.name == name]


def lookup(env, name, username="sample_player_01", title=None, headers=STAFF):
    body = {"username": username}
    if title is not None:
        body["title"] = title
    return env.player.post(f"/api/player/lookups/{name}", json=body, headers=headers)


def buy(env, item, key, headers=PLAYER4, method="credit_card", extra=None):
    body = {"storeItemId": item, "paymentMethod": method, **(extra or {})}
    h = dict(headers)
    if key is not None:
        h["Idempotency-Key"] = key
    return env.player.post("/api/player/purchases", json=body, headers=h)


def player_headers(pid):
    return {"User-Role": "PLAYER", "User-Id": str(pid)}


def new_player(env, pid, username, status="active"):
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (%s, %s, 'JP', %s)", pid, username, status)


def tx_row(env, tx_id):
    r = rows(env, "SELECT status, player_id, store_item_id, amount::text, currency, payment_method, idempotency_key"
                  " FROM player.transactions WHERE id = %s", tx_id)
    return r[0] if r else None


def tx_count(env):
    return rows(env, "SELECT count(*) FROM player.transactions")[0][0]


def report_row(env, rid):
    return rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at, detail, reporter_id, reported_id"
                     " FROM player.reports WHERE id = %s", rid)[0]


def add_report(env, rid, reported=4, reporter=1, status="open", reason="harassment", detail="対戦後のメッセージで暴言を送られた。",
               title=1, created="2026-06-20 10:00+09", resolution=None, note=None):
    decided = status in ("actioned", "dismissed")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at,"
                 " reviewed_by, reviewed_at, resolution, resolution_note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s,"
                 " CASE WHEN %s THEN %s::timestamptz + interval '1 day' END, %s, %s)",
            rid, reporter, reported, title, reason, detail, status, created, 9001 if decided else None, decided, created,
            resolution, note)


def suggest(env, rid=4, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/suggestion", headers=headers)


def decide(env, rid, decision, resolution=None, note=NOTE, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/decision",
                           json={"decision": decision, "resolution": resolution, "note": note}, headers=headers)


def suggestions(env, rid=None):
    sql = ("SELECT id, report_id, created_by, status, suggested_decision, suggested_resolution, note, checks, precedents,"
           " warnings, model, final_decision, final_resolution, agreed, decided_at, decided_by FROM review.suggestion")
    keys = ("id", "report_id", "created_by", "status", "suggested_decision", "suggested_resolution", "note", "checks",
            "precedents", "warnings", "model", "final_decision", "final_resolution", "agreed", "decided_at", "decided_by")
    r = rows(env, sql + (" WHERE report_id = %s ORDER BY id" if rid is not None else " ORDER BY id"), *([rid] if rid is not None else []))
    return [dict(zip(keys, x)) for x in r]


def sug(env, status, sd=None, sr=None, fd=None, fr=None, agreed=None, age=60.0, took=None, by=None, warnings=()):
    """review.suggestion に 1 行を直接入れる(統計の前提)。age: 何秒前に作ったか、took: 作成から判定までの秒数。"""
    execute(env, "INSERT INTO review.suggestion (report_id, created_at, created_by, status, suggested_decision, suggested_resolution,"
                 " checks, precedents, warnings, final_decision, final_resolution, agreed, decided_at, decided_by)"
                 " VALUES (4, now() - make_interval(secs => %s::float8), 'x', %s, %s, %s, '[]'::jsonb, '[]'::jsonb, %s::text[], %s, %s, %s,"
                 " now() - make_interval(secs => %s::float8), %s)",
            age, status, sd, sr, list(warnings), fd, fr, agreed, None if took is None else age - took, by)
