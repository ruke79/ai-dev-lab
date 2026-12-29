-- player サービス(player_app)のアカウント — player スキーマを読み、通報の判定列だけを更新する。python -m domain_rag.player migrate の後に実行する。
--   psql -d rag -v service_password=... -f domain_rag/sql/player_service_role.sql   (再実行してもよい)
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE player_service LOGIN PASSWORD %L', :'service_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'player_service') \gexec
SELECT format('ALTER ROLE player_service PASSWORD %L', :'service_password') \gexec
GRANT USAGE ON SCHEMA player TO player_service;
GRANT SELECT ON ALL TABLES IN SCHEMA player TO player_service;
-- 書き込めるのはこれだけ — 通報の本文 · 当事者、その他のテーブルは更新できない。
GRANT UPDATE (status, reviewed_by, reviewed_at, resolution, resolution_note) ON player.reports TO player_service;
-- 購入: 決済を作成し、状態だけを変える(金額 · 時刻は変えられない)。所有権は挿入し、返金時に revoked_at だけを埋める。削除の権限はない。
GRANT INSERT ON player.transactions, player.entitlements TO player_service;
GRANT UPDATE (status) ON player.transactions TO player_service;
GRANT UPDATE (revoked_at) ON player.entitlements TO player_service;
-- 通報の証拠画像: 追加と、中身を消すことだけ。行の削除の権限はなく、差し替えはトリガーが断る(006_attachment_deletion.sql)。
GRANT INSERT ON player.report_attachments TO player_service;
GRANT UPDATE (content, deleted_at, deleted_by, delete_reason) ON player.report_attachments TO player_service;
