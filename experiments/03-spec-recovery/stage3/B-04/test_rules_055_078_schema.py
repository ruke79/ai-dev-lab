import psycopg
import pytest

from conftest import rows, execute
from _rulehelp import rejects

E = psycopg.errors
DENIED = E.InsufficientPrivilege


def _enum(env, sql, good, bad):
    """CHECK 制約の値の一覧: 一覧の値はすべて入り、それ以外は拒否される。sql は値を 1 つ取る。"""
    for v in good:
        execute(env, sql, v)
    for v in bad:
        rejects(env, E.CheckViolation, sql, v)


def test_rule_55(env):
    """players.username は重複できない"""
    rejects(env, E.UniqueViolation, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_01', 'US', 'active')")
    execute(env, "INSERT INTO player.players (username, region, status) VALUES ('new_player_x', 'US', 'active')")
    rejects(env, E.UniqueViolation, "UPDATE player.players SET username = 'sample_player_02' WHERE username = 'new_player_x'")


def test_rule_56(env):
    """players.status は active・suspended・banned・closed のいずれかでなければならない"""
    _enum(env, "UPDATE player.players SET status = %s WHERE id = 4", ("active", "suspended", "banned", "closed"),
          ("deleted", "ACTIVE", "", "pending"))
    rejects(env, E.NotNullViolation, "UPDATE player.players SET status = NULL WHERE id = 4")


def test_rule_57(env):
    """store_items.item_type は game・dlc・subscription・currency のいずれかでなければならない"""
    _enum(env, "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, 1, 'JPY', 'x')",
          ("game", "dlc", "subscription", "currency"), ("bundle", "GAME", ""))


def test_rule_58(env):
    """store_items.price は 0 以上でなければならない"""
    sql = "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES ('game', %s, 'JPY', 'x')"
    execute(env, sql, 0)
    execute(env, sql, "0.01")
    rejects(env, E.CheckViolation, sql, "-0.01")
    rejects(env, E.CheckViolation, sql, -1)
    rejects(env, E.CheckViolation, "UPDATE player.store_items SET price = -5 WHERE id = 1")


def test_rule_59(env):
    """transactions.status は pending・completed・failed・refunded のいずれかでなければならない"""
    _enum(env, "UPDATE player.transactions SET status = %s WHERE id = 3", ("pending", "completed", "failed", "refunded"),
          ("cancelled", "PENDING", "", "approved"))


def test_rule_60(env):
    """transactions は存在するプレイヤーと存在する商品を参照していなければならない"""
    sql = "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (%s, %s, 1, 'JPY', 'x', 'failed')"
    execute(env, sql, 4, 3)
    rejects(env, E.ForeignKeyViolation, sql, 99999, 3)
    rejects(env, E.ForeignKeyViolation, sql, 4, 99999)
    rejects(env, E.NotNullViolation, sql, None, 3)
    rejects(env, E.NotNullViolation, sql, 4, None)
    rejects(env, E.ForeignKeyViolation, "DELETE FROM player.store_items WHERE id = 3")       # 参照されている商品は消せない


def test_rule_61(env):
    """entitlements.acquisition_type は purchase・subscription・giveaway のいずれかでなければならない"""
    _enum(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at)"
               " VALUES (4, 3, 3, %s, now(), now())", ("purchase", "subscription", "giveaway"), ("gift", "PURCHASE", ""))


def test_rule_62(env):
    """acquisition_type が purchase の entitlement は transaction_id を必ず持つ"""
    sql = "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at) VALUES (4, %s, %s, %s, now(), now())"
    rejects(env, E.CheckViolation, sql, 3, None, "purchase")
    execute(env, sql, 3, 3, "purchase")
    execute(env, sql, 3, None, "giveaway")
    execute(env, sql, 3, None, "subscription")
    rejects(env, E.CheckViolation, "UPDATE player.entitlements SET transaction_id = NULL WHERE id = 1")


def test_rule_63(env):
    """subscriptions.status は active・cancelled・expired のいずれかでなければならない"""
    _enum(env, "UPDATE player.subscriptions SET status = %s WHERE id = 1", ("active", "cancelled", "expired"), ("paused", "ACTIVE", ""))


def test_rule_64(env):
    """trophies.rarity は bronze・silver・gold・platinum のいずれかでなければならない"""
    _enum(env, "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)", ("bronze", "silver", "gold", "platinum"),
          ("diamond", "GOLD", ""))


def test_rule_65(env):
    """同じプレイヤーが同じトロフィーを 2 回獲得した記録は作れない"""
    rejects(env, E.UniqueViolation, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 2, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 3, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, now())")
    assert rows(env, "SELECT count(*) FROM player.player_trophies WHERE player_id = 1 AND trophy_id = 2") == [(1,)]


def test_rule_66(env):
    """セーブデータはプレイヤー・タイトル・save_slot の組み合わせごとに 1 件だけである"""
    sql = "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (%s, %s, %s, 'k', now())"
    rejects(env, E.UniqueViolation, sql, 1, 1, 1)
    execute(env, sql, 1, 1, 2)
    execute(env, sql, 1, 2, 1)
    execute(env, sql, 2, 1, 1)
    rejects(env, E.UniqueViolation, sql, 2, 1, 1)


def test_rule_67(env):
    """同じ requester_id と addressee_id の組み合わせの friendships は 1 件だけである"""
    sql = "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, %s)"
    rejects(env, E.UniqueViolation, sql, 1, 2, "blocked")
    rejects(env, E.UniqueViolation, sql, 4, 1, "accepted")
    execute(env, sql, 2, 1, "accepted")       # 逆向きは別の組み合わせ
    execute(env, sql, 1, 3, "pending")


def test_rule_68(env):
    """自分自身へのフレンド関係(requester_id = addressee_id)は作れない"""
    for p in (1, 2, 3, 4):
        rejects(env, E.CheckViolation, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, 'pending')", p, p)
    rejects(env, E.CheckViolation, "UPDATE player.friendships SET addressee_id = 1 WHERE requester_id = 1 AND addressee_id = 2")


def test_rule_69(env):
    """friendships.status は pending・accepted・blocked のいずれかでなければならない"""
    _enum(env, "UPDATE player.friendships SET status = %s WHERE requester_id = 1 AND addressee_id = 2", ("pending", "accepted", "blocked"),
          ("rejected", "ACCEPTED", ""))


REPORT = ("INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (%s, %s, 'spam', %s, %s)")


def test_rule_70(env):
    """自分自身を通報する(reporter_id = reported_id)ことはできない"""
    for p in (1, 2, 3, 4):
        rejects(env, E.CheckViolation, REPORT, p, p, "open", None)
    execute(env, REPORT, 1, 2, "open", None)
    rejects(env, E.CheckViolation, "UPDATE player.reports SET reported_id = reporter_id WHERE id = 4")


def test_rule_71(env):
    """reports.status は open・reviewing・actioned・dismissed のいずれかでなければならない"""
    for st in ("open", "reviewing"):
        execute(env, REPORT, 1, 2, st, None)
    for st in ("actioned", "dismissed"):
        execute(env, REPORT, 1, 2, st, "2026-06-01")
    for st in ("closed", "OPEN", "", "pending"):
        rejects(env, E.CheckViolation, REPORT, 1, 2, st, None)
        rejects(env, E.CheckViolation, REPORT, 1, 2, st, "2026-06-01")


def test_rule_72(env):
    """reports は status が actioned か dismissed のときに限り reviewed_at を持つ(未判定なら必ず NULL、判定済みなら必ず値がある)"""
    for st in ("open", "reviewing"):
        execute(env, REPORT, 1, 2, st, None)
        rejects(env, E.CheckViolation, REPORT, 1, 2, st, "2026-06-01")
    for st in ("actioned", "dismissed"):
        execute(env, REPORT, 1, 2, st, "2026-06-01")
        rejects(env, E.CheckViolation, REPORT, 1, 2, st, None)
    rejects(env, E.CheckViolation, "UPDATE player.reports SET status = 'actioned' WHERE id = 4")
    rejects(env, E.CheckViolation, "UPDATE player.reports SET reviewed_at = now() WHERE id = 4")
    rejects(env, E.CheckViolation, "UPDATE player.reports SET reviewed_at = NULL WHERE id = 1")
    rejects(env, E.CheckViolation, "UPDATE player.reports SET status = 'open' WHERE id = 1")


# ---- player_service ロール

def ok(conn, sql, *args):
    conn.execute(sql, args)
    conn.rollback()


def denied(conn, sql, *args):
    with pytest.raises(DENIED):
        conn.execute(sql, args)
    conn.rollback()


def _tables(env):
    return [r[0] for r in rows(env, "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                                    " WHERE n.nspname = 'player' AND c.relkind IN ('r', 'p') ORDER BY 1")]


def test_rule_73(env, service_conn):
    """player_service ロールは player スキーマの表を参照できるが、行を追加できるのは transactions と entitlements だけである"""
    tables = _tables(env)
    assert {"players", "titles", "store_items", "transactions", "entitlements", "subscriptions", "trophies", "player_trophies",
            "save_data", "friendships", "game_sessions", "reports"} <= set(tables)
    for t in tables:
        ok(service_conn, f"SELECT * FROM player.{t} LIMIT 1")
    for t in tables:
        if t not in ("transactions", "entitlements"):
            denied(service_conn, f"INSERT INTO player.{t} DEFAULT VALUES")
    denied(service_conn, "INSERT INTO player.players (username, region, status) VALUES ('svc_x', 'JP', 'active')")
    denied(service_conn, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")
    tx_id = service_conn.execute(
        "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
        " VALUES (4, 3, 2480, 'JPY', 'credit_card', 'completed') RETURNING id").fetchone()[0]
    service_conn.execute("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                         " VALUES (4, 3, %s, 'purchase', now())", (tx_id,))
    service_conn.commit()
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE transaction_id = %s", tx_id) == [(1,)]


def test_rule_74(env, service_conn):
    """player_service ロールが transactions で更新できる列は status だけである(amount などは変更できない)"""
    ok(service_conn, "UPDATE player.transactions SET status = 'refunded' WHERE id = 1")
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = 'transactions'")]
    assert {"amount", "currency", "payment_method", "created_at", "player_id", "store_item_id", "idempotency_key", "id"} <= set(cols)
    for c in cols:
        if c != "status":
            denied(service_conn, f"UPDATE player.transactions SET {c} = {c} WHERE id = 1")
    denied(service_conn, "UPDATE player.transactions SET amount = 1 WHERE id = 1")
    denied(service_conn, "UPDATE player.transactions SET status = 'refunded', amount = 0 WHERE id = 1")
    service_conn.execute("UPDATE player.transactions SET status = 'refunded' WHERE id = 1")
    service_conn.commit()
    assert rows(env, "SELECT status, amount::text FROM player.transactions WHERE id = 1") == [("refunded", "8980.00")]


def test_rule_75(env, service_conn):
    """player_service ロールが entitlements で更新できる列は revoked_at だけである"""
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = 'entitlements'")]
    assert {"player_id", "store_item_id", "transaction_id", "acquisition_type", "acquired_at", "revoked_at", "id"} <= set(cols)
    for c in cols:
        if c != "revoked_at":
            denied(service_conn, f"UPDATE player.entitlements SET {c} = {c} WHERE id = 1")
    service_conn.execute("UPDATE player.entitlements SET revoked_at = now() WHERE id = 1")
    service_conn.commit()
    assert rows(env, "SELECT revoked_at IS NOT NULL FROM player.entitlements WHERE id = 1") == [(True,)]


def test_rule_76(env, service_conn):
    """player_service ロールが reports で更新できる列は status・reviewed_by・reviewed_at・resolution・resolution_note だけである(reason や detail は変更できない)"""
    allowed = {"status", "reviewed_by", "reviewed_at", "resolution", "resolution_note"}
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = 'reports'")]
    assert allowed | {"reason", "detail", "reporter_id", "reported_id", "title_id", "created_at", "id"} <= set(cols)
    for c in cols:
        if c in allowed:
            ok(service_conn, f"UPDATE player.reports SET {c} = {c} WHERE id = 4")
        else:
            denied(service_conn, f"UPDATE player.reports SET {c} = {c} WHERE id = 4")
    denied(service_conn, "UPDATE player.reports SET reason = 'x' WHERE id = 4")
    denied(service_conn, "UPDATE player.reports SET detail = 'x' WHERE id = 4")
    service_conn.execute("UPDATE player.reports SET status = 'actioned', reviewed_by = 9003, reviewed_at = now(), resolution = 'warning',"
                         " resolution_note = 'note' WHERE id = 4")
    service_conn.commit()
    assert rows(env, "SELECT status, reviewed_by, resolution, resolution_note FROM player.reports WHERE id = 4") == [("actioned", 9003, "warning", "note")]


def test_rule_77(env, service_conn):
    """player_service ロールには DELETE の権限が無く、取引・所有権・通報の行を削除できない"""
    for t in _tables(env):
        denied(service_conn, f"DELETE FROM player.{t}")
    denied(service_conn, "DELETE FROM player.transactions WHERE id = 3")
    denied(service_conn, "DELETE FROM player.entitlements WHERE id = 3")
    denied(service_conn, "DELETE FROM player.reports WHERE id = 4")
    denied(service_conn, "TRUNCATE player.reports")
    assert rows(env, "SELECT (SELECT count(*) FROM player.transactions), (SELECT count(*) FROM player.entitlements), (SELECT count(*) FROM player.reports)") == [(3, 3, 4)]


def test_rule_78(env, service_conn):
    """player_service ロールは players を更新できない(プレイヤーの status を変えられない)"""
    denied(service_conn, "UPDATE player.players SET status = 'banned' WHERE id = 4")
    for c in ("id", "username", "region", "created_at", "status"):
        denied(service_conn, f"UPDATE player.players SET {c} = {c} WHERE id = 4")
    assert rows(env, "SELECT status FROM player.players WHERE id = 4") == [("active",)]
