"""購入 → 所有権付与(processes.md P1) · 返金。

    ① Transaction を pending で作成してコミットする        (ここで落ちた場合: pending が残る → reconcile が整理)
    ② 決済ゲートウェイに請求する(DB トランザクションの外で) (応答がない場合: pending のままにする — 成否は不明)
    ③ 承認なら status=completed + Entitlement insert を 1 トランザクションで、拒否なら status=failed

金額 · 通貨はリクエストではなく商品(store_items)から取る。決済が確定するまで所有権は付与されず、
返金では所有権を削除せず revoked_at を埋める(append-only)。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from psycopg import errors
from psycopg_pool import ConnectionPool

log = logging.getLogger(__name__)
SELLABLE = ("game", "dlc")       # サブスクリプション · ウォレットチャージは別のプロセスである — ここでは販売しない


class PurchaseError(RuntimeError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


class GatewayUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Tx:
    id: int
    player_id: int
    store_item_id: int
    amount: str
    currency: str
    payment_method: str
    status: str
    entitlement_id: int | None = None

    def body(self) -> dict:
        return {"transactionId": self.id, "storeItemId": self.store_item_id, "amount": self.amount, "currency": self.currency,
                "status": self.status, "entitlementId": self.entitlement_id}


def reference(tx_id: int) -> str:
    """ゲートウェイに渡す請求番号 — 同じ番号の請求は 1 回しか成立しない(ゲートウェイの冪等キー)。"""
    return f"tx-{tx_id}"


SELECT = ("SELECT t.id, t.player_id, t.store_item_id, t.amount::text, t.currency, t.payment_method, t.status,"
          " (SELECT e.id FROM player.entitlements e WHERE e.transaction_id = t.id ORDER BY e.id LIMIT 1) FROM player.transactions t")


def get(pool: ConnectionPool, tx_id: int) -> Tx | None:
    with pool.connection() as conn:
        r = conn.execute(SELECT + " WHERE t.id = %s", (tx_id,)).fetchone()
        conn.rollback()
    return Tx(*r) if r else None


def begin(pool: ConnectionPool, player_id: int, store_item_id: int, payment_method: str, key: str) -> tuple[Tx, bool]:
    """① pending の決済を作る。(決済, 新規作成か) — 同じキーのリクエストがすでにあればそれを返す。"""
    with pool.connection() as conn:
        try:
            p = conn.execute("SELECT status FROM player.players WHERE id = %s", (player_id,)).fetchone()
            if p is None or p[0] != "active":
                raise PurchaseError(403, "PLAYER_NOT_ACTIVE")          # 停止 · 退会済みのアカウントは購入できない
            old = conn.execute(SELECT + " WHERE t.player_id = %s AND t.idempotency_key = %s", (player_id, key)).fetchone()
            if old:
                # キーはリクエストの内容全体に結び付く。商品か支払い方法が違えば「同じリクエストの再送」ではない —
                # 前の結果を黙って返すと、別のカードでやり直したつもりのクライアントに古い failed が返り続ける。
                if old[2] != store_item_id or old[5] != payment_method:
                    raise PurchaseError(422, "IDEMPOTENCY_KEY_REUSED")
                return Tx(*old), False
            item = conn.execute("SELECT item_type, price::text, currency FROM player.store_items WHERE id = %s",
                                (store_item_id,)).fetchone()
            if item is None:
                raise PurchaseError(404, "ITEM_NOT_FOUND")
            if item[0] not in SELLABLE:
                raise PurchaseError(422, "ITEM_NOT_SELLABLE_HERE")
            if conn.execute("SELECT 1 FROM player.entitlements WHERE player_id = %s AND store_item_id = %s AND revoked_at IS NULL",
                            (player_id, store_item_id)).fetchone():
                raise PurchaseError(409, "ALREADY_OWNED")
            try:
                tx_id = conn.execute(
                    "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, idempotency_key)"
                    " VALUES (%s, %s, %s, %s, %s, 'pending', %s) RETURNING id",
                    (player_id, store_item_id, item[1], item[2], payment_method, key)).fetchone()[0]
            except errors.UniqueViolation as e:      # 同時に来た別のリクエストが先に作成した
                raise PurchaseError(409, "PURCHASE_IN_PROGRESS") from e
            conn.commit()
            return Tx(tx_id, player_id, store_item_id, item[1], item[2], payment_method, "pending"), True
        finally:
            conn.rollback()


def settle(pool: ConnectionPool, tx_id: int, approved: bool) -> Tx:
    """③ ゲートウェイの結果を書き込む。何度呼ばれても 1 回しか書き込まれない(pending のときだけ)。"""
    with pool.connection() as conn:
        try:
            r = conn.execute("UPDATE player.transactions SET status = %s WHERE id = %s AND status = 'pending'"
                             " RETURNING player_id, store_item_id", ("completed" if approved else "failed", tx_id)).fetchone()
            if r and approved:
                conn.execute("INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                             " VALUES (%s, %s, %s, 'purchase', now())", (r[0], r[1], tx_id))
            conn.commit()
        except errors.UniqueViolation:
            # 決済は承認されたが、その間に同じ商品の所有権が付与されていた(無料配布など)。代金は引き落とされている — pending のまま残し、人が返金する。
            conn.rollback()
            log.error("決済 %s: 承認されたがすでに所有権がある — 手動での返金が必要(ランブック「二重所有」)", tx_id)
        finally:
            conn.rollback()
    return get(pool, tx_id)


def charge(pool: ConnectionPool, gateway, tx: Tx) -> Tx:
    """② + ③。ゲートウェイが応答しない、または承認 · 拒否のどちらでもない状態(審査中など)を返したら pending のまま返す —
    失敗とは記録しない(請求済み、またはあとで成立する可能性がある)。"""
    try:
        outcome = gateway.charge(reference(tx.id), tx.amount, tx.currency, tx.payment_method)
    except Exception as e:  # noqa: BLE001
        log.warning("決済 %s: ゲートウェイの応答なし — pending のままにする: %r", tx.id, e)
        return tx
    if outcome not in ("approved", "declined"):
        log.warning("決済 %s: ゲートウェイが未確定の状態を返した — pending のままにする: %r", tx.id, outcome)
        return tx
    return settle(pool, tx.id, outcome == "approved")


def confirm(pool: ConnectionPool, gateway, tx: Tx) -> Tx:
    """pending の決済をゲートウェイに問い合わせて整理する。ゲートウェイが知らない請求(404)は未請求 → 再請求する(同じ番号なので 1 回しか成立しない)。"""
    if tx.status != "pending":
        return tx
    try:
        outcome = gateway.status(reference(tx.id))
    except Exception as e:  # noqa: BLE001
        raise GatewayUnavailable() from e
    if outcome is None:
        return charge(pool, gateway, tx)
    if outcome in ("approved", "declined"):
        return settle(pool, tx.id, outcome == "approved")
    return tx


def reconcile(pool: ConnectionPool, gateway, older_than_s: int = 120, limit: int = 100) -> dict:
    """長時間 pending の決済をまとめて整理する(定期的に実行する — python -m domain_rag.player reconcile)。
    limit 件ずつ最後まで見る — 決着しない pending が古い側にたまっても、新しい pending が後回しにならない。
    ゲートウェイが 3 件続けて応答しなければ、そこでやめる(次の実行でやり直す)。"""
    out = {"checked": 0, "completed": 0, "failed": 0, "pending": 0}
    after, down = 0, 0
    while down < 3:
        with pool.connection() as conn:
            rows = conn.execute(SELECT + " WHERE t.status = 'pending' AND t.created_at < now() - make_interval(secs => %s) AND t.id > %s"
                                " ORDER BY t.id LIMIT %s", (older_than_s, after, limit)).fetchall()
            conn.rollback()
        for r in rows:
            after = r[0]
            out["checked"] += 1
            try:
                out[confirm(pool, gateway, Tx(*r)).status] += 1
                down = 0
            except GatewayUnavailable:
                out["pending"] += 1
                down += 1
                if down == 3:
                    break
        if len(rows) < limit:
            break
    return out


def refund(pool: ConnectionPool, gateway, tx_id: int) -> Tx:
    """返金: ゲートウェイで返金した後、status=refunded + 所有権の revoked_at を 1 トランザクションで。所有権は削除しない。"""
    tx = get(pool, tx_id)
    if tx is None:
        raise PurchaseError(404, "TRANSACTION_NOT_FOUND")
    if tx.status != "completed":
        raise PurchaseError(409, "NOT_REFUNDABLE")
    try:
        gateway.refund(reference(tx_id))          # 同じ番号の返金も 1 回しか成立しない
    except Exception as e:  # noqa: BLE001
        raise GatewayUnavailable() from e
    with pool.connection() as conn:
        try:
            if conn.execute("UPDATE player.transactions SET status = 'refunded' WHERE id = %s AND status = 'completed'",
                            (tx_id,)).rowcount:
                conn.execute("UPDATE player.entitlements SET revoked_at = now() WHERE transaction_id = %s AND revoked_at IS NULL", (tx_id,))
            conn.commit()
        finally:
            conn.rollback()
    return get(pool, tx_id)
