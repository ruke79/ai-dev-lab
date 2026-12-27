import uuid

import pytest
from fastapi.testclient import TestClient

from domain_rag import payment_sandbox


@pytest.fixture()
def sb():
    return TestClient(payment_sandbox.app)


def ref():
    return "tx-" + uuid.uuid4().hex


def charge(sb, reference, method="credit_card", amount="100.00"):
    return sb.post("/charges", json={"reference": reference, "amount": amount, "currency": "JPY", "method": method})


def test_rule_150(sb):
    """決済サンドボックスは、同じ reference への課金を何度受けても最初の結果を返す"""
    a, d = ref(), ref()
    assert charge(sb, a, "credit_card").json() == {"status": "approved"}
    for m, amt in (("credit_card", "100.00"), ("declined_card", "100.00"), ("wallet", "999.00")):
        r = charge(sb, a, m, amt)
        assert r.status_code == 200 and r.json() == {"status": "approved"}
    assert charge(sb, d, "declined_card").json() == {"status": "declined"}
    for m in ("declined_card", "credit_card", "wallet"):
        assert charge(sb, d, m).json() == {"status": "declined"}
    assert sb.get(f"/charges/{a}").json() == {"status": "approved"} and sb.get(f"/charges/{d}").json() == {"status": "declined"}


def test_rule_151(sb):
    """決済サンドボックスは、method が declined_card の課金を declined、それ以外を approved にする"""
    r = charge(sb, ref(), "declined_card")
    assert r.status_code == 200 and r.json() == {"status": "declined"}
    for m in ("credit_card", "wallet", "paypal", "DECLINED_CARD", "declined", "declined_card2", ""):
        x = ref()
        r = charge(sb, x, m)
        assert r.status_code == 200 and r.json() == {"status": "approved"}, m
        assert sb.get(f"/charges/{x}").json() == {"status": "approved"}


def test_rule_152(sb):
    """決済サンドボックスは、記録のない reference の状態照会に 404 を返す"""
    x = ref()
    assert sb.get(f"/charges/{x}").status_code == 404
    assert sb.get("/charges/tx-0").status_code == 404
    charge(sb, x)
    assert sb.get(f"/charges/{x}").status_code == 200
    assert sb.get(f"/charges/{x}x").status_code == 404


def test_rule_153(sb):
    """決済サンドボックスの返金は、状態が approved か refunded の課金だけにでき(それ以外は 409)、繰り返しても refunded のままである"""
    a, d, none = ref(), ref(), ref()
    charge(sb, a)
    charge(sb, d, "declined_card")
    assert sb.post(f"/charges/{none}/refund").status_code == 409
    assert sb.get(f"/charges/{none}").status_code == 404
    for _ in range(2):
        assert sb.post(f"/charges/{d}/refund").status_code == 409
        assert sb.get(f"/charges/{d}").json() == {"status": "declined"}
    for _ in range(3):
        r = sb.post(f"/charges/{a}/refund")
        assert r.status_code == 200 and r.json() == {"status": "refunded"}
        assert sb.get(f"/charges/{a}").json() == {"status": "refunded"}
    assert charge(sb, a).json() == {"status": "refunded"}
