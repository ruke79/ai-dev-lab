"""規則 49–74: DB の制約 · player_service の権限 · RAG に公開するビュー · ソースの設定。"""
import re
from pathlib import Path

import pytest
from psycopg import errors

import domain_rag
from conftest import execute, rows
from domain_rag.config import Settings, load_sources

TX = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
      " VALUES (%s, %s, 100, 'JPY', 'wallet', %s)")
ENT = ("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at)"
       " VALUES (%s, %s, %s, %s, now(), %s)")
REPORT = ("INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at)"
          " VALUES (%s, %s, 'spam', %s, %s)")
NOW = "2026-06-01 00:00+00"


def test_rule_49(env):
    """同じプレイヤー・同じ商品について status = pending の決済は同時に 1 件しか存在できない"""
    execute(env, TX, 4, 1, "pending")
    with pytest.raises(errors.UniqueViolation):
        execute(env, TX, 4, 1, "pending")
    for status in ("completed", "failed", "refunded"):           # pending でなければ何件でも
        execute(env, TX, 4, 1, status)
        execute(env, TX, 4, 1, status)
    execute(env, TX, 4, 5, "pending")                            # 別の商品
    execute(env, TX, 2, 1, "pending")                            # 別のプレイヤー
    # 既存の決済を pending に変えて 2 件目にすることもできない。
    with pytest.raises(errors.UniqueViolation):
        execute(env, "UPDATE player.transactions SET status = 'pending' WHERE id ="
                     " (SELECT min(id) FROM player.transactions WHERE player_id = 4 AND store_item_id = 1 AND status = 'failed')")
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND store_item_id = 1 AND status = 'pending'")[0][0] == 1


def test_rule_50(env):
    """同じプレイヤー・同じ商品について取り消されていない(revoked_at IS NULL)所有権は同時に 1 件しか存在できない"""
    for kind, tx in (("giveaway", None), ("subscription", None), ("purchase", 1)):   # プレイヤー 1 · 商品 1 は所有中
        with pytest.raises(errors.UniqueViolation):
            execute(env, ENT, 1, 1, tx, kind, None)
    execute(env, ENT, 1, 1, None, "giveaway", NOW)               # 取り消し済みなら何件でも
    execute(env, ENT, 1, 1, None, "giveaway", NOW)
    execute(env, ENT, 2, 4, None, "giveaway", None)              # プレイヤー 2 · 商品 4 は取り消し済みが 1 件あるだけ
    with pytest.raises(errors.UniqueViolation):
        execute(env, ENT, 2, 4, None, "giveaway", None)
    execute(env, ENT, 2, 1, None, "giveaway", None)              # 別のプレイヤー
    execute(env, ENT, 1, 4, None, "giveaway", None)              # 別の商品
    with pytest.raises(errors.UniqueViolation):                  # 取り消しを戻して 2 件目にすることもできない
        execute(env, "UPDATE player.entitlements SET revoked_at = NULL WHERE id = 2")


def test_rule_51(env):
    """acquisition_type が purchase の所有権は transaction_id を必ず持つ"""
    with pytest.raises(errors.CheckViolation):
        execute(env, ENT, 4, 1, None, "purchase", None)
    with pytest.raises(errors.CheckViolation):
        execute(env, ENT, 4, 1, None, "purchase", NOW)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.entitlements SET transaction_id = NULL WHERE id = 1")
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.entitlements SET acquisition_type = 'purchase' WHERE id = 3")
    execute(env, ENT, 4, 1, 3, "purchase", None)                 # transaction_id があれば入る
    execute(env, ENT, 4, 5, None, "giveaway", None)              # purchase 以外は無くてよい
    execute(env, ENT, 4, 6, None, "subscription", None)


def test_rule_52(env):
    """所有権の acquisition_type は purchase・subscription・giveaway のいずれかに限られる"""
    for n, kind in enumerate(("purchase", "subscription", "giveaway")):
        execute(env, ENT, 4, n + 1, 3, kind, None)
    for kind in ("gift", "PURCHASE", "", "refund"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ENT, 4, 5, 3, kind, None)
    with pytest.raises(errors.NotNullViolation):
        execute(env, ENT, 4, 5, 3, None, None)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.entitlements SET acquisition_type = 'gift' WHERE id = 3")


def test_rule_53(env):
    """決済の status は pending・completed・failed・refunded のいずれかに限られる"""
    for status in ("pending", "completed", "failed", "refunded"):
        execute(env, TX, 4, 1, status)
    for status in ("cancelled", "PENDING", "", "approved", "declined"):
        with pytest.raises(errors.CheckViolation):
            execute(env, TX, 4, 5, status)
    with pytest.raises(errors.NotNullViolation):
        execute(env, TX, 4, 5, None)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.transactions SET status = 'void' WHERE id = 1")


def test_rule_54(env):
    """プレイヤーの username は重複できない"""
    with pytest.raises(errors.UniqueViolation):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_01', 'US', 'active')")
    with pytest.raises(errors.UniqueViolation):
        execute(env, "UPDATE player.players SET username = 'sample_player_01' WHERE id = 2")
    execute(env, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_99', 'US', 'active')")


def test_rule_55(env):
    """プレイヤーの status は active・suspended・banned・closed のいずれかに限られる"""
    ins = "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)"
    for status in ("active", "suspended", "banned", "closed"):
        execute(env, ins, "new_" + status, status)
    for status in ("deleted", "ACTIVE", "", "inactive"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, "bad_player", status)
    with pytest.raises(errors.NotNullViolation):
        execute(env, ins, "bad_player", None)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.players SET status = 'frozen' WHERE id = 1")


def test_rule_56(env):
    """ストア商品の item_type は game・dlc・subscription・currency のいずれかに限られ、price は 0 以上でなければならない"""
    ins = "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, %s, 'JPY', 'x')"
    for kind in ("game", "dlc", "subscription", "currency"):
        execute(env, ins, kind, 0)
        execute(env, ins, kind, 100)
    for kind in ("bundle", "GAME", "", "avatar"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, kind, 100)
    for price in (-1, "-0.01"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, "game", price)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.store_items SET price = -5 WHERE id = 1")
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.store_items SET item_type = 'bundle' WHERE id = 1")


def test_rule_57(env):
    """サブスクリプションの status は active・cancelled・expired のいずれかに限られる"""
    ins = ("INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status)"
           " VALUES (4, 7, '2026-01-01', true, %s)")
    for status in ("active", "cancelled", "expired"):
        execute(env, ins, status)
    for status in ("paused", "ACTIVE", "", "pending"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, status)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.subscriptions SET status = 'trial' WHERE id = 1")


def test_rule_58(env):
    """トロフィーの rarity は bronze・silver・gold・platinum のいずれかに限られる"""
    ins = "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)"
    for rarity in ("bronze", "silver", "gold", "platinum"):
        execute(env, ins, rarity)
    for rarity in ("diamond", "GOLD", "", "common"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, rarity)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.trophies SET rarity = 'legendary' WHERE id = 1")


def test_rule_59(env):
    """1 人のプレイヤーは同じトロフィーを 1 回しか獲得記録できない"""
    ins = "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (%s, %s, %s)"
    with pytest.raises(errors.UniqueViolation):                  # プレイヤー 1 · トロフィー 2 は獲得済み
        execute(env, ins, 1, 2, "2026-07-01 00:00+00")
    execute(env, ins, 1, 3, NOW)                                 # 別のトロフィー
    execute(env, ins, 2, 2, NOW)                                 # 別のプレイヤー
    assert rows(env, "SELECT count(*) FROM player.player_trophies WHERE player_id = 1 AND trophy_id = 2")[0][0] == 1


def test_rule_60(env):
    """セーブデータはプレイヤー・タイトル・save_slot の組み合わせごとに 1 件しか持てない"""
    ins = "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (%s, %s, %s, %s, now())"
    with pytest.raises(errors.UniqueViolation):                  # (1, 1, 1) はサンプルにある
        execute(env, ins, 1, 1, 1, "other/key")
    execute(env, ins, 1, 1, 2, "k")
    execute(env, ins, 1, 2, 1, "k")
    execute(env, ins, 2, 1, 1, "k")
    assert rows(env, "SELECT count(*) FROM player.save_data WHERE (player_id, title_id, save_slot) = (1, 1, 1)")[0][0] == 1


def test_rule_61(env):
    """フレンド関係は自分自身を相手にできず(requester_id <> addressee_id)、同じ申請者・相手の組は 1 件だけ、status は pending・accepted・blocked に限られる"""
    ins = "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, %s)"
    for status in ("pending", "accepted", "blocked"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, 2, 2, status)
    for status in ("pending", "accepted", "blocked"):            # (1, 2) はサンプルにある
        with pytest.raises(errors.UniqueViolation):
            execute(env, ins, 1, 2, status)
    for (a, b), status in zip(((2, 3), (3, 4), (2, 4)), ("pending", "accepted", "blocked")):
        execute(env, ins, a, b, status)
    for status in ("rejected", "ACCEPTED", "", "friends"):
        with pytest.raises(errors.CheckViolation):
            execute(env, ins, 3, 2, status)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.friendships SET status = 'removed' WHERE requester_id = 1 AND addressee_id = 2")
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.friendships SET addressee_id = 1 WHERE requester_id = 1 AND addressee_id = 2")


def test_rule_62(env):
    """通報は自分自身を通報できない(reporter_id <> reported_id)"""
    for status, at in (("open", None), ("reviewing", None), ("actioned", NOW), ("dismissed", NOW)):
        with pytest.raises(errors.CheckViolation):
            execute(env, REPORT, 2, 2, status, at)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reported_id = reporter_id WHERE id = 4")
    execute(env, REPORT, 2, 4, "open", None)


def test_rule_63(env):
    """通報の status は open・reviewing・actioned・dismissed のいずれかに限られる"""
    for status, at in (("open", None), ("reviewing", None), ("actioned", NOW), ("dismissed", NOW)):
        execute(env, REPORT, 2, 4, status, at)
    for status in ("closed", "OPEN", "", "resolved", "pending"):
        for at in (None, NOW):
            with pytest.raises(errors.CheckViolation):
                execute(env, REPORT, 2, 4, status, at)
    with pytest.raises(errors.NotNullViolation):
        execute(env, REPORT, 2, 4, None, None)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE player.reports SET status = 'escalated' WHERE id = 4")


def test_rule_64(env):
    """通報の reviewed_at は status が actioned か dismissed のときに限り、かつそのときは必ず入っている"""
    for status in ("open", "reviewing"):
        execute(env, REPORT, 2, 4, status, None)
        with pytest.raises(errors.CheckViolation):
            execute(env, REPORT, 2, 4, status, NOW)
    for status in ("actioned", "dismissed"):
        execute(env, REPORT, 2, 4, status, NOW)
        with pytest.raises(errors.CheckViolation):
            execute(env, REPORT, 2, 4, status, None)
    with pytest.raises(errors.CheckViolation):                   # 判定せずに reviewed_at だけを入れる
        execute(env, "UPDATE player.reports SET reviewed_at = now() WHERE id = 4")
    with pytest.raises(errors.CheckViolation):                   # reviewed_at なしで判定済みにする
        execute(env, "UPDATE player.reports SET status = 'dismissed' WHERE id = 4")
    with pytest.raises(errors.CheckViolation):                   # 判定済みの reviewed_at を消す
        execute(env, "UPDATE player.reports SET reviewed_at = NULL WHERE id = 1")
    with pytest.raises(errors.CheckViolation):                   # reviewed_at を残したまま open に戻す
        execute(env, "UPDATE player.reports SET status = 'open' WHERE id = 1")
    assert rows(env, "SELECT count(*) FROM player.reports WHERE (status IN ('actioned', 'dismissed')) <> (reviewed_at IS NOT NULL)")[0][0] == 0


def test_rule_65(env):
    """player_library ビューには取り消されていない(revoked_at IS NULL)所有権だけが現れる"""
    def lib():
        return sorted(rows(env, "SELECT player_id, store_item_id FROM player.player_library"))

    def active():
        return sorted(rows(env, "SELECT player_id, store_item_id FROM player.entitlements WHERE revoked_at IS NULL"))

    assert lib() == active() == [(1, 1), (1, 6)]
    assert (2, 4) not in lib()                                   # サンプルの取り消し済み
    execute(env, ENT, 4, 3, None, "giveaway", None)
    execute(env, ENT, 4, 5, None, "giveaway", NOW)               # 最初から取り消し済み
    assert lib() == active() == [(1, 1), (1, 6), (4, 3)]
    execute(env, "UPDATE player.entitlements SET revoked_at = now() WHERE player_id = 1 AND store_item_id = 6")
    assert lib() == active() == [(1, 1), (4, 3)]


def _denied(conn, sql, *args):
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql, args)
    conn.rollback()


def _allowed(conn, sql, *args):
    n = conn.execute(sql, args).rowcount
    conn.rollback()
    return n


def _columns(env, table):
    return [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                    " AND table_name = %s ORDER BY ordinal_position", table)]


def test_rule_66(env, service_conn):
    """player_service ロールは player スキーマの全テーブルを参照できるが、行を追加できるのは transactions と entitlements だけで、どのテーブルの行も削除できない"""
    tables = [r[0] for r in rows(env, "SELECT tablename FROM pg_tables WHERE schemaname = 'player' ORDER BY 1")]
    assert {"players", "titles", "store_items", "transactions", "entitlements", "subscriptions", "trophies", "player_trophies",
            "save_data", "friendships", "game_sessions", "reports"} <= set(tables)
    for t in tables:
        _allowed(service_conn, f"SELECT * FROM player.{t} LIMIT 1")
        _denied(service_conn, f"DELETE FROM player.{t}")
        _denied(service_conn, f"TRUNCATE player.{t}")
        if t not in ("transactions", "entitlements"):
            _denied(service_conn, f"INSERT INTO player.{t} DEFAULT VALUES")
    for sql in ("INSERT INTO player.players (username, region, status) VALUES ('x_player', 'JP', 'active')",
                "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', 1, 'JPY', 'x')",
                "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')",
                "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status)"
                " VALUES (4, 7, '2026-01-01', true, 'active')",
                "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 3, 'pending')"):
        _denied(service_conn, sql)
    tx = service_conn.execute(TX + " RETURNING id", (4, 1, "completed")).fetchone()[0]
    service_conn.execute(ENT, (4, 1, tx, "purchase", None))
    assert service_conn.execute("SELECT count(*) FROM player.entitlements WHERE transaction_id = %s", (tx,)).fetchone()[0] == 1
    service_conn.rollback()
    _denied(service_conn, "DELETE FROM player.transactions WHERE id = 3")
    _denied(service_conn, "DELETE FROM player.entitlements WHERE id = 2")


def test_rule_67(env, service_conn):
    """player_service ロールが決済について更新できるのは status 列だけで、金額・通貨・支払い方法は作成後に変更できない"""
    cols = _columns(env, "transactions")
    assert {"amount", "currency", "payment_method", "status"} <= set(cols)
    for col in cols:
        sql = f"UPDATE player.transactions SET {col} = {col} WHERE id = 1"
        if col == "status":
            assert _allowed(service_conn, sql) == 1
        else:
            _denied(service_conn, sql)
    _denied(service_conn, "UPDATE player.transactions SET amount = 1 WHERE id = 1")
    _denied(service_conn, "UPDATE player.transactions SET currency = 'USD' WHERE id = 1")
    _denied(service_conn, "UPDATE player.transactions SET payment_method = 'wallet' WHERE id = 1")
    _denied(service_conn, "UPDATE player.transactions SET status = 'refunded', amount = 0 WHERE id = 1")
    service_conn.execute("UPDATE player.transactions SET status = 'refunded' WHERE id = 1")
    service_conn.commit()
    assert rows(env, "SELECT status, amount::text, currency, payment_method FROM player.transactions WHERE id = 1") == \
        [("refunded", "8980.00", "JPY", "credit_card")]


def test_rule_68(env, service_conn):
    """player_service ロールが所有権について更新できるのは revoked_at 列だけである"""
    cols = _columns(env, "entitlements")
    assert "revoked_at" in cols and len(cols) >= 7
    for col in cols:
        sql = f"UPDATE player.entitlements SET {col} = {col} WHERE id = 1"
        if col == "revoked_at":
            assert _allowed(service_conn, sql) == 1
        else:
            _denied(service_conn, sql)
    _denied(service_conn, "UPDATE player.entitlements SET player_id = 4 WHERE id = 1")
    _denied(service_conn, "UPDATE player.entitlements SET acquired_at = now(), revoked_at = now() WHERE id = 1")
    service_conn.execute("UPDATE player.entitlements SET revoked_at = now() WHERE id = 1")
    service_conn.commit()
    assert rows(env, "SELECT revoked_at IS NOT NULL FROM player.entitlements WHERE id = 1") == [(True,)]


def test_rule_69(env, service_conn):
    """player_service ロールが通報について更新できるのは status・reviewed_by・reviewed_at・resolution・resolution_note だけで、通報の理由・内容・当事者は書き換えられず、通報の新規作成もできない"""
    ok = {"status", "reviewed_by", "reviewed_at", "resolution", "resolution_note"}
    cols = _columns(env, "reports")
    assert ok | {"reason", "detail", "reporter_id", "reported_id", "title_id", "created_at"} <= set(cols)
    for col in cols:
        sql = f"UPDATE player.reports SET {col} = {col} WHERE id = 4"
        if col in ok:
            assert _allowed(service_conn, sql) == 1
        else:
            _denied(service_conn, sql)
    _denied(service_conn, "UPDATE player.reports SET reason = 'spam' WHERE id = 4")
    _denied(service_conn, "UPDATE player.reports SET detail = '書き換え' WHERE id = 4")
    _denied(service_conn, "UPDATE player.reports SET reporter_id = 2 WHERE id = 4")
    _denied(service_conn, "UPDATE player.reports SET reported_id = 2 WHERE id = 4")
    _denied(service_conn, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")
    _denied(service_conn, "INSERT INTO player.reports DEFAULT VALUES")
    service_conn.execute("UPDATE player.reports SET status = 'actioned', reviewed_by = 9003, reviewed_at = now(),"
                         " resolution = 'warning', resolution_note = 'メモ' WHERE id = 4")
    service_conn.commit()
    assert rows(env, "SELECT status, reviewed_by, resolution, resolution_note FROM player.reports WHERE id = 4") == \
        [("actioned", 9003, "warning", "メモ")]


def test_rule_70(env):
    """RAG 用の通報事例ビュー(rag_report_docs)には、判定が済んだ通報(actioned・dismissed)だけが現れ、open・reviewing の通報は現れない"""
    def keys():
        return sorted(r[0] for r in rows(env, "SELECT doc_key FROM player.rag_report_docs"))

    assert keys() == ["report/1", "report/2", "report/3"]        # report/4 は open
    ids = {}
    for status, at in (("open", None), ("reviewing", None), ("actioned", NOW), ("dismissed", NOW)):
        with env.pool.connection() as c:
            ids[status] = c.execute(REPORT + " RETURNING id", (2, 4, status, at)).fetchone()[0]
            c.commit()
    assert keys() == sorted(["report/1", "report/2", "report/3", f"report/{ids['actioned']}", f"report/{ids['dismissed']}"])
    execute(env, "UPDATE player.reports SET status = 'dismissed', reviewed_at = now() WHERE id = %s", ids["reviewing"])
    assert f"report/{ids['reviewing']}" in keys() and f"report/{ids['open']}" not in keys() and "report/4" not in keys()


def _view_columns(env, view):
    return [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                    " AND table_name = %s ORDER BY ordinal_position", view)]


def test_rule_71(env):
    """RAG 用の通報事例ビューは通報者・被通報者・審査担当者を示す列を含まない(理由・判定・措置・対象タイトル・審査日・通報内容・判定の根拠のみ)"""
    # 見分けやすい当事者 · 担当者で、判定済みの通報を 1 件足す。
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7771, 'reporter_xyz', 'JP', 'active'),"
                 " (7772, 'reported_xyz', 'JP', 'active')")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, reviewed_by, reviewed_at,"
                 " resolution, resolution_note) VALUES (7773, 7771, 7772, 1, 'spam', '宣伝を繰り返された。', 'actioned', 987654,"
                 " now(), 'warning', '宣伝の投稿を確認した。')")
    assert _view_columns(env, "rag_report_docs") == ["doc_key", "title", "body"]
    docs = rows(env, "SELECT doc_key, title, body FROM player.rag_report_docs")
    assert len(docs) == 4
    names = [r[0] for r in rows(env, "SELECT username FROM player.players")]
    staff = [str(r[0]) for r in rows(env, "SELECT DISTINCT reviewed_by FROM player.reports WHERE reviewed_by IS NOT NULL")]
    for key, title, body in docs:
        text = f"{key}\n{title}\n{body}"
        assert not [n for n in names if n in text], key
        assert not [s for s in staff if s in text], key
        labels = set(re.findall(r"^- (.+?): ", body, flags=re.M))
        assert labels <= {"理由の分類", "判定", "措置", "対象タイトル", "審査日"}, labels
        assert set(re.findall(r"^## (.+)$", body, flags=re.M)) <= {"通報内容", "判定の根拠"}
    mine = [d for d in docs if d[0] == "report/7773"][0]
    assert "7771" not in mine[2] and "7772" not in mine[2] and "7771" not in mine[1] and "7772" not in mine[1]
    for part in ("理由の分類: spam", "判定: 措置あり", "措置: warning", "対象タイトル: 星降る王国", "審査日: ", "宣伝を繰り返された。",
                 "宣伝の投稿を確認した。"):
        assert part in mine[2]


SOURCES = str(Path(domain_rag.__file__).parent / "sources.toml")


def test_rule_72():
    """RAG ソース gns-reports(通報事例)は allowed_roles が CS だけに設定されている"""
    assert Settings().sources_file == SOURCES
    by_name = {s.name: s for s in load_sources(SOURCES)}
    assert by_name["gns-reports"].allowed_roles == ("CS",)
    assert "rag_report_docs" in by_name["gns-reports"].query


def test_rule_73():
    """RAG ソース domain-analysis・gns-titles・gns-store にはロール制限が設定されていない"""
    by_name = {s.name: s for s in load_sources(SOURCES)}
    for name in ("domain-analysis", "gns-titles", "gns-store"):
        assert by_name[name].allowed_roles == (), name


def test_rule_74(env):
    """RAG 用のタイトル・ストア商品ビューはカタログ情報(タイトル・トロフィー定義・商品・価格)だけで作られ、プレイヤー個人のデータを含まない"""
    catalog = {"titles", "trophies", "store_items"}
    for view in ("rag_title_docs", "rag_store_docs"):
        assert _view_columns(env, view) == ["doc_key", "title", "body"]
        used = {r[0] for r in rows(env, "SELECT table_name FROM information_schema.view_table_usage"
                                        " WHERE view_schema = 'player' AND view_name = %s", view)}
        assert used and used <= catalog, (view, used)
    # プレイヤーのデータを足しても、ビューの中身は変わらない。
    before = [rows(env, f"SELECT doc_key, title, body FROM player.{v} ORDER BY 1") for v in ("rag_title_docs", "rag_store_docs")]
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7771, 'private_xyz', 'JP', 'active')")
    execute(env, ENT, 7771, 1, None, "giveaway", None)
    execute(env, TX, 7771, 3, "completed")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (7771, 1, now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (7771, 1, 1, 'private/key', now())")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (7771, 1, 'accepted')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (7771, 7, '2026-01-01', true, 'active')")
    after = [rows(env, f"SELECT doc_key, title, body FROM player.{v} ORDER BY 1") for v in ("rag_title_docs", "rag_store_docs")]
    assert after == before and len(before[0]) == 3 and len(before[1]) == 9
    names = [r[0] for r in rows(env, "SELECT username FROM player.players")]
    for docs in after:
        for key, title, body in docs:
            assert not [n for n in names if n in f"{key}{title}{body}"], key
