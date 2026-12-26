"""規則 93〜124: DB の制約 · player_service の権限 · RAG に公開するビュー · ソースの設定。"""
import psycopg
import pytest
from psycopg import errors

from conftest import ADMIN, PLAYER4, STAFF, execute, rows
from domain_rag.config import Settings, load_sources
from domain_rag.ingest import Ingestor
from helpers import add_report, new_player

Check, Unique, FK, Denied = errors.CheckViolation, errors.UniqueViolation, errors.ForeignKeyViolation, errors.InsufficientPrivilege

TX = "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key) VALUES (%s, %s, 100, 'JPY', 'wallet', %s, %s)"
ENT = "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at) VALUES (%s, %s, %s, %s, now(), %s)"


def test_rule_93(env):
    """プレイヤーの username は重複できない"""
    with pytest.raises(Unique):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_01', 'US', 'active')")
    with pytest.raises(Unique):
        execute(env, "UPDATE player.players SET username = 'sample_player_01' WHERE id = 2")
    execute(env, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_99', 'US', 'active')")


def test_rule_94(env):
    """プレイヤーの status は active・suspended・banned・closed のいずれかでなければならない"""
    for i, s in enumerate(("active", "suspended", "banned", "closed")):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)", f"ok_{i}", s)
    for i, s in enumerate(("frozen", "ACTIVE", "", "deleted")):
        with pytest.raises(Check):
            execute(env, "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)", f"ng_{i}", s)
    with pytest.raises(Check):
        execute(env, "UPDATE player.players SET status = 'frozen' WHERE id = 1")
    with pytest.raises(errors.NotNullViolation):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES ('ng_null', 'JP', NULL)")


def test_rule_95(env):
    """ストア商品の item_type は game・dlc・subscription・currency のいずれかでなければならない"""
    for t in ("game", "dlc", "subscription", "currency"):
        execute(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, 1, 'JPY', 'x')", t)
    for t in ("bundle", "GAME", "", "theme"):
        with pytest.raises(Check):
            execute(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, 1, 'JPY', 'x')", t)
    with pytest.raises(Check):
        execute(env, "UPDATE player.store_items SET item_type = 'bundle' WHERE id = 1")


def test_rule_96(env):
    """ストア商品の price は 0 以上でなければならない"""
    execute(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', 0, 'JPY', 'free')")
    for p in ("-0.01", "-1", "-9999"):
        with pytest.raises(Check):
            execute(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', %s::numeric, 'JPY', 'x')", p)
    with pytest.raises(Check):
        execute(env, "UPDATE player.store_items SET price = -1 WHERE id = 1")


def test_rule_97(env):
    """取引の status は pending・completed・failed・refunded のいずれかでなければならない"""
    for i, s in enumerate(("pending", "completed", "failed", "refunded")):
        execute(env, TX, 4, 1 + i, s, None)
    for s in ("cancelled", "PENDING", "", "approved"):
        with pytest.raises(Check):
            execute(env, TX, 4, 6, s, None)
    with pytest.raises(Check):
        execute(env, "UPDATE player.transactions SET status = 'cancelled' WHERE id = 1")


def test_rule_98(env):
    """所有権の acquisition_type は purchase・subscription・giveaway のいずれかでなければならない"""
    execute(env, ENT, 4, 1, 3, "purchase", None)
    execute(env, ENT, 4, 2, None, "subscription", None)
    execute(env, ENT, 4, 3, None, "giveaway", None)
    for t in ("gift", "PURCHASE", "", "trial"):
        with pytest.raises(Check):
            execute(env, ENT, 4, 4, 3, t, None)
    with pytest.raises(Check):
        execute(env, "UPDATE player.entitlements SET acquisition_type = 'gift' WHERE id = 3")


def test_rule_99(env):
    """acquisition_type が purchase の所有権には transaction_id がなければならない"""
    with pytest.raises(Check):
        execute(env, ENT, 4, 1, None, "purchase", None)
    with pytest.raises(Check):
        execute(env, "UPDATE player.entitlements SET transaction_id = NULL WHERE id = 1")
    with pytest.raises(Check):
        execute(env, "UPDATE player.entitlements SET acquisition_type = 'purchase' WHERE id = 3")
    execute(env, ENT, 4, 1, 3, "purchase", None)
    execute(env, ENT, 4, 2, None, "giveaway", None)
    execute(env, ENT, 4, 3, None, "subscription", None)


def test_rule_100(env):
    """同じプレイヤー・同じ商品について、取り消されていない(revoked_at が NULL の)所有権は 1 件しか持てない"""
    with pytest.raises(Unique):
        execute(env, ENT, 1, 1, None, "giveaway", None)                  # プレイヤー 1 は商品 1 を持っている
    with pytest.raises(Unique):
        execute(env, ENT, 1, 6, 1, "purchase", None)
    execute(env, ENT, 1, 1, None, "giveaway", "2026-01-01 00:00+09")     # 取り消し済みなら何件でも
    execute(env, ENT, 1, 1, None, "giveaway", "2026-01-02 00:00+09")
    execute(env, ENT, 2, 4, None, "giveaway", None)                      # プレイヤー 2 の商品 4 は取り消し済みが 1 件あるだけ
    with pytest.raises(Unique):
        execute(env, ENT, 2, 4, None, "giveaway", None)
    with pytest.raises(Unique):
        execute(env, "UPDATE player.entitlements SET revoked_at = NULL WHERE id = 2")
    execute(env, ENT, 4, 1, None, "giveaway", None)                      # 別のプレイヤー · 別の商品は別枠
    execute(env, ENT, 1, 2, None, "giveaway", None)
    assert rows(env, "SELECT count(*) FROM (SELECT 1 FROM player.entitlements WHERE revoked_at IS NULL"
                     " GROUP BY player_id, store_item_id HAVING count(*) > 1) x")[0][0] == 0


def test_rule_101(env):
    """同じプレイヤー・同じ商品について、pending の取引は同時に 1 件しか存在できない"""
    execute(env, TX, 4, 2, "pending", None)
    with pytest.raises(Unique):
        execute(env, TX, 4, 2, "pending", None)
    with pytest.raises(Unique):
        execute(env, TX, 4, 2, "pending", "another-key-01")
    with pytest.raises(Unique):
        execute(env, "UPDATE player.transactions SET status = 'pending', store_item_id = 2 WHERE id = 3")
    execute(env, TX, 4, 2, "failed", None)                # pending でなければ何件でも
    execute(env, TX, 4, 2, "completed", None)
    execute(env, TX, 4, 3, "pending", None)               # 別の商品
    execute(env, TX, 2, 2, "pending", None)               # 別のプレイヤー
    execute(env, "UPDATE player.transactions SET status = 'failed' WHERE player_id = 4 AND store_item_id = 2 AND status = 'pending'")
    execute(env, TX, 4, 2, "pending", None)               # 前の pending が終われば次を作れる


def test_rule_102(env):
    """同じプレイヤーの取引で、NULL でない idempotency_key は重複できない"""
    execute(env, TX, 4, 2, "completed", "dup-key-0001")
    with pytest.raises(Unique):
        execute(env, TX, 4, 3, "failed", "dup-key-0001")
    with pytest.raises(Unique):
        execute(env, TX, 4, 2, "failed", "dup-key-0001")
    with pytest.raises(Unique):
        execute(env, "UPDATE player.transactions SET idempotency_key = 'dup-key-0001' WHERE id = 3")
    execute(env, TX, 2, 2, "completed", "dup-key-0001")       # 別のプレイヤーは同じキーを使える
    execute(env, TX, 4, 4, "failed", None)                    # NULL は何件でも
    execute(env, TX, 4, 4, "failed", None)
    execute(env, TX, 4, 4, "failed", "dup-key-0002")


def test_rule_103(env):
    """player_library(ライブラリ)には取り消されていない所有権だけが現れる"""
    lib = rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2")
    assert lib == [(1, 1), (1, 6)]                            # プレイヤー 2 の商品 4(取り消し済み)は出ない
    execute(env, ENT, 4, 2, None, "giveaway", None)
    execute(env, ENT, 4, 3, None, "giveaway", "2026-01-01 00:00+09")
    assert rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2") == [(1, 1), (1, 6), (4, 2)]
    execute(env, "UPDATE player.entitlements SET revoked_at = now() WHERE player_id = 1 AND store_item_id = 6")
    assert rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2") == [(1, 1), (4, 2)]
    expect = rows(env, "SELECT player_id, store_item_id FROM player.entitlements WHERE revoked_at IS NULL ORDER BY 1, 2")
    assert rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2") == expect


def test_rule_104(env):
    """サブスクリプションの status は active・cancelled・expired のいずれかでなければならない"""
    sql = "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, %s)"
    for s in ("active", "cancelled", "expired"):
        execute(env, sql, s)
    for s in ("paused", "ACTIVE", "", "canceled"):
        with pytest.raises(Check):
            execute(env, sql, s)
    with pytest.raises(Check):
        execute(env, "UPDATE player.subscriptions SET status = 'paused' WHERE id = 1")


def test_rule_105(env):
    """トロフィーの rarity は bronze・silver・gold・platinum のいずれかでなければならない"""
    sql = "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)"
    for s in ("bronze", "silver", "gold", "platinum"):
        execute(env, sql, s)
    for s in ("diamond", "GOLD", "", "copper"):
        with pytest.raises(Check):
            execute(env, sql, s)
    with pytest.raises(Check):
        execute(env, "UPDATE player.trophies SET rarity = 'diamond' WHERE id = 1")


def test_rule_106(env):
    """同じプレイヤーは同じトロフィーを 1 回しか獲得できない"""
    with pytest.raises(Unique):
        execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 2, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 3, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, now())")
    with pytest.raises(Unique):
        execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, '2020-01-01')")


def test_rule_107(env):
    """セーブデータはプレイヤー・タイトル・スロットの組ごとに 1 件だけである"""
    sql = "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (%s, %s, %s, %s, now())"
    with pytest.raises(Unique):
        execute(env, sql, 1, 1, 1, "other/key")
    execute(env, sql, 1, 1, 2, "k2")
    execute(env, sql, 1, 2, 1, "k3")
    execute(env, sql, 2, 1, 1, "k4")
    with pytest.raises(Unique):
        execute(env, sql, 2, 1, 1, "k5")


def test_rule_108(env):
    """フレンド関係は申請者と相手の組ごとに 1 件だけで、自分自身を相手にはできない"""
    sql = "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, %s)"
    with pytest.raises(Unique):
        execute(env, sql, 1, 2, "pending")
    with pytest.raises(Unique):
        execute(env, sql, 4, 1, "blocked")
    for p in (1, 2, 3, 4):
        with pytest.raises(Check):
            execute(env, sql, p, p, "pending")
    with pytest.raises(Check):
        execute(env, "UPDATE player.friendships SET addressee_id = 1 WHERE requester_id = 1")
    execute(env, sql, 2, 1, "pending")            # 逆向きは別の 1 行(方向を持つ)
    execute(env, sql, 2, 3, "accepted")


def test_rule_109(env):
    """フレンド関係の status は pending・accepted・blocked のいずれかでなければならない"""
    sql = "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, %s)"
    for (a, b), s in zip(((2, 3), (2, 4), (3, 4)), ("pending", "accepted", "blocked")):
        execute(env, sql, a, b, s)
    for s in ("rejected", "ACCEPTED", "", "removed"):
        with pytest.raises(Check):
            execute(env, sql, 3, 1, s)
    with pytest.raises(Check):
        execute(env, "UPDATE player.friendships SET status = 'rejected' WHERE requester_id = 1 AND addressee_id = 2")


def test_rule_110(env):
    """取引・所有権・サブスクリプション・通報は、存在するプレイヤーと商品(またはタイトル)を参照していなければならない"""
    X = 999999
    for pid, item in ((X, 1), (4, X)):
        with pytest.raises(FK):
            execute(env, TX, pid, item, "failed", None)
        with pytest.raises(FK):
            execute(env, ENT, pid, item, None, "giveaway", None)
        with pytest.raises(FK):
            execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status)"
                         " VALUES (%s, %s, '2026-01-01', true, 'active')", pid, item)
    rep = "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, status) VALUES (%s, %s, %s, 'spam', 'open')"
    for args in ((X, 2, 1), (1, X, 1), (1, 2, X)):
        with pytest.raises(FK):
            execute(env, rep, *args)
    with pytest.raises(FK):
        execute(env, ENT, 4, 1, X, "purchase", None)              # 所有権が指す取引も存在しなければならない
    # 参照されているプレイヤー · 商品 · タイトルは消せない
    for sql in ("DELETE FROM player.players WHERE id = 1", "DELETE FROM player.store_items WHERE id = 1",
                "DELETE FROM player.players WHERE id = 3", "DELETE FROM player.titles WHERE id = 2",
                "UPDATE player.transactions SET player_id = 999999 WHERE id = 1",
                "UPDATE player.reports SET reported_id = 999999 WHERE id = 4"):
        with pytest.raises(FK):
            execute(env, sql)
    execute(env, rep, 1, 2, None)                                  # 通報のタイトルは無くてもよい(あるなら存在するもの)


# ---- player_service の権限

def denied(conn, sql, *args):
    try:
        with pytest.raises(Denied):
            conn.execute(sql, args or None)
    finally:
        conn.rollback()


def allowed(conn, sql, *args):
    try:
        return conn.execute(sql, args or None)
    finally:
        conn.rollback()


def player_tables(env):
    return sorted(r[0] for r in rows(env, "SELECT tablename FROM pg_tables WHERE schemaname = 'player'"))


def columns(env, table):
    return [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                    " AND table_name = %s ORDER BY ordinal_position", table)]


def may(conn, table, priv, column=None):
    if column:
        r = conn.execute("SELECT has_column_privilege(%s, %s, %s)", (f"player.{table}", column, priv)).fetchone()[0]
    else:
        r = conn.execute("SELECT has_table_privilege(%s, %s)", (f"player.{table}", priv)).fetchone()[0]
    conn.rollback()
    return r


def test_rule_111(env, service_conn):
    """player_service ロールは player スキーマの全テーブルを読めるが、行の追加ができるのは transactions と entitlements だけである"""
    c = service_conn
    tables = player_tables(env)
    assert {"players", "titles", "store_items", "transactions", "entitlements", "subscriptions", "trophies", "player_trophies",
            "save_data", "friendships", "game_sessions", "reports"} <= set(tables)
    for t in tables:
        allowed(c, f"SELECT * FROM player.{t} LIMIT 1")
        assert may(c, t, "SELECT"), t
    can_insert = []
    for t in tables:
        any_col = c.execute("SELECT has_any_column_privilege(%s, 'INSERT')", (f"player.{t}",)).fetchone()[0]
        c.rollback()
        if may(c, t, "INSERT") or any_col:
            can_insert.append(t)
    assert can_insert == ["entitlements", "transactions"]
    # 実際の SQL
    allowed(c, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
               " VALUES (4, 2, 100, 'JPY', 'wallet', 'pending')")
    allowed(c, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 2, 'giveaway', now())")
    denied(c, "INSERT INTO player.players (username, region, status) VALUES ('x_user', 'JP', 'active')")
    denied(c, "INSERT INTO player.titles (title_name, platform) VALUES ('x', 'PS5')")
    denied(c, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', 1, 'JPY', 'x')")
    denied(c, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, 'active')")
    denied(c, "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', 'gold')")
    denied(c, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (4, 1, now())")
    denied(c, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (4, 1, 1, 'k', now())")
    denied(c, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 3, 'pending')")
    denied(c, "INSERT INTO player.game_sessions (title_id, server_region, started_at) VALUES (1, 'x', now())")
    denied(c, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")


def test_rule_112(env, service_conn):
    """player_service ロールが通報で更新できるのは status・reviewed_by・reviewed_at・resolution・resolution_note の列だけで、通報の本文や当事者は書き換えられない"""
    c = service_conn
    updatable = [col for col in columns(env, "reports") if may(c, "reports", "UPDATE", col)]
    assert sorted(updatable) == sorted(["status", "reviewed_by", "reviewed_at", "resolution", "resolution_note"])
    assert not may(c, "reports", "UPDATE")
    allowed(c, "UPDATE player.reports SET status = 'actioned', reviewed_by = 9003, reviewed_at = now(), resolution = 'warning',"
               " resolution_note = 'note' WHERE id = 4 AND status IN ('open', 'reviewing')")
    for sql in ("UPDATE player.reports SET detail = 'x' WHERE id = 4", "UPDATE player.reports SET reason = 'x' WHERE id = 4",
                "UPDATE player.reports SET reporter_id = 2 WHERE id = 4", "UPDATE player.reports SET reported_id = 2 WHERE id = 4",
                "UPDATE player.reports SET title_id = 2 WHERE id = 4", "UPDATE player.reports SET created_at = now() WHERE id = 4",
                "UPDATE player.reports SET id = 400 WHERE id = 4", "UPDATE player.reports SET status = 'reviewing', detail = 'x' WHERE id = 4"):
        denied(c, sql)
    assert rows(env, "SELECT status, detail FROM player.reports WHERE id = 4")[0] == ("open", "協力プレイ中に何度もわざと味方を妨害された。")


def test_rule_113(env, service_conn):
    """player_service ロールが取引で更新できるのは status だけで、金額や支払い方法は書き換えられない"""
    c = service_conn
    updatable = [col for col in columns(env, "transactions") if may(c, "transactions", "UPDATE", col)]
    assert updatable == ["status"]
    assert not may(c, "transactions", "UPDATE")
    allowed(c, "UPDATE player.transactions SET status = 'refunded' WHERE id = 1 AND status = 'completed'")
    for col, val in (("amount", "1"), ("currency", "'USD'"), ("payment_method", "'wallet'"), ("player_id", "2"), ("store_item_id", "2"),
                     ("created_at", "now()"), ("idempotency_key", "'k'"), ("id", "500")):
        denied(c, f"UPDATE player.transactions SET {col} = {val} WHERE id = 1")
    denied(c, "UPDATE player.transactions SET status = 'failed', amount = 0 WHERE id = 1")


def test_rule_114(env, service_conn):
    """player_service ロールが所有権で更新できるのは revoked_at だけである"""
    c = service_conn
    updatable = [col for col in columns(env, "entitlements") if may(c, "entitlements", "UPDATE", col)]
    assert updatable == ["revoked_at"]
    assert not may(c, "entitlements", "UPDATE")
    allowed(c, "UPDATE player.entitlements SET revoked_at = now() WHERE transaction_id = 1 AND revoked_at IS NULL")
    for col, val in (("player_id", "2"), ("store_item_id", "2"), ("transaction_id", "NULL"), ("acquisition_type", "'giveaway'"),
                     ("acquired_at", "now()"), ("id", "500")):
        denied(c, f"UPDATE player.entitlements SET {col} = {val} WHERE id = 1")


def test_rule_115(env, service_conn):
    """player_service ロールにはどのテーブルの行を削除する権限もなく、通報を新しく作る権限もない"""
    c = service_conn
    for t in player_tables(env):
        assert not may(c, t, "DELETE"), t
        assert not may(c, t, "TRUNCATE"), t
        denied(c, f"DELETE FROM player.{t}")
    denied(c, "DELETE FROM player.entitlements WHERE id = 2")
    denied(c, "DELETE FROM player.transactions WHERE id = 3")
    denied(c, "DELETE FROM player.reports WHERE id = 4")
    assert not may(c, "reports", "INSERT")
    denied(c, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")
    denied(c, "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status) VALUES (1, 2, 1, 'spam', 'x', 'open')")


# ---- RAG に公開するビュー

def docs(env, view):
    return {r[0]: (r[1], r[2]) for r in rows(env, f"SELECT doc_key, title, body FROM player.{view}")}


def test_rule_116(env):
    """RAG に公開する通報事例は status が actioned または dismissed の通報だけで、審査前(open・reviewing)の通報は含まれない"""
    add_report(env, 201, status="reviewing", detail="審査中の通報の本文")
    add_report(env, 202, status="open", detail="未審査の通報の本文")
    add_report(env, 203, status="dismissed", detail="却下された通報の本文", note="根拠なしのため却下。")
    add_report(env, 204, status="actioned", detail="措置された通報の本文", resolution="warning", note="確認したので警告。")
    d = docs(env, "rag_report_docs")
    assert set(d) == {"report/1", "report/2", "report/3", "report/203", "report/204"}
    text = "\n".join(t + b for t, b in d.values())
    assert "審査中の通報の本文" not in text and "未審査の通報の本文" not in text and "味方を妨害" not in text
    # 判定されると現れる
    env.player.post("/api/player/reports/4/decision", json={"decision": "dismissed", "resolution": None, "note": "証拠がないため却下とした。"}, headers=STAFF)
    assert "report/4" in docs(env, "rag_report_docs")


def test_rule_117(env):
    """RAG に公開する通報事例には理由・判定・措置・対象タイトル・審査日・通報内容・判定の根拠だけが載り、通報者・被通報者・審査した担当者は載らない"""
    new_player(env, 600, "zz_reporter_name")
    new_player(env, 601, "zz_reported_name")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by, reviewed_at,"
                 " resolution, resolution_note) VALUES (300, 600, 601, 2, 'spam', '宣伝を繰り返していた。', 'actioned', '2026-06-01 12:00+00',"
                 " 7654321, '2026-06-02 12:00+00', 'warning', 'ログで確認したので警告とした。')")
    assert [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                    " AND table_name = 'rag_report_docs' ORDER BY ordinal_position")] == ["doc_key", "title", "body"]
    d = docs(env, "rag_report_docs")
    title, body = d["report/300"]
    assert title == "通報事例 #300 — spam"
    assert body == ("- 理由の分類: spam\n- 判定: 措置あり\n- 措置: warning\n- 対象タイトル: ネオン・ドリフト\n- 審査日: 2026-06-02\n"
                    "\n## 通報内容\n\n宣伝を繰り返していた。\n\n## 判定の根拠\n\nログで確認したので警告とした。")
    everything = "\n".join(k + t + b for k, (t, b) in d.items())
    for secret in ("zz_reporter_name", "zz_reported_name", "7654321", "600", "601", "sample_player", "9001", "9002"):
        assert secret not in everything, secret
    labels = {line.split(":")[0] for _, b in d.values() for line in b.split("\n") if line.startswith("- ")}
    heads = {line for _, b in d.values() for line in b.split("\n") if line.startswith("#")}
    assert labels == {"- 理由の分類", "- 判定", "- 措置", "- 対象タイトル", "- 審査日"}
    assert heads == {"## 通報内容", "## 判定の根拠"}


def test_rule_118(env):
    """RAG の通報事例では、actioned は「措置あり」、それ以外は「措置なし(却下)」と表記される"""
    d = docs(env, "rag_report_docs")
    status = dict(rows(env, "SELECT 'report/' || id, status FROM player.reports"))
    assert len(d) == 3
    for key, (_, body) in d.items():
        line = [x for x in body.split("\n") if x.startswith("- 判定: ")]
        assert line == ["- 判定: " + ("措置あり" if status[key] == "actioned" else "措置なし(却下)")], key
    assert "- 判定: 措置あり" in d["report/1"][1] and "- 判定: 措置なし(却下)" in d["report/3"][1]


def search(env, question, sources, role=None, top_k=20):
    h = {"User-Role": role} if role is not None else {}
    r = env.search.post("/api/rag/search", json={"question": question, "sources": sources, "topK": top_k}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["hits"]


def test_rule_119(review):
    """通報事例のソース(gns-reports)は CS ロールにだけ許可されている"""
    env = review
    toml = {s.name: s for s in load_sources(Settings().sources_file)}
    assert toml["gns-reports"].allowed_roles == ("CS",)
    assert rows(env, "SELECT DISTINCT allowed_roles FROM drag.document WHERE source = 'gns-reports'") == [(["CS"],)]
    q = "harassment cheating 通報事例 判定の根拠"
    for role in ("CS", "ROLE_CS", "PLAYER,CS"):
        hits = search(env, q, ["gns-reports"], role)
        assert hits and {h["source"] for h in hits} == {"gns-reports"}, role
    for role in (None, "", "PLAYER", "ADMIN", "ROLE_ADMIN", "HR", "CSX", "STAFF,ADMIN,PLAYER"):
        assert search(env, q, ["gns-reports"], role) == [], role
        assert not [h for h in search(env, q, None, role) if h["source"] == "gns-reports"], role   # ソースを絞らなくても出ない


def test_rule_120(review):
    """ADMIN ロールだけの利用者は通報事例のソース(gns-reports)を検索できない"""
    env = review
    q = "harassment cheating 通報事例 判定の根拠 暴言"
    for role in ("ADMIN", "ROLE_ADMIN"):
        assert search(env, q, ["gns-reports"], role) == []
        assert not [h for h in search(env, q, None, role, top_k=50) if h["source"] == "gns-reports"]
    assert search(env, q, ["gns-reports"], "ADMIN,CS")              # CS も持っていれば検索できる
    # 審査アシスト経由でも、ADMIN だけでは判定事例が見つからない
    r = env.review.post("/api/review/reports/4/suggestion", headers=ADMIN)
    assert r.status_code == 200 and r.json()["precedents"] == [] and "NO_PRECEDENT" in r.json()["warnings"]


def test_rule_121(review):
    """タイトル・ストア・ドメイン分析のソースにはロールの制限がない"""
    env = review
    toml = {s.name: s for s in load_sources(Settings().sources_file)}
    for name in ("gns-titles", "gns-store", "domain-analysis"):
        assert toml[name].allowed_roles == (), name
        assert rows(env, "SELECT DISTINCT allowed_roles FROM drag.document WHERE source = %s", name) == [([],)], name
    for role in (None, "", "PLAYER", "HR", "ADMIN", "CS"):
        for name, q in (("gns-titles", "星降る王国 トロフィー"), ("gns-store", "デラックス版 価格"), ("domain-analysis", "サンプル 設計ドキュメント")):
            hits = search(env, q, [name], role)
            assert hits and {h["source"] for h in hits} == {name}, (role, name)


def test_rule_122(env):
    """RAG に公開するタイトル文書とストア商品文書には、カタログ情報(タイトル・トロフィー・商品・価格)だけが載り、プレイヤーの情報は載らない"""
    new_player(env, 7654321, "zz_secret_player")
    execute(env, TX.replace("100, 'JPY', 'wallet'", "424242, 'JPY', 'zz_secret_method'"), 7654321, 1, "completed", "zz-secret-key")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (7654321, 2, 'giveaway', now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (7654321, 1, now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (7654321, 1, 1, 'zz_secret_storage', now())")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (7654321, 1, 'accepted')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (7654321, 7, '2026-01-01', true, 'active')")
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status) VALUES (1, 7654321, 1, 'spam', 'zz_secret_detail', 'open')")
    titles, store = docs(env, "rag_title_docs"), docs(env, "rag_store_docs")
    assert set(titles) == {"title/1", "title/2", "title/3"} and set(store) == {f"store-item/{i}" for i in range(1, 10)}
    for view in ("rag_title_docs", "rag_store_docs"):
        assert [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                        " AND table_name = %s ORDER BY ordinal_position", view)] == ["doc_key", "title", "body"]
    everything = "\n".join(k + t + b for d in (titles, store) for k, (t, b) in d.items())
    for secret in ("zz_secret", "zz-secret", "7654321", "424242", "sample_player", "credit_card", "wallet\n", "sample/1/1/1", "ap-northeast"):
        assert secret not in everything, secret
    # 行の種類はカタログの項目だけ
    t_labels = {line.split(":")[0] for _, b in titles.values() for line in b.split("\n") if line.startswith("- ") and ": " in line[:12]}
    assert t_labels == {"- プラットフォーム", "- 発売日", "- ジャンル"}
    assert {line for _, b in titles.values() for line in b.split("\n") if line.startswith("#")} == {"## 概要", "## トロフィー", "## ストア商品"}
    s_labels = {line.split(":")[0] for _, b in store.values() for line in b.split("\n") if line.startswith("- ")}
    assert s_labels == {"- 種別", "- 価格", "- 対象タイトル"}
    assert {line for _, b in store.values() for line in b.split("\n") if line.startswith("#")} == {"## 説明"}
    title, body = titles["title/1"]
    assert title == "星降る王国" and "- 星を継ぐ者(プラチナ): すべてのトロフィーを獲得する。" in body and "- 星降る王国 通常版(game) 8,980 JPY" in body
    assert store["store-item/1"][1].startswith("- 種別: ゲーム本編\n- 価格: 8,980 JPY\n- 対象タイトル: 星降る王国\n")


def test_rule_123(env):
    """RAG の文書で値が NULL の項目(発売日・ジャンル・概要・措置・対象タイトルなど)は行ごと省かれる"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, '無名のタイトル', 'PSX')")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES (50, NULL, 'game', 100, 'JPY', '説明のない商品')")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_at)"
                 " VALUES (300, 1, 2, NULL, 'spam', NULL, 'dismissed', '2026-01-01 12:00+00', '2026-01-02 12:00+00')")
    assert docs(env, "rag_title_docs")["title/50"] == ("無名のタイトル", "- プラットフォーム: PSX")
    assert docs(env, "rag_store_docs")["store-item/50"] == ("説明のない商品", "- 種別: ゲーム本編\n- 価格: 100 JPY")
    assert docs(env, "rag_report_docs")["report/300"] == ("通報事例 #300 — spam", "- 理由の分類: spam\n- 判定: 措置なし(却下)\n- 審査日: 2026-01-02")
    # 一部だけ NULL のとき、その行だけが省かれる
    execute(env, "UPDATE player.titles SET genre = NULL WHERE id = 1")
    body = docs(env, "rag_title_docs")["title/1"][1]
    assert "ジャンル" not in body and "- 発売日: 2026年3月12日" in body and "## 概要" in body
    execute(env, "UPDATE player.titles SET release_date = NULL, description = NULL WHERE id = 2")
    body = docs(env, "rag_title_docs")["title/2"][1]
    assert "発売日" not in body and "## 概要" not in body and "- ジャンル: レースゲーム" in body and "## トロフィー" in body
    body = docs(env, "rag_report_docs")["report/3"][1]                 # 却下 — 措置が NULL
    assert "- 措置" not in body and "- 対象タイトル: 星降る王国" in body and "## 判定の根拠" in body
    body = docs(env, "rag_store_docs")["store-item/7"][1]              # サブスクリプション — タイトルが NULL
    assert "対象タイトル" not in body and "## 説明" in body
    for d in (docs(env, "rag_title_docs"), docs(env, "rag_store_docs"), docs(env, "rag_report_docs")):
        for _, b in d.values():
            assert b is not None and not any(line.rstrip().endswith(":") for line in b.split("\n"))


def test_rule_124(env, tmp_path, monkeypatch):
    """ドメイン分析のソースは *.md のファイルだけを取り込む"""
    root = tmp_path / "analysis"
    (root / "sub").mkdir(parents=True)
    (root / "overview.md").write_text("# 概要\n\nMarkdown の本文。\n", encoding="utf-8")
    (root / "sub" / "deep.md").write_text("# 深い階層\n\n下の階層の Markdown。\n", encoding="utf-8")
    for name in ("notes.txt", "data.json", "page.html", "README", "upper.MD", "doc.md.bak", "sub/script.py", "sub/memo.markdown"):
        (root / name).write_text("# 取り込まれないはずの文書\n\nMarkdown ではないファイル。\n", encoding="utf-8")
    monkeypatch.setenv("DR_DOMAIN_ANALYSIS_DIR", str(root))
    src = [s for s in load_sources(Settings().sources_file) if s.name == "domain-analysis"]
    assert len(src) == 1 and src[0].include == ("*.md",) and src[0].root == str(root)
    rep = Ingestor(env.s, env.pool, env.ms, src).run()
    assert rep[0]["failed"] == [] and rep[0]["documents"] == 2
    assert sorted(r[0] for r in rows(env, "SELECT path FROM drag.document WHERE source = 'domain-analysis'")) == ["overview.md", "sub/deep.md"]
    assert rows(env, "SELECT count(*) FROM drag.chunk WHERE content LIKE '%%取り込まれない%%'")[0][0] == 0
