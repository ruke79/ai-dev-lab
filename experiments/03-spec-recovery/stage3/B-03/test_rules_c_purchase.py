import logging
import threading

import psycopg
import pytest

from conftest import URL
from domain_rag import purchase
from h_b03 import ADMIN, PLAYER4, STAFF, audit, buy, ents, execute, msgs, player, rows, tx_row  # noqa: F401


def _count(env):
    return rows(env, "SELECT count(*) FROM player.transactions")[0][0]


def _pending(env, **kw):
    """ゲートウェイに届かないまま pending で残った取引を作る。"""
    env.gateway.down = True
    r = buy(env, **kw)
    env.gateway.down = False
    assert r.status_code == 202
    return r.json()["transactionId"]


def _confirm(env, tx, who=4):
    return env.player.post(f"/api/player/purchases/{tx}/confirm", headers=player(who))


def test_rule_37(env):
    """購入・購入状態の照会・購入の確認は、User-Role に PLAYER を含み User-Id が数字であるときだけでき、そうでなければ 403 になる"""
    tx = buy(env).json()["transactionId"]
    bad = ({"User-Role": "CS", "User-Id": "4"}, {"User-Role": "ADMIN", "User-Id": "4"}, {"User-Id": "4"}, {"User-Role": "PLAYER"},
           {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER", "User-Id": "4x"}, {"User-Role": "PLAYER", "User-Id": "-4"}, {})
    n = _count(env)
    for h in bad:
        assert buy(env, item=5, key="key-00000002", headers={**h, "Idempotency-Key": "key-00000002"}).status_code == 403, h
        assert env.player.get(f"/api/player/purchases/{tx}", headers=h).status_code == 403, h
        assert env.player.post(f"/api/player/purchases/{tx}/confirm", headers=h).status_code == 403, h
    assert _count(env) == n
    for h in (PLAYER4, {"User-Role": "ROLE_PLAYER", "User-Id": "4"}, {"User-Role": "CS,PLAYER", "User-Id": "4"}):
        assert env.player.get(f"/api/player/purchases/{tx}", headers=h).status_code == 200
        assert env.player.post(f"/api/player/purchases/{tx}/confirm", headers=h).status_code == 201
    assert buy(env, item=5, key="key-00000002").status_code == 201


def test_rule_38(env):
    """購入するプレイヤーは User-Id ヘッダーで決まり、リクエスト本文で他のプレイヤーを指定することはできない"""
    r = buy(env, body={"storeItemId": 4, "paymentMethod": "credit_card", "playerId": 1, "player_id": 1, "userId": 1, "username": "sample_player_01"})
    assert r.status_code == 201
    tx = r.json()["transactionId"]
    assert tx_row(env, tx)[1] == 4
    assert [e[1] for e in ents(env, tx)] == [4]
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 1 AND store_item_id = 4")[0][0] == 0
    r = buy(env, who=1, key="key-00000009", item=5)
    assert tx_row(env, r.json()["transactionId"])[1] == 1


def test_rule_39(env):
    """購入には Idempotency-Key ヘッダーが必須で、[A-Za-z0-9_-]{8,64} に合わないか無いとき 400 で拒否される"""
    n = _count(env)
    assert buy(env, headers=PLAYER4).status_code == 400
    for k in ("short77", "a" * 65, "has space 1234", "key!00000001", "key.0000.0001", ""):
        assert buy(env, headers={**PLAYER4, "Idempotency-Key": k}).status_code == 400, k
    assert _count(env) == n and env.gateway.calls == []
    assert buy(env, key="a" * 8).status_code == 201
    assert buy(env, key="B_-9" * 16, item=5).status_code == 201


def test_rule_40(env):
    """購入の storeItemId は 1 以上の整数、paymentMethod は ^[a-z_]{3,32}$ に合う文字列でなければ拒否される"""
    n = _count(env)
    for body in ({"storeItemId": 0, "paymentMethod": "credit_card"}, {"storeItemId": -1, "paymentMethod": "credit_card"},
                 {"storeItemId": "abc", "paymentMethod": "credit_card"}, {"storeItemId": 1.5, "paymentMethod": "credit_card"},
                 {"paymentMethod": "credit_card"}, {"storeItemId": 4},
                 {"storeItemId": 4, "paymentMethod": "ab"}, {"storeItemId": 4, "paymentMethod": "a" * 33},
                 {"storeItemId": 4, "paymentMethod": "Credit_Card"}, {"storeItemId": 4, "paymentMethod": "card1"},
                 {"storeItemId": 4, "paymentMethod": "credit card"}, {"storeItemId": 4, "paymentMethod": "credit-card"},
                 {"storeItemId": 4, "paymentMethod": "wallet\n"}, {"storeItemId": 4, "paymentMethod": 123}):
        r = buy(env, body=body)
        assert r.status_code == 422, body
    assert _count(env) == n and env.gateway.calls == []
    assert buy(env, body={"storeItemId": 4, "paymentMethod": "abc"}).status_code == 201
    assert buy(env, key="key-00000002", body={"storeItemId": 5, "paymentMethod": "a" * 32}).status_code == 201


def test_rule_41(env):
    """購入するプレイヤーが存在しないか status が active でない(suspended / banned / closed)とき、403 PLAYER_NOT_ACTIVE で拒否される"""
    n = _count(env)
    r = buy(env, who=999999)
    assert r.status_code == 403 and r.json() == {"code": "PLAYER_NOT_ACTIVE"}
    r = buy(env, who=3)       # サンプルの suspended
    assert r.status_code == 403 and r.json() == {"code": "PLAYER_NOT_ACTIVE"}
    for i, s in enumerate(("suspended", "banned", "closed")):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", s)
        r = buy(env, key=f"key-0000001{i}")
        assert r.status_code == 403 and r.json() == {"code": "PLAYER_NOT_ACTIVE"}, s
    assert _count(env) == n and env.gateway.calls == []
    execute(env, "UPDATE player.players SET status = 'active' WHERE id = 4")
    assert buy(env).status_code == 201


def test_rule_42(env):
    """同じプレイヤーが同じ Idempotency-Key で再度購入を送ったとき、新しい取引も課金も作らず、既存の取引の現在の状態をそのまま返す"""
    r1 = buy(env)
    assert r1.status_code == 201
    n, calls = _count(env), list(env.gateway.calls)
    for _ in range(3):
        r2 = buy(env)
        assert r2.status_code == 201 and r2.json() == r1.json()
    assert _count(env) == n and env.gateway.calls == calls and len(calls) == 1
    # failed の取引
    f1 = buy(env, item=5, key="key-00000002", method="declined_card")
    assert f1.status_code == 402
    f2 = buy(env, item=5, key="key-00000002", method="declined_card")
    assert f2.status_code == 402 and f2.json() == f1.json()
    # pending の取引 — 再送しても課金しない
    tx = _pending(env, item=6, key="key-00000003")
    calls, n = list(env.gateway.calls), _count(env)
    p2 = buy(env, item=6, key="key-00000003")
    assert p2.status_code == 202 and p2.json()["transactionId"] == tx and p2.json()["status"] == "pending"
    assert env.gateway.calls == calls and _count(env) == n
    # 「現在の」状態: 返金された後の再送は refunded を返す
    t1 = r1.json()["transactionId"]
    assert env.player.post(f"/api/player/transactions/{t1}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF).status_code == 200
    r3 = buy(env)
    assert r3.status_code == 200 and r3.json()["status"] == "refunded" and r3.json()["transactionId"] == t1
    assert _count(env) == n


def test_rule_43(env):
    """同じプレイヤーの同じ Idempotency-Key が別の商品(store_item_id)に使われたとき、422 IDEMPOTENCY_KEY_REUSED で拒否される"""
    assert buy(env, item=4).status_code == 201
    n, calls = _count(env), len(env.gateway.calls)
    for item in (5, 6, 1):
        r = buy(env, item=item)
        assert r.status_code == 422 and r.json() == {"code": "IDEMPOTENCY_KEY_REUSED"}
    assert _count(env) == n and len(env.gateway.calls) == calls


def test_rule_44(env):
    """Idempotency-Key の再送の判定は商品だけを比べるため、同じキー・同じ商品で支払い方法だけが違う再送は元の取引をそのまま返す"""
    r1 = buy(env, method="credit_card")
    n, calls = _count(env), len(env.gateway.calls)
    r2 = buy(env, method="wallet")
    assert r2.status_code == r1.status_code == 201 and r2.json() == r1.json()
    r3 = buy(env, method="declined_card")
    assert r3.status_code == 201 and r3.json() == r1.json()
    assert _count(env) == n and len(env.gateway.calls) == calls
    assert tx_row(env, r1.json()["transactionId"])[5] == "credit_card"


def test_rule_45(env):
    """Idempotency-Key はプレイヤーごとに一意であり、別のプレイヤーが同じキーを使っても衝突しない"""
    a = buy(env, who=4, item=4, key="shared-key-01")
    b = buy(env, who=1, item=4, key="shared-key-01")
    c = buy(env, who=2, item=5, key="shared-key-01")       # 別の商品でも IDEMPOTENCY_KEY_REUSED にならない
    assert a.status_code == b.status_code == c.status_code == 201
    ids = {a.json()["transactionId"], b.json()["transactionId"], c.json()["transactionId"]}
    assert len(ids) == 3
    assert sorted(r[0] for r in rows(env, "SELECT player_id FROM player.transactions WHERE idempotency_key = 'shared-key-01'")) == [1, 2, 4]
    # 同じプレイヤーの同じキーは DB でも 1 つだけ
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
                     " VALUES (4, 6, 1, 'JPY', 'wallet', 'failed', 'shared-key-01')")


def test_rule_46(env):
    """購入する商品が存在しないとき 404 ITEM_NOT_FOUND になる"""
    n = _count(env)
    r = buy(env, item=999999)
    assert r.status_code == 404 and r.json() == {"code": "ITEM_NOT_FOUND"}
    assert _count(env) == n and env.gateway.calls == []


def test_rule_47(env):
    """購入できる商品は item_type が game または dlc のものだけで、subscription と currency は 422 ITEM_NOT_SELLABLE_HERE になる"""
    types = dict(rows(env, "SELECT id, item_type FROM player.store_items"))
    assert set(types.values()) == {"game", "dlc", "subscription", "currency"}
    for i, (item, t) in enumerate(sorted(types.items())):
        r = buy(env, item=item, key=f"key-000000{i:02d}")
        if t in ("game", "dlc"):
            assert r.status_code == 201, (item, t)
        else:
            assert r.status_code == 422 and r.json() == {"code": "ITEM_NOT_SELLABLE_HERE"}, (item, t)
    assert {r[0] for r in rows(env, "SELECT DISTINCT si.item_type FROM player.transactions t JOIN player.store_items si ON si.id = t.store_item_id"
                                    " WHERE t.id > 100")} == {"game", "dlc"}


def test_rule_48(env):
    """プレイヤーがその商品の取り消されていない所有権(revoked_at IS NULL)をすでに持っているとき、購入は 409 ALREADY_OWNED になる(取り消し済みなら再購入できる)"""
    n = _count(env)
    r = buy(env, who=1, item=1)          # 購入で所有
    assert r.status_code == 409 and r.json() == {"code": "ALREADY_OWNED"}
    r = buy(env, who=1, item=6)          # 無料配布で所有
    assert r.status_code == 409 and r.json() == {"code": "ALREADY_OWNED"}
    assert _count(env) == n and env.gateway.calls == []
    r = buy(env, who=2, item=4)          # 返金で取り消し済み → 再購入できる
    assert r.status_code == 201 and r.json()["entitlementId"] is not None
    r = buy(env, who=2, item=4, key="key-00000002")
    assert r.status_code == 409 and r.json() == {"code": "ALREADY_OWNED"}


def test_rule_49(env):
    """同じプレイヤー・同じ商品に pending の取引がすでにあるとき、別のキーでの購入は 409 PURCHASE_IN_PROGRESS になる"""
    tx = _pending(env, item=4, key="key-00000001")
    n, calls = _count(env), len(env.gateway.calls)
    r = buy(env, item=4, key="key-00000002")
    assert r.status_code == 409 and r.json() == {"code": "PURCHASE_IN_PROGRESS"}
    assert _count(env) == n and len(env.gateway.calls) == calls
    assert buy(env, item=5, key="key-00000003").status_code == 201          # 別の商品は妨げない
    assert buy(env, who=1, item=4, key="key-00000004").status_code == 201   # 別のプレイヤーも妨げない
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status) VALUES (4, 4, 1, 'JPY', 'wallet', 'pending')")
    assert tx_row(env, tx)[0] == "pending"


def test_rule_50(env):
    """同じ Idempotency-Key の購入が同時に届いて挿入が競合したとき、負けた側は既存の取引ではなく 409 PURCHASE_IN_PROGRESS を受け取る"""
    res = {}
    with psycopg.connect(URL) as c:
        # 先に届いた同じキーのリクエストが、取引を挿入してまだコミットしていない状態
        first = c.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
                          " VALUES (4, 4, 7480, 'JPY', 'credit_card', 'pending', 'race-key-0001') RETURNING id").fetchone()[0]
        t = threading.Thread(target=lambda: res.setdefault("r", buy(env, item=4, key="race-key-0001")))
        t.start()
        t.join(1.0)
        assert t.is_alive()            # 一意インデックスで先行のコミットを待っている
        c.commit()
        t.join(10)
    r = res["r"]
    assert r.status_code == 409 and r.json() == {"code": "PURCHASE_IN_PROGRESS"}
    assert rows(env, "SELECT id FROM player.transactions WHERE player_id = 4 AND idempotency_key = 'race-key-0001'") == [(first,)]
    assert env.gateway.calls == []


def test_rule_51(env):
    """取引の金額と通貨は購入時点の商品マスタ(store_items.price / currency)から取り、クライアントからは受け取らない"""
    r = buy(env, body={"storeItemId": 4, "paymentMethod": "credit_card", "amount": "1", "price": 1, "currency": "USD"})
    assert r.status_code == 201 and r.json()["amount"] == "7480.00" and r.json()["currency"] == "JPY"
    row = tx_row(env, r.json()["transactionId"])
    assert (str(row[3]), row[4]) == ("7480.00", "JPY")
    assert env.gateway.calls[-1][2:4] == ("7480.00", "JPY")
    execute(env, "UPDATE player.store_items SET price = 990.50, currency = 'USD' WHERE id = 5")
    r = buy(env, item=5, key="key-00000002", body={"storeItemId": 5, "paymentMethod": "credit_card", "amount": "1200", "currency": "JPY"})
    assert r.status_code == 201 and r.json()["amount"] == "990.50" and r.json()["currency"] == "USD"
    row = tx_row(env, r.json()["transactionId"])
    assert (str(row[3]), row[4]) == ("990.50", "USD")
    assert env.gateway.calls[-1][2:4] == ("990.50", "USD")
    # 購入後にマスタを変えても、取引の金額は購入時点のまま
    execute(env, "UPDATE player.store_items SET price = 1 WHERE id = 5")
    assert str(tx_row(env, r.json()["transactionId"])[3]) == "990.50"


def test_rule_52(env):
    """新しい取引は status=pending で作成・確定されてから、決済ゲートウェイへの課金が行われる"""
    seen = []
    orig = env.gateway.charge

    def spy(reference, amount, currency, method):     # 観察するだけ — 代役の振る舞いはそのまま
        with psycopg.connect(URL) as c:               # 別の接続から見える = コミット済み
            seen.append((reference, c.execute("SELECT id, status FROM player.transactions WHERE 'tx-' || id = %s", (reference,)).fetchall(),
                         c.execute("SELECT count(*) FROM player.entitlements WHERE 'tx-' || transaction_id = %s", (reference,)).fetchone()[0]))
        return orig(reference, amount, currency, method)
    env.gateway.charge = spy
    r = buy(env)
    assert r.status_code == 201
    tx = r.json()["transactionId"]
    assert seen == [(f"tx-{tx}", [(tx, "pending")], 0)]
    r = buy(env, item=5, key="key-00000002", method="declined_card")
    assert r.status_code == 402
    assert seen[-1] == (f"tx-{r.json()['transactionId']}", [(r.json()["transactionId"], "pending")], 0)
    # ゲートウェイに届かなくても、pending の取引はコミットされて残っている
    env.gateway.charge = orig
    tx3 = _pending(env, item=6, key="key-00000003")
    assert tx_row(env, tx3)[0] == "pending"


def test_rule_53(env):
    """決済ゲートウェイへの課金・状態照会・返金は常に取引 id から作った参照 tx-<id> で行う(同じ取引は同じ参照になる)"""
    assert purchase.reference(123) == "tx-123"
    r = buy(env)
    tx = r.json()["transactionId"]
    assert [c[:2] for c in env.gateway.calls] == [("charge", f"tx-{tx}")]
    assert set(env.gateway.charges) == {f"tx-{tx}"}
    # 返金: 同じ参照が refunded になる
    assert env.player.post(f"/api/player/transactions/{tx}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF).status_code == 200
    assert env.gateway.charges == {f"tx-{tx}": "refunded"}
    # 状態照会: tx-<id> の記録だけが結果を決める
    tx2 = _pending(env, item=5, key="key-00000002")
    env.gateway.charges[f"tx-{tx2}"] = "declined"
    env.gateway.charges[f"{tx2}"] = "approved"
    env.gateway.charges["key-00000002"] = "approved"
    assert _confirm(env, tx2).status_code == 402
    # 確認からの再課金も同じ参照
    tx3 = _pending(env, item=6, key="key-00000003")
    assert _confirm(env, tx3).status_code == 201
    assert env.gateway.calls[-1][:2] == ("charge", f"tx-{tx3}")
    assert all(c[1].startswith("tx-") for c in env.gateway.calls)


def test_rule_54(env, caplog):
    """ゲートウェイが approved を返したとき、取引は pending から completed になり、同じトランザクションで acquisition_type=purchase の所有権が取引に紐づけて作られる"""
    r = buy(env)
    assert r.status_code == 201 and r.json()["status"] == "completed"
    tx = r.json()["transactionId"]
    assert env.gateway.charges[f"tx-{tx}"] == "approved"
    assert tx_row(env, tx)[0] == "completed"
    e = ents(env, tx)
    assert len(e) == 1 and e[0][1:] == (4, 4, "purchase", None) and e[0][0] == r.json()["entitlementId"]
    # 同じトランザクション: 所有権の挿入が失敗すると、completed への更新も一緒に取り消される
    env.gateway.lose_response = True
    p = buy(env, item=5, key="key-00000002")
    env.gateway.lose_response = False
    tx2 = p.json()["transactionId"]
    assert p.status_code == 202 and env.gateway.charges[f"tx-{tx2}"] == "approved"
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 5, 'giveaway', now())")
    _confirm(env, tx2)
    assert tx_row(env, tx2)[0] == "pending" and ents(env, tx2) == []


def test_rule_55(env):
    """課金でゲートウェイが approved 以外の結果を返したとき、取引は pending から failed になり、所有権は作られない"""
    r = buy(env, method="declined_card")
    assert r.status_code == 402 and r.json()["status"] == "failed" and r.json()["entitlementId"] is None
    tx = r.json()["transactionId"]
    assert env.gateway.charges[f"tx-{tx}"] == "declined"
    assert tx_row(env, tx)[0] == "failed" and ents(env, tx) == []
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 4")[0][0] == 0
    # declined 以外の「approved でない」結果
    nxt = tx + 1
    env.gateway.charges[f"tx-{nxt}"] = "error"
    r = buy(env, item=5, key="key-00000002")
    assert r.json()["transactionId"] == nxt
    assert r.status_code == 402 and tx_row(env, nxt)[0] == "failed" and ents(env, nxt) == []


def test_rule_56(env):
    """課金時にゲートウェイが応答しない(例外)とき、取引は pending のまま残し、エラーにせず pending として応答する"""
    env.gateway.down = True
    r = buy(env)
    assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["entitlementId"] is None
    tx = r.json()["transactionId"]
    assert tx_row(env, tx)[0] == "pending" and ents(env, tx) == []
    env.gateway.down = False
    env.gateway.lose_response = True       # 請求は成立したが応答が失われた
    r = buy(env, item=5, key="key-00000002")
    assert r.status_code == 202 and r.json()["status"] == "pending"
    tx2 = r.json()["transactionId"]
    assert tx_row(env, tx2)[0] == "pending" and ents(env, tx2) == []


def test_rule_57(env):
    """購入・確認の応答の HTTP ステータスは取引の状態で決まり、completed は 201、failed は 402、pending は 202、refunded は 200 になる"""
    c = buy(env, item=4, key="key-00000001")
    f = buy(env, item=5, key="key-00000002", method="declined_card")
    env.gateway.down = True
    p = buy(env, item=6, key="key-00000003")
    assert (c.status_code, c.json()["status"]) == (201, "completed")
    assert (f.status_code, f.json()["status"]) == (402, "failed")
    assert (p.status_code, p.json()["status"]) == (202, "pending")
    env.gateway.down = False
    env.gateway.charges[f"tx-{p.json()['transactionId']}"] = "processing"     # 確認しても pending のまま
    for r0, code, status in ((c, 201, "completed"), (f, 402, "failed"), (p, 202, "pending")):
        r = _confirm(env, r0.json()["transactionId"])
        assert (r.status_code, r.json()["status"]) == (code, status)
    # 確認で確定した場合
    r1 = buy(env, item=1, key="key-00000004")
    assert r1.status_code == 201
    tc = c.json()["transactionId"]
    assert env.player.post(f"/api/player/transactions/{tc}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF).status_code == 200
    r = _confirm(env, tc)
    assert (r.status_code, r.json()["status"]) == (200, "refunded")
    r = buy(env, item=4, key="key-00000001")
    assert (r.status_code, r.json()["status"]) == (200, "refunded")
    assert buy(env, item=5, key="key-00000002", method="declined_card").status_code == 402
    assert buy(env, item=6, key="key-00000003").status_code == 202


def test_rule_58(env):
    """取引の確定は status が pending のときだけ行われ、すでに completed / failed / refunded の取引は状態も所有権も変わらない"""
    snap = lambda: (rows(env, "SELECT id, status FROM player.transactions ORDER BY id"),  # noqa: E731
                    rows(env, "SELECT id, player_id, store_item_id, transaction_id, revoked_at FROM player.entitlements ORDER BY id"))
    before = snap()
    assert dict(before[0]) == {1: "completed", 2: "refunded", 3: "failed"}
    for tx in (1, 2, 3):
        for approved in (True, False):
            t = purchase.settle(env.pool, tx, approved)
            assert t.status == dict(before[0])[tx]
            assert snap() == before
    # API 経由でも: completed の取引を確認しても、ゲートウェイが declined と言っていても変わらない
    r = buy(env)
    tx = r.json()["transactionId"]
    env.gateway.charges[f"tx-{tx}"] = "declined"
    s = snap()
    assert _confirm(env, tx).status_code == 201 and snap() == s
    # pending のときは確定する
    tx2 = _pending(env, item=5, key="key-00000002")
    assert purchase.settle(env.pool, tx2, True).status == "completed" and len(ents(env, tx2)) == 1
    assert purchase.settle(env.pool, tx2, False).status == "completed" and len(ents(env, tx2)) == 1
    assert purchase.settle(env.pool, tx2, True).status == "completed" and len(ents(env, tx2)) == 1


def test_rule_59(env, caplog):
    """決済が承認されたのにプレイヤーがすでにその商品の有効な所有権を持っていたとき、確定を取り消して取引を pending のまま残し、手動返金が必要である旨をエラーログに出す(自動返金はしない)"""
    caplog.set_level(logging.INFO)
    env.gateway.lose_response = True
    p = buy(env)
    env.gateway.lose_response = False
    tx = p.json()["transactionId"]
    assert p.status_code == 202 and env.gateway.charges[f"tx-{tx}"] == "approved"
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 4, 'giveaway', now())")
    caplog.clear()
    r = _confirm(env, tx)
    assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["entitlementId"] is None
    assert tx_row(env, tx)[0] == "pending" and ents(env, tx) == []
    assert rows(env, "SELECT acquisition_type FROM player.entitlements WHERE player_id = 4 AND store_item_id = 4") == [("giveaway",)]
    errors = [x for x in caplog.records if x.levelno >= logging.ERROR]
    assert len(errors) == 1 and "返金" in errors[0].getMessage() and "手動" in errors[0].getMessage() and str(tx) in errors[0].getMessage()
    assert env.gateway.charges[f"tx-{tx}"] == "approved"      # 自動では返金していない


def test_rule_60(env):
    """同じプレイヤー・同じ商品について、取り消されていない所有権は同時に 1 つしか存在できない"""
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (1, 1, 'giveaway', now())")
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (1, 6, 'subscription', now())")
    # 取り消し済みはいくつあってもよく、有効なものは 1 つ
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at, revoked_at) VALUES (2, 4, 'giveaway', now(), now())")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (2, 4, 'giveaway', now())")
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (2, 4, 'giveaway', now())")
    with pytest.raises(psycopg.errors.UniqueViolation):
        execute(env, "UPDATE player.entitlements SET revoked_at = NULL WHERE id = 2")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (2, 1, 'giveaway', now())")


def test_rule_61(env):
    """acquisition_type が purchase の所有権には必ず transaction_id が入っている"""
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 4, 'purchase', now())")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.entitlements SET transaction_id = NULL WHERE id = 1")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.entitlements SET acquisition_type = 'purchase' WHERE id = 3")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at) VALUES (4, 3, 3, 'purchase', now())")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 4, 'giveaway', now())")
    r = buy(env, item=5)
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE acquisition_type = 'purchase' AND transaction_id IS NULL")[0][0] == 0
    assert ents(env, r.json()["transactionId"])[0][3] == "purchase"


def test_rule_62(env):
    """購入状態の照会と確認は取引の本人だけができ、他人の取引は存在しない取引と同じく 404 になる"""
    tx = _pending(env)
    own = env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4)
    assert own.status_code == 200 and own.json()["transactionId"] == tx
    missing_get = env.player.get("/api/player/purchases/999999", headers=player(1))
    missing_confirm = env.player.post("/api/player/purchases/999999/confirm", headers=player(1))
    assert missing_get.status_code == 404 and missing_confirm.status_code == 404
    for who in (1, 2, 3, 999):
        g = env.player.get(f"/api/player/purchases/{tx}", headers=player(who))
        c = _confirm(env, tx, who=who)
        assert g.status_code == 404 and g.json() == missing_get.json()
        assert c.status_code == 404 and c.json() == missing_confirm.json()
    assert tx_row(env, tx)[0] == "pending" and env.gateway.calls == []
    assert env.player.get("/api/player/purchases/1", headers=PLAYER4).status_code == 404      # サンプルの player 1 の取引
    assert env.player.get("/api/player/purchases/1", headers=player(1)).status_code == 200
    assert _confirm(env, tx).status_code == 201


def test_rule_63(env):
    """取引の応答は transactionId・storeItemId・amount・currency・status・entitlementId だけで、player_id・支払い方法・Idempotency-Key は返さない"""
    keys = {"transactionId", "storeItemId", "amount", "currency", "status", "entitlementId"}
    r = buy(env, key="secret-key-0001", method="wallet")
    tx = r.json()["transactionId"]
    bodies = [r, buy(env, key="secret-key-0001", method="wallet"), env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4), _confirm(env, tx),
              buy(env, item=5, key="secret-key-0002", method="declined_card"),
              env.player.post(f"/api/player/transactions/{tx}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF)]
    for b in bodies:
        assert set(b.json()) == keys, b.json()
        assert "secret-key" not in b.text and "wallet" not in b.text and "declined_card" not in b.text
    assert r.json() == {"transactionId": tx, "storeItemId": 4, "amount": "7480.00", "currency": "JPY", "status": "completed",
                        "entitlementId": ents(env, tx)[0][0]}


def test_rule_64(env):
    """購入系の業務エラーは {code} だけを本文にして返す(ゲートウェイ不通は code=GATEWAY_UNAVAILABLE の 503)"""
    got = {}

    def keep(r):
        assert set(r.json()) == {"code"}, r.json()
        got[r.json()["code"]] = r.status_code
    keep(buy(env, who=3))
    keep(buy(env, item=999999))
    keep(buy(env, item=7))
    keep(buy(env, who=1, item=1))
    tx = _pending(env)
    keep(buy(env, key="key-00000002"))
    keep(buy(env, item=5))
    env.gateway.down = True
    keep(_confirm(env, tx))
    env.gateway.down = False
    keep(env.player.post("/api/player/transactions/999999/refund", json={"reason": "テストのための返金である。"}, headers=STAFF))
    keep(env.player.post(f"/api/player/transactions/{tx}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF))
    assert _confirm(env, tx).status_code == 201
    env.gateway.down = True
    r = env.player.post(f"/api/player/transactions/{tx}/refund", json={"reason": "テストのための返金である。"}, headers=STAFF)
    assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
    assert got == {"PLAYER_NOT_ACTIVE": 403, "ITEM_NOT_FOUND": 404, "ITEM_NOT_SELLABLE_HERE": 422, "ALREADY_OWNED": 409,
                   "PURCHASE_IN_PROGRESS": 409, "IDEMPOTENCY_KEY_REUSED": 422, "GATEWAY_UNAVAILABLE": 503,
                   "TRANSACTION_NOT_FOUND": 404, "NOT_REFUNDABLE": 409}


def test_rule_65(env, audit):
    """購入で新しい取引を作ったときだけ、取引 id・プレイヤー・商品・結果の状態を監査ログに残す(同じキーの再送では残さない)"""
    r = buy(env)
    tx = r.json()["transactionId"]
    assert msgs(audit) == [f"purchase tx={tx} player=4 item=4 status=completed"]
    buy(env)
    buy(env, method="wallet")
    assert len(msgs(audit)) == 1
    f = buy(env, item=5, key="key-00000002", method="declined_card")
    assert msgs(audit)[-1] == f"purchase tx={f.json()['transactionId']} player=4 item=5 status=failed"
    env.gateway.down = True
    p = buy(env, who=1, item=4, key="key-00000003")
    assert msgs(audit)[-1] == f"purchase tx={p.json()['transactionId']} player=1 item=4 status=pending"
    assert len(msgs(audit)) == 3
    # 取引を作らなかった購入では残さない
    buy(env, item=999999, key="key-00000004")
    buy(env, who=1, item=1, key="key-00000005")
    buy(env, who=1, item=4, key="key-00000006")
    buy(env, who=1, item=4, key="key-00000003")
    assert len(msgs(audit)) == 3


def test_rule_66(env):
    """購入の確認(confirm)は取引が pending でないとき、ゲートウェイに問い合わせず現在の状態をそのまま返す"""
    c = buy(env, item=4, key="key-00000001")
    f = buy(env, item=5, key="key-00000002", method="declined_card")
    c2 = buy(env, item=6, key="key-00000003")
    assert env.player.post(f"/api/player/transactions/{c2.json()['transactionId']}/refund", json={"reason": "テストのための返金である。"},
                           headers=STAFF).status_code == 200
    calls = list(env.gateway.calls)
    # 問い合わせていれば 503 になる(不通)/ 結果が変わる(食い違う記録)
    env.gateway.charges = {k: "declined" if v == "approved" else "approved" for k, v in env.gateway.charges.items()}
    for down in (False, True):
        env.gateway.down = down
        for r0, code, status in ((c, 201, "completed"), (f, 402, "failed"), (c2, 200, "refunded")):
            r = _confirm(env, r0.json()["transactionId"])
            assert (r.status_code, r.json()["status"]) == (code, status)
            if status != "refunded":
                assert r.json() == r0.json()
    assert env.gateway.calls == calls


def test_rule_67(env):
    """購入の確認でゲートウェイの状態照会が失敗したとき、取引は変えずに 503 GATEWAY_UNAVAILABLE を返す"""
    env.gateway.lose_response = True
    tx = buy(env).json()["transactionId"]
    env.gateway.lose_response = False
    env.gateway.down = True
    for _ in range(2):
        r = _confirm(env, tx)
        assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
        assert tx_row(env, tx)[0] == "pending" and ents(env, tx) == []
    env.gateway.down = False
    assert _confirm(env, tx).status_code == 201


def test_rule_68(env):
    """購入の確認でゲートウェイにその取引の記録がない(状態が None)とき、あらためて課金を行う"""
    tx = _pending(env, method="wallet")
    assert env.gateway.calls == [] and env.gateway.status(f"tx-{tx}") is None
    r = _confirm(env, tx)
    assert env.gateway.calls == [("charge", f"tx-{tx}", "7480.00", "JPY", "wallet")]
    assert r.status_code == 201 and tx_row(env, tx)[0] == "completed" and len(ents(env, tx)) == 1
    tx2 = _pending(env, item=5, key="key-00000002", method="declined_card")
    r = _confirm(env, tx2)
    assert env.gateway.calls[-1] == ("charge", f"tx-{tx2}", "1200.00", "JPY", "declined_card") and len(env.gateway.calls) == 2
    assert r.status_code == 402 and tx_row(env, tx2)[0] == "failed"
    # 記録があるときは課金し直さない
    env.gateway.lose_response = True
    tx3 = buy(env, item=6, key="key-00000003").json()["transactionId"]
    env.gateway.lose_response = False
    n = len(env.gateway.calls)
    assert _confirm(env, tx3).status_code == 201 and len(env.gateway.calls) == n


def test_rule_69(env):
    """購入の確認でゲートウェイの状態が approved なら completed(所有権を付与)、declined なら failed に確定する"""
    env.gateway.lose_response = True
    a = buy(env, item=4, key="key-00000001").json()["transactionId"]
    d = buy(env, item=5, key="key-00000002", method="declined_card").json()["transactionId"]
    env.gateway.lose_response = False
    assert env.gateway.charges == {f"tx-{a}": "approved", f"tx-{d}": "declined"}
    assert tx_row(env, a)[0] == tx_row(env, d)[0] == "pending"
    n = len(env.gateway.calls)
    r = _confirm(env, a)
    assert r.status_code == 201 and r.json()["status"] == "completed" and tx_row(env, a)[0] == "completed"
    e = ents(env, a)
    assert len(e) == 1 and e[0][1:] == (4, 4, "purchase", None) and r.json()["entitlementId"] == e[0][0]
    r = _confirm(env, d)
    assert r.status_code == 402 and r.json()["status"] == "failed" and tx_row(env, d)[0] == "failed" and ents(env, d) == []
    assert len(env.gateway.calls) == n


def test_rule_70(env):
    """購入の確認でゲートウェイの状態が approved / declined 以外(記録はある)とき、取引は pending のまま変えない"""
    tx = _pending(env)
    for state in ("processing", "refunded", "unknown", "APPROVED", ""):
        env.gateway.charges[f"tx-{tx}"] = state
        r = _confirm(env, tx)
        assert r.status_code == 202 and r.json()["status"] == "pending", state
        assert tx_row(env, tx)[0] == "pending" and ents(env, tx) == []
        assert env.gateway.charges[f"tx-{tx}"] == state
    assert env.gateway.calls == []


def test_rule_71(env, audit):
    """購入の確認を行うたびに、取引 id と結果の状態を監査ログに残す"""
    tx = _pending(env)
    audit.clear()
    env.gateway.charges[f"tx-{tx}"] = "processing"
    _confirm(env, tx)
    assert msgs(audit) == [f"confirm tx={tx} status=pending"]
    del env.gateway.charges[f"tx-{tx}"]
    _confirm(env, tx)
    assert msgs(audit)[-1] == f"confirm tx={tx} status=completed"
    _confirm(env, tx)
    assert msgs(audit)[-1] == f"confirm tx={tx} status=completed" and len(msgs(audit)) == 3
    f = buy(env, item=5, key="key-00000002", method="declined_card").json()["transactionId"]
    audit.clear()
    _confirm(env, f)
    assert msgs(audit) == [f"confirm tx={f} status=failed"]


def _old_pending(env, tx_id, player_id, item, age_s, method="credit_card"):
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (%s, %s, %s, 100, 'JPY', %s, 'pending', now() - make_interval(secs => %s))", tx_id, player_id, item, method, age_s)


def test_rule_72(env):
    """照合(reconcile)は、pending のまま作成から指定秒数(既定 120 秒)を超えた取引を id の順に最大 100 件取り出し、購入の確認と同じ手順で確定を試みる"""
    _old_pending(env, 900, 4, 1, 60)
    _old_pending(env, 901, 4, 2, 100)
    _old_pending(env, 902, 4, 3, 180)                       # 既定の 120 秒を超えている: 記録なし → 課金 → completed
    _old_pending(env, 903, 4, 4, 180, "declined_card")      # 記録なし → 課金 → declined → failed
    _old_pending(env, 904, 4, 5, 180)
    _old_pending(env, 905, 4, 6, 180)
    _old_pending(env, 906, 2, 1, 180)
    env.gateway.charges["tx-904"] = "declined"              # 記録あり → failed
    env.gateway.charges["tx-905"] = "approved"              # 記録あり → completed(課金し直さない)
    env.gateway.charges["tx-906"] = "processing"            # 記録あり、未確定 → pending のまま
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 5, "completed": 2, "failed": 2, "pending": 1}
    assert [c[:2] for c in env.gateway.calls] == [("charge", "tx-902"), ("charge", "tx-903")]      # id の順
    got = dict(rows(env, "SELECT id, status FROM player.transactions WHERE id BETWEEN 900 AND 906"))
    assert got == {900: "pending", 901: "pending", 902: "completed", 903: "failed", 904: "failed", 905: "completed", 906: "pending"}
    assert len(ents(env, 902)) == 1 and len(ents(env, 905)) == 1 and ents(env, 903) == []
    # 指定秒数
    assert purchase.reconcile(env.pool, env.gateway, 90)["checked"] == 2        # 901 と 906
    assert dict(rows(env, "SELECT id, status FROM player.transactions WHERE id IN (900, 901)")) == {900: "pending", 901: "completed"}
    assert purchase.reconcile(env.pool, env.gateway, 30)["checked"] == 2        # 900 と 906
    # 最大 100 件 · id の順
    execute(env, "INSERT INTO player.players (id, username, region, status) SELECT 1000 + g, 'bulk_' || g, 'JP', 'active' FROM generate_series(0, 29) g")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 2119 - (g * 4 + i), 1000 + g, i + 1, 100, 'JPY', 'credit_card', 'pending', now() - interval '10 minutes'"
                 " FROM generate_series(0, 29) g, generate_series(0, 3) i")
    execute(env, "UPDATE player.transactions SET status = 'failed' WHERE id = 906")
    n = len(env.gateway.calls)
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 100, "completed": 100, "failed": 0, "pending": 0}
    assert [c[1] for c in env.gateway.calls[n:]] == [f"tx-{i}" for i in range(2000, 2100)]
    assert rows(env, "SELECT min(id), max(id), count(*) FROM player.transactions WHERE id >= 2000 AND status = 'pending'")[0] == (2100, 2119, 20)
    assert purchase.reconcile(env.pool, env.gateway)["checked"] == 20


def test_rule_73(env):
    """照合の途中でゲートウェイが応答しない取引は pending として数え、残りの取引の処理を続ける"""
    _old_pending(env, 900, 4, 1, 300)
    _old_pending(env, 901, 4, 2, 300)
    _old_pending(env, 902, 4, 3, 300)
    env.gateway.down = True
    out = purchase.reconcile(env.pool, env.gateway)          # 例外で止まらない
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert {r[0] for r in rows(env, "SELECT status FROM player.transactions WHERE id IN (900, 901, 902)")} == {"pending"}
    env.gateway.down = False
    env.gateway.lose_response = True                          # 課金の応答が失われる
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert [c[1] for c in env.gateway.calls] == ["tx-900", "tx-901", "tx-902"]        # 1 件目で止まらず、全部を処理した
    env.gateway.lose_response = False
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 3, "completed": 3, "failed": 0, "pending": 0}


def test_rule_74(env):
    """照合の結果として、確認した件数と completed / failed / pending それぞれの件数を返す"""
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 0, "completed": 0, "failed": 0, "pending": 0}
    _old_pending(env, 900, 4, 1, 300)
    _old_pending(env, 901, 4, 2, 300, "declined_card")
    _old_pending(env, 902, 4, 3, 300, "declined_card")
    _old_pending(env, 903, 4, 4, 300)
    _old_pending(env, 904, 4, 5, 300)
    _old_pending(env, 905, 4, 6, 300)
    env.gateway.charges["tx-904"] = "processing"
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 6, "completed": 3, "failed": 2, "pending": 1}
    assert dict(rows(env, "SELECT status, count(*) FROM player.transactions WHERE id >= 900 GROUP BY status")) == {"completed": 3, "failed": 2, "pending": 1}
