"""規則 148–152: 決済サンドボックス(payment_sandbox)と、その拒否を返金 API がどう扱うか。"""
import uuid

from fastapi.testclient import TestClient

from conftest import STAFF, rows
from _helpers import REASON, refund
from domain_rag import payment_sandbox
from domain_rag.player_app import create_app as player_app
from domain_rag.upstream import PaymentGateway


def _sb():
    return TestClient(payment_sandbox.app)


def _ref():
    return "t-" + uuid.uuid4().hex


def _charge(sb, reference, method="credit_card", amount="100.00"):
    return sb.post("/charges", json={"reference": reference, "amount": amount, "currency": "JPY", "method": method})


def test_rule_148():
    """決済サンドボックスは同じ reference の課金を 2 回受けても最初の結果を返し、二重に課金しない"""
    sb = _sb()
    a, b = _ref(), _ref()
    n = len(payment_sandbox.charges)
    assert _charge(sb, a).json() == {"status": "approved"}
    for method, amount in (("credit_card", "100.00"), ("declined_card", "100.00"), ("wallet", "999.00")):
        r = _charge(sb, a, method, amount)
        assert r.status_code == 200 and r.json() == {"status": "approved"}
    assert _charge(sb, b, "declined_card").json() == {"status": "declined"}
    for method in ("declined_card", "credit_card"):
        assert _charge(sb, b, method).json() == {"status": "declined"}
    assert len(payment_sandbox.charges) == n + 2                 # 請求は reference ごとに 1 件だけ
    assert sb.get(f"/charges/{a}").json() == {"status": "approved"} and sb.get(f"/charges/{b}").json() == {"status": "declined"}
    # 返金済みの請求に同じ reference の課金が届いても、課金し直さない。
    assert sb.post(f"/charges/{a}/refund").status_code == 200
    assert _charge(sb, a).json() == {"status": "refunded"} and len(payment_sandbox.charges) == n + 2


def test_rule_149():
    """決済サンドボックスは method が declined_card のとき declined、それ以外は approved を返す"""
    sb = _sb()
    r = _charge(sb, _ref(), "declined_card")
    assert r.status_code == 200 and r.json() == {"status": "declined"}
    for method in ("credit_card", "wallet", "DECLINED_CARD", "declined", "declined_card ", "", "paypal"):
        ref = _ref()
        r = _charge(sb, ref, method)
        assert r.status_code == 200 and r.json() == {"status": "approved"}, method
        assert sb.get(f"/charges/{ref}").json() == {"status": "approved"}


def test_rule_150():
    """決済サンドボックスは知らない reference の照会に 404 を返す"""
    sb = _sb()
    ref = _ref()
    assert sb.get(f"/charges/{ref}").status_code == 404
    assert sb.get(f"/charges/{_ref()}").status_code == 404
    assert _charge(sb, ref).status_code == 200
    assert sb.get(f"/charges/{ref}").status_code == 200           # 知っている reference は返す
    assert sb.get(f"/charges/{ref}x").status_code == 404


def test_rule_151():
    """決済サンドボックスの返金は課金が approved か refunded のときだけ成功し(refunded への再返金は同じ結果)、それ以外は 409 で拒否する"""
    sb = _sb()
    ok, ng, unknown = _ref(), _ref(), _ref()
    _charge(sb, ok)
    _charge(sb, ng, "declined_card")
    r = sb.post(f"/charges/{ok}/refund")                         # approved
    assert r.status_code == 200 and r.json() == {"status": "refunded"}
    assert sb.get(f"/charges/{ok}").json() == {"status": "refunded"}
    for _ in range(2):                                           # refunded への再返金
        again = sb.post(f"/charges/{ok}/refund")
        assert again.status_code == 200 and again.json() == r.json()
        assert sb.get(f"/charges/{ok}").json() == {"status": "refunded"}
    assert sb.post(f"/charges/{ng}/refund").status_code == 409   # declined
    assert sb.get(f"/charges/{ng}").json() == {"status": "declined"}
    assert sb.post(f"/charges/{unknown}/refund").status_code == 409      # 知らない請求
    assert sb.get(f"/charges/{unknown}").status_code == 404


def test_rule_152(env):
    """ゲートウェイが返金を 409 などで拒否した場合も応答なしと同じ扱いになり、返金 API は 503 GATEWAY_UNAVAILABLE を返す"""
    # 応答なしの場合(代役を落とす)の返金 API の応答。
    env.gateway.down = True
    silent = refund(env, 1)
    assert (silent.status_code, silent.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
    # 本物のクライアント(upstream.PaymentGateway)で、サンドボックスにつないだ player サービス。
    sb = _sb()
    client = TestClient(player_app(env.s, pool=env.pool, gateway=PaymentGateway(http=sb)))
    payment_sandbox.charges.pop("tx-1", None)                    # サンドボックスが知らない請求 → 返金は 409
    assert sb.post("/charges/tx-1/refund").status_code == 409
    r = refund(env, 1, client=client)
    assert (r.status_code, r.json()) == (silent.status_code, silent.json())
    assert rows(env, "SELECT status FROM player.transactions WHERE id = 1") == [("completed",)]
    assert rows(env, "SELECT revoked_at FROM player.entitlements WHERE transaction_id = 1") == [(None,)]
    payment_sandbox.charges["tx-1"] = "declined"                 # 拒否された請求 → 返金は 409
    r = refund(env, 1, client=client)
    assert (r.status_code, r.json()) == (503, {"code": "GATEWAY_UNAVAILABLE"})
    assert rows(env, "SELECT status FROM player.transactions WHERE id = 1") == [("completed",)]
    # 対照: サンドボックスが approved と知っている請求なら返金できる。
    payment_sandbox.charges["tx-1"] = "approved"
    r = refund(env, 1, client=client)
    assert r.status_code == 200 and r.json()["status"] == "refunded"
    payment_sandbox.charges.pop("tx-1", None)
