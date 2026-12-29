-- ROLLBACK-SAFE: ビューだけを作る。
-- インデックス作成サービスが通報の文章からプレイヤー名を隠すための一覧(domain_rag/pii.py)。
-- ドキュメントではない — インデックスに入れるソースとして使わない。利用停止 · 退会したプレイヤーの名前も隠す。
CREATE VIEW player.rag_mask_names AS
SELECT username AS name FROM player.players;
