import threading
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from conftest import URL
from domain_rag.config import load_sources
from h_b03 import ADMIN, PLAYER4, STAFF, add_report, audit, buy, ents, execute, msgs, player, rows, tx_row  # noqa: F401

REASON = "テストのための返金である。"


def refund(env, tx, reason=REASON, headers=STAFF):
    return env.player.post(f"/api/player/transactions/{tx}/refund", json={"reason": reason}, headers=headers)


def test_rule_75(env):
    """返金は User-Role に CS または ADMIN を含む者だけができ(プレイヤー自身はできない)、そうでなければ 403 になる"""
    tx = buy(env).json()["transactionId"]
    for h in (PLAYER4, {"User-Role": "PLAYER", "User-Id": "9003"}, {"User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}, {}):
        assert refund(env, tx, headers=h).status_code == 403, h
    assert tx_row(env, tx)[0] == "completed" and ents(env, tx)[0][4] is None and env.gateway.charges[f"tx-{tx}"] == "approved"
    assert refund(env, tx, headers=STAFF).status_code == 200
    tx2 = buy(env, item=5, key="key-00000002").json()["transactionId"]
    assert refund(env, tx2, headers=ADMIN).status_code == 200
    assert tx_row(env, tx)[0] == tx_row(env, tx2)[0] == "refunded"


def test_rule_76(env):
    """返金は User-Id が数字(社員番号)でないとき 400 で拒否される"""
    tx = buy(env).json()["transactionId"]
    for uid in ("abc", "emp9003", "9003x", None):
        h = {"User-Role": "CS", **({"User-Id": uid} if uid else {})}
        assert refund(env, tx, headers=h).status_code == 400, uid
    assert tx_row(env, tx)[0] == "completed" and env.gateway.charges[f"tx-{tx}"] == "approved"
    assert refund(env, tx).status_code == 200


def test_rule_77(env):
    """返金の reason は 10〜500 文字でなければ拒否される"""
    tx = buy(env).json()["transactionId"]
    tx2 = buy(env, item=5, key="key-00000002").json()["transactionId"]
    for bad in ("あ" * 9, "", "あ" * 501):
        assert refund(env, tx, reason=bad).status_code == 422
    assert env.player.post(f"/api/player/transactions/{tx}/refund", json={}, headers=STAFF).status_code == 422
    assert tx_row(env, tx)[0] == "completed" and env.gateway.charges[f"tx-{tx}"] == "approved"
    assert refund(env, tx, reason="あ" * 10).status_code == 200
    assert refund(env, tx2, reason="あ" * 500).status_code == 200


def test_rule_78(env):
    """返金する取引が存在しないとき 404 TRANSACTION_NOT_FOUND になる"""
    r = refund(env, 999999)
    assert r.status_code == 404 and r.json() == {"code": "TRANSACTION_NOT_FOUND"}


def test_rule_79(env):
    """返金できるのは status が completed の取引だけで、pending / failed / refunded の取引は 409 NOT_REFUNDABLE になる"""
    env.gateway.down = True
    p = buy(env, item=4, key="key-00000001").json()["transactionId"]
    env.gateway.down = False
    f = buy(env, item=5, key="key-00000002", method="declined_card").json()["transactionId"]
    c = buy(env, item=6, key="key-00000003").json()["transactionId"]
    assert (tx_row(env, p)[0], tx_row(env, f)[0], tx_row(env, c)[0]) == ("pending", "failed", "completed")
    snapshot = dict(env.gateway.charges)
    for tx in (p, f, 2, 3):           # 2 = サンプルの refunded、3 = サンプルの failed
        before = tx_row(env, tx)
        r = refund(env, tx)
        assert r.status_code == 409 and r.json() == {"code": "NOT_REFUNDABLE"}, tx
        assert tx_row(env, tx) == before
    assert env.gateway.charges == snapshot
    r = refund(env, c)
    assert r.status_code == 200 and r.json()["status"] == "refunded"
    r = refund(env, c)
    assert r.status_code == 409 and r.json() == {"code": "NOT_REFUNDABLE"}
    assert refund(env, 1).status_code == 200      # サンプルの completed


def test_rule_80(env):
    """返金でゲートウェイが応答しないか失敗したとき、取引と所有権は変えずに 503 GATEWAY_UNAVAILABLE を返す"""
    tx = buy(env).json()["transactionId"]
    before = (tx_row(env, tx), ents(env, tx))
    env.gateway.down = True
    for _ in range(2):
        r = refund(env, tx)
        assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
        assert (tx_row(env, tx), ents(env, tx)) == before
    assert before[0][0] == "completed" and before[1][0][4] is None
    env.gateway.down = False
    assert refund(env, tx).status_code == 200


def test_rule_81(env):
    """ゲートウェイの返金が成功した後、取引は completed から refunded になり、その取引に紐づく有効な所有権に revoked_at が入る"""
    tx = buy(env).json()["transactionId"]
    other = buy(env, item=5, key="key-00000002").json()["transactionId"]
    t0 = datetime.now(timezone.utc)
    r = refund(env, tx)
    assert r.status_code == 200 and r.json()["status"] == "refunded" and r.json()["transactionId"] == tx
    assert env.gateway.charges[f"tx-{tx}"] == "refunded"
    assert tx_row(env, tx)[0] == "refunded"
    e = ents(env, tx)
    assert len(e) == 1 and e[0][4] is not None and abs(e[0][4] - t0) < timedelta(seconds=10)     # 削除されず revoked_at が入る
    assert tx_row(env, other)[0] == "completed" and ents(env, other)[0][4] is None                # 他の取引の所有権はそのまま
    assert rows(env, "SELECT count(*) FROM player.player_library WHERE player_id = 4 AND store_item_id = 4")[0][0] == 0
    # サンプルの completed(player 1 · 取引 1)。無料配布の所有権(取引なし)は取り消されない
    assert refund(env, 1).status_code == 200
    assert rows(env, "SELECT id, revoked_at IS NOT NULL FROM player.entitlements WHERE player_id = 1 ORDER BY id") == [(1, True), (3, False)]


def test_rule_82(env):
    """返金が重なったとき、取引を completed から refunded に更新できた 1 回だけが所有権を取り消す"""
    # (1) 同時に 2 回
    tx = buy(env).json()["transactionId"]
    barrier = threading.Barrier(4)
    out = []

    def run():
        barrier.wait()
        out.append(refund(env, tx).status_code)
    ts = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert set(out) <= {200, 409} and 200 in out
    e = ents(env, tx)
    assert tx_row(env, tx)[0] == "refunded" and len(e) == 1 and e[0][4] is not None
    # (2) 先行の返金が取引を refunded にした(未コミット)ところへ重なった返金: 更新できなかった側は所有権に触らない
    tx2 = buy(env, item=5, key="key-00000002").json()["transactionId"]
    res = {}
    with psycopg.connect(URL) as c:
        c.execute("UPDATE player.transactions SET status = 'refunded' WHERE id = %s AND status = 'completed'", (tx2,))
        t = threading.Thread(target=lambda: res.setdefault("r", refund(env, tx2)))
        t.start()
        t.join(1.0)
        assert t.is_alive()              # 取引の行ロックを待っている
        c.commit()                       # 先行側は(まだ)所有権を取り消していない
        t.join(10)
    assert tx_row(env, tx2)[0] == "refunded"
    assert ents(env, tx2)[0][4] is None  # 負けた側は所有権を取り消していない


def test_rule_83(env, audit):
    """返金が成功したとき、取引 id・実行者の User-Id・理由(改行を除き先頭 200 文字)を監査ログに残す"""
    tx = buy(env).json()["transactionId"]
    audit.clear()
    assert refund(env, 999999).status_code == 404
    assert refund(env, tx, headers=PLAYER4).status_code == 403
    env.gateway.down = True
    assert refund(env, tx).status_code == 503
    env.gateway.down = False
    assert msgs(audit) == []
    reason = "一行目の理由である。\n二行目\n" + "長" * 300
    assert refund(env, tx, reason=reason).status_code == 200
    assert msgs(audit) == [f"refund tx={tx} by=9003 reason=" + reason.replace("\n", " ")[:200]]
    assert "\n" not in msgs(audit)[0]
    assert refund(env, tx).status_code == 409
    assert len(msgs(audit)) == 1
    tx2 = buy(env, item=5, key="key-00000002").json()["transactionId"]
    assert refund(env, tx2, headers=ADMIN).status_code == 200
    assert msgs(audit)[-1] == f"refund tx={tx2} by=9001 reason={REASON}"


def test_rule_84(env, audit):
    """返金の理由は監査ログにだけ残り、取引のレコードには保存されない"""
    tx = buy(env).json()["transactionId"]
    reason = "UNIQUE-REFUND-REASON-MARKER による返金。"
    assert refund(env, tx, reason=reason).status_code == 200
    assert any(reason in m for m in msgs(audit))
    assert "UNIQUE-REFUND-REASON-MARKER" not in rows(env, "SELECT t::text FROM player.transactions t WHERE id = %s", tx)[0][0]
    # player スキーマのどのテーブルにも残っていない
    for (t,) in rows(env, "SELECT tablename FROM pg_tables WHERE schemaname = 'player'"):
        assert rows(env, f"SELECT count(*) FROM player.{t} x WHERE x::text LIKE '%%UNIQUE-REFUND-REASON-MARKER%%'")[0][0] == 0, t


def test_rule_85(env):
    """所有ライブラリ(player_library)には取り消されていない所有権だけが現れる"""
    lib = rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2")
    assert lib == [(1, 1), (1, 6)]                 # player 2 の取り消し済み(item 4)は現れない
    assert lib == rows(env, "SELECT player_id, store_item_id FROM player.entitlements WHERE revoked_at IS NULL ORDER BY 1, 2")
    tx = buy(env).json()["transactionId"]
    assert (4, 4) in rows(env, "SELECT player_id, store_item_id FROM player.player_library")
    assert refund(env, tx).status_code == 200
    assert (4, 4) not in rows(env, "SELECT player_id, store_item_id FROM player.player_library")
    execute(env, "UPDATE player.entitlements SET revoked_at = now() WHERE id = 3")
    assert rows(env, "SELECT player_id, store_item_id FROM player.player_library") == [(1, 1)]


def _violates(env, exc, sql, *args):
    with pytest.raises(exc):
        execute(env, sql, *args)


CHECK, UNIQUE = psycopg.errors.CheckViolation, psycopg.errors.UniqueViolation


def test_rule_86(env):
    """プレイヤーの username は一意で、status は active / suspended / banned / closed のいずれかである"""
    _violates(env, UNIQUE, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_01', 'US', 'active')")
    _violates(env, UNIQUE, "UPDATE player.players SET username = 'sample_player_02' WHERE id = 1")
    for i, s in enumerate(("active", "suspended", "banned", "closed")):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)", f"new_player_{i}", s)
    for s in ("deleted", "ACTIVE", "", "pending"):
        _violates(env, CHECK, "INSERT INTO player.players (username, region, status) VALUES ('another_one', 'JP', %s)", s)
    _violates(env, CHECK, "UPDATE player.players SET status = 'frozen' WHERE id = 1")


def test_rule_87(env):
    """ストア商品の item_type は game / dlc / subscription / currency のいずれかで、price は 0 以上である"""
    for t in ("game", "dlc", "subscription", "currency"):
        execute(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, 0, 'JPY', 'x')", t)
    for t in ("bundle", "GAME", "", "theme"):
        _violates(env, CHECK, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, 100, 'JPY', 'x')", t)
    _violates(env, CHECK, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', -0.01, 'JPY', 'x')")
    _violates(env, CHECK, "UPDATE player.store_items SET price = -1 WHERE id = 1")
    execute(env, "UPDATE player.store_items SET price = 0 WHERE id = 1")


def test_rule_88(env):
    """取引の status は pending / completed / failed / refunded のいずれかである"""
    for i, s in enumerate(("pending", "completed", "failed", "refunded")):
        execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (4, %s, 1, 'JPY', 'wallet', %s)", i + 1, s)
    for s in ("cancelled", "PENDING", "", "approved", "declined"):
        _violates(env, CHECK, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (4, 6, 1, 'JPY', 'wallet', %s)", s)
    _violates(env, CHECK, "UPDATE player.transactions SET status = 'void' WHERE id = 1")


def test_rule_89(env):
    """所有権の acquisition_type は purchase / subscription / giveaway のいずれかである"""
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at) VALUES (4, 3, 3, 'purchase', now())")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 1, 'subscription', now())")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 2, 'giveaway', now())")
    for t in ("gift", "PURCHASE", "", "trial"):
        _violates(env, CHECK, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at) VALUES (4, 5, 3, %s, now())", t)
    _violates(env, CHECK, "UPDATE player.entitlements SET acquisition_type = 'rental' WHERE id = 1")


def test_rule_90(env):
    """サブスクリプションの status は active / cancelled / expired のいずれかである"""
    for s in ("active", "cancelled", "expired"):
        execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, %s)", s)
    for s in ("paused", "ACTIVE", "", "pending"):
        _violates(env, CHECK, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, %s)", s)
    _violates(env, CHECK, "UPDATE player.subscriptions SET status = 'trial' WHERE id = 1")


def test_rule_91(env):
    """トロフィーの rarity は bronze / silver / gold / platinum のいずれかである"""
    for s in ("bronze", "silver", "gold", "platinum"):
        execute(env, "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)", s)
    for s in ("diamond", "GOLD", "", "copper"):
        _violates(env, CHECK, "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)", s)
    _violates(env, CHECK, "UPDATE player.trophies SET rarity = 'ultra' WHERE id = 1")


def test_rule_92(env):
    """同じプレイヤーが同じトロフィーを 2 回獲得した記録は作れない"""
    _violates(env, UNIQUE, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 2, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 3, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, now())")
    _violates(env, UNIQUE, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, '2020-01-01')")
    assert rows(env, "SELECT count(*) FROM player.player_trophies WHERE player_id = 1 AND trophy_id = 2")[0][0] == 1


def test_rule_93(env):
    """セーブデータはプレイヤー・タイトル・スロットの組ごとに 1 件だけである"""
    _violates(env, UNIQUE, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (1, 1, 1, 'other/key', now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (1, 1, 2, 'k', now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (1, 2, 1, 'k', now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (2, 1, 1, 'k', now())")
    _violates(env, UNIQUE, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (2, 1, 1, 'k2', now())")
    assert rows(env, "SELECT count(*) FROM player.save_data WHERE player_id = 1 AND title_id = 1 AND save_slot = 1")[0][0] == 1


def test_rule_94(env):
    """フレンド関係は申請者と相手の組ごとに 1 件で、自分自身とは結べず、status は pending / accepted / blocked のいずれかである"""
    _violates(env, UNIQUE, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (1, 2, 'pending')")
    _violates(env, UNIQUE, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (4, 1, 'blocked')")
    _violates(env, CHECK, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 2, 'pending')")
    for s in ("rejected", "ACCEPTED", "", "friends"):
        _violates(env, CHECK, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 3, %s)", s)
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 3, 'pending')")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 4, 'accepted')")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (3, 4, 'blocked')")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 1, 'pending')")   # 逆向きは別の組(方向を持つ)
    _violates(env, CHECK, "UPDATE player.friendships SET status = 'x' WHERE requester_id = 1 AND addressee_id = 2")


DENIED = psycopg.errors.InsufficientPrivilege


def _tables(env):
    return sorted(r[0] for r in rows(env, "SELECT tablename FROM pg_tables WHERE schemaname = 'player'"))


def _allowed(conn, sql, args=()):
    """player_service として実行し、権限で通ったかどうかを返す(変更は取り消す)。権限以外の失敗はそのまま上げる。"""
    try:
        conn.execute(sql, args)
        return True
    except DENIED:
        return False
    finally:
        conn.rollback()


def test_rule_95(env, service_conn):
    """サービス用ロール player_service は player スキーマの全テーブルを読めるが、行の削除はどのテーブルにもできない"""
    tables = _tables(env)
    assert {"players", "titles", "store_items", "transactions", "entitlements", "subscriptions", "trophies", "player_trophies",
            "save_data", "friendships", "game_sessions", "reports"} <= set(tables)
    for t in tables:
        assert _allowed(service_conn, f"SELECT * FROM player.{t}"), t
        assert not _allowed(service_conn, f"DELETE FROM player.{t}"), t
        assert not _allowed(service_conn, f"DELETE FROM player.{t} WHERE false"), t
        assert not _allowed(service_conn, f"TRUNCATE player.{t} CASCADE"), t
    assert service_conn.execute("SELECT count(*) FROM player.players").fetchone()[0] == 4


def _updatable(env, conn, table):
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = %s", table)]
    assert cols
    return {c for c in cols if _allowed(conn, f"UPDATE player.{table} SET {c} = {c}")}


def test_rule_96(env, service_conn):
    """player_service が通報について更新できるのは status・reviewed_by・reviewed_at・resolution・resolution_note の列だけで、通報の作成や本文の書き換えはできない"""
    assert _updatable(env, service_conn, "reports") == {"status", "reviewed_by", "reviewed_at", "resolution", "resolution_note"}
    assert not _allowed(service_conn, "UPDATE player.reports SET detail = 'x' WHERE id = 4")
    assert not _allowed(service_conn, "UPDATE player.reports SET reason = 'x', status = 'open' WHERE id = 4")
    assert not _allowed(service_conn, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")
    service_conn.execute("UPDATE player.reports SET status = 'actioned', reviewed_by = 9003, reviewed_at = now(), resolution = 'warning',"
                         " resolution_note = 'ok' WHERE id = 4")
    assert service_conn.execute("SELECT status, detail FROM player.reports WHERE id = 4").fetchone() == ("actioned", "協力プレイ中に何度もわざと味方を妨害された。")
    service_conn.rollback()


def test_rule_97(env, service_conn):
    """player_service が行を追加できるのは transactions と entitlements だけで、更新できるのは transactions.status と entitlements.revoked_at だけである(金額やプレイヤー情報は書き換えられない)"""
    inserts = {
        "players": "INSERT INTO player.players (username, region, status) VALUES ('svc_new', 'JP', 'active')",
        "titles": "INSERT INTO player.titles (title_name, platform) VALUES ('x', 'PS5')",
        "store_items": "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', 1, 'JPY', 'x')",
        "transactions": "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (4, 4, 1, 'JPY', 'wallet', 'pending')",
        "entitlements": "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 4, 'giveaway', now())",
        "subscriptions": "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, 'active')",
        "trophies": "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', 'gold')",
        "player_trophies": "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (4, 1, now())",
        "save_data": "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (4, 1, 1, 'k', now())",
        "friendships": "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 4, 'pending')",
        "game_sessions": "INSERT INTO player.game_sessions (title_id, server_region, started_at) VALUES (1, 'x', now())",
        "game_sessions_default": "INSERT INTO player.game_sessions_default (title_id, server_region, started_at) VALUES (1, 'x', now())",
        "reports": "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')",
        "schema_migrations": "INSERT INTO player.schema_migrations (name) VALUES ('zzz')",
    }
    tables = _tables(env)
    assert set(tables) == set(inserts)
    can_insert = {t for t in tables if _allowed(service_conn, inserts[t])}
    assert can_insert == {"transactions", "entitlements"}
    can_update = {(t, c) for t in tables if t != "reports" for c in _updatable(env, service_conn, t)}     # 通報の判定列は規則 96
    assert can_update == {("transactions", "status"), ("entitlements", "revoked_at")}
    for sql in ("UPDATE player.transactions SET amount = 0 WHERE id = 1", "UPDATE player.transactions SET currency = 'USD' WHERE id = 1",
                "UPDATE player.transactions SET player_id = 2 WHERE id = 1", "UPDATE player.transactions SET created_at = now() WHERE id = 1",
                "UPDATE player.players SET status = 'active' WHERE id = 3", "UPDATE player.players SET username = 'x' WHERE id = 3",
                "UPDATE player.store_items SET price = 0 WHERE id = 1", "UPDATE player.entitlements SET player_id = 4 WHERE id = 1"):
        assert not _allowed(service_conn, sql), sql
    assert _allowed(service_conn, "UPDATE player.transactions SET status = 'refunded' WHERE id = 1")
    assert _allowed(service_conn, "UPDATE player.entitlements SET revoked_at = now() WHERE id = 1")


def _docs(env, view):
    return {r[0]: (r[1], r[2]) for r in rows(env, f"SELECT doc_key, title, body FROM player.{view}")}


def test_rule_98(env):
    """RAG に公開する通報事例(rag_report_docs)は、status が actioned または dismissed の判定済みの通報だけである"""
    add_report(env, 500, status="reviewing")
    add_report(env, 501, status="open")
    add_report(env, 502, status="actioned", resolution="warning", note="n")
    add_report(env, 503, status="dismissed", note="n")
    assert set(_docs(env, "rag_report_docs")) == {"report/1", "report/2", "report/3", "report/502", "report/503"}
    decided = {f"report/{r[0]}" for r in rows(env, "SELECT id FROM player.reports WHERE status IN ('actioned', 'dismissed')")}
    assert set(_docs(env, "rag_report_docs")) == decided
    execute(env, "UPDATE player.reports SET status = 'actioned', reviewed_at = now(), resolution = 'warning' WHERE id = 501")
    assert "report/501" in _docs(env, "rag_report_docs") and "report/500" not in _docs(env, "rag_report_docs")


def test_rule_99(env):
    """RAG に公開する通報事例には理由・判定・措置・対象タイトル・審査日・通報内容・判定の根拠だけを含め、通報者・被通報者・審査担当者は含めない"""
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = 'rag_report_docs' ORDER BY ordinal_position")]
    assert cols == ["doc_key", "title", "body"]
    execute(env, "UPDATE player.reports SET reviewed_by = 987654321 WHERE id = 1")
    docs = _docs(env, "rag_report_docs")
    title, body = docs["report/1"]
    assert title == "通報事例 #1 — cheating"
    assert body.split("\n\n## ")[0].splitlines() == ["- 理由の分類: cheating", "- 判定: 措置あり", "- 措置: 7day_suspension", "- 対象タイトル: ネオン・ドリフト", "- 審査日: 2026-05-03"]
    sections = [s.split("\n", 1)[0] for s in body.split("\n## ")[1:]]
    assert sections == ["通報内容", "判定の根拠"]
    assert "コースの壁をすり抜けて" in body and "サーバー側の走行ログ" in body
    for key, (t, b) in docs.items():
        labels = [ln.split(":")[0] for ln in b.splitlines() if ln.startswith("- ")]
        assert set(labels) <= {"- 理由の分類", "- 判定", "- 措置", "- 対象タイトル", "- 審査日"}, key
        assert [s.split("\n", 1)[0] for s in b.split("\n## ")[1:]] == ["通報内容", "判定の根拠"]
        for leak in ("sample_player", "9001", "9002", "987654321", "reporter", "reported"):
            assert leak not in t + b, (key, leak)
    usage = {r[0] for r in rows(env, "SELECT table_name FROM information_schema.view_table_usage WHERE view_schema = 'player' AND view_name = 'rag_report_docs'")}
    assert usage == {"reports", "titles"}        # players を参照していない


def _search(env, roles, sources=None, q="ランキング 不正 cheating 協力 星降る王国 追加シナリオ"):
    body = {"question": q, "topK": 50}
    if sources is not None:
        body["sources"] = sources
    r = env.search.post("/api/rag/search", json=body, headers={"User-Role": roles} if roles is not None else {})
    assert r.status_code == 200
    return {h["source"] for h in r.json()["hits"]}


def test_rule_100(review):
    """通報事例のソース gns-reports は CS ロールにだけ検索を許す(タイトル・ストアのソースにはロール制限がない)"""
    env = review
    src = {s.name: s for s in load_sources(env.s.sources_file)}
    assert src["gns-reports"].allowed_roles == ("CS",) and src["gns-titles"].allowed_roles == () and src["gns-store"].allowed_roles == ()
    stored = dict(rows(env, "SELECT source, array_agg(DISTINCT allowed_roles::text) FROM drag.document GROUP BY source"))
    assert stored["gns-reports"] == ["{CS}"] and stored["gns-titles"] == ["{}"] and stored["gns-store"] == ["{}"]
    assert _search(env, "CS", ["gns-reports"]) == {"gns-reports"}
    assert _search(env, "ROLE_CS,PLAYER", ["gns-reports"]) == {"gns-reports"}
    for roles in (None, "", "PLAYER", "HR", "ROLE_USER", "CSX", "ADMIN"):
        assert _search(env, roles, ["gns-reports"]) == set(), roles
        assert "gns-reports" not in _search(env, roles), roles
        assert _search(env, roles, ["gns-titles"]) == {"gns-titles"}, roles
        assert _search(env, roles, ["gns-store"]) == {"gns-store"}, roles
    assert {"gns-reports", "gns-titles", "gns-store"} <= _search(env, "CS")


def test_rule_101(review):
    """gns-reports の allowed_roles には ADMIN が含まれないため、ADMIN ロールだけの利用者は通報事例を検索できない"""
    env = review
    src = {s.name: s for s in load_sources(env.s.sources_file)}
    assert "ADMIN" not in src["gns-reports"].allowed_roles
    assert rows(env, "SELECT count(*) FROM drag.document WHERE source = 'gns-reports' AND 'ADMIN' = ANY(allowed_roles)")[0][0] == 0
    assert _search(env, "ADMIN", ["gns-reports"]) == set()
    assert _search(env, "ROLE_ADMIN", ["gns-reports"]) == set()
    assert "gns-reports" not in _search(env, "ADMIN")
    assert _search(env, "ADMIN", ["gns-reports"], q="cheating harassment 通報事例 判定の根拠") == set()
    assert _search(env, "ADMIN,CS", ["gns-reports"]) == {"gns-reports"}       # CS も持っていれば検索できる


def test_rule_102(env):
    """RAG に公開するタイトル文書とストア文書は titles・trophies・store_items の情報だけから作り、プレイヤー個人のデータは含めない"""
    usage = {}
    for v, t in rows(env, "SELECT view_name, table_name FROM information_schema.view_table_usage WHERE view_schema = 'player'"
                          " AND view_name IN ('rag_title_docs', 'rag_store_docs')"):
        usage.setdefault(v, set()).add(t)
    assert usage == {"rag_title_docs": {"titles", "trophies", "store_items"}, "rag_store_docs": {"store_items", "titles"}}
    src = {s.name: s for s in load_sources(env.s.sources_file)}
    assert "player.rag_title_docs" in src["gns-titles"].query and "player.rag_store_docs" in src["gns-store"].query
    titles, store = _docs(env, "rag_title_docs"), _docs(env, "rag_store_docs")
    assert set(titles) == {"title/1", "title/2", "title/3"} and set(store) == {f"store-item/{i}" for i in range(1, 10)}
    before = (titles, store)
    # プレイヤー個人のデータ(プレイヤー · 決済 · 所有権 · フレンド · セーブ · 通報 · 獲得トロフィー)を変えても文書は変わらない
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (77, 'leaky_player_77', 'ZZ', 'active')")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (77, 1, 424242, 'JPY', 'leakypay', 'completed')")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (77, 1, 'giveaway', now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (77, 1, now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (77, 1, 1, 'leaky/key', now())")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (77, 1, 'accepted')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (77, 7, '2026-01-01', true, 'active')")
    assert (_docs(env, "rag_title_docs"), _docs(env, "rag_store_docs")) == before
    for t, b in list(titles.values()) + list(store.values()):
        for leak in ("sample_player", "credit_card", "wallet", "sample/1/1/1"):
            assert leak not in t + b


def test_rule_103(env):
    """RAG 文書で値が NULL の項目(発売日・ジャンル・措置・対象タイトルなど)は行ごと省かれる"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, '空のタイトル', 'PS5')")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES (50, NULL, 'currency', 100, 'JPY', '説明のない商品')")
    add_report(env, 500, status="dismissed", title=None, resolution=None, note=None, detail=None)
    assert _docs(env, "rag_title_docs")["title/50"][1] == "- プラットフォーム: PS5"
    assert _docs(env, "rag_store_docs")["store-item/50"][1] == "- 種別: ウォレットチャージ\n- 価格: 100 JPY"
    assert _docs(env, "rag_report_docs")["report/500"][1] == "- 理由の分類: harassment\n- 判定: 措置なし(却下)\n- 審査日: 2026-06-21"
    # 値があるときは行が出る
    full = _docs(env, "rag_title_docs")["title/1"][1]
    assert "- 発売日: 2026年3月12日" in full and "- ジャンル: アクションRPG" in full and "## 概要" in full and "## トロフィー" in full
    assert "- 対象タイトル: " not in _docs(env, "rag_store_docs")["store-item/7"][1]
    assert "- 対象タイトル: 星降る王国" in _docs(env, "rag_store_docs")["store-item/1"][1]
    b3 = _docs(env, "rag_report_docs")["report/3"][1]
    assert not any(ln.startswith("- 措置:") for ln in b3.splitlines()) and "- 対象タイトル: 星降る王国" in b3
    for docs in (_docs(env, "rag_title_docs"), _docs(env, "rag_store_docs"), _docs(env, "rag_report_docs")):
        for _, b in docs.values():
            assert b is not None and "None" not in b and "NULL" not in b
            assert not any(ln.rstrip().endswith(":") for ln in b.splitlines())


def test_rule_104(env):
    """通報事例の文書では、status が actioned のとき「措置あり」、それ以外は「措置なし(却下)」と表示する"""
    add_report(env, 500, status="actioned", resolution="permanent_ban", note="n")
    add_report(env, 501, status="dismissed", note="n")
    docs = _docs(env, "rag_report_docs")
    status = dict(rows(env, "SELECT 'report/' || id, status FROM player.reports"))
    assert len(docs) == 5
    for key, (_, body) in docs.items():
        line = [ln for ln in body.splitlines() if ln.startswith("- 判定:")]
        assert line == ["- 判定: 措置あり" if status[key] == "actioned" else "- 判定: 措置なし(却下)"], key
    assert {status[k] for k in docs} == {"actioned", "dismissed"}
