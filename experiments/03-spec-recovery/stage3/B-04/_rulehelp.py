"""規則テストの共通の道具(土台の fixture をそのまま使う)。"""
from __future__ import annotations

import contextlib
import logging
import threading
import time

import psycopg
import pytest

from conftest import PLAYER4, STAFF, ADMIN, URL, rows, execute  # noqa: F401

P1 = {"User-Role": "PLAYER", "User-Id": "1"}
P2 = {"User-Role": "PLAYER", "User-Id": "2"}
P3 = {"User-Role": "PLAYER", "User-Id": "3"}
TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?$"
NOTE = "根拠を確認したうえでの判定メモです。"


def buy(env, item=3, key="idem-key-0001", headers=PLAYER4, method="credit_card", extra=None):
    body = {"storeItemId": item, "paymentMethod": method}
    body.update(extra or {})
    h = dict(headers or {})
    if key is not None:
        h["Idempotency-Key"] = key
    return env.player.post("/api/player/purchases", json=body, headers=h)


def tx_count(env):
    return rows(env, "SELECT count(*) FROM player.transactions")[0][0]


def tx_status(env, tx_id):
    r = rows(env, "SELECT status FROM player.transactions WHERE id = %s", tx_id)
    return r[0][0] if r else None


def ents(env, tx_id):
    return rows(env, "SELECT id, acquisition_type, transaction_id, revoked_at FROM player.entitlements WHERE transaction_id = %s", tx_id)


def confirm(env, tx_id, headers=PLAYER4):
    return env.player.post(f"/api/player/purchases/{tx_id}/confirm", headers=headers)


def refund(env, tx_id, headers=STAFF, reason="お客様からの返金依頼のため"):
    return env.player.post(f"/api/player/transactions/{tx_id}/refund", json={"reason": reason}, headers=headers)


def lookup(env, name, username, title=None, headers=STAFF, raw=None):
    body = raw if raw is not None else ({"username": username} if title is None else {"username": username, "title": title})
    return env.player.post(f"/api/player/lookups/{name}", json=body, headers=headers)


def decide(env, rid, decision="actioned", resolution="warning", note=NOTE, headers=STAFF, client=None):
    body = {"decision": decision, "note": note}
    if resolution is not None:
        body["resolution"] = resolution
    return (client or env.player).post(f"/api/player/reports/{rid}/decision", json=body, headers=headers)


def rdecide(env, rid, decision="actioned", resolution="warning", note=NOTE, headers=STAFF):
    body = {"decision": decision, "note": note}
    if resolution is not None:
        body["resolution"] = resolution
    return env.review.post(f"/api/review/reports/{rid}/decision", json=body, headers=headers)


def suggest(env, rid=4, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/suggestion", headers=headers)


def add_report(env, rid, reporter=1, reported=4, title=1, reason="harassment", detail="協力プレイ中に暴言を言われた。", status="open",
               resolution=None, note=None, created_sql="now()"):
    decided = status in ("actioned", "dismissed")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by,"
                 f" reviewed_at, resolution, resolution_note) VALUES (%s, %s, %s, %s, %s, %s, %s, {created_sql}, %s,"
                 f" {'now()' if decided else 'NULL'}, %s, %s)",
            rid, reporter, reported, title, reason, detail, status, 9001 if decided else None, resolution, note)


def sug_rows(env, rid=None):
    q = ("SELECT id, report_id, created_by, status, suggested_decision, suggested_resolution, note, checks, precedents, warnings, model,"
         " final_decision, final_resolution, agreed, decided_at, decided_by FROM review.suggestion")
    keys = ["id", "report_id", "created_by", "status", "suggested_decision", "suggested_resolution", "note", "checks", "precedents",
            "warnings", "model", "final_decision", "final_resolution", "agreed", "decided_at", "decided_by"]
    r = rows(env, q + (" WHERE report_id = %s ORDER BY id" if rid is not None else " ORDER BY id"), *([rid] if rid is not None else []))
    return [dict(zip(keys, x)) for x in r]


def add_sug(env, status="DECIDED", sd="actioned", sr="warning", fd="actioned", fr="warning", agreed=True, by="9003", secs=60,
            warnings=(), age_days=0, report_id=4):
    """review.suggestion に 1 行を直接入れる(統計の前提データ)。"""
    execute(env, "INSERT INTO review.suggestion (report_id, created_at, created_by, status, suggested_decision, suggested_resolution,"
                 " checks, precedents, warnings, final_decision, final_resolution, agreed, decided_at, decided_by)"
                 " VALUES (%s, now() - make_interval(days => %s), 'seed', %s, %s, %s, '[]', '[]', %s, %s, %s, %s,"
                 " CASE WHEN %s::int IS NULL THEN NULL ELSE now() - make_interval(days => %s) + make_interval(secs => %s::int) END, %s)",
            report_id, age_days, status, sd, sr, list(warnings), fd, fr, agreed, secs, age_days, secs, by)


def stats(env, headers=STAFF, days=None):
    return env.review.get("/api/review/stats", headers=headers, params={} if days is None else {"days": days})


@contextlib.contextmanager
def audit(caplog, name="audit.player"):
    """監査ロガーは propagate=False なので、caplog のハンドラーを直接つなぐ。"""
    lg = logging.getLogger(name)
    lg.addHandler(caplog.handler)
    try:
        yield lambda: [r.getMessage() for r in caplog.records if r.name == name]
    finally:
        lg.removeHandler(caplog.handler)


def rejects(env, exc, sql, *args):
    with pytest.raises(exc):
        execute(env, sql, *args)


def blocked(lock_sql, calls, wait=1.5):
    """別の接続で行ロックを握ったまま calls を並行に走らせ、ロックを離して結果を集める(同時に届いた状況を作る)。"""
    conn = psycopg.connect(URL)
    out = [None] * len(calls)
    try:
        conn.execute(lock_sql)

        def work(i):
            try:
                out[i] = calls[i]()
            except Exception as e:  # noqa: BLE001
                out[i] = e
        ts = [threading.Thread(target=work, args=(i,)) for i in range(len(calls))]
        for t in ts:
            t.start()
        time.sleep(wait)
        alive = [t.is_alive() for t in ts]
        conn.commit()
        for t in ts:
            t.join(30)
    finally:
        conn.close()
    return out, alive
