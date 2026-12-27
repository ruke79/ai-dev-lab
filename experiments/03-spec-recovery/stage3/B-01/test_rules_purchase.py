"""規則 1–48: 購入 · 確定 · reconcile · 返金 · 監査ログ。"""
import logging
import time

import psycopg
import pytest

from conftest import ADMIN, PLAYER4, STAFF, URL, execute, rows
from _helpers import (P1, P2, P3, REASON, TX_KEYS, audit, buy, confirm, ents, in_thread, new_client, pending_buy, refund,
                      tx_count, tx_status, wait_blocked)
from domain_rag import purchase

PURCHASES = "/api/player/purchases"
BODY = {"storeItemId": 3, "paymentMethod": "credit_card"}


def test_rule_1(env):
    """購入 API(POST /api/player/purchases)は、User-Role に PLAYER が無いか User-Id が数字でないとき 403 で拒否する"""
    before = tx_count(env)
    for h in ({}, {"User-Id": "4"}, {"User-Role": "ROLE_CS", "User-Id": "4"}, {"User-Role": "ADMIN", "User-Id": "4"},
              {"User-Role": "PLAYER"}, {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER", "User-Id": "4a"},
              {"User-Role": "PLAYER", "User-Id": "-4"}, {"User-Role": "PLAYER", "User-Id": "4.0"}):
        r = env.player.post(PURCHASES, json=BODY, headers={**h, "Idempotency-Key": "key-0000-0001"})
        assert r.status_code == 403, (h, r.status_code, r.text)
    assert tx_count(env) == before and env.gateway.calls == []
    assert buy(env).status_code == 201


def test_rule_2(env):
    """購入リクエストに Idempotency-Key ヘッダーが無い、または [A-Za-z0-9_-]{8,64} に完全一致しないとき 400 で拒否する"""
    before = tx_count(env)
    assert env.player.post(PURCHASES, json=BODY, headers=PLAYER4).status_code == 400
    for key in ("", "short12", "a" * 65, "bad key!!", "abcd.efgh", "abcdefgh!", "!abcdefgh", "abcd efgh"):
        r = buy(env, key=key)
        assert r.status_code == 400, (key, r.status_code, r.text)
    assert tx_count(env) == before and env.gateway.calls == []
    for key in ("a" * 8, "A" * 64, "Az09_-zA"):
        assert buy(env, key=key).status_code != 400, key


def test_rule_3(env):
    """購入リクエストの storeItemId が 1 未満、または paymentMethod が ^[a-z_]{3,32}$ に合わないとき、入力検証で拒否する"""
    before = tx_count(env)
    for item, method in ((0, "credit_card"), (-1, "credit_card"), (3, "ab"), (3, "a" * 33), (3, "Credit_Card"), (3, "card1"),
                         (3, "credit card"), (3, ""), (3, "credit-card")):
        r = buy(env, item=item, method=method)
        assert r.status_code == 422, (item, method, r.status_code, r.text)
    assert tx_count(env) == before and env.gateway.calls == []
    assert buy(env, item=1, method="abc", key="key-0000-000a").status_code == 201
    assert buy(env, item=3, method="a" * 32, key="key-0000-000b").status_code == 201


def test_rule_4(env):
    """購入しようとするプレイヤーが存在しない、または players.status が active でないとき 403 PLAYER_NOT_ACTIVE で拒否する"""
    before = tx_count(env)
    r = buy(env, headers={"User-Role": "PLAYER", "User-Id": "999"})
    assert (r.status_code, r.json().get("code")) == (403, "PLAYER_NOT_ACTIVE")
    r = buy(env, headers=P3)                                   # suspended
    assert (r.status_code, r.json().get("code")) == (403, "PLAYER_NOT_ACTIVE")
    for status in ("banned", "closed", "suspended"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 2", status)
        r = buy(env, headers=P2, item=1)
        assert (r.status_code, r.json().get("code")) == (403, "PLAYER_NOT_ACTIVE"), status
    assert tx_count(env) == before and env.gateway.calls == []
    execute(env, "UPDATE player.players SET status = 'active' WHERE id = 2")
    assert buy(env, headers=P2, item=1).status_code == 201


def test_rule_5(env):
    """同じプレイヤーが同じ Idempotency-Key と同じ storeItemId で再送したとき、新しい決済も課金も作らず既存の決済の現在の状態を返す"""
    r1 = buy(env)
    assert r1.status_code == 201
    n_tx, n_calls = tx_count(env), len(env.gateway.calls)
    r2 = buy(env)
    assert (r2.status_code, r2.json()) == (201, r1.json())
    assert tx_count(env) == n_tx and len(env.gateway.calls) == n_calls
    # pending の決済の再送 — 課金をやり直さず、pending のまま返す。確定後の再送は確定後の状態を返す。
    tid = pending_buy(env, item=5, key="key-0000-0002")
    n_tx, n_calls = tx_count(env), len(env.gateway.calls)
    r = buy(env, item=5, key="key-0000-0002")
    assert r.status_code == 202 and r.json()["transactionId"] == tid and r.json()["status"] == "pending"
    assert tx_count(env) == n_tx and len(env.gateway.calls) == n_calls
    assert confirm(env, tid).status_code == 201
    r = buy(env, item=5, key="key-0000-0002")
    assert r.status_code == 201 and r.json()["transactionId"] == tid and r.json()["status"] == "completed"
    assert tx_count(env) == n_tx and len(env.gateway.calls) == n_calls


def test_rule_6(env):
    """同じプレイヤーが既に使った Idempotency-Key を別の storeItemId で送ったとき 422 IDEMPOTENCY_KEY_REUSED で拒否する"""
    assert buy(env, item=3).status_code == 201
    n_tx, n_calls = tx_count(env), len(env.gateway.calls)
    r = buy(env, item=5)
    assert (r.status_code, r.json().get("code")) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert tx_count(env) == n_tx and len(env.gateway.calls) == n_calls


def test_rule_7(env):
    """idempotency_key はプレイヤーごとに一意であり(player_id, idempotency_key)、別のプレイヤーが同じキーを使っても重複とは扱わない"""
    r4 = buy(env, item=3, headers=PLAYER4, key="shared-key-01")
    r2 = buy(env, item=3, headers=P2, key="shared-key-01")
    assert r4.status_code == 201 and r2.status_code == 201
    assert r4.json()["transactionId"] != r2.json()["transactionId"]
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE idempotency_key = 'shared-key-01'")[0][0] == 2
    # DB の一意制約: 同じプレイヤー · 同じキーは(商品が違っても)入らない。別のプレイヤーなら入る。
    ins = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
           " VALUES (%s, %s, 100, 'JPY', 'wallet', 'failed', %s)")
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, ins, 4, 5, "shared-key-01")
    execute(env, ins, 1, 5, "shared-key-01")


def test_rule_8(env):
    """Idempotency-Key の再送判定は所有済み判定より先に行うため、購入完了後に同じキーで再送しても ALREADY_OWNED ではなく元の決済が返る"""
    r1 = buy(env)
    assert r1.status_code == 201 and r1.json()["entitlementId"] is not None
    r2 = buy(env)
    assert r2.status_code == 201 and r2.json() == r1.json()
    assert "code" not in r2.json()
    r3 = buy(env, key="key-0000-other")                         # 対照: 別のキーなら所有済み
    assert (r3.status_code, r3.json().get("code")) == (409, "ALREADY_OWNED")


def test_rule_9(env):
    """プレイヤーが active かどうかの判定は再送判定より先に行うため、過去に使ったキーの再送でもプレイヤーが active でなければ 403 PLAYER_NOT_ACTIVE になる"""
    assert buy(env).status_code == 201
    for status in ("suspended", "banned", "closed"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", status)
        r = buy(env)
        assert (r.status_code, r.json().get("code")) == (403, "PLAYER_NOT_ACTIVE"), status


def test_rule_10(env):
    """指定した store_items が存在しないとき 404 ITEM_NOT_FOUND で購入を拒否する"""
    before = tx_count(env)
    r = buy(env, item=99999)
    assert (r.status_code, r.json().get("code")) == (404, "ITEM_NOT_FOUND")
    assert tx_count(env) == before and env.gateway.calls == []


def test_rule_11(env):
    """商品の item_type が game でも dlc でもないとき(subscription・currency)422 ITEM_NOT_SELLABLE_HERE で購入を拒否する"""
    before = tx_count(env)
    for n, (item, kind) in enumerate(((7, "subscription"), (8, "subscription"), (9, "currency"))):
        assert rows(env, "SELECT item_type FROM player.store_items WHERE id = %s", item)[0][0] == kind
        r = buy(env, item=item, key=f"key-0000-000{n}")
        assert (r.status_code, r.json().get("code")) == (422, "ITEM_NOT_SELLABLE_HERE"), item
    assert tx_count(env) == before and env.gateway.calls == []
    assert buy(env, item=1, key="key-game-0001").status_code == 201      # game
    assert buy(env, item=3, key="key-dlc-00001").status_code == 201      # dlc


def test_rule_12(env):
    """プレイヤーがその商品の取り消されていない(revoked_at IS NULL)所有権を既に持っているとき 409 ALREADY_OWNED で購入を拒否する"""
    before = tx_count(env)
    for n, item in enumerate((1, 6)):                           # 1 = 購入で取得、6 = 無料配布で取得
        r = buy(env, item=item, headers=P1, key=f"key-own-000{n}")
        assert (r.status_code, r.json().get("code")) == (409, "ALREADY_OWNED"), item
    assert tx_count(env) == before and env.gateway.calls == []
    # 取り消された所有権(プレイヤー 2 · 商品 4)は「所有済み」ではない。
    assert buy(env, item=4, headers=P2, key="key-own-0009").status_code == 201


def test_rule_13(env):
    """同じプレイヤー・同じ商品の pending の決済が既にあるとき、別のキーでの購入は 409 PURCHASE_IN_PROGRESS で拒否する"""
    tid = pending_buy(env, item=3, key="key-aaaa-0001")
    n_tx, n_calls = tx_count(env), len(env.gateway.calls)
    r = buy(env, item=3, key="key-bbbb-0002")
    assert (r.status_code, r.json().get("code")) == (409, "PURCHASE_IN_PROGRESS")
    assert tx_count(env) == n_tx and len(env.gateway.calls) == n_calls and tx_status(env, tid) == "pending"


def test_rule_14(env):
    """同じプレイヤー・同じ Idempotency-Key の購入が同時に届いて INSERT が一意制約で競合したとき、負けた側は 409 PURCHASE_IN_PROGRESS になる"""
    # 先に届いたリクエスト(勝つ側)の INSERT をまだコミットしていない状態にして、同じキーの購入をもう 1 つ流す。
    winner = psycopg.connect(URL)
    try:
        winner.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status,"
                       " idempotency_key) VALUES (4, 3, 2480, 'JPY', 'credit_card', 'pending', 'key-race-0001')")
        client = new_client(env)
        t, box = in_thread(lambda: buy(env, item=3, key="key-race-0001", client=client))
        wait_blocked(1)
        winner.commit()
        t.join(20)
    finally:
        winner.close()
    assert "error" not in box, box
    r = box["value"]
    assert (r.status_code, r.json().get("code")) == (409, "PURCHASE_IN_PROGRESS")
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND idempotency_key = 'key-race-0001'")[0][0] == 1
    assert env.gateway.calls == []


def test_rule_15(env):
    """決済の amount と currency はクライアントからは受け取らず、購入時点の store_items の price と currency をそのまま記録する"""
    r = buy(env, item=3, amount=1, currency="USD", price=1)
    assert r.status_code == 201
    tid = r.json()["transactionId"]
    assert rows(env, "SELECT amount, currency FROM player.transactions WHERE id = %s", tid) == \
        rows(env, "SELECT price, currency FROM player.store_items WHERE id = 3")
    assert float(r.json()["amount"]) == 2480 and r.json()["currency"] == "JPY"
    assert float(env.gateway.calls[-1][2]) == 2480 and env.gateway.calls[-1][3] == "JPY"
    # 購入時点の価格: 価格 · 通貨を変えた後の購入は新しい値で記録する。前の決済は変わらない。
    execute(env, "UPDATE player.store_items SET price = 3210.50, currency = 'EUR' WHERE id = 5")
    execute(env, "UPDATE player.store_items SET price = 1 WHERE id = 3")
    r = buy(env, item=5, key="key-0000-0002", amount="9", currency="USD")
    assert r.status_code == 201
    got = rows(env, "SELECT amount::text, currency FROM player.transactions WHERE id = %s", r.json()["transactionId"])
    assert got == [("3210.50", "EUR")]
    assert float(env.gateway.calls[-1][2]) == 3210.5 and env.gateway.calls[-1][3] == "EUR"
    assert rows(env, "SELECT amount::text FROM player.transactions WHERE id = %s", tid) == [("2480.00",)]


def _spy_charge(env, seen):
    """代役の charge をそのまま呼ぶ前に、別の接続から(= コミット済みの)決済の状態を見る。振る舞いは変えない。"""
    orig = env.gateway.charge

    def charge(reference, amount, currency, method):
        with psycopg.connect(URL) as c:
            seen.append((reference, c.execute("SELECT status FROM player.transactions WHERE id = %s",
                                              (int(reference.split("-")[1]),)).fetchone()))
        return orig(reference, amount, currency, method)

    env.gateway.charge = charge


def test_rule_16(env):
    """新しい購入が受け付けられたとき、決済は status = pending で作成される"""
    seen = []
    _spy_charge(env, seen)
    r = buy(env)
    assert r.status_code == 201
    assert seen == [(f"tx-{r.json()['transactionId']}", ("pending",))]
    # ゲートウェイに届かない場合 — 作成されたままの状態が残る。
    env.gateway.down = True
    r = buy(env, item=5, key="key-0000-0002")
    assert r.json()["status"] == "pending" and tx_status(env, r.json()["transactionId"]) == "pending"


def test_rule_17(env):
    """pending の決済レコードをコミットしてからゲートウェイへ課金を依頼する(課金が記録より先に行われることはない)"""
    seen = []
    _spy_charge(env, seen)
    for n, (item, method) in enumerate(((3, "credit_card"), (5, "declined_card"))):
        r = buy(env, item=item, method=method, key=f"key-0000-000{n}")
        tid = r.json()["transactionId"]
        # 課金の呼び出しの時点で、別の接続から pending の行が見えている(= コミット済み)。
        assert seen[-1] == (f"tx-{tid}", ("pending",))
    assert len(seen) == 2


def test_rule_18(env):
    """ゲートウェイへの課金・照会・返金は決済ごとに固定の参照番号 tx-{決済ID} で行う"""
    r = buy(env)
    tid = r.json()["transactionId"]
    assert [c[1] for c in env.gateway.calls] == [f"tx-{tid}"]
    # 照会: 応答が失われた課金を、同じ番号で照会して確定する(番号が違えば「知らない請求」になり再課金される)。
    tid2 = pending_buy(env, item=5, key="key-0000-0002")
    assert env.gateway.charges.get(f"tx-{tid2}") == "approved"
    n = len(env.gateway.calls)
    assert confirm(env, tid2).status_code == 201
    assert len(env.gateway.calls) == n
    # ゲートウェイが知らない請求の再課金も同じ番号。
    env.gateway.down = True
    tid3 = buy(env, item=1, key="key-0000-0003").json()["transactionId"]
    env.gateway.down = False
    assert confirm(env, tid3).status_code == 201
    assert env.gateway.calls[-1][1] == f"tx-{tid3}"
    # 返金
    assert refund(env, tid).status_code == 200
    assert env.gateway.charges == {f"tx-{tid}": "refunded", f"tx-{tid2}": "approved", f"tx-{tid3}": "approved"}


def test_rule_19(env):
    """ゲートウェイが approved を返したとき、決済は pending から completed になり、同じトランザクションで acquisition_type = purchase・transaction_id 付きの所有権が作られる"""
    seen = []
    _spy_charge(env, seen)
    r = buy(env)
    tid = r.json()["transactionId"]
    assert seen == [(f"tx-{tid}", ("pending",))] and env.gateway.charges[f"tx-{tid}"] == "approved"
    assert r.status_code == 201 and tx_status(env, tid) == "completed"
    e = rows(env, "SELECT id, transaction_id, acquisition_type, revoked_at, xmin::text FROM player.entitlements"
                  " WHERE player_id = 4 AND store_item_id = 3")
    assert len(e) == 1 and e[0][:4] == (r.json()["entitlementId"], tid, "purchase", None)
    # 同じトランザクション: 決済の行を更新した DB トランザクションと、所有権の行を作った DB トランザクションが同じ。
    assert rows(env, "SELECT xmin::text FROM player.transactions WHERE id = %s", tid)[0][0] == e[0][4]


def test_rule_20(env):
    """ゲートウェイの課金結果が approved 以外のとき、決済は pending から failed になり、所有権は作られない"""
    r = buy(env, item=3, method="declined_card")
    tid = r.json()["transactionId"]
    assert env.gateway.charges[f"tx-{tid}"] == "declined"
    assert r.status_code == 402 and r.json()["status"] == "failed" and r.json()["entitlementId"] is None
    assert tx_status(env, tid) == "failed" and ents(env, 4, 3) == []
    # approved でも declined でもない結果(代役に、次の決済の番号の結果を先に置いておく)。
    for n, odd in enumerate(("processing", "error", "refunded")):
        nxt = rows(env, "SELECT max(id) + 1 FROM player.transactions")[0][0]
        env.gateway.charges[f"tx-{nxt}"] = odd
        r = buy(env, item=5, key=f"key-0000-odd{n}")
        assert r.json()["transactionId"] == nxt and env.gateway.calls[-1][1] == f"tx-{nxt}"
        assert r.status_code == 402 and tx_status(env, nxt) == "failed", odd
        assert ents(env, 4, 5) == []


def test_rule_21(env):
    """課金の呼び出しでゲートウェイが応答しない(例外)とき、決済は pending のまま残し、購入 API は 202 を返す"""
    env.gateway.down = True
    r = buy(env, item=3)
    assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["entitlementId"] is None
    assert tx_status(env, r.json()["transactionId"]) == "pending" and ents(env, 4, 3) == []
    env.gateway.down, env.gateway.lose_response = False, True
    r = buy(env, item=5, key="key-0000-0002")
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, r.json()["transactionId"]) == "pending" and ents(env, 4, 5) == []


def test_rule_22(env):
    """決済の確定(completed / failed への更新)は status が pending のときだけ行われ、既に確定した決済に結果が重ねて届いても状態は変わらず所有権も二重に作られない"""
    done = buy(env, item=3).json()["transactionId"]
    failed = buy(env, item=5, method="declined_card", key="key-0000-0002").json()["transactionId"]
    assert (tx_status(env, done), tx_status(env, failed)) == ("completed", "failed")
    one = ents(env, 4, 3)
    for approved in (True, False, True):
        assert purchase.settle(env.pool, done, approved).status == "completed"
        assert purchase.settle(env.pool, failed, approved).status == "failed"
    assert (tx_status(env, done), tx_status(env, failed)) == ("completed", "failed")
    assert ents(env, 4, 3) == one and len(one) == 1 and ents(env, 4, 5) == []
    # 返金済みの決済にも重ねて届かない。
    assert refund(env, done).status_code == 200
    assert purchase.settle(env.pool, done, True).status == "refunded"
    assert len(ents(env, 4, 3)) == 1 and ents(env, 4, 3)[0][3] is not None
    # pending のときは行われる(対照)。
    p = pending_buy(env, item=1, key="key-0000-0003")
    assert purchase.settle(env.pool, p, True).status == "completed" and len(ents(env, 4, 1)) == 1
    assert purchase.settle(env.pool, p, True).status == "completed" and len(ents(env, 4, 1)) == 1


def test_rule_23(env, caplog):
    """承認されたが所有権の作成が一意制約に違反したとき、状態の更新ごとロールバックして決済は pending のまま残り、自動返金はせず手動返金が必要である旨をエラーログに残す"""
    tid = pending_buy(env, item=3)
    assert env.gateway.charges[f"tx-{tid}"] == "approved"
    # 決済が確定する前に、同じ商品の所有権が別の経路(無料配布)で付与された。
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at)"
                 " VALUES (4, 3, 'giveaway', now())")
    with caplog.at_level(logging.ERROR, logger="domain_rag.purchase"):
        r = confirm(env, tid)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_status(env, tid) == "pending"
    e = ents(env, 4, 3)
    assert len(e) == 1 and e[0][2] == "giveaway"
    assert env.gateway.charges[f"tx-{tid}"] == "approved"            # 自動返金していない
    errs = [x for x in caplog.records if x.levelno >= logging.ERROR and x.name == "domain_rag.purchase"]
    assert len(errs) == 1
    msg = errs[0].getMessage()
    assert str(tid) in msg and "手動" in msg and "返金" in msg


def test_rule_24(env):
    """購入 API と確定 API の HTTP ステータスは決済の状態で決まる(completed = 201、failed = 402、pending = 202、refunded = 200)"""
    r = buy(env, item=3, key="key-done-0001")
    done = r.json()["transactionId"]
    assert (r.status_code, r.json()["status"]) == (201, "completed")
    r = confirm(env, done)
    assert (r.status_code, r.json()["status"]) == (201, "completed")
    r = buy(env, item=3, key="key-done-0001")
    assert (r.status_code, r.json()["status"]) == (201, "completed")

    r = buy(env, item=5, key="key-fail-0001", method="declined_card")
    failed = r.json()["transactionId"]
    assert (r.status_code, r.json()["status"]) == (402, "failed")
    r = confirm(env, failed)
    assert (r.status_code, r.json()["status"]) == (402, "failed")
    r = buy(env, item=5, key="key-fail-0001", method="declined_card")
    assert (r.status_code, r.json()["status"]) == (402, "failed")

    env.gateway.down = True
    r = buy(env, item=1, key="key-pend-0001")
    pend = r.json()["transactionId"]
    assert (r.status_code, r.json()["status"]) == (202, "pending")
    env.gateway.down = False
    env.gateway.charges[f"tx-{pend}"] = "processing"                # ゲートウェイでもまだ確定していない
    r = confirm(env, pend)
    assert (r.status_code, r.json()["status"]) == (202, "pending")
    r = buy(env, item=1, key="key-pend-0001")
    assert (r.status_code, r.json()["status"]) == (202, "pending")

    assert refund(env, done).status_code == 200
    r = confirm(env, done)
    assert (r.status_code, r.json()["status"]) == (200, "refunded")
    r = buy(env, item=3, key="key-done-0001")
    assert (r.status_code, r.json()["status"]) == (200, "refunded")


def test_rule_25(env):
    """決済の応答本文は transactionId・storeItemId・amount・currency・status・entitlementId だけで、payment_method と player_id は返さない"""
    bodies = []
    r = buy(env, item=3, method="secret_method")
    tid = r.json()["transactionId"]
    bodies.append(r.json())
    bodies.append(buy(env, item=3, method="secret_method").json())                  # 再送
    bodies.append(env.player.get(f"/api/player/purchases/{tid}", headers=PLAYER4).json())
    bodies.append(confirm(env, tid).json())
    bodies.append(buy(env, item=5, key="key-0000-0002", method="declined_card").json())
    env.gateway.down = True
    bodies.append(buy(env, item=1, key="key-0000-0003", method="secret_method").json())
    env.gateway.down = False
    bodies.append(refund(env, tid).json())
    for b in bodies:
        assert set(b) == TX_KEYS, b
        assert "secret_method" not in str(b) and "declined_card" not in str(b)
    assert bodies[0] == {"transactionId": tid, "storeItemId": 3, "amount": bodies[0]["amount"], "currency": "JPY",
                         "status": "completed", "entitlementId": ents(env, 4, 3)[0][0]}


def test_rule_26(env):
    """購入系のエラーは code(エラーコード)だけを本文に返す"""
    got = {}
    got["PLAYER_NOT_ACTIVE"] = buy(env, headers=P3)
    got["ITEM_NOT_FOUND"] = buy(env, item=99999)
    got["ITEM_NOT_SELLABLE_HERE"] = buy(env, item=7)
    got["ALREADY_OWNED"] = buy(env, item=1, headers=P1)
    tid = pending_buy(env, item=3, key="key-aaaa-0001")
    got["PURCHASE_IN_PROGRESS"] = buy(env, item=3, key="key-bbbb-0002")
    got["IDEMPOTENCY_KEY_REUSED"] = buy(env, item=5, key="key-aaaa-0001")
    got["TRANSACTION_NOT_FOUND"] = refund(env, 99999)
    got["NOT_REFUNDABLE"] = refund(env, 3)
    env.gateway.down = True
    got["GATEWAY_UNAVAILABLE"] = confirm(env, tid)
    got["GATEWAY_UNAVAILABLE(refund)"] = refund(env, 1)
    env.gateway.down = False
    for code, r in got.items():
        assert r.status_code >= 400 and r.json() == {"code": code.split("(")[0]}, (code, r.status_code, r.text)
    # 購入系の API が返す、その他のエラー(ロール · キー · 入力検証 · 見つからない)も本文は code だけのはず。
    other = {
        "403 ロールなし(購入)": env.player.post(PURCHASES, json=BODY, headers={"Idempotency-Key": "key-0000-0009"}),
        "400 Idempotency-Key なし": env.player.post(PURCHASES, json=BODY, headers=PLAYER4),
        "422 入力検証(購入)": buy(env, item=0),
        "404 決済なし(照会)": env.player.get(f"{PURCHASES}/99999", headers=PLAYER4),
        "404 決済なし(確定)": confirm(env, 99999),
        "403 ロールなし(返金)": refund(env, 1, headers=PLAYER4),
        "400 社員番号なし(返金)": refund(env, 1, headers={"User-Role": "ROLE_CS", "User-Id": "abc"}),
        "422 入力検証(返金)": refund(env, 1, reason="短い"),
    }
    bad = {k: r.text for k, r in other.items() if r.status_code >= 400 and set(r.json()) != {"code"}}
    assert not bad, f"code だけでない本文を返すエラー: {bad}"


def test_rule_27(env):
    """決済の照会(GET /api/player/purchases/{id})と確定(POST .../confirm)は PLAYER ロールと数字の User-Id が必要で、無ければ 403 になる"""
    tid = pending_buy(env, item=3)
    for h in ({}, {"User-Id": "4"}, {"User-Role": "ROLE_CS", "User-Id": "4"}, {"User-Role": "ADMIN", "User-Id": "4"},
              {"User-Role": "PLAYER"}, {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER", "User-Id": "4x"}):
        assert env.player.get(f"{PURCHASES}/{tid}", headers=h).status_code == 403, h
        assert env.player.post(f"{PURCHASES}/{tid}/confirm", headers=h).status_code == 403, h
    assert tx_status(env, tid) == "pending"
    assert env.player.get(f"{PURCHASES}/{tid}", headers=PLAYER4).status_code == 200
    assert confirm(env, tid).status_code == 201


def test_rule_28(env):
    """他のプレイヤーの決済を照会・確定しようとしたとき、存在しない決済と同じ 404 を返す(存在を明かさない)"""
    tid = pending_buy(env, item=3, headers=P2)                   # プレイヤー 2 の pending の決済
    for other in (1, tid):                                       # 1 = プレイヤー 1 の completed の決済
        miss = env.player.get(f"{PURCHASES}/99999", headers=PLAYER4)
        r = env.player.get(f"{PURCHASES}/{other}", headers=PLAYER4)
        assert r.status_code == 404 and miss.status_code == 404 and r.json() == miss.json()
        miss = env.player.post(f"{PURCHASES}/99999/confirm", headers=PLAYER4)
        r = env.player.post(f"{PURCHASES}/{other}/confirm", headers=PLAYER4)
        assert r.status_code == 404 and miss.status_code == 404 and r.json() == miss.json()
    assert tx_status(env, tid) == "pending"                      # 他人の確定は何も変えていない
    assert env.player.get(f"{PURCHASES}/{tid}", headers=P2).status_code == 200


def test_rule_29(env):
    """決済の照会(GET)はゲートウェイに問い合わせず、pending の決済の状態を変えない"""
    tid = pending_buy(env, item=3)                               # ゲートウェイでは approved になっている
    n = len(env.gateway.calls)
    r = env.player.get(f"{PURCHASES}/{tid}", headers=PLAYER4)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    env.gateway.down = True                                      # 問い合わせていれば失敗する
    r = env.player.get(f"{PURCHASES}/{tid}", headers=PLAYER4)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert len(env.gateway.calls) == n and tx_status(env, tid) == "pending" and ents(env, 4, 3) == []


def test_rule_30(env):
    """確定 API は決済が pending でないとき、ゲートウェイに問い合わせずに現在の状態をそのまま返す"""
    done = buy(env, item=3).json()["transactionId"]
    failed = buy(env, item=5, key="key-0000-0002", method="declined_card").json()["transactionId"]
    gone = buy(env, item=1, key="key-0000-0003").json()["transactionId"]
    assert refund(env, gone).status_code == 200
    n, charges = len(env.gateway.calls), dict(env.gateway.charges)
    env.gateway.down = True                                      # 問い合わせていれば 503 になる
    for tid, status in ((done, "completed"), (failed, "failed"), (gone, "refunded")):
        r = confirm(env, tid)
        assert r.status_code != 503 and r.json()["status"] == status and r.json()["transactionId"] == tid
        assert tx_status(env, tid) == status
    assert len(env.gateway.calls) == n and env.gateway.charges == charges


def test_rule_31(env):
    """確定 API でゲートウェイの照会が失敗したとき 503 GATEWAY_UNAVAILABLE を返し、決済は pending のままにする"""
    tid = pending_buy(env, item=3)
    env.gateway.down = True
    r = confirm(env, tid)
    assert (r.status_code, r.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
    assert tx_status(env, tid) == "pending" and ents(env, 4, 3) == []


def test_rule_32(env):
    """確定時にゲートウェイがその参照番号の課金を知らない(照会結果なし)とき、同じ参照番号で課金をやり直す"""
    env.gateway.down = True
    tid = buy(env, item=3).json()["transactionId"]
    env.gateway.down = False
    assert env.gateway.calls == [] and env.gateway.status(f"tx-{tid}") is None
    r = confirm(env, tid)
    assert [c[:2] for c in env.gateway.calls] == [("charge", f"tx-{tid}")]
    assert float(env.gateway.calls[0][2]) == 2480 and env.gateway.calls[0][3:] == ("JPY", "credit_card")
    assert r.status_code == 201 and tx_status(env, tid) == "completed" and len(ents(env, 4, 3)) == 1


def test_rule_33(env):
    """確定時にゲートウェイの照会結果が approved なら completed(所有権を付与)、declined なら failed に確定する"""
    ok = pending_buy(env, item=3, key="key-0000-0001")
    ng = pending_buy(env, item=5, key="key-0000-0002", method="declined_card")
    assert env.gateway.charges == {f"tx-{ok}": "approved", f"tx-{ng}": "declined"}
    n = len(env.gateway.calls)
    r = confirm(env, ok)
    assert r.status_code == 201 and tx_status(env, ok) == "completed"
    e = ents(env, 4, 3)
    assert len(e) == 1 and e[0][1:] == (ok, "purchase", None) and r.json()["entitlementId"] == e[0][0]
    r = confirm(env, ng)
    assert r.status_code == 402 and tx_status(env, ng) == "failed" and ents(env, 4, 5) == []
    assert len(env.gateway.calls) == n                           # 照会だけで確定した(再課金していない)


def test_rule_34(env):
    """確定時にゲートウェイの照会結果が approved でも declined でもない値のとき、決済は pending のまま変えない"""
    tid = pending_buy(env, item=3)
    n = len(env.gateway.calls)
    for odd in ("processing", "refunded", "unknown", ""):
        env.gateway.charges[f"tx-{tid}"] = odd
        r = confirm(env, tid)
        assert r.status_code == 202 and r.json()["status"] == "pending", odd
        assert tx_status(env, tid) == "pending" and ents(env, 4, 3) == [] and len(env.gateway.calls) == n


OLD_TX = ("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
          " VALUES (%s, %s, 100, 'JPY', %s, 'pending', now() - make_interval(secs => %s)) RETURNING id")


def _old_pending(env, player, item, age_s, method="credit_card"):
    with env.pool.connection() as c:
        tid = c.execute(OLD_TX, (player, item, method, age_s)).fetchone()[0]
        c.commit()
    return tid


def test_rule_35(env):
    """reconcile は作成から指定秒数(既定 120 秒)より古い pending の決済を、id の小さい順に 1 回最大 100 件、確定 API と同じ手順で確定させる"""
    # (1) 既定は 120 秒: それより新しい pending には触れない。確定 API と同じ手順(照会 → approved / declined / 知らなければ再課金)。
    fresh = _old_pending(env, 4, 1, 60)
    edge = _old_pending(env, 2, 1, 110)
    lost_ok = _old_pending(env, 4, 3, 130)
    lost_ng = _old_pending(env, 4, 5, 3600, method="declined_card")
    unknown = _old_pending(env, 2, 3, 500)
    odd = _old_pending(env, 2, 5, 500)
    env.gateway.charges.update({f"tx-{lost_ok}": "approved", f"tx-{lost_ng}": "declined", f"tx-{odd}": "processing"})
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 4, "completed": 2, "failed": 1, "pending": 1}
    assert [tx_status(env, t) for t in (fresh, edge, lost_ok, lost_ng, unknown, odd)] == \
        ["pending", "pending", "completed", "failed", "completed", "pending"]
    assert [c[1] for c in env.gateway.calls] == [f"tx-{unknown}"]            # 知らない請求だけ再課金
    assert len(ents(env, 4, 3)) == 1 and len(ents(env, 2, 3)) == 1 and ents(env, 4, 5) == []
    # 指定秒数: 100 秒なら 110 秒前のものは対象、60 秒前のものは対象外。
    out = purchase.reconcile(env.pool, env.gateway, 100)
    assert out["checked"] == 2 and tx_status(env, edge) == "completed" and tx_status(env, fresh) == "pending"
    execute(env, "DELETE FROM player.entitlements WHERE transaction_id IS NOT NULL AND id > 100")
    execute(env, "DELETE FROM player.transactions WHERE id > 100")
    env.gateway.calls.clear()
    env.gateway.charges.clear()

    # (2) 1 回最大 100 件 · id の小さい順。
    with env.pool.connection() as c:
        c.execute("INSERT INTO player.store_items (title_id, item_type, price, currency, item_name)"
                  " SELECT 1, 'dlc', 100, 'JPY', 'bulk ' || g FROM generate_series(1, 105) g")
        # 新しい id ほど古い作成日時にする(作成日時の順ではなく id の順であることを見る)。
        c.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                  " SELECT 4, id, price, currency, 'credit_card', 'pending', now() - make_interval(secs => 1000 + id)"
                  " FROM player.store_items WHERE item_name LIKE 'bulk %' ORDER BY id")
        c.commit()
    ids = [r[0] for r in rows(env, "SELECT id FROM player.transactions WHERE status = 'pending' AND id <> %s ORDER BY id", fresh)]
    assert len(ids) == 105
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 100, "completed": 100, "failed": 0, "pending": 0}
    assert [c[1] for c in env.gateway.calls] == [f"tx-{i}" for i in ids[:100]]
    left = [r[0] for r in rows(env, "SELECT id FROM player.transactions WHERE status = 'pending' AND id <> %s ORDER BY id", fresh)]
    assert left == ids[100:]
    assert purchase.reconcile(env.pool, env.gateway)["checked"] == 5


def test_rule_36(env):
    """reconcile の途中でゲートウェイが応答しない決済は pending として数え、残りの決済の処理を続ける"""
    a, b, c = (_old_pending(env, 4, item, 600) for item in (1, 3, 5))
    env.gateway.down = True
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert [tx_status(env, t) for t in (a, b, c)] == ["pending"] * 3
    # 照会はできるが課金の応答が返らない場合も同じ(pending と数えて続ける)。
    env.gateway.down, env.gateway.lose_response = False, True
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert [x[1] for x in env.gateway.calls] == [f"tx-{a}", f"tx-{b}", f"tx-{c}"]
    env.gateway.lose_response = False
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 3, "completed": 3, "failed": 0, "pending": 0}


def test_rule_37(env):
    """返金 API(POST /api/player/transactions/{id}/refund)は CS か ADMIN のロールが無いとき 403 で拒否する(プレイヤー自身は返金できない)"""
    for h in ({}, {"User-Id": "9003"}, P1, {"User-Role": "PLAYER", "User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}):
        assert refund(env, 1, headers=h).status_code == 403, h
    assert tx_status(env, 1) == "completed" and env.gateway.charges == {}
    assert refund(env, 1, headers=STAFF).status_code == 200
    tid = buy(env).json()["transactionId"]
    assert refund(env, tid, headers=PLAYER4).status_code == 403          # 買った本人
    assert refund(env, tid, headers=ADMIN).status_code == 200


def test_rule_38(env):
    """返金 API は User-Id が数字(社員番号)でないとき 400 で拒否する"""
    for uid in (None, "", "abc", "cs-9003", "9003a", "90.03"):
        h = {"User-Role": "ROLE_CS", **({"User-Id": uid} if uid is not None else {})}
        assert refund(env, 1, headers=h).status_code == 400, uid
    assert tx_status(env, 1) == "completed" and env.gateway.charges == {}
    assert refund(env, 1, headers={"User-Role": "ROLE_CS", "User-Id": "9003"}).status_code == 200


def test_rule_39(env):
    """返金リクエストの reason が 10 文字未満または 500 文字超のとき、入力検証で拒否する"""
    for reason in ("", "あ" * 9, "a" * 9, "あ" * 501, "a" * 1000):
        assert refund(env, 1, reason=reason).status_code == 422, len(reason)
    assert env.player.post("/api/player/transactions/1/refund", json={}, headers=STAFF).status_code == 422
    assert tx_status(env, 1) == "completed" and env.gateway.charges == {}
    assert refund(env, 1, reason="あ" * 10).status_code == 200
    tid = buy(env).json()["transactionId"]
    assert refund(env, tid, reason="あ" * 500).status_code == 200


def test_rule_40(env):
    """返金対象の決済が存在しないとき 404 TRANSACTION_NOT_FOUND で拒否する"""
    r = refund(env, 99999)
    assert (r.status_code, r.json()) == (404, {"code": "TRANSACTION_NOT_FOUND"})
    assert env.gateway.charges == {}


def test_rule_41(env):
    """決済の status が completed でないとき(pending・failed・refunded)返金は 409 NOT_REFUNDABLE で拒否する"""
    pend = pending_buy(env, item=5)
    charges = dict(env.gateway.charges)
    for tid, status in ((pend, "pending"), (3, "failed"), (2, "refunded")):
        assert tx_status(env, tid) == status
        r = refund(env, tid)
        assert (r.status_code, r.json()) == (409, {"code": "NOT_REFUNDABLE"}), status
        assert tx_status(env, tid) == status
    assert env.gateway.charges == charges
    assert refund(env, 1).status_code == 200                     # completed は返金できる
    r = refund(env, 1)                                           # 返金済みの再返金
    assert (r.status_code, r.json()) == (409, {"code": "NOT_REFUNDABLE"})


def test_rule_42(env):
    """ゲートウェイへの返金依頼が失敗したとき 503 GATEWAY_UNAVAILABLE を返し、決済は completed のまま、所有権も取り消さない"""
    tid = buy(env).json()["transactionId"]
    env.gateway.down = True
    for t, player, item in ((tid, 4, 3), (1, 1, 1)):
        r = refund(env, t)
        assert (r.status_code, r.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
        assert tx_status(env, t) == "completed"
        e = ents(env, player, item)
        assert len(e) == 1 and e[0][3] is None


def test_rule_43(env):
    """ゲートウェイの返金が成功したとき、決済は completed から refunded になり、その決済で得た所有権は(削除ではなく)revoked_at に現在時刻を入れて取り消される"""
    tid = buy(env).json()["transactionId"]
    before = ents(env, 4, 3)
    n = rows(env, "SELECT count(*) FROM player.entitlements")[0][0]
    r = refund(env, tid)
    assert r.status_code == 200 and r.json()["status"] == "refunded" and r.json()["entitlementId"] == before[0][0]
    assert env.gateway.charges[f"tx-{tid}"] == "refunded" and tx_status(env, tid) == "refunded"
    after = rows(env, "SELECT id, transaction_id, acquisition_type, extract(epoch FROM now() - revoked_at)"
                      " FROM player.entitlements WHERE player_id = 4 AND store_item_id = 3")
    assert len(after) == 1 and after[0][:3] == before[0][:3]     # 同じ行が残っている
    assert after[0][3] is not None and 0 <= float(after[0][3]) < 30
    assert rows(env, "SELECT count(*) FROM player.entitlements")[0][0] == n
    # 他の所有権には触れない。
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE revoked_at IS NULL")[0][0] == 2
    assert rows(env, "SELECT count(*) FROM player.player_library WHERE player_id = 4")[0][0] == 0


def test_rule_44(env):
    """返金の DB 更新は決済がまだ completed のときだけ行われ、同時に届いた 2 件目の返金は状態も所有権も重ねて更新しない"""
    tid = buy(env).json()["transactionId"]
    # 決済の行をロックして 2 件の返金を同時に流す — どちらも「completed である」ことを見てからゲートウェイに返金し、UPDATE で待つ。
    locker = psycopg.connect(URL)
    try:
        locker.execute("SELECT 1 FROM player.transactions WHERE id = %s FOR UPDATE", (tid,))
        c1, c2 = new_client(env), new_client(env)
        t1, b1 = in_thread(lambda: refund(env, tid, client=c1))
        t2, b2 = in_thread(lambda: refund(env, tid, headers=ADMIN, client=c2))
        wait_blocked(2)
        locker.rollback()
        t1.join(20)
        t2.join(20)
    finally:
        locker.close()
    assert "error" not in b1 and "error" not in b2, (b1, b2)
    for b in (b1, b2):
        assert b["value"].status_code == 200 and b["value"].json()["status"] == "refunded"
    assert tx_status(env, tid) == "refunded"
    e = rows(env, "SELECT revoked_at, xmin::text FROM player.entitlements WHERE transaction_id = %s", tid)
    assert len(e) == 1 and e[0][0] is not None
    # 所有権の行を最後に書いたのは、決済を refunded にした(1 件目の)DB トランザクションである — 2 件目は書いていない。
    assert e[0][1] == rows(env, "SELECT xmin::text FROM player.transactions WHERE id = %s", tid)[0][0]
    # 順に届いた 2 件目(すでに refunded)は状態も所有権も変えない。
    snap = rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = %s", tid)
    time.sleep(0.05)
    with pytest.raises(purchase.PurchaseError):
        purchase.refund(env.pool, env.gateway, tid)
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = %s", tid) == snap


def test_rule_45(env):
    """返金で所有権が取り消された商品は、所有済み判定が revoked_at IS NULL の所有権だけを見るため、再び購入できる"""
    # サンプル: プレイヤー 2 · 商品 4 は返金済み(所有権は取り消し済み)。
    r = buy(env, item=4, headers=P2, key="key-again-001")
    assert r.status_code == 201 and r.json()["entitlementId"] is not None
    # 購入 → 返金 → 再購入。
    first = buy(env, item=3, key="key-first-001")
    assert first.status_code == 201
    assert buy(env, item=3, key="key-dup-00001").json().get("code") == "ALREADY_OWNED"
    assert refund(env, first.json()["transactionId"]).status_code == 200
    again = buy(env, item=3, key="key-second-01")
    assert again.status_code == 201 and again.json()["transactionId"] != first.json()["transactionId"]
    e = ents(env, 4, 3)
    assert len(e) == 2 and e[0][3] is not None and e[1][3] is None and e[1][1] == again.json()["transactionId"]


def test_rule_46(env, caplog):
    """新しい決済を作った購入は、決済 ID・プレイヤー ID・商品 ID・結果の状態を監査ログに残す(同じキーの再送は記録しない)"""
    with audit(caplog) as messages:
        done = buy(env, item=3, key="key-0000-0001").json()["transactionId"]
        failed = buy(env, item=5, key="key-0000-0002", method="declined_card").json()["transactionId"]
        env.gateway.down = True
        pend = buy(env, item=1, key="key-0000-0003").json()["transactionId"]
        env.gateway.down = False
        got = [m for m in messages() if m.startswith("purchase")]
        assert len(got) == 3
        for m, tid, item, status in zip(got, (done, failed, pend), (3, 5, 1), ("completed", "failed", "pending")):
            assert m.split() == ["purchase", f"tx={tid}", "player=4", f"item={item}", f"status={status}"]
        # 同じキーの再送 · 受け付けなかった購入は記録しない。
        buy(env, item=3, key="key-0000-0001")
        buy(env, item=5, key="key-0000-0002", method="declined_card")
        buy(env, item=1, key="key-0000-0003")
        buy(env, item=3, key="key-0000-0009")                    # ALREADY_OWNED
        assert [m for m in messages() if m.startswith("purchase")] == got


def test_rule_47(env, caplog):
    """決済の確定 API が実行されたとき、決済 ID と結果の状態を監査ログに残す"""
    ok = pending_buy(env, item=3, key="key-0000-0001")
    ng = pending_buy(env, item=5, key="key-0000-0002", method="declined_card")
    with audit(caplog) as messages:
        assert confirm(env, ok).status_code == 201
        assert confirm(env, ng).status_code == 402
        assert confirm(env, ok).status_code == 201               # すでに確定済みでも、実行は記録する
        got = [m for m in messages() if m.startswith("confirm")]
    assert [m.split() for m in got] == [["confirm", f"tx={ok}", "status=completed"], ["confirm", f"tx={ng}", "status=failed"],
                                        ["confirm", f"tx={ok}", "status=completed"]]


def test_rule_48(env, caplog):
    """返金が成功したとき、決済 ID・実行した社員番号・理由(改行を除き先頭 200 文字)を監査ログに残す"""
    tid = buy(env).json()["transactionId"]
    reason = "A" * 150 + "\n" + "B" * 150
    with audit(caplog) as messages:
        assert refund(env, 99999, reason=reason).status_code == 404          # 失敗した返金は記録しない
        assert [m for m in messages() if m.startswith("refund")] == []
        assert refund(env, tid, reason=reason).status_code == 200
        assert refund(env, 1, headers=ADMIN, reason="二重請求の\r\n申し出により返金する。").status_code == 200
        got = [m for m in messages() if m.startswith("refund")]
    assert len(got) == 2
    assert "\n" not in got[0] and got[0].startswith(f"refund tx={tid} by=9003 reason=")
    logged = got[0].split("reason=", 1)[1]
    assert len(logged) <= 200 and logged.startswith("A" * 150) and logged.count("B") in (49, 50) and logged.endswith("B")
    assert logged.replace(" ", "") == "A" * 150 + "B" * logged.count("B")
    assert "\n" not in got[1] and got[1].startswith("refund tx=1 by=9001 reason=二重請求の")
    assert got[1].rstrip().endswith("申し出により返金する。")
