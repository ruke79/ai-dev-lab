-- 購入 → 所有権付与(processes.md P1)の書き込み API を支えるもの。

-- [拡張] 同じリクエストを 2 回送っても決済が 2 回行われないように — クライアントが決めたキー(プレイヤーごとに一意)。
ALTER TABLE player.transactions ADD COLUMN idempotency_key TEXT;
CREATE UNIQUE INDEX transactions_idempotency ON player.transactions (player_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

-- 1 つの商品につき処理中の決済は 1 つ · 有効な所有権も 1 つ — 同時に 2 回押しても DB が防ぐ。
CREATE UNIQUE INDEX transactions_one_pending ON player.transactions (player_id, store_item_id) WHERE status = 'pending';
CREATE UNIQUE INDEX entitlements_one_active ON player.entitlements (player_id, store_item_id) WHERE revoked_at IS NULL;

-- プレイヤーライブラリのビュー(P1 の最後の段階) — 現在所有しているもの。テーブルではなくビューなので、「更新」は所有権の insert そのものである。
CREATE VIEW player.player_library AS
SELECT e.player_id, e.store_item_id, si.item_name, si.item_type, si.title_id, e.acquisition_type, e.acquired_at
  FROM player.entitlements e JOIN player.store_items si ON si.id = e.store_item_id
 WHERE e.revoked_at IS NULL;
