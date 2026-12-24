-- 質問サービスの読み取り専用アカウント — インデックススキーマ drag を読むだけである。インデックス作成サービスが一度起動した(スキーマができた)後に実行する。
--   psql -d rag -v reader_password=... -f domain_rag/sql/reader_role.sql   (再実行してもよい)
\set ON_ERROR_STOP on
SELECT format('CREATE ROLE drag_reader LOGIN PASSWORD %L', :'reader_password')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'drag_reader') \gexec
SELECT format('ALTER ROLE drag_reader PASSWORD %L', :'reader_password') \gexec
ALTER ROLE drag_reader SET default_transaction_read_only = on;
GRANT USAGE ON SCHEMA drag, public TO drag_reader;
GRANT SELECT ON drag.document, drag.chunk TO drag_reader;
