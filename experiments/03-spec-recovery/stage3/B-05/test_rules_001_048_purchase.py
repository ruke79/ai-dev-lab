import logging
import threading
import time
import uuid

from fastapi.testclient import TestClient

from domain_rag import payment_sandbox, purchase
from h import (ADMIN, PLAYER1, PLAYER2, PLAYER4, REASON, STAFF, TX_KEYS, audit_log, buy, confirm, ents, execute, key,  # noqa: F401
               new_client, owner_conn, refund, rows, tx_count, tx_status)


def test_rule_1(env):
    """購入系 API(購入・取引照会・confirm)は、User-Role に PLAYER を含み User-Id が数字であるときだけ使え、そうでなければ 403 になる"""
    tx = buy(env, 3).json()["transactionId"]
    before = tx_count(env)
    bad = [{}, {"User-Role": "PLAYER"}, {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER", "User-Id": "4a"},
           {"User-Role": "ROLE_CS", "User-Id": "4"}, {"User-Role": "ADMIN", "User-Id": "4"}, {"User-Id": "4"},
           {"User-Role": "CS,ADMIN", "User-Id": "4"}]
    for h in bad:
        assert buy(env, 1, headers=h).status_code == 403, h
        assert env.player.get(f"/api/player/purchases/{tx}", headers=h).status_code == 403, h
        assert confirm(env, tx, headers=h).status_code == 403, h
    assert tx_count(env) == before
    for i, h in enumerate([{"User-Role": "PLAYER", "User-Id": "4"}, {"User-Role": "CS,PLAYER", "User-Id": "4"},
                           {"User-Role": "ROLE_PLAYER", "User-Id": "4"}]):
        assert buy(env, [1, 2, 4][i], headers=h).status_code == 201, h
        assert env.player.get(f"/api/player/purchases/{tx}", headers=h).status_code == 200, h
        assert confirm(env, tx, headers=h).status_code == 201, h


def test_rule_2(env):
    """購入リクエストに Idempotency-Key ヘッダーがない、または英数字・_・- の 8〜64 文字でないとき、400 で拒否され取引は作られない"""
    before = tx_count(env)
    assert buy(env, 3, k=False).status_code == 400
    for bad in ["short77", "a" * 65, "bad key!!", "abcd/efgh", "abcdefg.", "abcdefg+h"]:
        r = buy(env, 3, k=bad)
        assert r.status_code == 400, bad
    r = env.player.post("/api/player/purchases", json={"storeItemId": 3, "paymentMethod": "credit_card"},
                        headers={**PLAYER4, "Idempotency-Key": ""})
    assert r.status_code == 400
    assert tx_count(env) == before
    assert env.gateway.calls == []
    for item, good in [(1, "a" * 8), (2, "A_b-9" * 12 + "abcd"), (3, "Az09_-Az")]:
        assert len(good) in (8, 64)
        assert buy(env, item, k=good).status_code == 201, good
    assert tx_count(env) == before + 3


def test_rule_3(env):
    """購入リクエストの storeItemId が 1 未満、または paymentMethod が ^[a-z_]{3,32}$ に合わないとき、入力検証で拒否される"""
    before = tx_count(env)
    for item in (0, -1):
        assert buy(env, item).status_code == 422, item
    for method in ("ab", "Credit_Card", "a" * 33, "card1", "credit card", ""):
        assert buy(env, 3, method=method).status_code == 422, method
    assert tx_count(env) == before
    assert buy(env, 1, method="abc").status_code == 201
    assert buy(env, 2, method="a" * 32).status_code == 201


def test_rule_4(env):
    """プレイヤーが存在しないか players.status が active でないとき、購入は 403 PLAYER_NOT_ACTIVE で拒否される"""
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (50, 'p_banned', 'JP', 'banned'),"
                 " (51, 'p_closed', 'JP', 'closed')")
    before = tx_count(env)
    for uid in ("9999", "3", "50", "51"):
        r = buy(env, 2, headers={"User-Role": "PLAYER", "User-Id": uid})
        assert r.status_code == 403, uid
        assert r.json().get("code") == "PLAYER_NOT_ACTIVE", uid
    assert tx_count(env) == before
    assert buy(env, 2).status_code == 201


def test_rule_5(env):
    """同じプレイヤーが同じ Idempotency-Key と同じ商品で購入を再送したとき、新しい取引も課金も行われず、既存の取引が現在の状態のまま返る"""
    k = key()
    r1 = buy(env, 3, k=k)
    assert r1.status_code == 201
    n, calls = tx_count(env), len(env.gateway.calls)
    r2 = buy(env, 3, k=k)
    assert r2.status_code == 201 and r2.json() == r1.json()
    assert tx_count(env) == n and len(env.gateway.calls) == calls
    # pending の取引も、現在の状態(pending)のまま返り、再課金されない。
    k2 = key()
    env.gateway.down = True
    p1 = buy(env, 1, k=k2)
    assert p1.status_code == 202
    env.gateway.down = False
    n, calls = tx_count(env), len(env.gateway.calls)
    p2 = buy(env, 1, k=k2)
    assert p2.status_code == 202 and p2.json() == p1.json() and p2.json()["status"] == "pending"
    assert tx_count(env) == n and len(env.gateway.calls) == calls


def test_rule_6(env):
    """同じプレイヤーが使用済みの Idempotency-Key を別の商品で送ったとき、422 IDEMPOTENCY_KEY_REUSED で拒否される"""
    k = key()
    assert buy(env, 3, k=k).status_code == 201
    n = tx_count(env)
    r = buy(env, 1, k=k)
    assert r.status_code == 422 and r.json().get("code") == "IDEMPOTENCY_KEY_REUSED"
    assert tx_count(env) == n


def test_rule_7(env):
    """失敗(failed)した取引と同じ Idempotency-Key で再送したとき、再課金されず failed の取引が 402 で返る"""
    k = key()
    r1 = buy(env, 1, k=k, method="declined_card")
    assert r1.status_code == 402 and r1.json()["status"] == "failed"
    n, calls = tx_count(env), len(env.gateway.calls)
    r2 = buy(env, 1, k=k, method="declined_card")
    assert r2.status_code == 402 and r2.json() == r1.json()
    r3 = buy(env, 1, k=k, method="credit_card")
    assert r3.status_code == 402 and r3.json() == r1.json()
    assert tx_count(env) == n and len(env.gateway.calls) == calls


def test_rule_8(env):
    """active でなくなったプレイヤーは、過去に使った Idempotency-Key の再送であっても 403 PLAYER_NOT_ACTIVE になる(冪等応答よりプレイヤー状態の確認が先)"""
    k = key()
    assert buy(env, 3, k=k).status_code == 201
    for status in ("suspended", "banned", "closed"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", status)
        r = buy(env, 3, k=k)
        assert r.status_code == 403 and r.json().get("code") == "PLAYER_NOT_ACTIVE", status


def test_rule_9(env):
    """存在しない商品を購入しようとしたとき、404 ITEM_NOT_FOUND になる"""
    r = buy(env, 99999)
    assert r.status_code == 404 and r.json().get("code") == "ITEM_NOT_FOUND"


def test_rule_10(env):
    """item_type が game または dlc でない商品(subscription・currency)は、この購入 API では 422 ITEM_NOT_SELLABLE_HERE で拒否される"""
    n = tx_count(env)
    for item in (7, 8, 9):
        r = buy(env, item)
        assert r.status_code == 422 and r.json().get("code") == "ITEM_NOT_SELLABLE_HERE", item
    assert tx_count(env) == n
    assert buy(env, 1).status_code == 201      # game
    assert buy(env, 3).status_code == 201      # dlc


def test_rule_11(env):
    """プレイヤーが同じ商品の取り消されていない(revoked_at IS NULL)所有権を持っているとき、購入は 409 ALREADY_OWNED で拒否される"""
    n = tx_count(env)
    for item in (1, 6):                         # 1 = 購入、6 = 無料配布で所有
        r = buy(env, item, headers=PLAYER1)
        assert r.status_code == 409 and r.json().get("code") == "ALREADY_OWNED", item
    assert tx_count(env) == n
    # 取り消された所有権(プレイヤー 2 · 商品 4)は所有に数えない
    assert buy(env, 4, headers=PLAYER2).status_code == 201


def test_rule_12(env):
    """同じプレイヤー・同じ商品の pending の取引がすでにあるとき、別のキーでの購入は 409 PURCHASE_IN_PROGRESS で拒否される"""
    env.gateway.down = True
    assert buy(env, 3).status_code == 202
    env.gateway.down = False
    n = tx_count(env)
    r = buy(env, 3)
    assert r.status_code == 409 and r.json().get("code") == "PURCHASE_IN_PROGRESS"
    assert tx_count(env) == n


def test_rule_13(env):
    """同じ Idempotency-Key の購入が同時に届いて取引の INSERT が一意制約に当たったとき、後着は 409 PURCHASE_IN_PROGRESS になる"""
    # 先着の INSERT がまだコミットされていない状態を別の接続で作る → 後着は存在確認を通過し、INSERT で一意制約を待つ。
    k = key()
    conn = owner_conn()
    out = {}
    try:
        conn.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status,"
                     " idempotency_key) VALUES (4, 3, 2480, 'JPY', 'credit_card', 'pending', %s)", (k,))
        client = new_client(env.player)
        t = threading.Thread(target=lambda: out.setdefault("r", buy(env, 3, k=k, client=client)))
        t.start()
        time.sleep(1.0)
        conn.commit()
        t.join(20)
    finally:
        conn.close()
    r = out["r"]
    assert r.status_code == 409 and r.json().get("code") == "PURCHASE_IN_PROGRESS"
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND idempotency_key = %s", k)[0][0] == 1


def test_rule_14(env):
    """取引の金額と通貨は、リクエストの値ではなく store_items の price と currency から決まる"""
    r = buy(env, 3, extra={"amount": "1.00", "currency": "USD", "price": 1})
    assert r.status_code == 201
    body = r.json()
    assert float(body["amount"]) == 2480 and body["currency"] == "JPY"
    assert rows(env, "SELECT amount, currency FROM player.transactions WHERE id = %s", body["transactionId"])[0] == (2480, "JPY")
    assert float(env.gateway.calls[-1][2]) == 2480 and env.gateway.calls[-1][3] == "JPY"
    execute(env, "UPDATE player.store_items SET price = 1234.50, currency = 'USD' WHERE id = 5")
    b2 = buy(env, 5, extra={"amount": "9"}).json()
    assert float(b2["amount"]) == 1234.5 and b2["currency"] == "USD"
    assert float(env.gateway.calls[-1][2]) == 1234.5 and env.gateway.calls[-1][3] == "USD"


def test_rule_15(env):
    """購入を受け付けたとき、取引は課金の前に status = pending で保存される"""
    # ゲートウェイに到達しない: 課金は一度も成立していないのに、取引は pending で保存されている。
    env.gateway.down = True
    r = buy(env, 3)
    tx = r.json()["transactionId"]
    assert env.gateway.calls == [] and env.gateway.charges == {}
    assert tx_status(env, tx) == "pending"
    # 課金の応答が失われた場合も、課金の参照番号は保存済みの取引の ID である。
    env.gateway.down, env.gateway.lose_response = False, True
    tx2 = buy(env, 1).json()["transactionId"]
    assert env.gateway.calls[-1][1] == f"tx-{tx2}" and tx_status(env, tx2) == "pending"


def test_rule_16(env):
    """ゲートウェイが approved を返したとき、pending の取引は completed になり、acquisition_type = purchase でその取引に結び付いた所有権が同じトランザクションで作られる"""
    r = buy(env, 3)
    assert r.status_code == 201
    tx = r.json()["transactionId"]
    assert tx_status(env, tx) == "completed"
    e = ents(env, tx)
    assert len(e) == 1
    assert e[0][1:] == (4, 3, "purchase", None) and r.json()["entitlementId"] == e[0][0]
    # 同じ DB トランザクションで書かれた(xmin が同じ)
    x_tx = rows(env, "SELECT xmin::text FROM player.transactions WHERE id = %s", tx)[0][0]
    x_en = rows(env, "SELECT xmin::text FROM player.entitlements WHERE transaction_id = %s", tx)[0][0]
    assert x_tx == x_en


def test_rule_17(env):
    """ゲートウェイの課金結果が approved 以外のとき、pending の取引は failed になり所有権は作られない"""
    r = buy(env, 3, method="declined_card")
    tx = r.json()["transactionId"]
    assert r.json()["status"] == "failed" and tx_status(env, tx) == "failed" and ents(env, tx) == []
    # approved でも declined でもない結果
    for i in range(90, 200):
        env.gateway.charges[f"tx-{i}"] = "error"
    r = buy(env, 1)
    tx = r.json()["transactionId"]
    assert env.gateway.calls[-1][1] == f"tx-{tx}"
    assert r.json()["status"] == "failed" and tx_status(env, tx) == "failed" and ents(env, tx) == []


def test_rule_18(env):
    """購入時にゲートウェイへの課金呼び出しが例外になったとき、取引は pending のまま残り、エラーにせず 202 で pending を返す"""
    env.gateway.down = True
    r = buy(env, 3)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, r.json()["transactionId"]) == "pending"
    env.gateway.down, env.gateway.lose_response = False, True
    r = buy(env, 1)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, r.json()["transactionId"]) == "pending" and ents(env, r.json()["transactionId"]) == []


def test_rule_19(env):
    """取引の確定(completed / failed への変更)は status が pending のときだけ行われ、すでに completed・failed・refunded の取引は変わらない"""
    n_ent = rows(env, "SELECT count(*) FROM player.entitlements")[0][0]
    for tx, status in ((1, "completed"), (3, "failed"), (2, "refunded")):
        for approved in (True, False):
            assert purchase.settle(env.pool, tx, approved).status == status
            assert tx_status(env, tx) == status
    assert rows(env, "SELECT count(*) FROM player.entitlements")[0][0] == n_ent
    # pending のときは変わる
    env.gateway.down = True
    a = buy(env, 1).json()["transactionId"]
    b = buy(env, 2).json()["transactionId"]
    assert purchase.settle(env.pool, a, True).status == "completed"
    assert purchase.settle(env.pool, b, False).status == "failed"
    assert purchase.settle(env.pool, a, False).status == "completed"
    assert purchase.settle(env.pool, b, True).status == "failed" and ents(env, b) == []
    assert len(ents(env, a)) == 1


def test_rule_20(env, caplog):
    """課金が承認されたが同じプレイヤー・商品の有効な所有権がすでにあるとき、確定はロールバックされて取引は pending のまま残り、手動返金が必要である旨のエラーログが出る"""
    env.gateway.lose_response = True
    tx = buy(env, 3).json()["transactionId"]
    assert tx_status(env, tx) == "pending" and env.gateway.charges[f"tx-{tx}"] == "approved"
    env.gateway.lose_response = False
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                 " VALUES (4, 3, NULL, 'giveaway', now())")
    with caplog.at_level(logging.ERROR, logger="domain_rag.purchase"):
        r = confirm(env, tx)
    assert r.json()["status"] == "pending" and tx_status(env, tx) == "pending"
    assert ents(env, tx) == []
    errors = [x.getMessage() for x in caplog.records if x.levelno >= logging.ERROR and x.name == "domain_rag.purchase"]
    assert any("返金" in m and str(tx) in m for m in errors), errors


def test_rule_21(env):
    """購入・confirm の応答の HTTP ステータスは取引の状態で決まる(completed = 201、failed = 402、pending = 202、refunded = 200)"""
    # 購入の応答
    k_done = key()
    done = buy(env, 1, k=k_done)
    assert (done.status_code, done.json()["status"]) == (201, "completed")
    failed = buy(env, 2, method="declined_card")
    assert (failed.status_code, failed.json()["status"]) == (402, "failed")
    env.gateway.lose_response = True
    pend = buy(env, 4)
    env.gateway.lose_response = False
    assert (pend.status_code, pend.json()["status"]) == (202, "pending")
    # confirm の応答
    c = confirm(env, done.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (201, "completed")
    c = confirm(env, failed.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (402, "failed")
    env.gateway.charges[f"tx-{pend.json()['transactionId']}"] = "processing"
    c = confirm(env, pend.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (202, "pending")
    # refunded
    assert refund(env, done.json()["transactionId"]).status_code == 200
    c = confirm(env, done.json()["transactionId"])
    assert (c.status_code, c.json()["status"]) == (200, "refunded")
    again = buy(env, 1, k=k_done)
    assert (again.status_code, again.json()["status"]) == (200, "refunded")


def test_rule_22(env, audit_log):
    """新しい取引を作って課金を試みたとき、取引 ID・プレイヤー ID・商品 ID・結果の状態が監査ログに残る(冪等な再送では残らない)"""
    k = key()
    tx = buy(env, 3, k=k).json()["transactionId"]
    msgs = audit_log()
    hit = [m for m in msgs if f"tx={tx}" in m]
    assert len(hit) == 1
    assert "player=4" in hit[0] and "item=3" in hit[0] and "status=completed" in hit[0]
    f = buy(env, 1, method="declined_card").json()["transactionId"]
    assert any(f"tx={f}" in m and "player=4" in m and "item=1" in m and "status=failed" in m for m in audit_log())
    env.gateway.down = True
    p = buy(env, 2).json()["transactionId"]
    env.gateway.down = False
    assert any(f"tx={p}" in m and "player=4" in m and "item=2" in m and "status=pending" in m for m in audit_log())
    n = len(audit_log())
    assert buy(env, 3, k=k).status_code == 201
    assert len(audit_log()) == n              # 冪等な再送では残らない


def test_rule_23(env):
    """他のプレイヤーの取引を照会・confirm しようとしたとき、存在しない取引と同じ 404 になる"""
    missing_get = env.player.get("/api/player/purchases/999999", headers=PLAYER4)
    missing_confirm = confirm(env, 999999)
    assert missing_get.status_code == 404 and missing_confirm.status_code == 404
    mine = buy(env, 3).json()["transactionId"]
    for tx in (1, 2):                                   # プレイヤー 1 · 2 の取引
        g = env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4)
        c = confirm(env, tx)
        assert g.status_code == 404 and g.json() == missing_get.json()
        assert c.status_code == 404 and c.json() == missing_confirm.json()
    assert env.player.get(f"/api/player/purchases/{mine}", headers=PLAYER1).status_code == 404
    assert confirm(env, mine, headers=PLAYER1).status_code == 404
    assert env.player.get(f"/api/player/purchases/{mine}", headers=PLAYER4).status_code == 200


def test_rule_24(env):
    """取引の応答には transactionId・storeItemId・amount・currency・status・entitlementId だけが含まれ、支払い方法とプレイヤー ID は返さない"""
    r = buy(env, 3, method="secret_method")
    tx = r.json()["transactionId"]
    bodies = [r.json(), env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4).json(), confirm(env, tx).json(),
              refund(env, tx).json(), buy(env, 1, method="declined_card").json()]
    env.gateway.down = True
    bodies.append(buy(env, 2).json())
    for b in bodies:
        assert set(b) == TX_KEYS, b
        assert "secret_method" not in str(b)


def test_rule_25(env):
    """購入系のエラー応答は code(エラーコード)だけを返す"""
    k = key()
    assert buy(env, 3, k=k).status_code == 201
    errors = {
        "PLAYER_NOT_ACTIVE": buy(env, 1, headers={"User-Role": "PLAYER", "User-Id": "3"}),
        "ITEM_NOT_FOUND": buy(env, 99999),
        "ITEM_NOT_SELLABLE_HERE": buy(env, 7),
        "ALREADY_OWNED": buy(env, 3),
        "IDEMPOTENCY_KEY_REUSED": buy(env, 1, k=k),
        "TRANSACTION_NOT_FOUND": refund(env, 999999),
        "NOT_REFUNDABLE": refund(env, 3),
        "権限なし(403)": buy(env, 1, headers={"User-Role": "ROLE_CS", "User-Id": "4"}),
        "キーなし(400)": buy(env, 1, k=False),
        "他人の取引(404)": env.player.get("/api/player/purchases/1", headers=PLAYER4),
        "confirm 他人の取引(404)": confirm(env, 1),
    }
    env.gateway.down = True
    errors["GATEWAY_UNAVAILABLE"] = refund(env, 1)
    wrong = {}
    for name, r in errors.items():
        assert r.status_code >= 400, name
        if set(r.json()) != {"code"}:
            wrong[name] = r.json()
    assert not wrong, f"code だけではないエラー応答: {wrong}"


def test_rule_26(env):
    """confirm の対象の取引が pending でないとき、ゲートウェイに問い合わせず現在の状態をそのまま返す"""
    env.gateway.down = True                    # 問い合わせれば 503 になる状態
    for tx, headers, status, code in ((1, PLAYER1, "completed", 201), (3, PLAYER4, "failed", 402), (2, PLAYER2, "refunded", 200)):
        r = confirm(env, tx, headers=headers)
        assert r.status_code == code and r.json()["status"] == status
        assert tx_status(env, tx) == status
    assert env.gateway.calls == []


def test_rule_27(env):
    """confirm でゲートウェイへの状態照会が例外になったとき、503 GATEWAY_UNAVAILABLE を返し取引は変更されない"""
    env.gateway.lose_response = True
    tx = buy(env, 3).json()["transactionId"]
    env.gateway.lose_response, env.gateway.down = False, True
    r = confirm(env, tx)
    assert r.status_code == 503 and r.json().get("code") == "GATEWAY_UNAVAILABLE"
    assert tx_status(env, tx) == "pending" and ents(env, tx) == []


def test_rule_28(env):
    """confirm でゲートウェイに課金の記録がない(状態が None)とき、同じ参照番号で課金をやり直す"""
    env.gateway.down = True
    tx = buy(env, 3).json()["transactionId"]
    env.gateway.down = False
    assert env.gateway.calls == [] and env.gateway.status(f"tx-{tx}") is None
    r = confirm(env, tx)
    assert [c[:2] for c in env.gateway.calls] == [("charge", f"tx-{tx}")]
    assert float(env.gateway.calls[0][2]) == 2480 and env.gateway.calls[0][3:] == ("JPY", "credit_card")
    assert r.status_code == 201 and tx_status(env, tx) == "completed" and len(ents(env, tx)) == 1


def test_rule_29(env):
    """confirm でゲートウェイの状態が approved のとき completed(所有権を付与)、declined のとき failed に確定する"""
    env.gateway.lose_response = True
    ok = buy(env, 3).json()["transactionId"]
    ng = buy(env, 1, method="declined_card").json()["transactionId"]
    env.gateway.lose_response = False
    assert env.gateway.status(f"tx-{ok}") == "approved" and env.gateway.status(f"tx-{ng}") == "declined"
    calls = len(env.gateway.calls)
    r = confirm(env, ok)
    assert r.json()["status"] == "completed" and tx_status(env, ok) == "completed"
    e = ents(env, ok)
    assert len(e) == 1 and e[0][1:] == (4, 3, "purchase", None) and r.json()["entitlementId"] == e[0][0]
    r = confirm(env, ng)
    assert r.json()["status"] == "failed" and tx_status(env, ng) == "failed" and ents(env, ng) == []
    assert len(env.gateway.calls) == calls


def test_rule_30(env):
    """confirm でゲートウェイの状態が approved・declined 以外のとき、取引は pending のまま変わらない"""
    env.gateway.lose_response = True
    txs = [buy(env, item).json()["transactionId"] for item in (1, 2, 3, 4)]
    env.gateway.lose_response = False
    calls = len(env.gateway.calls)
    for tx, outcome in zip(txs, ("processing", "refunded", "error", "")):
        env.gateway.charges[f"tx-{tx}"] = outcome
        r = confirm(env, tx)
        assert r.status_code == 202 and r.json()["status"] == "pending", outcome
        assert tx_status(env, tx) == "pending" and ents(env, tx) == [], outcome
    assert len(env.gateway.calls) == calls


def test_rule_31(env):
    """ゲートウェイへの課金・照会・返金は取引ごとに固定の参照番号 tx-{取引ID} で行われ、同じ取引の再試行は同じ参照番号になる"""
    # 課金
    a = buy(env, 3).json()["transactionId"]
    assert env.gateway.calls[-1][:2] == ("charge", f"tx-{a}")
    # 再試行(confirm からの再課金)も同じ参照番号
    env.gateway.down = True
    b = buy(env, 1).json()["transactionId"]
    env.gateway.down = False
    assert confirm(env, b).status_code == 201
    assert confirm(env, b).status_code == 201
    assert [c[1] for c in env.gateway.calls] == [f"tx-{a}", f"tx-{b}"]
    # 照会: ゲートウェイには tx-{id} の記録しかない状態で confirm が確定できる
    env.gateway.lose_response = True
    c = buy(env, 2).json()["transactionId"]
    env.gateway.lose_response = False
    assert confirm(env, c).json()["status"] == "completed"
    assert set(env.gateway.charges) == {f"tx-{a}", f"tx-{b}", f"tx-{c}"}
    # 返金
    assert refund(env, a).status_code == 200
    assert env.gateway.charges == {f"tx-{a}": "refunded", f"tx-{b}": "approved", f"tx-{c}": "approved"}


def test_rule_32(env, audit_log):
    """confirm が完了したとき、取引 ID と結果の状態が監査ログに残る"""
    env.gateway.lose_response = True
    tx = buy(env, 3).json()["transactionId"]
    env.gateway.lose_response = False
    assert not any(m.startswith("confirm") for m in audit_log())
    assert confirm(env, tx).status_code == 201
    hits = [m for m in audit_log() if "confirm" in m and f"tx={tx}" in m]
    assert len(hits) == 1 and "status=completed" in hits[0]
    assert confirm(env, 3).status_code == 402
    assert any("confirm" in m and "tx=3" in m and "status=failed" in m for m in audit_log())


def _old_pending(env, n=105):
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name)"
                 " SELECT 1000 + g, 1, 'dlc', 100, 'JPY', 'item ' || g FROM generate_series(1, %s) g", n)
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 2000 + g, 4, 1000 + g, 100, 'JPY', 'credit_card', 'pending', now() - interval '10 minutes'"
                 " FROM generate_series(1, %s) g", n)


def test_rule_33(env):
    """reconcile は、pending で作成から指定秒数(既定 120 秒)より古い取引だけを、ID の小さい順に最大 100 件 confirm と同じ手順で確定する"""
    _old_pending(env, 105)
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (1500, 4, 1, 8980, 'JPY', 'credit_card', 'pending', now() - interval '60 seconds'),"
                 " (1501, 4, 2, 10980, 'JPY', 'credit_card', 'pending', now() - interval '180 seconds'),"
                 " (1502, 4, 4, 7480, 'JPY', 'declined_card', 'pending', now() - interval '125 seconds'),"
                 " (1503, 4, 5, 1200, 'JPY', 'credit_card', 'pending', now() - interval '115 seconds')")
    out = purchase.reconcile(env.pool, env.gateway)                     # 既定 = 120 秒 · 100 件
    expected = [1501, 1502] + [2000 + g for g in range(1, 99)]
    assert out == {"checked": 100, "completed": 99, "failed": 1, "pending": 0}
    assert [c[1] for c in env.gateway.calls] == [f"tx-{i}" for i in expected]
    assert tx_status(env, 1501) == "completed" and tx_status(env, 1502) == "failed" and len(ents(env, 1501)) == 1
    assert tx_status(env, 1500) == "pending" and tx_status(env, 1503) == "pending"       # 120 秒より新しい
    still = [r[0] for r in rows(env, "SELECT id FROM player.transactions WHERE status = 'pending' ORDER BY id")]
    assert still == [1500, 1503] + [2000 + g for g in range(99, 106)]
    assert [tx_status(env, i) for i in (1, 2, 3)] == ["completed", "refunded", "failed"]   # pending 以外は対象外
    # 秒数を指定したとき
    out = purchase.reconcile(env.pool, env.gateway, 100)
    assert out["checked"] == 8 and tx_status(env, 1503) == "completed" and tx_status(env, 1500) == "pending"


def test_rule_34(env):
    """reconcile の途中でゲートウェイが応答しない取引は pending として数え、残りの取引の処理を続ける"""
    _old_pending(env, 4)
    env.gateway.down = True
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 4, "completed": 0, "failed": 0, "pending": 4}
    assert all(tx_status(env, 2000 + g) == "pending" for g in range(1, 5))
    # 応答が返らない取引(2001 · 2003)のあとも、残り(2002 · 2004)は処理される
    env.gateway.down, env.gateway.lose_response = False, True
    env.gateway.charges["tx-2002"] = "approved"
    env.gateway.charges["tx-2004"] = "declined"
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 4, "completed": 1, "failed": 1, "pending": 2}
    assert [tx_status(env, 2000 + g) for g in range(1, 5)] == ["pending", "completed", "pending", "failed"]


def test_rule_35(env):
    """返金は User-Role に CS または ADMIN を含むときだけ実行でき、そうでなければ 403 になる"""
    mine = buy(env, 3).json()["transactionId"]
    for h in ({}, {"User-Id": "9003"}, {"User-Role": "PLAYER", "User-Id": "4"}, {"User-Role": "HR", "User-Id": "9003"},
              {"User-Role": "PLAYER,HR", "User-Id": "9003"}):
        assert refund(env, 1, headers=h).status_code == 403, h
        assert refund(env, mine, headers=h).status_code == 403, h
    assert tx_status(env, 1) == "completed" and tx_status(env, mine) == "completed"
    assert refund(env, 1, headers=STAFF).status_code == 200
    assert refund(env, mine, headers=ADMIN).status_code == 200
    again = buy(env, 3).json()["transactionId"]
    assert refund(env, again, headers={"User-Role": "PLAYER,CS", "User-Id": "9003"}).status_code == 200


def test_rule_36(env):
    """返金で User-Id が数字(社員番号)でないとき、400 で拒否される"""
    for h in ({"User-Role": "ROLE_CS"}, {"User-Role": "ROLE_CS", "User-Id": "alice"}, {"User-Role": "ADMIN", "User-Id": "90x1"},
              {"User-Role": "ADMIN", "User-Id": "-1"}):
        assert refund(env, 1, headers=h).status_code == 400, h
    assert tx_status(env, 1) == "completed"
    assert refund(env, 1, headers={"User-Role": "ROLE_CS", "User-Id": "9003"}).status_code == 200


def test_rule_37(env):
    """返金の reason が 10 文字未満または 500 文字超のとき、入力検証で拒否される"""
    for reason in ("", "x" * 9, "y" * 501):
        assert refund(env, 1, reason=reason).status_code == 422, len(reason)
    assert env.player.post("/api/player/transactions/1/refund", json={}, headers=STAFF).status_code == 422
    assert tx_status(env, 1) == "completed"
    mine = buy(env, 3).json()["transactionId"]
    assert refund(env, 1, reason="x" * 10).status_code == 200
    assert refund(env, mine, reason="y" * 500).status_code == 200


def test_rule_38(env):
    """存在しない取引を返金しようとしたとき、404 TRANSACTION_NOT_FOUND になる"""
    r = refund(env, 999999)
    assert r.status_code == 404 and r.json().get("code") == "TRANSACTION_NOT_FOUND"


def test_rule_39(env):
    """status が completed でない取引(pending・failed・返金済み)を返金しようとしたとき、409 NOT_REFUNDABLE になる"""
    env.gateway.down = True
    pending = buy(env, 1).json()["transactionId"]
    env.gateway.down = False
    for tx, status in ((pending, "pending"), (3, "failed"), (2, "refunded")):
        r = refund(env, tx)
        assert r.status_code == 409 and r.json().get("code") == "NOT_REFUNDABLE", status
        assert tx_status(env, tx) == status
    assert env.gateway.charges == {}
    assert refund(env, 1).status_code == 200


def test_rule_40(env):
    """返金でゲートウェイの呼び出しが例外になったとき、503 GATEWAY_UNAVAILABLE を返し、取引の状態と所有権は変更されない"""
    before = rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1")
    env.gateway.down = True
    r = refund(env, 1)
    assert r.status_code == 503 and r.json().get("code") == "GATEWAY_UNAVAILABLE"
    assert tx_status(env, 1) == "completed"
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1") == before == [(None,)]


def test_rule_41(env):
    """ゲートウェイの返金が成功したとき、completed の取引は refunded になり、その取引に結び付いた有効な所有権に revoked_at が入る"""
    tx = buy(env, 3).json()["transactionId"]
    for t in (1, tx):
        assert ents(env, t)[0][4] is None
        r = refund(env, t)
        assert r.status_code == 200 and r.json()["status"] == "refunded"
        assert tx_status(env, t) == "refunded"
        e = ents(env, t)
        assert len(e) == 1 and e[0][4] is not None
    # 別の取引 · 決済なしの所有権は触らない
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE id = 3") == [(None,)]


def test_rule_42(env):
    """返金が同時に重なったとき、取引を completed から refunded に変えられた処理だけが所有権を取り消す"""
    tx = buy(env, 3).json()["transactionId"]
    conn = owner_conn()
    out = []
    try:
        conn.execute("SELECT 1 FROM player.transactions WHERE id = %s FOR UPDATE", (tx,))     # 両方を UPDATE の手前で待たせる
        clients = [new_client(env.player) for _ in range(3)]
        threads = [threading.Thread(target=lambda c=c: out.append(refund(env, tx, client=c))) for c in clients]
        for t in threads:
            t.start()
        time.sleep(1.0)
        conn.commit()
        for t in threads:
            t.join(20)
    finally:
        conn.close()
    assert len(out) == 3 and all(r.status_code == 200 and r.json()["status"] == "refunded" for r in out)
    assert tx_status(env, tx) == "refunded"
    e = rows(env, "SELECT xmin::text, revoked_at FROM player.entitlements WHERE transaction_id = %s", tx)
    assert len(e) == 1 and e[0][1] is not None
    # 所有権を取り消したのは、取引を refunded に変えたのと同じ DB トランザクションである
    assert e[0][0] == rows(env, "SELECT xmin::text FROM player.transactions WHERE id = %s", tx)[0][0]


def test_rule_43(env, audit_log):
    """返金が成功したとき、取引 ID・実行者の User-Id・理由(改行を除き先頭 200 文字)が監査ログに残る"""
    reason = "一行目の理由\n二行目の理由 " + "あ" * 300
    assert refund(env, 1, reason=reason).status_code == 200
    hits = [m for m in audit_log() if "refund" in m and "tx=1" in m]
    assert len(hits) == 1
    m = hits[0]
    assert "9003" in m and "\n" not in m
    logged = m.split("reason=", 1)[1]
    assert logged in (reason.replace("\n", " ")[:200], reason.replace("\n", "")[:200])
    assert len(logged) == 200
    # 失敗した返金は残らない
    n = len(audit_log())
    assert refund(env, 3).status_code == 409
    assert len(audit_log()) == n


def test_rule_44(env):
    """返金で所有権が取り消された商品は、ALREADY_OWNED にならず再び購入できる"""
    tx = buy(env, 3).json()["transactionId"]
    r = buy(env, 3)
    assert r.status_code == 409 and r.json()["code"] == "ALREADY_OWNED"
    assert refund(env, tx).status_code == 200
    r = buy(env, 3)
    assert r.status_code == 201 and r.json()["transactionId"] != tx
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 4 AND store_item_id = 3 AND revoked_at IS NULL")[0][0] == 1
    # サンプルの返金済み(プレイヤー 2 · 商品 4)も同じ
    assert buy(env, 4, headers=PLAYER2).status_code == 201


def _sandbox():
    return TestClient(payment_sandbox.app), "ref-" + uuid.uuid4().hex


def test_rule_45():
    """決済サンドボックスは同じ reference の課金を繰り返し受けても最初の結果を返し、二重に課金しない"""
    c, ref = _sandbox()
    first = c.post("/charges", json={"reference": ref, "amount": "100", "currency": "JPY", "method": "credit_card"})
    assert first.status_code == 200 and first.json() == {"status": "approved"}
    again = c.post("/charges", json={"reference": ref, "amount": "100", "currency": "JPY", "method": "declined_card"})
    assert again.json() == {"status": "approved"}
    assert c.post("/charges", json={"reference": ref, "amount": "999", "currency": "JPY", "method": "wallet"}).json() == {"status": "approved"}
    c2, ref2 = _sandbox()
    assert c2.post("/charges", json={"reference": ref2, "amount": "1", "currency": "JPY", "method": "declined_card"}).json() == {"status": "declined"}
    assert c2.post("/charges", json={"reference": ref2, "amount": "1", "currency": "JPY", "method": "credit_card"}).json() == {"status": "declined"}
    assert [k for k in payment_sandbox.charges if k in (ref, ref2)] == [ref, ref2]
    assert c.get(f"/charges/{ref}").json() == {"status": "approved"}


def test_rule_46():
    """決済サンドボックスは method が declined_card のとき declined、それ以外は approved を返す"""
    c, ref = _sandbox()
    assert c.post("/charges", json={"reference": ref + "d", "amount": "1", "currency": "JPY", "method": "declined_card"}).json() == {"status": "declined"}
    for i, method in enumerate(("credit_card", "wallet", "paypay", "declined", "DECLINED_CARD", "")):
        r = c.post("/charges", json={"reference": f"{ref}-{i}", "amount": "1", "currency": "JPY", "method": method})
        assert r.status_code == 200 and r.json() == {"status": "approved"}, method


def test_rule_47():
    """決済サンドボックスは課金の記録がない reference の状態照会に 404 を返す"""
    c, ref = _sandbox()
    assert c.get(f"/charges/{ref}").status_code == 404
    c.post("/charges", json={"reference": ref, "amount": "1", "currency": "JPY", "method": "wallet"})
    assert c.get(f"/charges/{ref}").status_code == 200


def test_rule_48():
    """決済サンドボックスは状態が approved または refunded の課金だけ返金でき(結果は refunded)、それ以外は 409 になる"""
    c, ref = _sandbox()
    assert c.post(f"/charges/{ref}/refund").status_code == 409                 # 記録なし
    c.post("/charges", json={"reference": ref, "amount": "1", "currency": "JPY", "method": "declined_card"})
    assert c.post(f"/charges/{ref}/refund").status_code == 409                 # declined
    assert c.get(f"/charges/{ref}").json() == {"status": "declined"}
    ok = ref + "-ok"
    c.post("/charges", json={"reference": ok, "amount": "1", "currency": "JPY", "method": "wallet"})
    r = c.post(f"/charges/{ok}/refund")
    assert r.status_code == 200 and r.json() == {"status": "refunded"}        # approved → refunded
    r = c.post(f"/charges/{ok}/refund")
    assert r.status_code == 200 and r.json() == {"status": "refunded"}        # refunded → refunded
    assert c.get(f"/charges/{ok}").json() == {"status": "refunded"}
