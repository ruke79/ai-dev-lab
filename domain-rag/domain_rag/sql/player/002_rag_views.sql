-- ROLLBACK-SAFE: ビューだけを作る。
-- RAG に公開する契約(domain-rag/README.md) — インデックス作成サービスはテーブルではなくこのビューだけを読む。列は常に doc_key · title · body(Markdown)。
-- 何を公開するかはこのサービスが決める: プレイヤーを指すもの(名前 · ID · 決済 · フレンド · セーブ)はどのビューにもない。

-- タイトル 1 件 = 文書 1 つ: 概要 · トロフィー · ストア商品。
CREATE VIEW player.rag_title_docs AS
SELECT 'title/' || t.id AS doc_key,
       t.title_name     AS title,
       concat_ws(E'\n',
           '- プラットフォーム: ' || t.platform,
           '- 発売日: ' || to_char(t.release_date, 'YYYY"年"FMMM"月"FMDD"日"'),
           '- ジャンル: ' || t.genre,
           E'\n## 概要\n\n' || t.description,
           E'\n## トロフィー\n\n' || (
               SELECT string_agg('- ' || tr.trophy_name || '(' ||
                          CASE tr.rarity WHEN 'platinum' THEN 'プラチナ' WHEN 'gold' THEN 'ゴールド'
                                         WHEN 'silver' THEN 'シルバー' ELSE 'ブロンズ' END || ')' ||
                          coalesce(': ' || tr.description, ''), E'\n' ORDER BY tr.id)
                 FROM player.trophies tr WHERE tr.title_id = t.id),
           E'\n## ストア商品\n\n' || (
               SELECT string_agg('- ' || si.item_name || '(' || si.item_type || ') ' ||
                          to_char(si.price, 'FM999,999,990') || ' ' || si.currency, E'\n' ORDER BY si.id)
                 FROM player.store_items si WHERE si.title_id = t.id)
       ) AS body
  FROM player.titles t;

-- ストア商品 1 件 = 文書 1 つ。
CREATE VIEW player.rag_store_docs AS
SELECT 'store-item/' || si.id AS doc_key,
       si.item_name           AS title,
       concat_ws(E'\n',
           '- 種別: ' || CASE si.item_type WHEN 'game' THEN 'ゲーム本編' WHEN 'dlc' THEN '追加コンテンツ(DLC)'
                                          WHEN 'subscription' THEN 'サブスクリプション' ELSE 'ウォレットチャージ' END,
           '- 価格: ' || to_char(si.price, 'FM999,999,990') || ' ' || si.currency,
           '- 対象タイトル: ' || t.title_name,
           E'\n## 説明\n\n' || si.description
       ) AS body
  FROM player.store_items si
  LEFT JOIN player.titles t ON t.id = si.title_id;

-- 処理が終わった通報だけ = 判定事例。通報者 · 被通報者 · 担当者は含めない。
-- detail はプレイヤーが書いた文章である — 名前が混じりうるため、このソースは CS ロールだけが閲覧できる(インデックス作成サービスの allowed-roles)。
CREATE VIEW player.rag_report_docs AS
SELECT 'report/' || r.id AS doc_key,
       '通報事例 #' || r.id || ' — ' || r.reason AS title,
       concat_ws(E'\n',
           '- 理由の分類: ' || r.reason,
           '- 判定: ' || CASE r.status WHEN 'actioned' THEN '措置あり' ELSE '措置なし(却下)' END,
           '- 措置: ' || r.resolution,
           '- 対象タイトル: ' || t.title_name,
           '- 審査日: ' || to_char(r.reviewed_at, 'YYYY-MM-DD'),
           E'\n## 通報内容\n\n' || r.detail,
           E'\n## 判定の根拠\n\n' || r.resolution_note
       ) AS body
  FROM player.reports r
  LEFT JOIN player.titles t ON t.id = r.title_id
 WHERE r.status IN ('actioned', 'dismissed');
