# 土台の使い方

実行(このフォルダーで):

```bash
PYTHONPATH=. DR_TEST_DB_URL=<渡された URL> <渡された python> -m pytest -q -p no:cacheprovider out/
```

- `domain_rag/` — 対象のシステム(書き換えない)。サンプルデータは `domain_rag/sql/player/sample_data.sql`。
- `conftest.py` の fixture:
  - `env` — テストごとに player · drag · review スキーマを作り直し、サンプルデータを入れる。
    `env.player`(player サービスの TestClient) · `env.pool`(所有者の接続プール) · `env.gateway`(決済ゲートウェイの代役) · `env.llm` · `env.ms` ·
    `env.clock` · `env.ingestor` · `env.retriever` · `env.s`(設定)。
  - `review` — `env` に加えて review スキーマ · インデックス作成済み。`env.review`(審査アシストの TestClient) · `env.reviewer` · `env.search_breaker` · `env.llm_breaker`。
  - `service_conn` — DB アカウント `player_service` としての接続(権限の規則を確かめる)。`env` も一緒に使える。
  - ヘッダーの定数 `PLAYER4` · `STAFF` · `ADMIN`、関数 `rows(env, sql, *args)` · `execute(env, sql, *args)`。`from conftest import ...` で使う。
- `fakes.py` — 上流の代役。`env.gateway.down = True`(到達しない) · `env.gateway.lose_response = True`(請求は成立したが応答が失われた) ·
  `env.llm.down = True` · `env.llm.review = {...}`(審査の提案としてモデルが返す内容) など。中を読んで使う。
- `test_harness_sanity.py` — 土台が動くことの確認。書き方の例として読んでよい(規則のテストではない)。
