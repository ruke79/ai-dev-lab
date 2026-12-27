import psycopg
import pytest
from psycopg import errors

from domain_rag.config import load_sources
from domain_rag.search import Scope
from h import add_report, execute, rows

SOURCES_TOML = __import__("pathlib").Path(__import__("domain_rag").__file__).parent / "sources.toml"


def violates(env, exc, sql, *args):
    with pytest.raises(exc):
        execute(env, sql, *args)


def test_rule_49(env):
    """players.username は重複できない"""
    violates(env, errors.UniqueViolation, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_01', 'US', 'active')")
    execute(env, "INSERT INTO player.players (username, region, status) VALUES ('brand_new_name', 'US', 'active')")
    violates(env, errors.UniqueViolation, "UPDATE player.players SET username = 'sample_player_02' WHERE id = 1")


def test_rule_50(env):
    """players.status は active・suspended・banned・closed のいずれかでなければならない"""
    for i, s in enumerate(("active", "suspended", "banned", "closed")):
        execute(env, "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)", f"st_{i}", s)
    for s in ("deleted", "ACTIVE", "", "pending"):
        violates(env, errors.CheckViolation, "INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', %s)", f"bad_{s}", s)
        violates(env, errors.CheckViolation, "UPDATE player.players SET status = %s WHERE id = 1", s)
    violates(env, errors.NotNullViolation, "INSERT INTO player.players (username, region, status) VALUES ('nul_st', 'JP', NULL)")


def test_rule_51(env):
    """store_items.item_type は game・dlc・subscription・currency のいずれかで、price は 0 以上でなければならない"""
    ins = "INSERT INTO player.store_items (item_type, price, currency, item_name) VALUES (%s, %s, 'JPY', 'x')"
    for t in ("game", "dlc", "subscription", "currency"):
        execute(env, ins, t, 0)
        execute(env, ins, t, 100)
    for t in ("bundle", "GAME", ""):
        violates(env, errors.CheckViolation, ins, t, 100)
    violates(env, errors.CheckViolation, ins, "game", -1)
    violates(env, errors.CheckViolation, ins, "game", "-0.01")
    violates(env, errors.CheckViolation, "UPDATE player.store_items SET price = -5 WHERE id = 1")
    violates(env, errors.CheckViolation, "UPDATE player.store_items SET item_type = 'bundle' WHERE id = 1")


def test_rule_52(env):
    """transactions.status は pending・completed・failed・refunded のいずれかでなければならない"""
    ins = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
           " VALUES (4, 1, 100, 'JPY', 'wallet', %s)")
    for s in ("pending", "completed", "failed", "refunded"):
        execute(env, ins, s)
    for s in ("cancelled", "PENDING", "", "approved"):
        violates(env, errors.CheckViolation, ins, s)
        violates(env, errors.CheckViolation, "UPDATE player.transactions SET status = %s WHERE id = 1", s)


def test_rule_53(env):
    """entitlements.acquisition_type は purchase・subscription・giveaway のいずれかでなければならない"""
    ins = ("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
           " VALUES (4, %s, %s, %s, now())")
    execute(env, ins, 3, 3, "purchase")
    execute(env, ins, 1, None, "subscription")
    execute(env, ins, 2, None, "giveaway")
    for t in ("gift", "PURCHASE", "", "refund"):
        violates(env, errors.CheckViolation, ins, 4, 3, t)
        violates(env, errors.CheckViolation, "UPDATE player.entitlements SET acquisition_type = %s WHERE id = 1", t)


def test_rule_54(env):
    """acquisition_type が purchase の所有権は transaction_id を必ず持つ"""
    ins = ("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
           " VALUES (4, %s, %s, %s, now())")
    violates(env, errors.CheckViolation, ins, 3, None, "purchase")
    violates(env, errors.CheckViolation, "UPDATE player.entitlements SET transaction_id = NULL WHERE id = 1")
    violates(env, errors.CheckViolation, "UPDATE player.entitlements SET acquisition_type = 'purchase' WHERE id = 3")
    execute(env, ins, 3, 3, "purchase")
    execute(env, ins, 1, None, "giveaway")
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE acquisition_type = 'purchase' AND transaction_id IS NULL")[0][0] == 0


def test_rule_55(env):
    """同じプレイヤー・同じ商品について、取り消されていない(revoked_at IS NULL)所有権は 1 件しか持てない"""
    ins = ("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at)"
           " VALUES (%s, %s, NULL, 'giveaway', now(), %s)")
    violates(env, errors.UniqueViolation, ins, 1, 1, None)                 # プレイヤー 1 は商品 1 を所有している
    execute(env, ins, 2, 4, "2026-05-01")                                  # 取り消し済みは何件でもよい
    execute(env, ins, 2, 4, None)                                          # 有効な 1 件
    violates(env, errors.UniqueViolation, ins, 2, 4, None)                 # 有効な 2 件目
    violates(env, errors.UniqueViolation, "UPDATE player.entitlements SET revoked_at = NULL WHERE id = 2")
    execute(env, ins, 4, 4, None)                                          # 別のプレイヤー
    execute(env, ins, 2, 5, None)                                          # 別の商品


def test_rule_56(env):
    """同じプレイヤー・同じ商品について、pending の取引は同時に 1 件しか存在できない"""
    ins = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
           " VALUES (%s, %s, 100, 'JPY', 'wallet', %s)")
    execute(env, ins, 4, 1, "pending")
    violates(env, errors.UniqueViolation, ins, 4, 1, "pending")
    execute(env, ins, 4, 1, "completed")
    execute(env, ins, 4, 1, "failed")
    execute(env, ins, 4, 2, "pending")
    execute(env, ins, 1, 1, "pending")
    violates(env, errors.UniqueViolation, "UPDATE player.transactions SET status = 'pending' WHERE id = 3 OR"
                                          " (player_id = 4 AND store_item_id = 1 AND status = 'failed')")
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND store_item_id = 1 AND status = 'pending'")[0][0] == 1


def test_rule_57(env):
    """同じプレイヤーの取引で idempotency_key は重複できない(NULL は除く)"""
    ins = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
           " VALUES (%s, %s, 100, 'JPY', 'wallet', 'completed', %s)")
    execute(env, ins, 4, 1, "same-key-0001")
    violates(env, errors.UniqueViolation, ins, 4, 2, "same-key-0001")
    violates(env, errors.UniqueViolation, ins, 4, 1, "same-key-0001")
    execute(env, ins, 1, 1, "same-key-0001")           # 別のプレイヤーなら同じキーでよい
    execute(env, ins, 4, 1, None)
    execute(env, ins, 4, 1, None)                      # NULL は重複してよい
    execute(env, ins, 4, 1, "other-key-0002")


def test_rule_58(env):
    """subscriptions.status は active・cancelled・expired のいずれかでなければならない"""
    ins = "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 7, '2026-01-01', true, %s)"
    for s in ("active", "cancelled", "expired"):
        execute(env, ins, s)
    for s in ("paused", "ACTIVE", "", "canceled"):
        violates(env, errors.CheckViolation, ins, s)
        violates(env, errors.CheckViolation, "UPDATE player.subscriptions SET status = %s WHERE id = 1", s)


def test_rule_59(env):
    """trophies.rarity は bronze・silver・gold・platinum のいずれかでなければならない"""
    ins = "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, 'x', %s)"
    for s in ("bronze", "silver", "gold", "platinum"):
        execute(env, ins, s)
    for s in ("diamond", "Gold", ""):
        violates(env, errors.CheckViolation, ins, s)
        violates(env, errors.CheckViolation, "UPDATE player.trophies SET rarity = %s WHERE id = 1", s)


def test_rule_60(env):
    """同じプレイヤーが同じトロフィーを 2 回獲得した記録は作れない"""
    violates(env, errors.UniqueViolation, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 2, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 3, now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, now())")
    violates(env, errors.UniqueViolation, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (2, 2, '2020-01-01')")


def test_rule_61(env):
    """セーブデータはプレイヤー・タイトル・save_slot の組み合わせごとに 1 件である"""
    ins = "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (%s, %s, %s, %s, now())"
    violates(env, errors.UniqueViolation, ins, 1, 1, 1, "other/key")
    execute(env, ins, 1, 1, 2, "k2")
    execute(env, ins, 1, 2, 1, "k3")
    execute(env, ins, 2, 1, 1, "k4")
    violates(env, errors.UniqueViolation, ins, 2, 1, 1, "k5")
    assert rows(env, "SELECT count(*) FROM player.save_data WHERE player_id = 1 AND title_id = 1 AND save_slot = 1")[0][0] == 1


def test_rule_62(env):
    """自分自身へのフレンド申請(requester_id = addressee_id)は登録できない"""
    for s in ("pending", "accepted", "blocked"):
        violates(env, errors.CheckViolation, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 2, %s)", s)
    violates(env, errors.CheckViolation, "UPDATE player.friendships SET addressee_id = 1 WHERE requester_id = 1 AND addressee_id = 2")
    execute(env, "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (2, 3, 'pending')")


def test_rule_63(env):
    """同じ申請者と相手の組み合わせのフレンド関係は 1 件だけで、status は pending・accepted・blocked のいずれかである"""
    ins = "INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (%s, %s, %s)"
    for s in ("pending", "accepted", "blocked"):
        violates(env, errors.UniqueViolation, ins, 1, 2, s)             # (1, 2) はすでにある
    execute(env, ins, 2, 3, "pending")
    execute(env, ins, 3, 4, "accepted")
    execute(env, ins, 2, 4, "blocked")
    for s in ("rejected", "ACCEPTED", ""):
        violates(env, errors.CheckViolation, ins, 3, 1, s)
        violates(env, errors.CheckViolation, "UPDATE player.friendships SET status = %s WHERE requester_id = 1 AND addressee_id = 2", s)
    assert rows(env, "SELECT count(*) FROM player.friendships WHERE requester_id = 1 AND addressee_id = 2")[0][0] == 1


def test_rule_64(env):
    """自分自身を通報する(reporter_id = reported_id)ことはできない"""
    violates(env, errors.CheckViolation, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 1, 'spam', 'open')")
    violates(env, errors.CheckViolation, "UPDATE player.reports SET reported_id = reporter_id WHERE id = 4")
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")


def test_rule_65(env):
    """reports.status は open・reviewing・actioned・dismissed のいずれかでなければならない"""
    ins = "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, %s)"
    execute(env, ins, "open", None)
    execute(env, ins, "reviewing", None)
    execute(env, ins, "actioned", "2026-06-01")
    execute(env, ins, "dismissed", "2026-06-01")
    for s in ("closed", "OPEN", "", "resolved"):
        violates(env, errors.CheckViolation, ins, s, None)
        violates(env, errors.CheckViolation, ins, s, "2026-06-01")
        violates(env, errors.CheckViolation, "UPDATE player.reports SET status = %s WHERE id = 4", s)


def test_rule_66(env):
    """通報の status が actioned または dismissed であることと reviewed_at が入っていることは常に一致する"""
    ins = "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, %s)"
    violates(env, errors.CheckViolation, ins, "open", "2026-06-01")
    violates(env, errors.CheckViolation, ins, "reviewing", "2026-06-01")
    violates(env, errors.CheckViolation, ins, "actioned", None)
    violates(env, errors.CheckViolation, ins, "dismissed", None)
    violates(env, errors.CheckViolation, "UPDATE player.reports SET status = 'actioned' WHERE id = 4")
    violates(env, errors.CheckViolation, "UPDATE player.reports SET reviewed_at = now() WHERE id = 4")
    violates(env, errors.CheckViolation, "UPDATE player.reports SET reviewed_at = NULL WHERE id = 1")
    violates(env, errors.CheckViolation, "UPDATE player.reports SET status = 'open' WHERE id = 3")
    execute(env, ins, "open", None)
    execute(env, ins, "reviewing", None)
    execute(env, ins, "actioned", "2026-06-01")
    execute(env, ins, "dismissed", "2026-06-01")
    assert rows(env, "SELECT count(*) FROM player.reports WHERE (status IN ('actioned', 'dismissed')) <> (reviewed_at IS NOT NULL)")[0][0] == 0


def test_rule_67(env):
    """player_library ビューには取り消されていない所有権だけが現れる"""
    lib = set(rows(env, "SELECT player_id, store_item_id FROM player.player_library"))
    assert lib == {(1, 1), (1, 6)}                         # サンプルの取り消し済み (2, 4) は現れない
    assert lib == set(rows(env, "SELECT player_id, store_item_id FROM player.entitlements WHERE revoked_at IS NULL"))
    execute(env, "UPDATE player.entitlements SET revoked_at = now() WHERE id = 1")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at, revoked_at) VALUES"
                 " (4, 2, 'giveaway', now(), NULL), (4, 5, 'giveaway', now(), now())")
    assert set(rows(env, "SELECT player_id, store_item_id FROM player.player_library")) == {(1, 6), (4, 2)}


def denied(conn, sql, *args):
    with pytest.raises(errors.InsufficientPrivilege):
        with conn.transaction():
            conn.execute(sql, args)


def allowed(conn, sql, *args):
    with conn.transaction():
        return conn.execute(sql, args)


def test_rule_68(service_conn):
    """player_service ロールは player.reports について status・reviewed_by・reviewed_at・resolution・resolution_note の列だけ更新できる"""
    c = service_conn
    allowed(c, "UPDATE player.reports SET status = 'reviewing' WHERE id = 4")
    allowed(c, "UPDATE player.reports SET reviewed_by = 9003 WHERE id = 4")
    allowed(c, "UPDATE player.reports SET resolution = 'warning' WHERE id = 4")
    allowed(c, "UPDATE player.reports SET resolution_note = 'note' WHERE id = 4")
    allowed(c, "UPDATE player.reports SET status = 'actioned', reviewed_at = now() WHERE id = 4")
    assert c.execute("SELECT status, reviewed_by, resolution, resolution_note, reviewed_at IS NOT NULL FROM player.reports"
                     " WHERE id = 4").fetchone() == ("actioned", 9003, "warning", "note", True)
    for col, value in (("id", 999), ("reporter_id", 2), ("reported_id", 2), ("title_id", 2), ("reason", "x"), ("detail", "x"),
                       ("created_at", "2020-01-01")):
        denied(c, f"UPDATE player.reports SET {col} = %s WHERE id = 4", value)
    # 行の追加 · 削除もできない
    denied(c, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")
    denied(c, "DELETE FROM player.reports WHERE id = 4")


def test_rule_69(service_conn):
    """player_service ロールは transactions と entitlements に行を追加できるが、更新できるのは transactions.status と entitlements.revoked_at だけである"""
    c = service_conn
    tx = allowed(c, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
                    " VALUES (4, 1, 8980, 'JPY', 'wallet', 'pending', 'svc-key-0001') RETURNING id").fetchone()[0]
    en = allowed(c, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                    " VALUES (4, 1, %s, 'purchase', now()) RETURNING id", tx).fetchone()[0]
    allowed(c, "UPDATE player.transactions SET status = 'completed' WHERE id = %s", tx)
    allowed(c, "UPDATE player.entitlements SET revoked_at = now() WHERE id = %s", en)
    for col, value in (("id", 999999), ("player_id", 1), ("store_item_id", 2), ("amount", 1), ("currency", "USD"),
                       ("payment_method", "x"), ("created_at", "2020-01-01"), ("idempotency_key", "zzzzzzzz")):
        denied(c, f"UPDATE player.transactions SET {col} = %s WHERE id = %s", value, tx)
    for col, value in (("id", 999999), ("player_id", 1), ("store_item_id", 2), ("transaction_id", None),
                       ("acquisition_type", "giveaway"), ("acquired_at", "2020-01-01")):
        denied(c, f"UPDATE player.entitlements SET {col} = %s WHERE id = %s", value, en)
    assert c.execute("SELECT status, amount FROM player.transactions WHERE id = %s", (tx,)).fetchone() == ("completed", 8980)
    assert c.execute("SELECT revoked_at IS NOT NULL FROM player.entitlements WHERE id = %s", (en,)).fetchone() == (True,)


def test_rule_70(env, service_conn):
    """player_service ロールは player スキーマの行を削除できず、players・store_items・titles などは参照しかできない"""
    c = service_conn
    tables = [r[0] for r in rows(env, "SELECT tablename FROM pg_tables WHERE schemaname = 'player' ORDER BY 1")]
    assert {"players", "store_items", "titles", "reports", "transactions", "entitlements"} <= set(tables)
    for t in tables:
        denied(c, f"DELETE FROM player.{t}")
        denied(c, f"TRUNCATE player.{t} CASCADE")
    writable = {"reports", "transactions", "entitlements"}
    for t in tables:
        if t in writable:
            continue
        allowed(c, f"SELECT * FROM player.{t} LIMIT 1")
        cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                        " AND table_name = %s ORDER BY ordinal_position", t)]
        denied(c, f"INSERT INTO player.{t} DEFAULT VALUES")
        for col in cols:
            denied(c, f"UPDATE player.{t} SET {col} = {col}")
    for v in ("rag_title_docs", "rag_store_docs", "rag_report_docs", "player_library"):
        allowed(c, f"SELECT * FROM player.{v} LIMIT 1")
    denied(c, "INSERT INTO player.players (username, region, status) VALUES ('svc_new', 'JP', 'active')")
    denied(c, "UPDATE player.store_items SET price = 0 WHERE id = 1")
    denied(c, "UPDATE player.titles SET title_name = 'x' WHERE id = 1")


def test_rule_71(review):
    """review.suggestion.status は PENDING・NO_SUGGESTION・DECIDED・SUPERSEDED のいずれか、suggested_decision は actioned・dismissed または NULL でなければならない"""
    env = review
    ins = ("INSERT INTO review.suggestion (report_id, created_by, status, suggested_decision, checks, precedents, warnings)"
           " VALUES (4, 'u', %s, %s, '[]', '[]', '{}')")
    for s in ("PENDING", "NO_SUGGESTION", "DECIDED", "SUPERSEDED"):
        for d in ("actioned", "dismissed", None):
            execute(env, ins, s, d)
    for s in ("pending", "DONE", "", "REJECTED"):
        violates(env, errors.CheckViolation, ins, s, None)
    for d in ("insufficient", "ACTIONED", "", "warning"):
        violates(env, errors.CheckViolation, ins, "PENDING", d)
    violates(env, errors.NotNullViolation, ins, None, None)
    violates(env, errors.CheckViolation, "UPDATE review.suggestion SET status = 'CLOSED'")
    violates(env, errors.CheckViolation, "UPDATE review.suggestion SET suggested_decision = 'insufficient'")


def test_rule_72(env):
    """RAG に公開する通報事例(rag_report_docs)には、判定済み(actioned・dismissed)の通報だけが含まれ、open・reviewing の通報は含まれない"""
    reviewing = add_report(env, status="reviewing")
    opened = add_report(env, status="open")
    actioned = add_report(env, status="actioned", resolution="warning", note="確認した")
    dismissed = add_report(env, status="dismissed", note="根拠なし")
    keys = {r[0] for r in rows(env, "SELECT doc_key FROM player.rag_report_docs")}
    assert keys == {"report/1", "report/2", "report/3", f"report/{actioned}", f"report/{dismissed}"}
    assert "report/4" not in keys and f"report/{reviewing}" not in keys and f"report/{opened}" not in keys
    env.ingestor.run()
    indexed = {r[0] for r in rows(env, "SELECT path FROM drag.document WHERE source = 'gns-reports'")}
    assert indexed == keys


def test_rule_73(env):
    """RAG に公開する通報事例には、通報者・被通報者のユーザー名や ID、審査した担当者は含まれない"""
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7777701, 'reporter_zq9x', 'JP', 'active'),"
                 " (7777702, 'reported_zq9x', 'JP', 'active')")
    rid = add_report(env, reporter=7777701, reported=7777702, status="actioned", resolution="warning", note="ログで確認した。",
                     reviewed_by=8888801, detail="味方を妨害された。")
    rid2 = add_report(env, reporter=7777702, reported=7777701, status="dismissed", note="根拠がなかった。", reviewed_by=8888801)
    cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                    " AND table_name = 'rag_report_docs' ORDER BY ordinal_position")]
    assert cols == ["doc_key", "title", "body"]
    docs = rows(env, "SELECT doc_key, title, body FROM player.rag_report_docs")
    assert {f"report/{rid}", f"report/{rid2}"} <= {d[0] for d in docs}
    usernames = [r[0] for r in rows(env, "SELECT username FROM player.players")]
    for d in docs:
        text = "\n".join(d)
        for forbidden in usernames + ["7777701", "7777702", "8888801", "9001", "9002"]:
            assert forbidden not in text, (d[0], forbidden)


def _search(env, roles, source, q="通報 暴言 メッセージ 不正 ランキング 星降る王国 トロフィー 設計"):
    return env.retriever.retrieve(q, 10, Scope(roles=tuple(roles), sources=(source,) if source else None)).hits


def test_rule_74(env):
    """通報事例のソース(gns-reports)は CS ロールにだけ検索が許可される"""
    src = {s.name: s for s in load_sources(str(SOURCES_TOML))}
    assert src["gns-reports"].allowed_roles == ("CS",)
    env.ingestor.run()
    assert {tuple(r[0]) for r in rows(env, "SELECT allowed_roles FROM drag.document WHERE source = 'gns-reports'")} == {("CS",)}
    assert len(_search(env, ["CS"], "gns-reports")) > 0
    assert any(h.source == "gns-reports" for h in _search(env, ["CS"], None))
    for roles in ([], ["PLAYER"], ["ADMIN"], ["HR"], ["ADMIN", "PLAYER"]):
        assert _search(env, roles, "gns-reports") == [], roles
        assert not any(h.source == "gns-reports" for h in _search(env, roles, None)), roles


def test_rule_75(env):
    """タイトル・ストア商品・ドメイン分析のソースにはロールの制限がない"""
    src = {s.name: s for s in load_sources(str(SOURCES_TOML))}
    for name in ("domain-analysis", "gns-titles", "gns-store"):
        assert src[name].allowed_roles == (), name
    env.ingestor.run()
    for name in ("domain-analysis", "gns-titles", "gns-store"):
        assert {tuple(r[0]) for r in rows(env, "SELECT allowed_roles FROM drag.document WHERE source = %s", name)} == {()}, name
        for roles in ([], ["PLAYER"], ["CS"]):
            assert len(_search(env, roles, name)) > 0, (name, roles)


def test_rule_76(env):
    """RAG に公開するタイトル文書・ストア商品文書はカタログ情報(タイトル・トロフィー・商品・価格)だけで、プレイヤー個人のデータを含まない"""
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7777701, 'buyer_zq9x', 'JP', 'active')")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (7777701, 1, 'giveaway', now())")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (7777701, 1, now())")
    execute(env, "INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (7777701, 1, 1, 'save/zq9x', now())")
    for view in ("rag_title_docs", "rag_store_docs"):
        used = {r[0] for r in rows(env, "SELECT table_name FROM information_schema.view_table_usage WHERE view_schema = 'player'"
                                        " AND view_name = %s", view)}
        assert used <= {"titles", "trophies", "store_items"}, (view, used)
        cols = [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player'"
                                        " AND table_name = %s ORDER BY ordinal_position", view)]
        assert cols == ["doc_key", "title", "body"]
        usernames = [r[0] for r in rows(env, "SELECT username FROM player.players")]
        docs = rows(env, f"SELECT doc_key, title, body FROM player.{view}")
        assert docs
        for d in docs:
            for forbidden in usernames + ["7777701", "save/zq9x", "credit_card", "wallet"]:
                assert forbidden not in "\n".join(d), (view, d[0], forbidden)
    assert len(rows(env, "SELECT 1 FROM player.rag_title_docs")) == rows(env, "SELECT count(*) FROM player.titles")[0][0]
    assert len(rows(env, "SELECT 1 FROM player.rag_store_docs")) == rows(env, "SELECT count(*) FROM player.store_items")[0][0]
    body = rows(env, "SELECT body FROM player.rag_title_docs WHERE doc_key = 'title/1'")[0][0]
    assert "最初の一歩" in body and "星降る王国 通常版" in body and "8,980 JPY" in body


def test_rule_77(env):
    """RAG の通報事例の判定は、status が actioned なら「措置あり」、それ以外(dismissed)は「措置なし(却下)」と表記される"""
    a = add_report(env, status="actioned", resolution="warning", note="確認した")
    d = add_report(env, status="dismissed", note="根拠なし")
    docs = dict(rows(env, "SELECT r.id, v.body FROM player.rag_report_docs v JOIN player.reports r ON v.doc_key = 'report/' || r.id"))
    statuses = dict(rows(env, "SELECT id, status FROM player.reports"))
    assert set(docs) == {1, 2, 3, a, d}
    for rid, body in docs.items():
        line = [x for x in body.splitlines() if x.startswith("- 判定:")]
        assert len(line) == 1
        if statuses[rid] == "actioned":
            assert line[0] == "- 判定: 措置あり", rid
        else:
            assert statuses[rid] == "dismissed" and line[0] == "- 判定: 措置なし(却下)", rid


def test_rule_78(env):
    """RAG 文書の各項目は元の値が NULL のとき行ごと省かれる(発売日・ジャンル・措置・対象タイトルなど)"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform, release_date, genre, description) VALUES"
                 " (50, '無名の試作', 'PS5', NULL, NULL, NULL)")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name, description) VALUES"
                 " (50, NULL, 'currency', 500, 'JPY', '説明なしチャージ', NULL)")
    rid = add_report(env, status="dismissed", title_id=None, detail=None, note=None)
    title = rows(env, "SELECT body FROM player.rag_title_docs WHERE doc_key = 'title/50'")[0][0]
    assert title is not None and "プラットフォーム: PS5" in title
    for label in ("発売日", "ジャンル", "概要", "トロフィー", "ストア商品"):
        assert label not in title, label
    full = rows(env, "SELECT body FROM player.rag_title_docs WHERE doc_key = 'title/1'")[0][0]
    for label in ("発売日", "ジャンル", "概要", "トロフィー", "ストア商品"):
        assert label in full, label
    store = rows(env, "SELECT body FROM player.rag_store_docs WHERE doc_key = 'store-item/50'")[0][0]
    assert store is not None and "価格: 500 JPY" in store
    assert "対象タイトル" not in store and "説明" not in store
    assert "対象タイトル" in rows(env, "SELECT body FROM player.rag_store_docs WHERE doc_key = 'store-item/1'")[0][0]
    rep = rows(env, "SELECT body FROM player.rag_report_docs WHERE doc_key = %s", f"report/{rid}")[0][0]
    assert rep is not None and "- 判定:" in rep and "- 審査日:" in rep
    for label in ("- 措置:", "対象タイトル", "通報内容", "判定の根拠"):
        assert label not in rep, label
    sample3 = rows(env, "SELECT body FROM player.rag_report_docs WHERE doc_key = 'report/3'")[0][0]
    assert "- 措置:" not in sample3 and "対象タイトル" in sample3          # 却下 = 措置が NULL
    assert "- 措置: warning" in rows(env, "SELECT body FROM player.rag_report_docs WHERE doc_key = 'report/2'")[0][0]
    for body in (title, store, rep):
        assert all(line.strip() != "-" and not line.rstrip().endswith(": ") for line in body.splitlines())
