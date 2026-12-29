import logging

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import PLAYER4, STAFF, ADMIN, URL, rows, execute
from domain_rag import purchase
from _rulehelp import P1, P2, P3, buy, tx_count, tx_status, ents, confirm, refund, audit, rejects, blocked

UV = psycopg.errors.UniqueViolation
TXINS = ("INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at,"
         " idempotency_key) VALUES (%s, %s, %s, 100, 'JPY', %s, %s, now() - make_interval(secs => %s), %s)")


def add_tx(env, tx_id, player, item, status="pending", age=0, key=None, method="credit_card"):
    execute(env, TXINS, tx_id, player, item, method, status, age, key)


def test_rule_1(env):
    """User-Role に PLAYER が含まれない、または User-Id が数字でないとき、購入(POST /api/player/purchases)は 403 で拒否される"""
    n = tx_count(env)
    for h in (STAFF, ADMIN, {}, {"User-Id": "4"}, {"User-Role": "CS,ADMIN", "User-Id": "4"},
              {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER"}, {"User-Role": "PLAYER", "User-Id": "4a"}):
        assert buy(env, headers=h).status_code == 403, h
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env).status_code == 201


def test_rule_2(env):
    """Idempotency-Key ヘッダーが無い、または [A-Za-z0-9_-]{8,64} に全体一致しないとき、購入は 400 で拒否され取引は作られない"""
    n = tx_count(env)
    for k in (None, "short12", "a" * 65, "bad key 01", "abcd/efgh", "abcdefg!", "abcdefgh!"):
        assert buy(env, key=k).status_code == 400, k
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env, item=3, key="aB3_-xyz").status_code == 201
    assert buy(env, item=5, key="k" * 64).status_code == 201


def test_rule_3(env):
    """storeItemId が 1 未満、または paymentMethod が ^[a-z_]{3,32}$ に合わないとき、購入リクエストは検証エラーで拒否される"""
    n = tx_count(env)
    for item in (0, -1):
        assert buy(env, item=item).status_code == 422
    for m in ("ab", "a" * 33, "Credit", "card1", "credit card", "", "credit-card"):
        assert buy(env, method=m).status_code == 422, m
    assert tx_count(env) == n
    assert buy(env, item=3, key="k" * 8, method="abc").status_code == 201
    assert buy(env, item=5, key="j" * 8, method="a" * 32).status_code == 201


def test_rule_4(env):
    """購入するプレイヤーが存在しない、または players.status が active でないとき、購入は 403 PLAYER_NOT_ACTIVE で拒否される"""
    n = tx_count(env)
    r = buy(env, headers={"User-Role": "PLAYER", "User-Id": "999"})
    assert (r.status_code, r.json()) == (403, {"code": "PLAYER_NOT_ACTIVE"})
    r = buy(env, headers=P3)   # suspended
    assert (r.status_code, r.json()) == (403, {"code": "PLAYER_NOT_ACTIVE"})
    for st in ("banned", "closed", "suspended"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", st)
        r = buy(env)
        assert (r.status_code, r.json()) == (403, {"code": "PLAYER_NOT_ACTIVE"}), st
    assert tx_count(env) == n
    execute(env, "UPDATE player.players SET status = 'active' WHERE id = 4")
    assert buy(env).status_code == 201


def test_rule_5(env):
    """同じプレイヤーが同じ Idempotency-Key と同じ storeItemId で購入を再送したとき、新しい取引は作られず、ゲートウェイへの課金もされず、既存の取引がそのまま返る"""
    n = tx_count(env)
    a = buy(env)
    assert a.status_code == 201 and len(env.gateway.calls) == 1
    b = buy(env)
    assert b.status_code == 201 and b.json() == a.json()
    assert tx_count(env) == n + 1 and len(env.gateway.calls) == 1
    # pending の取引でも同じ
    env.gateway.down = True
    c = buy(env, item=5, key="idem-key-0002")
    env.gateway.down = False
    d = buy(env, item=5, key="idem-key-0002")
    assert d.status_code == 202 and d.json() == c.json() and d.json()["status"] == "pending"
    assert tx_count(env) == n + 2 and len(env.gateway.calls) == 1


def test_rule_6(env):
    """同じプレイヤーが使用済みの Idempotency-Key を別の storeItemId で送ったとき、購入は 422 IDEMPOTENCY_KEY_REUSED で拒否される"""
    assert buy(env, item=3).status_code == 201
    n = tx_count(env)
    r = buy(env, item=5)
    assert (r.status_code, r.json()) == (422, {"code": "IDEMPOTENCY_KEY_REUSED"})
    assert tx_count(env) == n and len(env.gateway.calls) == 1


def test_rule_7(env):
    """同じ Idempotency-Key と同じ storeItemId で paymentMethod だけを変えて再送したとき、支払い方法は比較されず既存の取引が返る"""
    a = buy(env, method="credit_card")
    b = buy(env, method="wallet")
    assert b.status_code == 201 and b.json() == a.json()
    assert len(env.gateway.calls) == 1
    assert rows(env, "SELECT payment_method FROM player.transactions WHERE id = %s", a.json()["transactionId"]) == [("credit_card",)]


def test_rule_8(env):
    """Idempotency-Key の再送であっても、その時点でプレイヤーが active でなければ、既存の取引は返らず PLAYER_NOT_ACTIVE になる"""
    assert buy(env).status_code == 201
    for st in ("suspended", "banned", "closed"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", st)
        r = buy(env)
        assert (r.status_code, r.json()) == (403, {"code": "PLAYER_NOT_ACTIVE"})


def test_rule_9(env):
    """Idempotency-Key の重複判定はプレイヤー単位であり、別のプレイヤーが同じキーを使っても別の取引として扱われる"""
    a = buy(env, item=3, headers=PLAYER4, key="shared-key-01")
    b = buy(env, item=3, headers=P2, key="shared-key-01")
    c = buy(env, item=5, headers=P1, key="shared-key-01")     # 別の商品でも IDEMPOTENCY_KEY_REUSED にならない
    assert a.status_code == b.status_code == c.status_code == 201
    assert len({a.json()["transactionId"], b.json()["transactionId"], c.json()["transactionId"]}) == 3
    assert len(env.gateway.calls) == 3
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE idempotency_key = 'shared-key-01'") == [(3,)]


def test_rule_10(env):
    """storeItemId に該当する store_items が無いとき、購入は 404 ITEM_NOT_FOUND で拒否される"""
    n = tx_count(env)
    r = buy(env, item=999)
    assert (r.status_code, r.json()) == (404, {"code": "ITEM_NOT_FOUND"})
    assert tx_count(env) == n


def test_rule_11(env):
    """商品の item_type が game でも dlc でもない(subscription・currency)とき、購入は 422 ITEM_NOT_SELLABLE_HERE で拒否される"""
    n = tx_count(env)
    for i, item in enumerate((7, 8, 9)):
        r = buy(env, item=item, key=f"sellable-{i:04d}")
        assert (r.status_code, r.json()) == (422, {"code": "ITEM_NOT_SELLABLE_HERE"})
    assert tx_count(env) == n
    assert buy(env, item=4, key="sellable-game").status_code == 201     # game
    assert buy(env, item=3, key="sellable-dlc1").status_code == 201     # dlc


def test_rule_12(env):
    """プレイヤーがその商品の取り消されていない(revoked_at IS NULL)entitlement を持っているとき、購入は 409 ALREADY_OWNED で拒否される"""
    n = tx_count(env)
    r = buy(env, item=1, headers=P1, key="owned-key-01")      # 購入で取得
    assert (r.status_code, r.json()) == (409, {"code": "ALREADY_OWNED"})
    r = buy(env, item=6, headers=P1, key="owned-key-02")      # 無料配布で取得
    assert (r.status_code, r.json()) == (409, {"code": "ALREADY_OWNED"})
    assert tx_count(env) == n and env.gateway.calls == []


def test_rule_13(env):
    """entitlement が取り消し済み(revoked_at あり)だけのとき、同じ商品は ALREADY_OWNED にならず再び購入できる"""
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 2 AND store_item_id = 4 AND revoked_at IS NOT NULL") == [(1,)]
    r = buy(env, item=4, headers=P2)
    assert r.status_code == 201 and r.json()["status"] == "completed"
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 2 AND store_item_id = 4 AND revoked_at IS NULL") == [(1,)]


def test_rule_14(env):
    """同じプレイヤーと同じ商品に pending の取引がすでにあるとき、新しい購入は 409 PURCHASE_IN_PROGRESS で拒否される"""
    env.gateway.down = True
    assert buy(env, key="pending-key-1").status_code == 202
    env.gateway.down = False
    n = tx_count(env)
    r = buy(env, key="pending-key-2")
    assert (r.status_code, r.json()) == (409, {"code": "PURCHASE_IN_PROGRESS"})
    assert tx_count(env) == n and env.gateway.calls == []


def test_rule_15(env):
    """同じプレイヤーと同じ商品について status が pending の取引は同時に 1 件しか存在できない"""
    add_tx(env, 500, 4, 3, "pending")
    rejects(env, UV, TXINS, 501, 4, 3, "credit_card", "pending", 0, None)
    add_tx(env, 502, 4, 5, "pending")          # 別の商品
    add_tx(env, 503, 2, 3, "pending")          # 別のプレイヤー
    add_tx(env, 504, 4, 3, "failed")           # pending でなければ何件でも
    add_tx(env, 505, 4, 3, "completed")
    rejects(env, UV, "UPDATE player.transactions SET status = 'pending' WHERE id = 504")
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND store_item_id = 3 AND status = 'pending'") == [(1,)]


def test_rule_16(env):
    """同じプレイヤーで同じ idempotency_key(NULL 以外)を持つ取引は 1 件しか存在できない"""
    add_tx(env, 500, 4, 3, "completed", key="dup-key-0001")
    rejects(env, UV, TXINS, 501, 4, 5, "credit_card", "failed", 0, "dup-key-0001")
    add_tx(env, 502, 2, 3, "completed", key="dup-key-0001")     # 別のプレイヤー
    add_tx(env, 503, 4, 5, "failed", key=None)                  # NULL は何件でも
    add_tx(env, 504, 4, 5, "failed", key=None)
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND idempotency_key = 'dup-key-0001'") == [(1,)]


def test_rule_17(env):
    """同じ Idempotency-Key の購入が同時に 2 つ届いて挿入が一意制約に当たったとき、後の方は PURCHASE_IN_PROGRESS(409)になる"""
    # 先の購入が挿入してまだコミットしていない状態を別の接続で作り、その間に同じキーの購入を届かせる。
    out, alive = blocked(
        "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
        " VALUES (4, 3, 2480, 'JPY', 'credit_card', 'pending', 'race-key-0001')",
        [lambda: buy(env, item=3, key="race-key-0001")])
    assert alive == [True], "後の購入は先の挿入の確定を待っていなければならない(同時に届いた状況)"
    r = out[0]
    assert not isinstance(r, Exception), r
    assert (r.status_code, r.json()) == (409, {"code": "PURCHASE_IN_PROGRESS"})
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE idempotency_key = 'race-key-0001'") == [(1,)]
    assert env.gateway.calls == []


def test_rule_18(env):
    """取引の amount と currency は購入時点の store_items の price と currency から決まり、リクエストからは指定できない"""
    r = buy(env, item=3, extra={"amount": "1", "currency": "USD", "price": 1})
    assert r.status_code == 201
    assert (r.json()["amount"], r.json()["currency"]) == ("2480.00", "JPY")
    assert rows(env, "SELECT amount::text, currency::text FROM player.transactions WHERE id = %s", r.json()["transactionId"]) == [("2480.00", "JPY")]
    assert env.gateway.calls[-1][2:4] == ("2480.00", "JPY")
    # 購入時点の価格: 価格を変えた後の購入は新しい価格になる
    execute(env, "UPDATE player.store_items SET price = 999.50, currency = 'USD' WHERE id = 5")
    r = buy(env, item=5, key="idem-key-0002", extra={"amount": "1200", "currency": "JPY"})
    assert r.status_code == 201 and (r.json()["amount"], r.json()["currency"]) == ("999.50", "USD")
    assert rows(env, "SELECT amount::text, currency::text FROM player.transactions WHERE id = %s", r.json()["transactionId"]) == [("999.50", "USD")]


def test_rule_19(env):
    """購入が受け付けられたとき、取引は status = pending で作られ、ゲートウェイを呼ぶ前に確定(commit)される"""
    tx, created = purchase.begin(env.pool, 4, 3, "credit_card", "begin-key-01")
    assert created and tx.status == "pending"
    assert env.gateway.calls == [] and env.gateway.charges == {}       # まだゲートウェイは呼ばれていない
    with psycopg.connect(URL) as other:                                  # 別の接続から見える = コミット済み
        assert other.execute("SELECT status FROM player.transactions WHERE id = %s", (tx.id,)).fetchone() == ("pending",)
    # HTTP 経由: ゲートウェイに届かなくても pending の取引が確定して残っている
    env.gateway.down = True
    r = buy(env, item=5, key="begin-key-02")
    assert r.status_code == 202
    with psycopg.connect(URL) as other:
        assert other.execute("SELECT status FROM player.transactions WHERE id = %s", (r.json()["transactionId"],)).fetchone() == ("pending",)


def test_rule_20(env):
    """ゲートウェイが approved を返したとき、取引は pending から completed になり、同じトランザクションで acquisition_type = purchase・transaction_id 付きの entitlement が作られる"""
    r = buy(env)
    assert r.status_code == 201 and r.json()["status"] == "completed"
    tx_id = r.json()["transactionId"]
    assert env.gateway.charges[f"tx-{tx_id}"] == "approved"
    e = rows(env, "SELECT id, player_id, store_item_id, acquisition_type, transaction_id, revoked_at FROM player.entitlements"
                  " WHERE transaction_id = %s", tx_id)
    assert len(e) == 1 and e[0][1:] == (4, 3, "purchase", tx_id, None)
    assert r.json()["entitlementId"] == e[0][0]
    # 同じトランザクション: 取引の更新と entitlement の挿入の xmin が同じ
    x = rows(env, "SELECT t.xmin::text, e.xmin::text FROM player.transactions t JOIN player.entitlements e ON e.transaction_id = t.id"
                  " WHERE t.id = %s", tx_id)
    assert x[0][0] == x[0][1]


def test_rule_21(env):
    """ゲートウェイが approved 以外を返したとき、取引は pending から failed になり entitlement は作られない"""
    r = buy(env, method="declined_card")
    tx_id = r.json()["transactionId"]
    assert r.json()["status"] == "failed" and tx_status(env, tx_id) == "failed"
    assert ents(env, tx_id) == [] and r.json()["entitlementId"] is None
    # declined 以外の「approved でない」応答
    nxt = rows(env, "SELECT max(id) FROM player.transactions")[0][0] + 1
    env.gateway.charges[f"tx-{nxt}"] = "refunded"
    r = buy(env, item=5, key="idem-key-0002")
    assert r.json()["transactionId"] == nxt
    assert r.json()["status"] == "failed" and tx_status(env, nxt) == "failed" and ents(env, nxt) == []


def test_rule_22(env):
    """購入時のゲートウェイ呼び出しが例外(応答なし)になったとき、取引は pending のまま残り、応答は 202 になる"""
    env.gateway.down = True
    r = buy(env, item=3)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, r.json()["transactionId"]) == "pending" and ents(env, r.json()["transactionId"]) == []
    env.gateway.down, env.gateway.lose_response = False, True
    r = buy(env, item=5, key="idem-key-0002")
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, r.json()["transactionId"]) == "pending" and ents(env, r.json()["transactionId"]) == []


def test_rule_23(env):
    """取引の status が pending でないとき、決済結果の反映(settle)は status を変えず entitlement も作らない"""
    before = rows(env, "SELECT id, player_id, store_item_id, transaction_id, revoked_at FROM player.entitlements ORDER BY id")
    for tx_id, st in ((1, "completed"), (2, "refunded"), (3, "failed")):
        for approved in (True, False):
            tx = purchase.settle(env.pool, tx_id, approved)
            assert tx.status == st and tx_status(env, tx_id) == st
    assert rows(env, "SELECT id, player_id, store_item_id, transaction_id, revoked_at FROM player.entitlements ORDER BY id") == before


def test_rule_24(env, caplog):
    """承認された取引の entitlement 作成が「有効な所有権は 1 件」の一意制約に当たったとき、取引の completed への更新も巻き戻されて pending のまま残り、手動返金が必要である旨がエラーログに出る"""
    env.gateway.lose_response = True
    r = buy(env, item=3)
    tx_id = r.json()["transactionId"]
    assert r.status_code == 202 and env.gateway.charges[f"tx-{tx_id}"] == "approved"
    env.gateway.lose_response = False
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 3, 'giveaway', now())")
    with caplog.at_level(logging.ERROR, logger="domain_rag.purchase"):
        c = confirm(env, tx_id)
    assert c.status_code == 202 and c.json()["status"] == "pending"
    assert tx_status(env, tx_id) == "pending" and ents(env, tx_id) == []
    errs = [x.getMessage() for x in caplog.records if x.levelno >= logging.ERROR and x.name == "domain_rag.purchase"]
    assert any("返金" in m and "手動" in m and str(tx_id) in m for m in errs), errs


def test_rule_25(env):
    """同じプレイヤーと同じ商品について revoked_at が NULL の entitlement は同時に 1 件しか存在できない"""
    ins = "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at, revoked_at) VALUES (%s, %s, 'giveaway', now(), %s)"
    rejects(env, UV, ins, 1, 1, None)                       # player 1 は item 1 を所有している
    execute(env, ins, 1, 1, "2026-01-01")                   # 取り消し済みなら何件でも
    execute(env, ins, 1, 1, "2026-01-02")
    execute(env, ins, 2, 1, None)                           # 別のプレイヤー
    execute(env, ins, 1, 2, None)                           # 別の商品
    rejects(env, UV, "UPDATE player.entitlements SET revoked_at = NULL WHERE player_id = 1 AND store_item_id = 1 AND revoked_at = '2026-01-01'")
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 1 AND store_item_id = 1 AND revoked_at IS NULL") == [(1,)]


def test_rule_26(env):
    """購入と確認の応答は取引の status で HTTP ステータスが決まる(completed は 201、failed は 402、pending は 202、refunded は 200)"""
    # completed
    r = buy(env, item=3, key="status-key-1")
    assert (r.status_code, r.json()["status"]) == (201, "completed")
    c = confirm(env, r.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (201, "completed")
    # failed
    r = buy(env, item=5, key="status-key-2", method="declined_card")
    assert (r.status_code, r.json()["status"]) == (402, "failed")
    c = confirm(env, r.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (402, "failed")
    # pending
    env.gateway.down = True
    r = buy(env, item=4, key="status-key-3")
    assert (r.status_code, r.json()["status"]) == (202, "pending")
    env.gateway.down = False
    env.gateway.charges[f"tx-{r.json()['transactionId']}"] = "refunded"
    c = confirm(env, r.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (202, "pending")
    # refunded
    r = buy(env, item=3, key="status-key-4", headers=P2)
    assert refund(env, r.json()["transactionId"]).status_code == 200
    again = buy(env, item=3, key="status-key-4", headers=P2)
    assert (again.status_code, again.json()["status"]) == (200, "refunded")
    c = confirm(env, r.json()["transactionId"], headers=P2)
    assert (c.status_code, c.json()["status"]) == (200, "refunded")


def test_rule_27(env):
    """ゲートウェイへの課金・照会・返金は、常に取引 id から作る同じ参照 tx-{id} で行われる"""
    assert purchase.reference(123) == "tx-123"
    # 課金(応答が失われる)→ 照会 → 返金
    env.gateway.lose_response = True
    r = buy(env, item=3)
    a = r.json()["transactionId"]
    env.gateway.lose_response = False
    assert [c[1] for c in env.gateway.calls] == [f"tx-{a}"] and set(env.gateway.charges) == {f"tx-{a}"}
    c = confirm(env, a)       # 照会が同じ参照なら approved が見つかり、再課金は起きない
    assert c.status_code == 201 and [x[1] for x in env.gateway.calls] == [f"tx-{a}"]
    assert refund(env, a).status_code == 200
    assert env.gateway.charges == {f"tx-{a}": "refunded"}
    # 課金記録なし → 確認でのやり直しの課金も同じ参照
    env.gateway.down = True
    b = buy(env, item=5, key="idem-key-0002").json()["transactionId"]
    env.gateway.down = False
    assert confirm(env, b).status_code == 201
    assert [x[1] for x in env.gateway.calls] == [f"tx-{a}", f"tx-{b}"]
    assert set(env.gateway.charges) == {f"tx-{a}", f"tx-{b}"}


def test_rule_28(env):
    """取引が存在しない、または自分(User-Id)の取引でないとき、取引の照会(GET /api/player/purchases/{tx_id})は 404 になる"""
    assert env.player.get("/api/player/purchases/999999", headers=PLAYER4).status_code == 404
    assert env.player.get("/api/player/purchases/1", headers=PLAYER4).status_code == 404      # player 1 の取引
    assert env.player.get("/api/player/purchases/2", headers=PLAYER4).status_code == 404
    assert env.player.get("/api/player/purchases/3", headers=P1).status_code == 404
    r = env.player.get("/api/player/purchases/3", headers=PLAYER4)
    assert r.status_code == 200 and r.json()["transactionId"] == 3


def test_rule_29(env):
    """購入の確認(confirm)は PLAYER ロールの本人だけが行え、ロールが無ければ 403、他人の取引は 404 になる"""
    env.gateway.lose_response = True
    tx_id = buy(env).json()["transactionId"]
    env.gateway.lose_response = False
    for h in ({}, {"User-Id": "4"}, {"User-Role": "CS", "User-Id": "4"}, STAFF, ADMIN):
        assert confirm(env, tx_id, headers=h).status_code == 403, h
    for h in (P1, P2):
        assert confirm(env, tx_id, headers=h).status_code == 404
    assert tx_status(env, tx_id) == "pending"
    c = confirm(env, tx_id, headers=PLAYER4)
    assert c.status_code == 201 and tx_status(env, tx_id) == "completed"


def test_rule_30(env):
    """確認(confirm)の対象の取引が pending でないとき、ゲートウェイを呼ばずに現在の取引をそのまま返す"""
    env.gateway.down = True        # 呼べば 503 になる
    for tx_id, h, code, st in ((1, P1, 201, "completed"), (2, P2, 200, "refunded"), (3, PLAYER4, 402, "failed")):
        before = env.player.get(f"/api/player/purchases/{tx_id}", headers=h).json()
        c = confirm(env, tx_id, headers=h)
        assert c.status_code == code and c.json() == before and c.json()["status"] == st
    assert env.gateway.calls == [] and env.gateway.charges == {}


def test_rule_31(env):
    """確認(confirm)でゲートウェイの照会が失敗したとき、取引は変更されず 503 と code GATEWAY_UNAVAILABLE が返る"""
    env.gateway.lose_response = True
    tx_id = buy(env).json()["transactionId"]
    env.gateway.lose_response, env.gateway.down = False, True
    c = confirm(env, tx_id)
    assert (c.status_code, c.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
    assert tx_status(env, tx_id) == "pending" and ents(env, tx_id) == []


def test_rule_32(env):
    """確認(confirm)でゲートウェイにその参照の課金記録が無い(None)とき、同じ参照で課金をやり直す"""
    env.gateway.down = True
    tx_id = buy(env).json()["transactionId"]
    env.gateway.down = False
    assert env.gateway.calls == [] and env.gateway.status(f"tx-{tx_id}") is None
    c = confirm(env, tx_id)
    assert env.gateway.calls == [("charge", f"tx-{tx_id}", "2480.00", "JPY", "credit_card")]
    assert c.status_code == 201 and tx_status(env, tx_id) == "completed" and len(ents(env, tx_id)) == 1


def test_rule_33(env):
    """確認(confirm)でゲートウェイの状態が approved なら取引は completed になって entitlement が作られ、declined なら failed になる"""
    env.gateway.lose_response = True
    a = buy(env, item=3, key="confirm-key-1").json()["transactionId"]
    b = buy(env, item=5, key="confirm-key-2", method="declined_card").json()["transactionId"]
    env.gateway.lose_response = False
    assert env.gateway.charges == {f"tx-{a}": "approved", f"tx-{b}": "declined"}
    assert tx_status(env, a) == tx_status(env, b) == "pending"
    c = confirm(env, a)
    assert c.status_code == 201 and tx_status(env, a) == "completed"
    e = ents(env, a)
    assert len(e) == 1 and e[0][1:] == ("purchase", a, None) and c.json()["entitlementId"] == e[0][0]
    c = confirm(env, b)
    assert c.status_code == 402 and tx_status(env, b) == "failed" and ents(env, b) == []
    assert len(env.gateway.calls) == 2      # 再課金はしていない


def test_rule_34(env):
    """確認(confirm)でゲートウェイの状態が approved・declined 以外(例: refunded)のとき、取引は pending のまま変更されない"""
    env.gateway.down = True
    tx_id = buy(env).json()["transactionId"]
    env.gateway.down = False
    for state in ("refunded", "processing"):
        env.gateway.charges[f"tx-{tx_id}"] = state
        c = confirm(env, tx_id)
        assert c.status_code == 202 and c.json()["status"] == "pending"
        assert tx_status(env, tx_id) == "pending" and ents(env, tx_id) == []
    assert env.gateway.calls == []


def test_rule_35(env):
    """照合(reconcile)は、status が pending で作成から指定秒数(既定 120 秒)より古い取引だけを、id の小さい順に最大 100 件まで対象にする"""
    execute(env, "INSERT INTO player.players (id, username, region, status) SELECT 1000 + g, 'bulk_' || g, 'JP', 'active' FROM generate_series(1, 110) g")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 2000 + g, 1000 + g, 1, 8980, 'JPY', 'credit_card', 'pending', now() - interval '1 hour' FROM generate_series(1, 110) g")
    add_tx(env, 1500, 4, 3, "pending", age=100)       # 既定の 120 秒より新しい
    add_tx(env, 1501, 4, 5, "pending", age=130)       # 120 秒より古い
    add_tx(env, 1502, 2, 3, "failed", age=3600)       # pending でない
    add_tx(env, 1503, 2, 5, "completed", age=3600)
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 100, "completed": 100, "failed": 0, "pending": 0}
    expected = [1501] + list(range(2001, 2100))
    assert [c[1] for c in env.gateway.calls] == [f"tx-{i}" for i in expected]        # id の小さい順、100 件
    assert [r[0] for r in rows(env, "SELECT id FROM player.transactions WHERE status = 'pending' ORDER BY id")] == [1500] + list(range(2100, 2111))
    assert tx_status(env, 1502) == "failed" and tx_status(env, 1503) == "completed"
    # 指定秒数
    out = purchase.reconcile(env.pool, env.gateway, 50)
    assert out["checked"] == 12 and tx_status(env, 1500) == "completed"


def test_rule_36(env):
    """照合(reconcile)の対象になった取引は、確認(confirm)と同じ規則でゲートウェイの状態に合わせて確定される"""
    add_tx(env, 601, 4, 3, age=600)                              # ゲートウェイ: approved
    add_tx(env, 602, 4, 5, age=600, method="declined_card")      # ゲートウェイ: declined
    add_tx(env, 603, 2, 3, age=600)                              # ゲートウェイ: 記録なし → 同じ参照で課金
    add_tx(env, 604, 2, 5, age=600)                              # ゲートウェイ: refunded → pending のまま
    add_tx(env, 605, 2, 1, age=600, method="declined_card")      # 記録なし → 課金 → declined
    env.gateway.charges.update({"tx-601": "approved", "tx-602": "declined", "tx-604": "refunded"})
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 5, "completed": 2, "failed": 2, "pending": 1}
    assert [tx_status(env, i) for i in (601, 602, 603, 604, 605)] == ["completed", "failed", "completed", "pending", "failed"]
    assert len(ents(env, 601)) == 1 and len(ents(env, 603)) == 1 and ents(env, 602) == ents(env, 604) == ents(env, 605) == []
    assert [c[1] for c in env.gateway.calls] == ["tx-603", "tx-605"]


def test_rule_37(env):
    """照合(reconcile)中にある取引でゲートウェイの照会が失敗したとき、その取引は pending として数えられ、残りの取引の処理は続く"""
    add_tx(env, 601, 4, 3, age=600)
    add_tx(env, 602, 4, 5, age=600)
    add_tx(env, 603, 2, 3, age=600)
    env.gateway.down = True
    out = purchase.reconcile(env.pool, env.gateway)      # 例外で止まらない
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert [tx_status(env, i) for i in (601, 602, 603)] == ["pending"] * 3


def test_rule_38(env):
    """User-Role に CS も ADMIN も含まれないとき、返金(POST /api/player/transactions/{tx_id}/refund)は 403 で拒否される"""
    for h in (PLAYER4, P1, {}, {"User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "PLAYER,HR", "User-Id": "9003"}):
        assert refund(env, 1, headers=h).status_code == 403, h
    assert tx_status(env, 1) == "completed" and env.gateway.charges == {}
    assert refund(env, 1, headers=STAFF).status_code == 200
    tx_id = buy(env).json()["transactionId"]
    assert refund(env, tx_id, headers=ADMIN).status_code == 200


def test_rule_39(env):
    """返金で User-Id が数字(社員番号)でないとき、400 で拒否される"""
    for h in ({"User-Role": "CS", "User-Id": "tanaka"}, {"User-Role": "CS"}, {"User-Role": "ADMIN", "User-Id": "90x3"}):
        assert refund(env, 1, headers=h).status_code == 400, h
    assert tx_status(env, 1) == "completed" and env.gateway.charges == {}


def test_rule_40(env):
    """返金の reason が 10 文字未満または 500 文字を超えるとき、リクエストは検証エラーで拒否される"""
    for reason in ("", "x" * 9, "y" * 501):
        assert refund(env, 1, reason=reason).status_code == 422
    assert env.player.post("/api/player/transactions/1/refund", json={}, headers=STAFF).status_code == 422
    assert tx_status(env, 1) == "completed"
    assert refund(env, 1, reason="x" * 10).status_code == 200
    tx_id = buy(env).json()["transactionId"]
    assert refund(env, tx_id, reason="y" * 500).status_code == 200


def test_rule_41(env):
    """返金の対象の取引が存在しないとき、404 TRANSACTION_NOT_FOUND になる"""
    r = refund(env, 999999)
    assert (r.status_code, r.json()) == (404, {"code": "TRANSACTION_NOT_FOUND"})


def test_rule_42(env):
    """取引の status が completed でない(pending・failed・refunded)とき、返金は 409 NOT_REFUNDABLE で拒否され、ゲートウェイは呼ばれない"""
    env.gateway.down = True
    pending = buy(env, item=5).json()["transactionId"]
    assert tx_status(env, pending) == "pending"
    # ゲートウェイは落としたまま — 呼べば 503 になる
    for tx_id, st in ((pending, "pending"), (3, "failed"), (2, "refunded")):
        r = refund(env, tx_id)
        assert (r.status_code, r.json()) == (409, {"code": "NOT_REFUNDABLE"}), st
        assert tx_status(env, tx_id) == st
    assert env.gateway.charges == {} and env.gateway.calls == []


def test_rule_43(env):
    """返金でゲートウェイの返金呼び出しが失敗したとき、503 GATEWAY_UNAVAILABLE が返り、取引は completed のまま、entitlement も取り消されない"""
    env.gateway.down = True
    r = refund(env, 1)
    assert (r.status_code, r.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
    assert tx_status(env, 1) == "completed"
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1") == [(None,)]


def test_rule_44(env):
    """ゲートウェイの返金が成功したとき、取引は completed から refunded になり、その取引に紐づく未取り消しの entitlement の revoked_at に現在時刻が入る"""
    tx_id = buy(env).json()["transactionId"]
    others = rows(env, "SELECT id, revoked_at FROM player.entitlements WHERE transaction_id IS DISTINCT FROM %s ORDER BY id", tx_id)
    r = refund(env, tx_id)
    assert r.status_code == 200 and r.json()["status"] == "refunded"
    assert tx_status(env, tx_id) == "refunded" and env.gateway.charges[f"tx-{tx_id}"] == "refunded"
    e = rows(env, "SELECT revoked_at IS NOT NULL, abs(extract(epoch FROM now() - revoked_at)) < 30 FROM player.entitlements WHERE transaction_id = %s", tx_id)
    assert e == [(True, True)]
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE transaction_id = %s", tx_id) == [(1,)]     # 削除はしない
    assert rows(env, "SELECT id, revoked_at FROM player.entitlements WHERE transaction_id IS DISTINCT FROM %s ORDER BY id", tx_id) == others


def test_rule_45(env):
    """返金の DB 更新は取引が completed のときだけ行われ、同時に来た 2 つ目の返金は取引も entitlement も変更しない"""
    # 更新された行を数える(観測用のトリガー)。
    execute(env, "CREATE TABLE player.upd_log (tbl TEXT)")
    execute(env, "CREATE FUNCTION player.log_upd() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN INSERT INTO player.upd_log VALUES (TG_TABLE_NAME); RETURN NEW; END $$")
    execute(env, "CREATE TRIGGER upd_tx AFTER UPDATE ON player.transactions FOR EACH ROW EXECUTE FUNCTION player.log_upd()")
    execute(env, "CREATE TRIGGER upd_ent AFTER UPDATE ON player.entitlements FOR EACH ROW EXECUTE FUNCTION player.log_upd()")
    # 2 つの返金がどちらも「completed である」ことを確かめた後で DB 更新に進む状況を、行ロックで作る。
    out, alive = blocked("SELECT 1 FROM player.transactions WHERE id = 1 FOR UPDATE",
                         [lambda: refund(env, 1, headers=STAFF), lambda: refund(env, 1, headers=ADMIN)])
    assert alive == [True, True]
    assert all(not isinstance(r, Exception) for r in out), out
    assert tx_status(env, 1) == "refunded"
    assert rows(env, "SELECT tbl, count(*) FROM player.upd_log GROUP BY tbl ORDER BY tbl") == [("entitlements", 1), ("transactions", 1)]
    revoked = rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1")
    # さらに後から来た返金も何も変えない
    assert refund(env, 1).status_code == 409
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1") == revoked
    assert rows(env, "SELECT count(*) FROM player.upd_log") == [(2,)]


def test_rule_46(env, caplog):
    """新しい取引を作った購入では、取引 id・プレイヤー id・商品 id・結果の status が監査ログに記録される(Idempotency-Key の再送では記録されない)"""
    with audit(caplog) as msgs:
        tx_id = buy(env, item=3).json()["transactionId"]
        m = [x for x in msgs() if x.startswith("purchase")]
        assert len(m) == 1
        assert all(p in m[0].split() for p in (f"tx={tx_id}", "player=4", "item=3", "status=completed"))
        assert buy(env, item=3).status_code == 201          # 再送
        assert len([x for x in msgs() if x.startswith("purchase")]) == 1
        f = buy(env, item=5, key="idem-key-0002", method="declined_card").json()["transactionId"]
        m = [x for x in msgs() if x.startswith("purchase")]
        assert len(m) == 2 and all(p in m[1].split() for p in (f"tx={f}", "player=4", "item=5", "status=failed"))


def test_rule_47(env, caplog):
    """購入の確認(confirm)が終わったとき、取引 id と status が監査ログに記録される"""
    env.gateway.lose_response = True
    tx_id = buy(env).json()["transactionId"]
    env.gateway.lose_response = False
    with audit(caplog) as msgs:
        assert confirm(env, tx_id).status_code == 201
        m = [x for x in msgs() if x.startswith("confirm")]
        assert len(m) == 1 and f"tx={tx_id}" in m[0].split() and "status=completed" in m[0].split()
        assert confirm(env, 3).status_code == 402
        m = [x for x in msgs() if x.startswith("confirm")]
        assert len(m) == 2 and "tx=3" in m[1].split() and "status=failed" in m[1].split()


def test_rule_48(env, caplog):
    """返金が成功したとき、取引 id・実行者の User-Id・理由(改行を空白にして先頭 200 文字)が監査ログに記録される"""
    reason = "一行目の理由\n二行目の理由\n" + "あ" * 300
    with audit(caplog) as msgs:
        assert refund(env, 999999, reason=reason).status_code == 404          # 失敗した返金は記録されない
        assert refund(env, 3, reason=reason).status_code == 409
        assert [x for x in msgs() if x.startswith("refund")] == []
        assert refund(env, 1, reason=reason).status_code == 200
        m = [x for x in msgs() if x.startswith("refund")]
    assert len(m) == 1
    assert m[0] == "refund tx=1 by=9003 reason=" + reason.replace("\n", " ")[:200]


KEYS = {"transactionId", "storeItemId", "amount", "currency", "status", "entitlementId"}


def test_rule_49(env):
    """取引の応答には transactionId・storeItemId・amount・currency・status・entitlementId だけが含まれ、player_id と payment_method は含まれない"""
    r = buy(env)
    tx_id = r.json()["transactionId"]
    bodies = [r.json(), buy(env).json(), env.player.get(f"/api/player/purchases/{tx_id}", headers=PLAYER4).json(),
              confirm(env, tx_id).json(), refund(env, tx_id).json(), buy(env, item=5, key="idem-key-0002", method="declined_card").json()]
    env.gateway.down = True
    bodies.append(buy(env, item=4, key="idem-key-0003").json())
    for b in bodies:
        assert set(b) == KEYS, b
        assert "credit_card" not in str(b) and "declined_card" not in str(b)


def test_rule_50(env):
    """購入・返金の業務エラーの応答本文は code だけを含む"""
    got = {}

    def note(r):
        assert set(r.json()) == {"code"}, r.json()
        got[r.json()["code"]] = r.status_code
    note(buy(env, headers=P3))                                     # PLAYER_NOT_ACTIVE
    note(buy(env, item=999))                                       # ITEM_NOT_FOUND
    note(buy(env, item=7))                                         # ITEM_NOT_SELLABLE_HERE
    note(buy(env, item=1, headers=P1))                             # ALREADY_OWNED
    assert buy(env, item=3).status_code == 201
    note(buy(env, item=5))                                         # IDEMPOTENCY_KEY_REUSED
    env.gateway.down = True
    p = buy(env, item=5, key="idem-key-0002").json()["transactionId"]
    note(buy(env, item=5, key="idem-key-0003"))                    # PURCHASE_IN_PROGRESS
    note(confirm(env, p))                                          # GATEWAY_UNAVAILABLE(確認)
    note(refund(env, 999999))                                      # TRANSACTION_NOT_FOUND
    note(refund(env, 3))                                           # NOT_REFUNDABLE
    r = refund(env, 1)                                             # GATEWAY_UNAVAILABLE(返金)
    assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
    assert got == {"PLAYER_NOT_ACTIVE": 403, "ITEM_NOT_FOUND": 404, "ITEM_NOT_SELLABLE_HERE": 422, "ALREADY_OWNED": 409,
                   "IDEMPOTENCY_KEY_REUSED": 422, "PURCHASE_IN_PROGRESS": 409, "GATEWAY_UNAVAILABLE": 503,
                   "TRANSACTION_NOT_FOUND": 404, "NOT_REFUNDABLE": 409}


def test_rule_51(env):
    """player_library ビューには取り消されていない(revoked_at IS NULL)entitlement だけが現れる"""
    lib = lambda: rows(env, "SELECT player_id, store_item_id FROM player.player_library ORDER BY 1, 2")  # noqa: E731
    assert lib() == [(1, 1), (1, 6)]            # player 2 の item 4 は取り消し済み
    assert lib() == rows(env, "SELECT player_id, store_item_id FROM player.entitlements WHERE revoked_at IS NULL ORDER BY 1, 2")
    tx_id = buy(env).json()["transactionId"]
    assert lib() == [(1, 1), (1, 6), (4, 3)]
    assert refund(env, tx_id).status_code == 200
    assert refund(env, 1).status_code == 200
    assert lib() == [(1, 6)]


@pytest.fixture()
def sandbox():
    from domain_rag import payment_sandbox
    payment_sandbox.charges.clear()
    yield TestClient(payment_sandbox.app)
    payment_sandbox.charges.clear()


def _charge(c, ref, method):
    return c.post("/charges", json={"reference": ref, "amount": "100.00", "currency": "JPY", "method": method})


def test_rule_52(sandbox):
    """サンドボックスのゲートウェイは、method が declined_card の課金を declined、それ以外を approved とし、同じ reference の課金が再び来ても最初の結果を返す"""
    assert _charge(sandbox, "tx-1", "declined_card").json() == {"status": "declined"}
    for i, m in enumerate(("credit_card", "wallet", "anything_else")):
        assert _charge(sandbox, f"tx-ok-{i}", m).json() == {"status": "approved"}
    assert _charge(sandbox, "tx-1", "credit_card").json() == {"status": "declined"}         # 最初の結果
    assert _charge(sandbox, "tx-ok-0", "declined_card").json() == {"status": "approved"}
    assert sandbox.get("/charges/tx-1").json() == {"status": "declined"}


def test_rule_53(sandbox):
    """サンドボックスのゲートウェイは、課金記録の無い reference の照会に 404 を返す"""
    assert sandbox.get("/charges/tx-unknown").status_code == 404
    _charge(sandbox, "tx-known", "credit_card")
    assert sandbox.get("/charges/tx-known").status_code == 200
    assert sandbox.get("/charges/tx-known2").status_code == 404


def test_rule_54(sandbox):
    """サンドボックスのゲートウェイは、状態が approved か refunded の課金だけを返金でき(繰り返しても refunded)、それ以外は 409 を返す"""
    _charge(sandbox, "tx-a", "credit_card")
    _charge(sandbox, "tx-d", "declined_card")
    for _ in range(3):
        r = sandbox.post("/charges/tx-a/refund")
        assert (r.status_code, r.json()) == (200, {"status": "refunded"})
        assert sandbox.get("/charges/tx-a").json() == {"status": "refunded"}
    assert sandbox.post("/charges/tx-d/refund").status_code == 409
    assert sandbox.get("/charges/tx-d").json() == {"status": "declined"}
    assert sandbox.post("/charges/tx-none/refund").status_code == 409
    assert sandbox.get("/charges/tx-none").status_code == 404
