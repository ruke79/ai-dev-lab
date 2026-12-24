-- サンプルデータ — すべて架空のものである(タイトル · プレイヤー · 価格 · 通報事例)。実在するゲーム · 人物 · 価格とは関係がない。
-- 再実行しても結果は同じ(ON CONFLICT DO NOTHING)。投入方法: python -m domain_rag.player migrate --sample

INSERT INTO player.players (id, username, region, status) VALUES
 (1, 'sample_player_01', 'JP', 'active'), (2, 'sample_player_02', 'JP', 'active'),
 (3, 'sample_player_03', 'US', 'suspended'), (4, 'sample_player_04', 'JP', 'active')
ON CONFLICT DO NOTHING;

INSERT INTO player.titles (id, title_name, platform, release_date, project_id, genre, description) VALUES
 (1, '星降る王国', 'PS5', '2026-03-12', 101, 'アクションRPG',
  '星の力を失った王国を旅するアクションRPG。一人用のストーリーモードに加えて、最大4人のオンライン協力プレイに対応する。オンライン協力プレイにはネットワーク会員プランへの加入が必要。セーブデータはクラウドに3スロットまで保存できる。'),
 (2, 'ネオン・ドリフト', 'PS5', '2025-11-20', 102, 'レースゲーム',
  '近未来の都市を舞台にしたレースゲーム。最大12人のオンライン対戦と、週替わりのランキングイベントがある。ランキングで不正なツールの使用が確認された場合、記録は削除される。'),
 (3, 'ミッドナイト・ハーバー', 'PS5 / PS4', '2024-07-04', 103, '推理アドベンチャー',
  '港町で起きた事件を追う推理アドベンチャー。オフライン専用で、オンライン機能はトロフィーの同期のみ。PS4版の購入者はPS5版へ無料でアップグレードできる。')
ON CONFLICT DO NOTHING;

INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name, description) VALUES
 (1, 1, 'game', 8980, 'JPY', '星降る王国 通常版', 'ゲーム本編。予約特典の配布は2026年3月31日で終了した。'),
 (2, 1, 'game', 10980, 'JPY', '星降る王国 デラックス版', 'ゲーム本編、追加シナリオ「北の灯台」、デジタルサウンドトラックのセット。通常版からの差額アップグレードは2,000円。'),
 (3, 1, 'dlc', 2480, 'JPY', '追加シナリオ「北の灯台」', '本編クリア後に遊べる約8時間の追加シナリオ。プレイには「星降る王国」本編が必要。'),
 (4, 2, 'game', 7480, 'JPY', 'ネオン・ドリフト', 'ゲーム本編。オンライン対戦にはネットワーク会員プランへの加入が必要。'),
 (5, 2, 'dlc', 1200, 'JPY', 'ネオン・ドリフト シーズンパス 第2期', '新コース4本と車両6台を順次配信する。配信期間は2026年10月から2027年3月まで。'),
 (6, 3, 'game', 4980, 'JPY', 'ミッドナイト・ハーバー', 'ゲーム本編。PS4版とPS5版の両方が含まれる。'),
 (7, NULL, 'subscription', 850, 'JPY', 'ネットワーク会員プラン(1か月)', 'オンラインマルチプレイ、クラウドセーブ、毎月のフリープレイタイトルを利用できる。自動更新で、更新日の24時間前までに解約すれば次回の請求は発生しない。'),
 (8, NULL, 'subscription', 6800, 'JPY', 'ネットワーク会員プラン(12か月)', '1か月プランと同じ内容を12か月分まとめて購入する。期間の途中で解約しても、残り期間の返金はない。'),
 (9, NULL, 'currency', 3000, 'JPY', 'ウォレットチャージ 3,000円', 'ストアでの購入に使える残高。チャージ後の返金はできない。有効期限はない。')
ON CONFLICT DO NOTHING;

INSERT INTO player.trophies (id, title_id, trophy_name, rarity, description) VALUES
 (1, 1, '星を継ぐ者', 'platinum', 'すべてのトロフィーを獲得する。'),
 (2, 1, '最初の一歩', 'bronze', 'チュートリアルを完了する。'),
 (3, 1, '灯台守', 'gold', '追加シナリオ「北の灯台」をクリアする。'),
 (4, 2, '無敗の夜', 'gold', 'オンライン対戦で10連勝する。'),
 (5, 2, '初完走', 'bronze', 'いずれかのコースを完走する。'),
 (6, 3, '名探偵', 'platinum', 'すべての事件を証拠の取りこぼしなしで解決する。')
ON CONFLICT DO NOTHING;

INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at) VALUES
 (1, 1, 1, 8980, 'JPY', 'credit_card', 'completed', '2026-03-12 10:00+09'),
 (2, 2, 4, 7480, 'JPY', 'wallet', 'refunded', '2026-04-02 21:15+09'),
 (3, 4, 3, 2480, 'JPY', 'credit_card', 'failed', '2026-05-20 08:30+09')
ON CONFLICT DO NOTHING;

INSERT INTO player.entitlements (id, player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at) VALUES
 (1, 1, 1, 1, 'purchase', '2026-03-12 10:00+09', NULL),
 (2, 2, 4, 2, 'purchase', '2026-04-02 21:15+09', '2026-04-05 12:00+09'),
 (3, 1, 6, NULL, 'giveaway', '2026-06-01 00:00+09', NULL)
ON CONFLICT DO NOTHING;

INSERT INTO player.subscriptions (id, player_id, store_item_id, start_date, end_date, auto_renew, status) VALUES
 (1, 1, 7, '2026-03-01', NULL, true, 'active'), (2, 2, 8, '2025-12-01', '2026-11-30', false, 'expired')
ON CONFLICT DO NOTHING;

INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 2, '2026-03-12 11:00+09') ON CONFLICT DO NOTHING;
INSERT INTO player.save_data (player_id, title_id, save_slot, storage_key, updated_at) VALUES (1, 1, 1, 'sample/1/1/1', '2026-06-10 22:00+09') ON CONFLICT DO NOTHING;
INSERT INTO player.friendships (requester_id, addressee_id, status) VALUES (1, 2, 'accepted'), (4, 1, 'pending') ON CONFLICT DO NOTHING;
INSERT INTO player.game_sessions (id, title_id, server_region, started_at, ended_at) VALUES (1, 2, 'ap-northeast', '2026-06-10 21:00+09', '2026-06-10 21:25+09') ON CONFLICT DO NOTHING;

INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by, reviewed_at, resolution, resolution_note) VALUES
 (1, 1, 3, 2, 'cheating', 'ランキングイベントで、コースの壁をすり抜けて走っているように見えた。3レース続けて同じ動きだった。',
  'actioned', '2026-05-01 20:00+09', 9001, '2026-05-03 10:00+09', '7day_suspension',
  'サーバー側の走行ログで、3レースともコース外の座標を通過していることを確認した。不正ツールの使用と判断し、初回のため7日間の利用停止とランキング記録の削除とした。2回目以降は30日間の停止とする。'),
 (2, 2, 3, 2, 'harassment', '対戦後のメッセージで暴言を繰り返し送られた。',
  'actioned', '2026-05-10 22:30+09', 9001, '2026-05-11 09:30+09', 'warning',
  'メッセージ履歴で侮辱的な表現を2件確認した。過去に同種の措置がないため警告とし、メッセージ機能を72時間制限した。'),
 (3, 4, 1, 1, 'cheating', '協力プレイで相手のレベルが高すぎる。チートだと思う。',
  'dismissed', '2026-05-15 19:00+09', 9002, '2026-05-16 14:00+09', NULL,
  'プレイ時間とレベルの推移に不自然な点はなかった。レベル差だけでは不正の根拠にならないため却下とした。'),
 (4, 1, 4, 1, 'harassment', '協力プレイ中に何度もわざと味方を妨害された。', 'open', '2026-06-18 23:00+09', NULL, NULL, NULL, NULL)
ON CONFLICT DO NOTHING;

-- IDENTITY がサンプルの ID の続きから始まるようにする(すでにそれより先にあれば触らない)。
DO $$
DECLARE t TEXT; seq TEXT; cur BIGINT;
BEGIN
    FOREACH t IN ARRAY ARRAY['players', 'titles', 'store_items', 'transactions', 'entitlements', 'subscriptions',
                             'trophies', 'reports', 'game_sessions'] LOOP
        seq := pg_get_serial_sequence('player.' || t, 'id');
        EXECUTE 'SELECT last_value FROM ' || seq INTO cur;
        IF cur < 100 THEN
            PERFORM setval(seq, 100);
        END IF;
    END LOOP;
END $$;
