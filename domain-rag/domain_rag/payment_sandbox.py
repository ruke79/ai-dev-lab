"""決済ゲートウェイのスタブ — 開発 · デモ用。実際の決済は行わない。本番では使わない。

    uvicorn domain_rag.payment_sandbox:app --port 8105

purchase.py が期待する契約(このリポジトリが定めたもの — 実際のゲートウェイにつなぐときは upstream.PaymentGateway をその API に合わせる):
    POST /charges {reference, amount, currency, method} → {status: approved | declined}   同じ reference は1回だけ請求される
    GET  /charges/{reference}                           → {status} | 404(未知の請求)
    POST /charges/{reference}/refund                    → {status: refunded}
支払い方法が "declined_card" なら拒否する。状態はプロセス内にのみ保持する(再起動すると失われる)。
"""
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="payment sandbox")
charges: dict[str, str] = {}


class Charge(BaseModel):
    reference: str
    amount: str
    currency: str
    method: str


@app.post("/charges")
def charge(c: Charge):
    charges.setdefault(c.reference, "declined" if c.method == "declined_card" else "approved")
    return {"status": charges[c.reference]}


@app.get("/charges/{reference}")
def status(reference: str):
    if reference not in charges:
        raise HTTPException(status_code=404)
    return {"status": charges[reference]}


@app.post("/charges/{reference}/refund")
def refund(reference: str):
    if charges.get(reference) not in ("approved", "refunded"):
        raise HTTPException(status_code=409)
    charges[reference] = "refunded"
    return {"status": "refunded"}
