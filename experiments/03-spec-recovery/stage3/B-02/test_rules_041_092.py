"""規則 41〜92: 購入 · 返金 · 決済サンドボックス。"""
import logging
import threading
import time
import uuid
from decimal import Decimal

import psycopg
import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN, PLAYER4, STAFF, URL, execute, rows
from domain_rag import payment_sandbox, purchase
from domain_rag.player_app import create_app as player_app
from domain_rag.upstream import PaymentGateway
from helpers import audit, audit_msgs, buy, new_player, player_headers, tx_count, tx_row  # noqa: F401

REASON = "誤って購入したため返金する。"


def ents(env, pid, item):
    return rows(env, "SELECT id, transaction_id, acquisition_type, revoked_at FROM player.entitlements"
                     " WHERE player_id = %s AND store_item_id = %s ORDER BY id", pid, item)


def refund(env, tx_id, headers=STAFF, reason=REASON):
    return env.player.post(f"/api/player/transactions/{tx_id}/refund", json={"reason": reason}, headers=headers)


def confirm(env, tx_id, headers=PLAYER4):
    return env.player.post(f"/api/player/purchases/{tx_id}/confirm", headers=headers)


def pending(env, item=2, key="pending-key-01", headers=PLAYER4, method="credit_card", lost=True):
    """pending の取引を作る。lost=True: 課金は成立したが応答が失われた。False: ゲートウェイに届いていない。"""
    setattr(env.gateway, "lose_response" if lost else "down", True)
    r = buy(env, item, key, headers=headers, method=method)
    env.gateway.lose_response = env.gateway.down = False
    assert r.status_code == 202 and r.json()["status"] == "pending"
    return r.json()["transactionId"]


def test_rule_41(env):
    """購入・購入照会・購入確認で User-Role に PLAYER がない、または User-Id が数字だけでないとき、403 になる"""
    n = tx_count(env)
    bad = ({"User-Role": "CS", "User-Id": "4"}, {"User-Role": "ADMIN", "User-Id": "4"}, {"User-Id": "4"}, {},
           {"User-Role": "PLAYER", "User-Id": "abc"}, {"User-Role": "PLAYER", "User-Id": "4a"}, {"User-Role": "PLAYER"},
           {"User-Role": "PLAYER", "User-Id": "-4"})
    for h in bad:
        assert buy(env, 2, "valid-key-0001", headers=h).status_code == 403, h
        assert env.player.get("/api/player/purchases/3", headers=h).status_code == 403, h
        assert confirm(env, 3, headers=h).status_code == 403, h
    assert tx_count(env) == n and env.gateway.calls == []
    assert env.player.get("/api/player/purchases/3", headers=PLAYER4).status_code == 200


def test_rule_42(env):
    """購入するプレイヤーは User-Id ヘッダーの値で決まり、リクエスト本文で他人を指定することはできない"""
    r = buy(env, 2, "valid-key-0001", extra={"playerId": 2, "player_id": 2, "userId": 2, "User-Id": "2", "player": 2})
    assert r.status_code == 201
    tx = r.json()["transactionId"]
    assert tx_row(env, tx)[1] == 4
    assert len(ents(env, 4, 2)) == 1 and ents(env, 2, 2) == []
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 2 AND store_item_id = 2")[0][0] == 0


def test_rule_43(env):
    """購入で Idempotency-Key ヘッダーがない、または英数字・アンダースコア・ハイフンの 8〜64 文字でないとき、400 になる"""
    n = tx_count(env)
    assert buy(env, 2, None).status_code == 400
    for key in ("short", "a" * 7, "a" * 65, "bad key 0001", "bad!key!0001", "bad.key.0001", ""):
        assert buy(env, 2, key).status_code == 400, key
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env, 2, "aB3_-xyz").status_code == 201
    assert buy(env, 3, "k" * 64).status_code == 201


def test_rule_44(env):
    """購入の storeItemId が 1 未満、または paymentMethod が小文字とアンダースコアの 3〜32 文字でないとき、リクエストは受け付けられない"""
    n = tx_count(env)
    for item in (0, -1):
        assert buy(env, item, "valid-key-0001").status_code == 422, item
    for m in ("ab", "", "a" * 33, "Credit_Card", "card1", "credit card", "credit-card", "credit_card\n"):
        assert buy(env, 2, "valid-key-0002", method=m).status_code == 422, m
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env, 2, "valid-key-0003", method="abc").status_code == 201
    assert buy(env, 3, "valid-key-0004", method="a" * 32).status_code == 201


def test_rule_45(env):
    """プレイヤーが存在しない、または status が active でないとき、購入は 403 PLAYER_NOT_ACTIVE になる"""
    new_player(env, 501, "banned_user", "banned")
    new_player(env, 502, "closed_user", "closed")
    n = tx_count(env)
    for pid in (3, 501, 502, 999999):
        r = buy(env, 2, "valid-key-0001", headers=player_headers(pid))
        assert r.status_code == 403 and r.json() == {"code": "PLAYER_NOT_ACTIVE"}, pid
    assert tx_count(env) == n and env.gateway.calls == []


def test_rule_46(env):
    """同じプレイヤーが同じ Idempotency-Key・同じ storeItemId で再送したとき、新しい取引も課金も作らず、既存の取引を現在の状態で返す"""
    a = buy(env, 2, "valid-key-0001")
    assert a.status_code == 201
    n = tx_count(env)
    for _ in range(3):
        b = buy(env, 2, "valid-key-0001")
        assert b.status_code == 201 and b.json() == a.json()
    assert tx_count(env) == n and len(env.gateway.calls) == 1 and len(ents(env, 4, 2)) == 1
    # pending のものは pending のまま返る(課金をやり直さない)
    tx = pending(env, item=3, key="valid-key-0002", lost=False)
    calls = len(env.gateway.calls)
    b = buy(env, 3, "valid-key-0002")
    assert b.status_code == 202 and b.json()["transactionId"] == tx and b.json()["status"] == "pending"
    assert len(env.gateway.calls) == calls and tx_count(env) == n + 1
    # 状態が変わった後は、その状態で返る
    assert confirm(env, tx).json()["status"] == "completed"
    b = buy(env, 3, "valid-key-0002")
    assert b.status_code == 201 and b.json()["status"] == "completed" and b.json()["transactionId"] == tx


def test_rule_47(env):
    """同じプレイヤーが同じ Idempotency-Key を別の storeItemId に使ったとき、422 IDEMPOTENCY_KEY_REUSED になる"""
    assert buy(env, 2, "valid-key-0001").status_code == 201
    n = tx_count(env)
    r = buy(env, 4, "valid-key-0001")
    assert r.status_code == 422 and r.json() == {"code": "IDEMPOTENCY_KEY_REUSED"}
    assert tx_count(env) == n and len(env.gateway.calls) == 1 and ents(env, 4, 4) == []


def test_rule_48(env):
    """同じ Idempotency-Key・同じ storeItemId の再送で paymentMethod だけが違うとき、その違いは無視され既存の取引が返る"""
    a = buy(env, 2, "valid-key-0001", method="credit_card")
    n = tx_count(env)
    b = buy(env, 2, "valid-key-0001", method="declined_card")
    assert b.status_code == 201 and b.json() == a.json()
    assert tx_count(env) == n and len(env.gateway.calls) == 1
    assert tx_row(env, a.json()["transactionId"])[5] == "credit_card"


def test_rule_49(env):
    """Idempotency-Key の一意性はプレイヤーごとであり、別のプレイヤーが同じキーを使っても衝突しない"""
    a = buy(env, 2, "shared-key-0001", headers=PLAYER4)
    b = buy(env, 2, "shared-key-0001", headers=player_headers(2))
    c = buy(env, 3, "shared-key-0001", headers=player_headers(1))        # 別の商品でも IDEMPOTENCY_KEY_REUSED にならない
    assert (a.status_code, b.status_code, c.status_code) == (201, 201, 201)
    ids = {a.json()["transactionId"], b.json()["transactionId"], c.json()["transactionId"]}
    assert len(ids) == 3
    assert [tx_row(env, x.json()["transactionId"])[1] for x in (a, b, c)] == [4, 2, 1]


def test_rule_50(env):
    """active でないプレイヤーが過去の Idempotency-Key で再送したとき、既存の取引は返らず 403 PLAYER_NOT_ACTIVE になる"""
    a = buy(env, 2, "valid-key-0001")
    assert a.status_code == 201
    for status in ("suspended", "banned", "closed"):
        execute(env, "UPDATE player.players SET status = %s WHERE id = 4", status)
        r = buy(env, 2, "valid-key-0001")
        assert r.status_code == 403 and r.json() == {"code": "PLAYER_NOT_ACTIVE"}, status
        assert "transactionId" not in r.json()


def test_rule_51(env):
    """storeItemId の商品が存在しないとき、購入は 404 ITEM_NOT_FOUND になる"""
    n = tx_count(env)
    r = buy(env, 999999, "valid-key-0001")
    assert r.status_code == 404 and r.json() == {"code": "ITEM_NOT_FOUND"}
    assert tx_count(env) == n and env.gateway.calls == []


def test_rule_52(env):
    """商品の item_type が game でも dlc でもない(subscription・currency)とき、購入は 422 ITEM_NOT_SELLABLE_HERE になる"""
    n = tx_count(env)
    for i, item in enumerate((7, 8, 9)):
        r = buy(env, item, f"valid-key-000{i}")
        assert r.status_code == 422 and r.json() == {"code": "ITEM_NOT_SELLABLE_HERE"}, item
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env, 2, "valid-key-0010").status_code == 201        # game
    assert buy(env, 3, "valid-key-0011").status_code == 201        # dlc


def test_rule_53(env):
    """プレイヤーがその商品の取り消されていない所有権をすでに持っているとき、購入は 409 ALREADY_OWNED になる"""
    n = tx_count(env)
    for i, item in enumerate((1, 6)):                              # 購入で得たもの · 無料配布で得たもの
        r = buy(env, item, f"valid-key-000{i}", headers=player_headers(1))
        assert r.status_code == 409 and r.json() == {"code": "ALREADY_OWNED"}, item
    assert tx_count(env) == n and env.gateway.calls == []
    assert buy(env, 2, "valid-key-0010").status_code == 201
    r = buy(env, 2, "valid-key-0011")
    assert r.status_code == 409 and r.json() == {"code": "ALREADY_OWNED"}
    # 取り消された所有権は「持っている」に入らない(プレイヤー 2 の商品 4 は返金済み)
    assert buy(env, 4, "valid-key-0012", headers=player_headers(2)).status_code == 201


def test_rule_54(env):
    """同じプレイヤー・同じ商品の pending の取引がすでにあるとき、別のキーでの購入は 409 PURCHASE_IN_PROGRESS になる"""
    pending(env, item=2, key="valid-key-0001")
    n, calls = tx_count(env), len(env.gateway.calls)
    r = buy(env, 2, "valid-key-0002")
    assert r.status_code == 409 and r.json() == {"code": "PURCHASE_IN_PROGRESS"}
    assert tx_count(env) == n and len(env.gateway.calls) == calls
    assert buy(env, 3, "valid-key-0003").status_code == 201                        # 別の商品は妨げない
    assert buy(env, 2, "valid-key-0004", headers=player_headers(2)).status_code == 201   # 別のプレイヤーも妨げない


def test_rule_55(env):
    """同じ Idempotency-Key の購入が同時に届いて一意制約に当たったとき、後の方は 409 PURCHASE_IN_PROGRESS になる"""
    # 先に届いたリクエストの代わり: 同じプレイヤー · 同じキーの pending を別の接続で挿入し、まだコミットしない。
    first = psycopg.connect(URL)
    out = {}
    try:
        first.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
                      " VALUES (4, 2, 10980, 'JPY', 'credit_card', 'pending', 'same-key-0001')")
        t = threading.Thread(target=lambda: out.setdefault("r", buy(env, 2, "same-key-0001")))
        t.start()
        time.sleep(1.0)
        assert t.is_alive()                 # 後のリクエストは一意インデックスで待っている
        first.commit()
        t.join(20)
    finally:
        first.close()
    r = out["r"]
    assert r.status_code == 409 and r.json() == {"code": "PURCHASE_IN_PROGRESS"}
    assert rows(env, "SELECT count(*) FROM player.transactions WHERE player_id = 4 AND idempotency_key = 'same-key-0001'")[0][0] == 1
    assert env.gateway.calls == []


def test_rule_56(env):
    """取引の amount と currency は購入時点の商品の price と currency から決まり、利用者は指定できない"""
    r = buy(env, 2, "valid-key-0001", extra={"amount": "1", "currency": "USD", "price": 1})
    assert r.status_code == 201
    b = r.json()
    assert Decimal(b["amount"]) == Decimal("10980") and b["currency"] == "JPY"
    row = tx_row(env, b["transactionId"])
    assert Decimal(row[3]) == Decimal("10980") and row[4] == "JPY"
    charge = env.gateway.calls[0]
    assert Decimal(charge[2]) == Decimal("10980") and charge[3] == "JPY"
    # 価格を変えても、すでにある取引は購入時点の金額のまま。次の購入は新しい価格になる。
    execute(env, "UPDATE player.store_items SET price = 5000, currency = 'USD' WHERE id = 2")
    assert Decimal(tx_row(env, b["transactionId"])[3]) == Decimal("10980")
    r2 = buy(env, 2, "valid-key-0002", headers=player_headers(2))
    assert Decimal(r2.json()["amount"]) == Decimal("5000") and r2.json()["currency"] == "USD"


def test_rule_57(env):
    """新しい購入は status=pending の取引として確定(commit)されてから、決済ゲートウェイに課金を依頼する"""
    # 課金の依頼が失敗しても、pending の取引は別の接続から見える(= 依頼の前にコミットされている)。
    env.gateway.down = True
    r = buy(env, 2, "valid-key-0001")
    tx = r.json()["transactionId"]
    assert r.status_code == 202 and tx_row(env, tx)[0] == "pending"
    env.gateway.down = False
    # 課金の依頼には取引の id が要る — 依頼が届いた時点で取引は存在し、応答が失われても pending のまま残っている。
    env.gateway.lose_response = True
    r = buy(env, 3, "valid-key-0002")
    tx2 = r.json()["transactionId"]
    assert env.gateway.calls == [("charge", f"tx-{tx2}", r.json()["amount"], "JPY", "credit_card")]
    assert tx_row(env, tx2)[0] == "pending" and tx_row(env, tx2)[6] == "valid-key-0002"
    # begin だけを呼んだ直後(課金の前)に、別の接続から pending が見える
    env.gateway.lose_response = False
    t, created = purchase.begin(env.pool, 4, 4, "credit_card", "valid-key-0003")
    assert created and t.status == "pending"
    with psycopg.connect(URL) as other:
        assert other.execute("SELECT status FROM player.transactions WHERE id = %s", (t.id,)).fetchone() == ("pending",)
    assert len(env.gateway.calls) == 1


def test_rule_58(env):
    """決済ゲートウェイへの課金・照会・返金は取引ごとに固定の参照 tx-{取引id} で行う"""
    a = buy(env, 2, "valid-key-0001").json()["transactionId"]
    b = buy(env, 3, "valid-key-0002").json()["transactionId"]
    assert [c[:2] for c in env.gateway.calls] == [("charge", f"tx-{a}"), ("charge", f"tx-{b}")]
    assert set(env.gateway.charges) == {f"tx-{a}", f"tx-{b}"}
    # 返金: 同じ参照が refunded になる
    assert refund(env, a).status_code == 200
    assert env.gateway.charges == {f"tx-{a}": "refunded", f"tx-{b}": "approved"}
    # 照会: 応答を失った取引 c は、ゲートウェイが tx-{c} で覚えている結果で確定する
    c = pending(env, item=4, key="valid-key-0003")
    assert env.gateway.charges[f"tx-{c}"] == "approved"
    calls = len(env.gateway.calls)
    assert confirm(env, c).json()["status"] == "completed" and len(env.gateway.calls) == calls
    # 照会: その参照を別の結果にしておくと、その結果に従う
    d = pending(env, item=5, key="valid-key-0004")
    env.gateway.charges[f"tx-{d}"] = "declined"
    assert confirm(env, d).json()["status"] == "failed"
    # 課金のやり直しも同じ参照
    e = pending(env, item=6, key="valid-key-0005", lost=False)
    assert confirm(env, e).json()["status"] == "completed"
    assert env.gateway.calls[-1][:2] == ("charge", f"tx-{e}")


def test_rule_59(env):
    """ゲートウェイが approved を返したとき、pending の取引は completed になり、同じトランザクションで acquisition_type=purchase の所有権が作られる"""
    r = buy(env, 2, "valid-key-0001")
    assert r.status_code == 201 and r.json()["status"] == "completed"
    tx = r.json()["transactionId"]
    assert env.gateway.charges[f"tx-{tx}"] == "approved"
    assert tx_row(env, tx)[0] == "completed"
    e = ents(env, 4, 2)
    assert len(e) == 1 and e[0][1] == tx and e[0][2] == "purchase" and e[0][3] is None
    assert r.json()["entitlementId"] == e[0][0]
    assert rows(env, "SELECT count(*) FROM player.player_library WHERE player_id = 4 AND store_item_id = 2")[0][0] == 1


def test_rule_60(env):
    """ゲートウェイが approved 以外の結果(declined など)を返したとき、pending の取引は failed になり所有権は作られない"""
    r = buy(env, 2, "valid-key-0001", method="declined_card")
    assert r.status_code == 402 and r.json()["status"] == "failed" and r.json()["entitlementId"] is None
    assert tx_row(env, r.json()["transactionId"])[0] == "failed" and ents(env, 4, 2) == []
    # declined 以外の、approved でない結果
    for i, outcome in enumerate(("error", "unknown", "refunded", "APPROVED", "")):
        nxt = rows(env, "SELECT max(id) FROM player.transactions")[0][0] + 1
        for k in range(nxt, nxt + 5):
            env.gateway.charges[f"tx-{k}"] = outcome
        r = buy(env, 3, f"valid-key-001{i}")
        tx = r.json()["transactionId"]
        assert env.gateway.charges[f"tx-{tx}"] == outcome
        assert r.json()["status"] == "failed" and tx_row(env, tx)[0] == "failed", outcome
        assert ents(env, 4, 3) == []


def test_rule_61(env):
    """取引が pending でないとき、決済結果の反映は何も変更しない(所有権を二重に作らない)"""
    done = buy(env, 2, "valid-key-0001").json()["transactionId"]
    failed = buy(env, 3, "valid-key-0002", method="declined_card").json()["transactionId"]
    n_ent = rows(env, "SELECT count(*) FROM player.entitlements")[0][0]
    for tx, status in ((done, "completed"), (failed, "failed"), (2, "refunded"), (1, "completed"), (3, "failed")):
        for approved in (True, False, True):
            assert purchase.settle(env.pool, tx, approved).status == status
            assert tx_row(env, tx)[0] == status
    assert rows(env, "SELECT count(*) FROM player.entitlements")[0][0] == n_ent
    assert len(ents(env, 4, 2)) == 1 and ents(env, 4, 3) == []
    # API 経由: 完了した取引を confirm し直しても変わらない
    assert confirm(env, done).json()["status"] == "completed" and len(ents(env, 4, 2)) == 1


def test_rule_62(env):
    """課金の依頼でゲートウェイが応答しない(例外)とき、取引は pending のまま残り、購入の応答は 202 になる"""
    env.gateway.down = True
    r = buy(env, 2, "valid-key-0001")
    assert r.status_code == 202 and r.json()["status"] == "pending" and r.json()["entitlementId"] is None
    assert tx_row(env, r.json()["transactionId"])[0] == "pending" and ents(env, 4, 2) == []
    env.gateway.down = False
    env.gateway.lose_response = True
    r = buy(env, 3, "valid-key-0002")
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_row(env, r.json()["transactionId"])[0] == "pending" and ents(env, 4, 3) == []


def test_rule_63(env):
    """購入の応答の HTTP ステータスは取引の状態で決まる: completed は 201、failed は 402、pending は 202、refunded は 200"""
    a = buy(env, 2, "valid-key-0001")
    assert (a.status_code, a.json()["status"]) == (201, "completed")
    b = buy(env, 3, "valid-key-0002", method="declined_card")
    assert (b.status_code, b.json()["status"]) == (402, "failed")
    env.gateway.down = True
    c = buy(env, 4, "valid-key-0003")
    assert (c.status_code, c.json()["status"]) == (202, "pending")
    env.gateway.down = False
    # 同じキーの再送も、そのときの状態で決まる
    assert buy(env, 2, "valid-key-0001").status_code == 201
    assert buy(env, 3, "valid-key-0002").status_code == 402
    assert buy(env, 4, "valid-key-0003").status_code == 202
    assert refund(env, a.json()["transactionId"]).status_code == 200
    d = buy(env, 2, "valid-key-0001")
    assert (d.status_code, d.json()["status"]) == (200, "refunded")
    # 購入確認の応答も同じ対応
    assert confirm(env, a.json()["transactionId"]).status_code == 200
    assert confirm(env, b.json()["transactionId"]).status_code == 402
    assert confirm(env, c.json()["transactionId"]).status_code == 201


def test_rule_64(env, caplog):
    """承認されたが有効な所有権がすでにあって所有権を作れないとき、取引の completed への更新も取り消されて pending のまま残り、手動返金が必要というエラーログを出す"""
    caplog.set_level(logging.INFO)
    tx = pending(env, item=2, key="valid-key-0001")          # 課金は承認されたが、応答が失われた
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 2, 'giveaway', now())")
    caplog.clear()
    r = confirm(env, tx)
    assert env.gateway.charges[f"tx-{tx}"] == "approved"
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert tx_row(env, tx)[0] == "pending"
    e = ents(env, 4, 2)
    assert len(e) == 1 and e[0][2] == "giveaway"
    errors = [x for x in caplog.records if x.levelno >= logging.ERROR and x.name == "domain_rag.purchase"]
    assert len(errors) == 1
    msg = errors[0].getMessage()
    assert str(tx) in msg and "手動" in msg and "返金" in msg


def test_rule_65(env, audit):
    """新しく取引を作った購入では、取引 id・プレイヤー id・商品 id・結果の status を監査ログに残す(同じキーの再送では残さない)"""
    a = buy(env, 2, "valid-key-0001").json()["transactionId"]
    b = buy(env, 3, "valid-key-0002", method="declined_card").json()["transactionId"]
    env.gateway.down = True
    c = buy(env, 4, "valid-key-0003").json()["transactionId"]
    env.gateway.down = False
    expect = [f"purchase tx={a} player=4 item=2 status=completed", f"purchase tx={b} player=4 item=3 status=failed",
              f"purchase tx={c} player=4 item=4 status=pending"]
    assert [m for m in audit_msgs(audit) if m.startswith("purchase")] == expect
    for item, key in ((2, "valid-key-0001"), (3, "valid-key-0002"), (4, "valid-key-0003")):
        buy(env, item, key)
    assert buy(env, 999999, "valid-key-0009").status_code == 404
    assert [m for m in audit_msgs(audit) if m.startswith("purchase")] == expect


def test_rule_66(env):
    """購入照会・購入確認で取引が存在しない、または他のプレイヤーの取引のとき、どちらも 404 になる"""
    mine = pending(env, item=2, key="valid-key-0001")
    for tx in (999999, 1, 2):                                    # 存在しない · プレイヤー 1 のもの · プレイヤー 2 のもの
        assert env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4).status_code == 404
        assert confirm(env, tx).status_code == 404
    other = player_headers(2)
    a = env.player.get(f"/api/player/purchases/{mine}", headers=other)
    b = confirm(env, mine, headers=other)
    assert a.status_code == 404 and b.status_code == 404
    assert a.json() == env.player.get("/api/player/purchases/999999", headers=other).json()     # 区別が付かない
    assert tx_row(env, mine)[0] == "pending"
    assert env.player.get(f"/api/player/purchases/{mine}", headers=PLAYER4).status_code == 200


def test_rule_67(env):
    """取引の応答には transactionId・storeItemId・amount・currency・status・entitlementId だけを含め、支払い方法・プレイヤー id・Idempotency-Key は含めない"""
    keys = {"transactionId", "storeItemId", "amount", "currency", "status", "entitlementId"}
    r = buy(env, 2, "secret-key-000001", method="wallet")
    tx = r.json()["transactionId"]
    responses = [r, buy(env, 2, "secret-key-000001", method="wallet"), env.player.get(f"/api/player/purchases/{tx}", headers=PLAYER4),
                 confirm(env, tx), refund(env, tx), buy(env, 3, "secret-key-000002", method="declined_card")]
    for x in responses:
        assert set(x.json()) == keys
        assert "secret-key" not in x.text and "wallet" not in x.text and "declined_card" not in x.text


def test_rule_68(env):
    """購入照会は取引の状態にかかわらず 200 で返る"""
    p = pending(env, item=2, key="valid-key-0001")
    for tx, pid, status in ((1, 1, "completed"), (2, 2, "refunded"), (3, 4, "failed"), (p, 4, "pending")):
        r = env.player.get(f"/api/player/purchases/{tx}", headers=player_headers(pid))
        assert r.status_code == 200 and r.json()["status"] == status and r.json()["transactionId"] == tx


def test_rule_69(env):
    """購入確認で取引が pending でないとき、ゲートウェイに問い合わせず取引をそのまま返す"""
    done = buy(env, 2, "valid-key-0001").json()["transactionId"]
    calls = len(env.gateway.calls)
    env.gateway.down = True                 # 問い合わせれば 503 になる
    for tx, pid, status in ((1, 1, "completed"), (2, 2, "refunded"), (3, 4, "failed"), (done, 4, "completed")):
        before = tx_row(env, tx)
        r = confirm(env, tx, headers=player_headers(pid))
        assert r.status_code != 503 and r.json()["status"] == status and r.json()["transactionId"] == tx
        assert tx_row(env, tx) == before
    assert len(env.gateway.calls) == calls
    # ゲートウェイ側の結果が違っていても、問い合わせないので変わらない
    env.gateway.down = False
    env.gateway.charges[f"tx-{done}"] = "declined"
    assert confirm(env, done).json()["status"] == "completed"


def test_rule_70(env):
    """購入確認でゲートウェイへの状態照会が失敗したとき、503 GATEWAY_UNAVAILABLE になり取引は pending のまま変わらない"""
    tx = pending(env, item=2, key="valid-key-0001")
    env.gateway.down = True
    r = confirm(env, tx)
    assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
    assert tx_row(env, tx)[0] == "pending" and ents(env, 4, 2) == []


def test_rule_71(env):
    """購入確認でゲートウェイがその参照を知らない(課金が届いていなかった)とき、同じ参照で課金をやり直す"""
    tx = pending(env, item=2, key="valid-key-0001", lost=False)
    assert env.gateway.calls == [] and env.gateway.charges == {}
    r = confirm(env, tx)
    assert [c[:2] for c in env.gateway.calls] == [("charge", f"tx-{tx}")]
    assert env.gateway.calls[0][2:] == (r.json()["amount"], "JPY", "credit_card")
    assert r.status_code == 201 and r.json()["status"] == "completed" and len(ents(env, 4, 2)) == 1
    # 拒否されるカードなら、やり直した課金の結果で failed になる
    tx2 = pending(env, item=3, key="valid-key-0002", lost=False, method="declined_card")
    r = confirm(env, tx2)
    assert env.gateway.calls[-1][:2] == ("charge", f"tx-{tx2}") and r.json()["status"] == "failed"


def test_rule_72(env):
    """購入確認でゲートウェイの状態が approved または declined のとき、取引をそれぞれ completed または failed に確定する"""
    a = pending(env, item=2, key="valid-key-0001")
    b = pending(env, item=3, key="valid-key-0002", method="declined_card")
    assert env.gateway.charges == {f"tx-{a}": "approved", f"tx-{b}": "declined"}
    calls = len(env.gateway.calls)
    ra, rb = confirm(env, a), confirm(env, b)
    assert (ra.status_code, ra.json()["status"]) == (201, "completed")
    assert (rb.status_code, rb.json()["status"]) == (402, "failed")
    assert tx_row(env, a)[0] == "completed" and tx_row(env, b)[0] == "failed"
    e = ents(env, 4, 2)
    assert len(e) == 1 and e[0][1] == a and ents(env, 4, 3) == []
    assert len(env.gateway.calls) == calls              # 課金はやり直していない


def test_rule_73(env):
    """購入確認でゲートウェイの状態が approved・declined 以外のとき、取引は pending のまま返る"""
    tx = pending(env, item=2, key="valid-key-0001")
    for outcome in ("processing", "refunded", "unknown", "APPROVED", ""):
        env.gateway.charges[f"tx-{tx}"] = outcome
        r = confirm(env, tx)
        assert r.status_code == 202 and r.json()["status"] == "pending", outcome
        assert tx_row(env, tx)[0] == "pending" and ents(env, 4, 2) == []
    assert [c[0] for c in env.gateway.calls].count("charge") == 1


def test_rule_74(env, audit):
    """購入確認を行ったとき、取引 id と結果の status を監査ログに残す"""
    a = pending(env, item=2, key="valid-key-0001")
    b = pending(env, item=3, key="valid-key-0002", method="declined_card")
    c = pending(env, item=4, key="valid-key-0003")
    env.gateway.charges[f"tx-{c}"] = "processing"
    for tx in (a, b, c, a):
        confirm(env, tx)
    assert confirm(env, 3).status_code == 402             # pending でない取引の確認
    assert [m for m in audit_msgs(audit) if m.startswith("confirm")] == [
        f"confirm tx={a} status=completed", f"confirm tx={b} status=failed", f"confirm tx={c} status=pending",
        f"confirm tx={a} status=completed", "confirm tx=3 status=failed"]


def old_pending(env, tx_id, pid, item, secs):
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (%s, %s, %s, 100, 'JPY', 'credit_card', 'pending', now() - make_interval(secs => %s))", tx_id, pid, item, secs)


def test_rule_75(env):
    """reconcile は、作成から一定秒数(既定 120 秒、引数で変更可)を過ぎた pending の取引だけを id 順に最大 100 件、ゲートウェイに照会して確定する"""
    execute(env, "INSERT INTO player.players (id, username, region, status) SELECT 1000 + g, 'bulk_' || g, 'JP', 'active' FROM generate_series(0, 103) g")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 2000 + g, 1000 + g, 2, 100, 'JPY', 'credit_card', 'pending', now() - interval '1 hour' FROM generate_series(0, 103) g")
    old_pending(env, 3000, 4, 2, 60)          # 60 秒前 — 既定(120 秒)ではまだ対象外
    old_pending(env, 3001, 2, 2, 150)         # 150 秒前 — 既定で対象
    old_pending(env, 3002, 2, 3, 5)           # 作ったばかり
    env.gateway.charges["tx-2001"] = "declined"       # ゲートウェイが結果を覚えているもの
    env.gateway.charges["tx-2002"] = "approved"
    before = {tx: tx_row(env, tx) for tx in (1, 2, 3)}
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 100, "completed": 99, "failed": 1, "pending": 0}
    st = dict(rows(env, "SELECT id, status FROM player.transactions WHERE id >= 2000"))
    assert all(st[2000 + g] == "completed" for g in range(100) if g != 1) and st[2001] == "failed"
    assert all(st[2000 + g] == "pending" for g in range(100, 104))            # id 順で 101 件目以降は次回
    assert st[3000] == "pending" and st[3001] == "pending" and st[3002] == "pending"
    assert {tx: tx_row(env, tx) for tx in (1, 2, 3)} == before               # pending でない取引には触れない
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE transaction_id BETWEEN 2000 AND 2099")[0][0] == 99
    # 既定は 120 秒: 残りの古いもの(2100〜2103 と 3001)だけ
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 5, "completed": 5, "failed": 0, "pending": 0}
    assert tx_row(env, 3000)[0] == "pending" and tx_row(env, 3002)[0] == "pending" and tx_row(env, 3001)[0] == "completed"
    # 引数で秒数を変えられる
    out = purchase.reconcile(env.pool, env.gateway, 30)
    assert out == {"checked": 1, "completed": 1, "failed": 0, "pending": 0}
    assert tx_row(env, 3000)[0] == "completed" and tx_row(env, 3002)[0] == "pending"


def test_rule_76(env):
    """reconcile の途中でゲートウェイが応答しない取引は pending として数え、残りの取引の処理を続ける"""
    old_pending(env, 3000, 4, 2, 600)
    old_pending(env, 3001, 4, 3, 600)
    old_pending(env, 3002, 2, 2, 600)
    env.gateway.down = True
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    assert [tx_row(env, t)[0] for t in (3000, 3001, 3002)] == ["pending"] * 3
    # 応答が失われる場合(課金のやり直しが応答なし)も同じく pending に数えて続ける
    env.gateway.down = False
    env.gateway.lose_response = True
    out = purchase.reconcile(env.pool, env.gateway)
    assert out == {"checked": 3, "completed": 0, "failed": 0, "pending": 3}
    env.gateway.lose_response = False
    assert purchase.reconcile(env.pool, env.gateway) == {"checked": 3, "completed": 3, "failed": 0, "pending": 0}


def test_rule_77(env):
    """failed になった取引は同じ Idempotency-Key では再試行されず(failed のまま 402 で返る)、買い直すには新しいキーが要る"""
    a = buy(env, 2, "valid-key-0001", method="declined_card")
    assert a.status_code == 402
    n, calls = tx_count(env), len(env.gateway.calls)
    for _ in range(2):
        b = buy(env, 2, "valid-key-0001", method="credit_card")
        assert b.status_code == 402 and b.json() == a.json() and b.json()["status"] == "failed"
    assert tx_count(env) == n and len(env.gateway.calls) == calls and ents(env, 4, 2) == []
    c = buy(env, 2, "valid-key-0002", method="credit_card")
    assert c.status_code == 201 and c.json()["transactionId"] != a.json()["transactionId"] and len(ents(env, 4, 2)) == 1


def test_rule_78(env):
    """返金を呼んだ利用者の User-Role に CS も ADMIN も含まれないとき(プレイヤー本人を含む)、403 になる"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    for h in (PLAYER4, player_headers(1), {}, {"User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}):
        assert refund(env, tx, headers=h).status_code == 403, h
        assert refund(env, 1, headers=h).status_code == 403, h
    assert tx_row(env, tx)[0] == "completed" and tx_row(env, 1)[0] == "completed"
    assert ents(env, 4, 2)[0][3] is None and "refund" not in [c[0] for c in env.gateway.calls]
    assert env.gateway.charges[f"tx-{tx}"] == "approved"
    assert refund(env, tx, headers=ADMIN).status_code == 200
    assert refund(env, 1, headers=STAFF).status_code == 200


def test_rule_79(env):
    """返金で User-Id が数字だけでないとき、400 になる"""
    for uid in ("abc", "9003x", "-1", "1.5"):
        assert refund(env, 1, headers={"User-Role": "CS", "User-Id": uid}).status_code == 400, uid
    assert refund(env, 1, headers={"User-Role": "ADMIN"}).status_code == 400
    assert tx_row(env, 1)[0] == "completed" and env.gateway.charges == {}


def test_rule_80(env):
    """返金の reason が 10 文字未満または 500 文字超のとき、リクエストは受け付けられない"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    for reason in ("", "あ" * 9, "あ" * 501):
        assert refund(env, tx, reason=reason).status_code == 422
    assert env.player.post(f"/api/player/transactions/{tx}/refund", json={}, headers=STAFF).status_code == 422
    assert tx_row(env, tx)[0] == "completed"
    assert refund(env, tx, reason="あ" * 10).status_code == 200
    assert refund(env, 1, reason="あ" * 500).status_code == 200


def test_rule_81(env):
    """返金の対象の取引が存在しないとき、404 TRANSACTION_NOT_FOUND になる"""
    r = refund(env, 999999)
    assert r.status_code == 404 and r.json() == {"code": "TRANSACTION_NOT_FOUND"}
    assert env.gateway.charges == {}


def test_rule_82(env):
    """取引の status が completed でない(pending・failed・refunded)とき、返金は 409 NOT_REFUNDABLE になる"""
    p = pending(env, item=2, key="valid-key-0001")
    before_ent = rows(env, "SELECT id, revoked_at FROM player.entitlements ORDER BY id")
    for tx, status in ((p, "pending"), (3, "failed"), (2, "refunded")):
        r = refund(env, tx)
        assert r.status_code == 409 and r.json() == {"code": "NOT_REFUNDABLE"}, status
        assert tx_row(env, tx)[0] == status
    assert rows(env, "SELECT id, revoked_at FROM player.entitlements ORDER BY id") == before_ent
    assert env.gateway.charges[f"tx-{p}"] == "approved"            # ゲートウェイの返金は呼ばれていない


def test_rule_83(env):
    """返金でゲートウェイが応答しない、または拒否したとき、503 GATEWAY_UNAVAILABLE になり取引と所有権は変わらない"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    before = (tx_row(env, tx), ents(env, 4, 2))
    env.gateway.down = True
    r = refund(env, tx)
    assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
    assert (tx_row(env, tx), ents(env, 4, 2)) == before and before[1][0][3] is None
    # 拒否: 決済サンドボックス(実装そのもの)は、知らない請求の返金を 409 で拒否する
    app = player_app(env.s, pool=env.pool, gateway=PaymentGateway(http=TestClient(payment_sandbox.app)))
    client = TestClient(app)
    before = (tx_row(env, 1), ents(env, 1, 1))
    r = client.post("/api/player/transactions/1/refund", json={"reason": REASON}, headers=STAFF)
    assert r.status_code == 503 and r.json() == {"code": "GATEWAY_UNAVAILABLE"}
    assert (tx_row(env, 1), ents(env, 1, 1)) == before and before[0][0] == "completed" and before[1][0][3] is None


def test_rule_84(env):
    """ゲートウェイの返金が成功したとき、completed の取引は refunded になり、その取引に紐づく有効な所有権に revoked_at が入る(同じトランザクション)"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    other = buy(env, 3, "valid-key-0002").json()["transactionId"]
    r = refund(env, tx)
    assert r.status_code == 200 and r.json()["status"] == "refunded" and r.json()["transactionId"] == tx
    assert env.gateway.charges[f"tx-{tx}"] == "refunded"
    assert tx_row(env, tx)[0] == "refunded"
    e = ents(env, 4, 2)
    assert len(e) == 1 and e[0][1] == tx and e[0][3] is not None           # 削除ではなく revoked_at
    assert rows(env, "SELECT abs(extract(epoch FROM now() - revoked_at)) < 30 FROM player.entitlements WHERE transaction_id = %s", tx)[0][0]
    # 他の取引 · 他の所有権はそのまま
    assert tx_row(env, other)[0] == "completed" and ents(env, 4, 3)[0][3] is None
    assert rows(env, "SELECT count(*) FROM player.entitlements WHERE player_id = 1 AND revoked_at IS NOT NULL")[0][0] == 0
    # サンプルの取引 1 も同じ
    assert refund(env, 1).json()["status"] == "refunded" and ents(env, 1, 1)[0][3] is not None


def test_rule_85(env):
    """返金の DB 更新時に取引がすでに completed でなくなっていたとき、取引も所有権も変更しない"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    other = psycopg.connect(URL)
    out = {}
    try:
        # 別の処理が先に状態を変えた(まだコミットしていない — 返金側の最初の読み取りには completed と見える)。
        other.execute("UPDATE player.transactions SET status = 'failed' WHERE id = %s", (tx,))
        t = threading.Thread(target=lambda: out.setdefault("tx", purchase.refund(env.pool, env.gateway, tx)))
        t.start()
        time.sleep(1.0)
        assert t.is_alive()                      # 返金の UPDATE が行ロックで待っている
        other.commit()
        t.join(20)
    finally:
        other.close()
    assert env.gateway.charges[f"tx-{tx}"] == "refunded"       # ゲートウェイの返金までは進んでいた
    assert out["tx"].status == "failed"
    assert tx_row(env, tx)[0] == "failed"                      # refunded に書き換えていない
    e = ents(env, 4, 2)
    assert len(e) == 1 and e[0][3] is None                     # 所有権も取り消していない


def test_rule_86(env, audit):
    """返金が成功したとき、取引 id・User-Id・reason(改行を空白に置換し 200 文字まで)を監査ログに残す"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    assert refund(env, 999999).status_code == 404
    assert refund(env, 3).status_code == 409
    assert refund(env, tx, headers=PLAYER4).status_code == 403
    assert [m for m in audit_msgs(audit) if m.startswith("refund")] == []
    assert refund(env, tx, reason="一行目の理由です\n二行目の理由です").status_code == 200
    assert [m for m in audit_msgs(audit) if m.startswith("refund")] == [f"refund tx={tx} by=9003 reason=一行目の理由です 二行目の理由です"]
    long = "長" * 150 + "\n" + "い" * 300
    assert refund(env, 1, headers=ADMIN, reason=long).status_code == 200
    assert audit_msgs(audit)[-1] == "refund tx=1 by=9001 reason=" + ("長" * 150 + " " + "い" * 300)[:200]


def test_rule_87(env):
    """返金で所有権が取り消された後は、同じプレイヤーが同じ商品を再び購入できる"""
    tx = buy(env, 2, "valid-key-0001").json()["transactionId"]
    assert buy(env, 2, "valid-key-0002").status_code == 409
    assert refund(env, tx).status_code == 200
    r = buy(env, 2, "valid-key-0003")
    assert r.status_code == 201 and r.json()["status"] == "completed" and r.json()["transactionId"] != tx
    e = ents(env, 4, 2)
    assert len(e) == 2 and e[0][3] is not None and e[1][3] is None and e[1][1] == r.json()["transactionId"]
    # サンプルのプレイヤー 2(商品 4 を返金済み)も買い直せる
    assert buy(env, 4, "valid-key-0004", headers=player_headers(2)).status_code == 201


def test_rule_88(env):
    """購入・返金の業務エラーは code だけを本文に持つ応答で返る"""
    new_player(env, 501, "banned_user", "banned")
    done = buy(env, 2, "valid-key-0001").json()["transactionId"]
    p = pending(env, item=3, key="valid-key-0002")
    got = {}

    def add(r):
        assert set(r.json()) == {"code"} and isinstance(r.json()["code"], str), r.text
        got[r.json()["code"]] = r.status_code

    add(buy(env, 2, "valid-key-0003", headers=player_headers(501)))
    add(buy(env, 4, "valid-key-0001"))
    add(buy(env, 999999, "valid-key-0004"))
    add(buy(env, 7, "valid-key-0005"))
    add(buy(env, 2, "valid-key-0006"))
    add(buy(env, 3, "valid-key-0007"))
    add(refund(env, 999999))
    add(refund(env, p))
    env.gateway.down = True
    add(refund(env, done))
    add(confirm(env, p))
    assert got == {"PLAYER_NOT_ACTIVE": 403, "IDEMPOTENCY_KEY_REUSED": 422, "ITEM_NOT_FOUND": 404, "ITEM_NOT_SELLABLE_HERE": 422,
                   "ALREADY_OWNED": 409, "PURCHASE_IN_PROGRESS": 409, "TRANSACTION_NOT_FOUND": 404, "NOT_REFUNDABLE": 409,
                   "GATEWAY_UNAVAILABLE": 503}


@pytest.fixture()
def sandbox():
    return TestClient(payment_sandbox.app)


def charge(sandbox, ref, method="credit_card", amount="100"):
    return sandbox.post("/charges", json={"reference": ref, "amount": amount, "currency": "JPY", "method": method})


def test_rule_89(sandbox):
    """決済サンドボックスは同じ reference の課金を二度受けても最初の結果を返し、結果を変えない"""
    a, b = f"a-{uuid.uuid4().hex}", f"b-{uuid.uuid4().hex}"
    assert charge(sandbox, a, "credit_card").json() == {"status": "approved"}
    assert charge(sandbox, a, "declined_card", amount="999").json() == {"status": "approved"}
    assert sandbox.get(f"/charges/{a}").json() == {"status": "approved"}
    assert charge(sandbox, b, "declined_card").json() == {"status": "declined"}
    assert charge(sandbox, b, "credit_card").json() == {"status": "declined"}
    assert sandbox.get(f"/charges/{b}").json() == {"status": "declined"}
    # 返金した後に同じ課金が届いても、approved に戻らない
    assert sandbox.post(f"/charges/{a}/refund").status_code == 200
    assert charge(sandbox, a, "credit_card").json() == {"status": "refunded"}


def test_rule_90(sandbox):
    """決済サンドボックスは method が declined_card の課金を declined、それ以外を approved にする"""
    r = charge(sandbox, f"d-{uuid.uuid4().hex}", "declined_card")
    assert r.status_code == 200 and r.json() == {"status": "declined"}
    for m in ("credit_card", "wallet", "DECLINED_CARD", "declined", "declined_card2", ""):
        r = charge(sandbox, f"m-{uuid.uuid4().hex}", m)
        assert r.status_code == 200 and r.json() == {"status": "approved"}, m


def test_rule_91(sandbox):
    """決済サンドボックスは知らない reference の状態照会に 404 を返す"""
    ref = f"u-{uuid.uuid4().hex}"
    assert sandbox.get(f"/charges/{ref}").status_code == 404
    charge(sandbox, ref)
    assert sandbox.get(f"/charges/{ref}").status_code == 200
    # upstream.PaymentGateway はこれを「知らない」(None)として受け取る
    assert PaymentGateway(http=sandbox).status(f"u-{uuid.uuid4().hex}") is None


def test_rule_92(sandbox):
    """決済サンドボックスは approved または refunded の課金だけを返金でき(refunded の再返金は成功扱い)、それ以外は 409 を返す"""
    ok, ng, unknown = f"ok-{uuid.uuid4().hex}", f"ng-{uuid.uuid4().hex}", f"un-{uuid.uuid4().hex}"
    charge(sandbox, ok)
    charge(sandbox, ng, "declined_card")
    r = sandbox.post(f"/charges/{ok}/refund")
    assert r.status_code == 200 and r.json() == {"status": "refunded"}
    assert sandbox.get(f"/charges/{ok}").json() == {"status": "refunded"}
    r = sandbox.post(f"/charges/{ok}/refund")
    assert r.status_code == 200 and r.json() == {"status": "refunded"}
    assert sandbox.post(f"/charges/{ng}/refund").status_code == 409
    assert sandbox.get(f"/charges/{ng}").json() == {"status": "declined"}
    assert sandbox.post(f"/charges/{unknown}/refund").status_code == 409
    assert sandbox.get(f"/charges/{unknown}").status_code == 404
