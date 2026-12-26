"""規則テストの共通の道具(土台 conftest.py · fakes.py の上に載せるだけ — 振る舞いは作り替えない)。"""
from __future__ import annotations

import contextlib
import logging
import threading
import time

import psycopg
from fastapi.testclient import TestClient

from conftest import PLAYER4, STAFF, URL, rows
from domain_rag.player_app import create_app as player_app

P1 = {"User-Role": "PLAYER", "User-Id": "1"}
P2 = {"User-Role": "PLAYER", "User-Id": "2"}
P3 = {"User-Role": "PLAYER", "User-Id": "3"}
NOTE = "判定の根拠を十分な長さで書いたメモです。"
REASON = "お客様からの申し出により返金する。"
TX_KEYS = {"transactionId", "storeItemId", "amount", "currency", "status", "entitlementId"}


def buy(env, item=3, key="key-0000-0001", headers=PLAYER4, method="credit_card", client=None, **extra):
    return (client or env.player).post("/api/player/purchases", json={"storeItemId": item, "paymentMethod": method, **extra},
                                       headers={**headers, "Idempotency-Key": key})


def confirm(env, tx_id, headers=PLAYER4):
    return env.player.post(f"/api/player/purchases/{tx_id}/confirm", headers=headers)


def refund(env, tx_id, headers=STAFF, reason=REASON, client=None):
    return (client or env.player).post(f"/api/player/transactions/{tx_id}/refund", json={"reason": reason}, headers=headers)


def tx_status(env, tx_id):
    r = rows(env, "SELECT status FROM player.transactions WHERE id = %s", tx_id)
    return r[0][0] if r else None


def tx_count(env):
    return rows(env, "SELECT count(*) FROM player.transactions")[0][0]


def ents(env, player, item):
    return rows(env, "SELECT id, transaction_id, acquisition_type, revoked_at FROM player.entitlements"
                     " WHERE player_id = %s AND store_item_id = %s ORDER BY id", player, item)


def pending_buy(env, item=3, key="key-pend-0001", headers=PLAYER4, method="credit_card"):
    """請求は成立したが応答が失われた購入 → pending。決済 ID を返す。"""
    env.gateway.lose_response = True
    r = buy(env, item=item, key=key, headers=headers, method=method)
    env.gateway.lose_response = False
    assert r.status_code == 202, r.text
    return r.json()["transactionId"]


@contextlib.contextmanager
def audit(caplog, name="audit.player"):
    """監査ロガー(propagate=False)の記録を caplog で受ける。yield した関数が、このブロックに入ってからのメッセージの一覧を返す。"""
    lg = logging.getLogger(name)
    added = caplog.handler not in lg.handlers
    if added:
        lg.addHandler(caplog.handler)
    start = len(caplog.records)
    try:
        yield lambda: [r.getMessage() for r in caplog.records[start:] if r.name == name]
    finally:
        if added:
            lg.removeHandler(caplog.handler)


def new_client(env):
    """同じ DB · 同じゲートウェイの代役につながる player サービスのクライアントをもう 1 つ(スレッドごとに使う)。"""
    return TestClient(player_app(env.s, pool=env.pool, gateway=env.gateway))


def wait_blocked(n, timeout=15.0):
    """n 個のセッションが行ロック待ちになるまで待つ。"""
    with psycopg.connect(URL, autocommit=True) as c:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                            " AND wait_event_type = 'Lock'").fetchone()[0]
            if got >= n:
                return
            time.sleep(0.05)
    raise AssertionError(f"ロック待ちのセッションが {n} 個にならなかった")


def in_thread(fn):
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=run)
    t.start()
    return t, box


def new_report(env, reporter=1, reported=3, title=2, reason="harassment", detail="対戦後のメッセージで暴言を繰り返し送られた。",
               status="open", created_at=None, resolution=None, note=None):
    decided = status in ("actioned", "dismissed")
    with env.pool.connection() as c:
        rid = c.execute(
            "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by,"
            " reviewed_at, resolution, resolution_note) VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s::timestamptz, now()), %s,"
            " CASE WHEN %s THEN now() END, %s, %s) RETURNING id",
            (reporter, reported, title, reason, detail, status, created_at, 9001 if decided else None, decided, resolution,
             note if note is not None else ("メッセージ履歴で侮辱的な表現を確認したため警告とした。" if decided else None))).fetchone()[0]
        c.commit()
    return rid


def seed_bulk(env, username, n):
    """プレイヤー 1 人に、所有権 · 決済 · サブスクリプション · 受けた通報 · トロフィーを n 件ずつ。g が大きいほど新しい。"""
    out = {"items": [], "reports": [], "trophies": []}
    with env.pool.connection() as c:
        pid = c.execute("INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', 'active') RETURNING id",
                        (username,)).fetchone()[0]
        tid = c.execute("INSERT INTO player.titles (title_name, platform) VALUES (%s, 'PS5') RETURNING id",
                        (f"{username}-title",)).fetchone()[0]
        for g in range(1, n + 1):
            ts = f"2026-01-01 00:00:30+00"
            item = c.execute("INSERT INTO player.store_items (title_id, item_type, price, currency, item_name)"
                             " VALUES (%s, 'dlc', %s, 'JPY', %s) RETURNING id", (tid, 100 + g, f"{username}-item-{g:03d}")).fetchone()[0]
            c.execute("INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at)"
                      " VALUES (%s, %s, 'giveaway', %s::timestamptz + make_interval(hours => %s))", (pid, item, ts, g))
            c.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                      " VALUES (%s, %s, %s, 'JPY', 'wallet', 'failed', %s::timestamptz + make_interval(hours => %s))",
                      (pid, item, 100 + g, ts, g))
            c.execute("INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status)"
                      " VALUES (%s, %s, date '2020-01-01' + %s::int, false, 'expired')", (pid, item, g))
            rid = c.execute("INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status, created_at)"
                            " VALUES (1, %s, %s, 'spam', %s, 'open', %s::timestamptz + make_interval(hours => %s)) RETURNING id",
                            (pid, tid, f"bulk detail {g}", ts, g)).fetchone()[0]
            tr = c.execute("INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (%s, %s, 'bronze') RETURNING id",
                           (tid, f"{username}-trophy-{g:03d}")).fetchone()[0]
            c.execute("INSERT INTO player.player_trophies (player_id, trophy_id, earned_at)"
                      " VALUES (%s, %s, %s::timestamptz + make_interval(hours => %s))", (pid, tr, ts, g))
            out["items"].append(f"{username}-item-{g:03d}")
            out["reports"].append(rid)
            out["trophies"].append(f"{username}-trophy-{g:03d}")
        c.commit()
    out["player_id"], out["title_id"] = pid, tid
    return out


def lookup(env, name, username, title=None, headers=STAFF):
    body = {"username": username}
    if title is not None:
        body["title"] = title
    return env.player.post(f"/api/player/lookups/{name}", json=body, headers=headers)


LOOKUPS = ("entitlements", "transactions", "subscriptions", "reports_against", "trophies")
# 各照会の「新しい順」を決める日時の列 · 行を見分ける列
DATE_COL = {"entitlements": 3, "transactions": 6, "subscriptions": 2, "reports_against": 5, "trophies": 3}
NAME_COL = {"entitlements": 0, "transactions": 0, "subscriptions": 0, "reports_against": 0, "trophies": 1}


# ---- 審査アシスト ----
def suggest(env, rid=4, headers=STAFF):
    return env.review.post(f"/api/review/reports/{rid}/suggestion", headers=headers)


def rdecide(env, rid=4, decision="actioned", resolution="warning", note=NOTE, headers=STAFF):
    body = {"decision": decision, "note": note}
    if resolution is not None:
        body["resolution"] = resolution
    return env.review.post(f"/api/review/reports/{rid}/decision", json=body, headers=headers)


def pdecide(env, rid=4, decision="actioned", resolution="warning", note=NOTE, headers=STAFF, client=None):
    body = {"decision": decision, "note": note}
    if resolution is not None:
        body["resolution"] = resolution
    return (client or env.player).post(f"/api/player/reports/{rid}/decision", json=body, headers=headers)


SUGG_COLS = ("id", "report_id", "created_at", "created_by", "status", "suggested_decision", "suggested_resolution", "note",
             "checks", "precedents", "warnings", "model", "final_decision", "final_resolution", "agreed", "decided_at", "decided_by")


def suggestions(env, report_id=None):
    sql = "SELECT " + ", ".join(SUGG_COLS) + " FROM review.suggestion"
    r = rows(env, sql + " WHERE report_id = %s ORDER BY id", report_id) if report_id is not None else rows(env, sql + " ORDER BY id")
    return [dict(zip(SUGG_COLS, x)) for x in r]


def ins_suggestion(env, status, sd=None, sr=None, fd=None, fr=None, agreed=None, days_ago=0, decided_after_s=None,
                   warnings=(), by=None, report_id=4):
    """統計の前提にする提案の記録を直接入れる。"""
    with env.pool.connection() as c:
        c.execute(
            "INSERT INTO review.suggestion (report_id, created_at, created_by, status, suggested_decision, suggested_resolution, note,"
            " checks, precedents, warnings, model, final_decision, final_resolution, agreed, decided_at, decided_by)"
            " VALUES (%s, now() - make_interval(days => %s) - interval '1 hour', 'seed', %s, %s, %s, 'n', '[]', '[]', %s, NULL, %s, %s, %s,"
            " now() - make_interval(days => %s) - interval '1 hour' + make_interval(secs => %s::float8), %s)",
            (report_id, days_ago, status, sd, sr, list(warnings), fd, fr, agreed, days_ago, decided_after_s, by))
        c.commit()


def stats(env, headers=STAFF, **params):
    return env.review.get("/api/review/stats", params=params, headers=headers)
