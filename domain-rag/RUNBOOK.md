# domain-rag ランブック (運用手順書)

当番担当者がこのドキュメントだけを見て、起動し、確認し、直せるように書いています。設計の理由は [README.md](README.md) を参照してください。

> 検証範囲: 以下の手順は PostgreSQL 16 + pgvector、テスト用の埋め込み(hash · lexical)、スタブ LLM · スタブ決済ゲートウェイで実行して確認したものです。
> 実際のモデル · 実際のゲートウェイを接続した本番運用で検証された手順ではありません — 初めて本番に投入するときに、数値(時間 · しきい値)を決め直してください。

## 1. 全体像

| サービス | ポート | モジュール | DB アカウント(推奨) | 落ちると |
|---|---|---|---|---|
| インデックス | 8101 | `domain_rag.ingest_app` | 所有者(`drag` スキーマ) | インデックスが更新されない。検索 · 回答は継続する |
| クエリ | 8102 | `domain_rag.query_app` | `drag_reader`(読み取り専用) | 検索 · 回答 · 審査の提案ができない |
| player | 8103 | `domain_rag.player_app` | `player_service` | 定型照会 · 購入 · 返金 · 通報の判定ができない |
| 審査アシスト | 8104 | `domain_rag.review_app` | 所有者(`review` スキーマ) | 審査画面が使えない。判定は player API で直接可能 |
| model-serving | 8000 | `../model-serving` | — | キーワード検索だけで答える(`degraded: embedding, rerank`) |
| Ollama | 11434 | — | — | 関連ドキュメントだけを返す(`degraded: llm`)。審査は事例のみ |
| 決済ゲートウェイ | 8105(開発) | `domain_rag.payment_sandbox`(スタブ) | — | 購入が 202 pending のまま残る。返金は 503 |
| PostgreSQL | 5432 | — | — | クエリ 503、購入 5xx。復旧すれば自動的に回復 |

依存関係: クエリ → DB · model-serving · Ollama · player。審査アシスト → player · クエリ · Ollama。player → DB · 決済ゲートウェイ。

## 2. 起動前の準備

サービスより先に、DB と周辺を用意します。ここを飛ばすと `migrate` が `Connection refused` / `PoolTimeout` で止まります。

**① Python 環境**(`domain-rag/` で)

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

**② PostgreSQL + pgvector**(リポジトリのルートで)。データベース `rag` が `localhost:5432` にできます。

```bash
docker compose up -d
```

```bash
docker compose ps
```

`rag-pgvector` が `healthy` になってから次へ進みます。すでに別の PostgreSQL を使う場合は、pgvector 拡張が入っていること、
データベースがあることを確認し、接続先を `DR_DB_URL` で渡します(デフォルト `postgresql://postgres:postgres@localhost:5432/rag`)。
5432 番が使用中なら `RAG_DB_PORT=5433 docker compose up -d` とし、`DR_DB_URL` のポートも合わせます。
最初のマイグレーションは `vector` · `pg_trgm` 拡張を作るため、スーパーユーザー(`postgres`)で実行します。

**③ model-serving**(`model-serving/` で、別のターミナル)

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

GPU · モデルなしで動作だけ確認する場合(テスト用バックエンド — 検索品質は出ません):

```bash
MS_EMBED_BACKEND=hash MS_RERANK_BACKEND=lexical uvicorn app.main:app --port 8000
```

実際のモデルを使う場合は Ollama に `bge-m3` を入れ、リランク用に `pip install -r requirements-gpu.txt` をしてから:

```bash
uvicorn app.main:app --port 8000
```

**④ Ollama**(回答 · 照会の振り分け · 審査の提案に使う LLM)。モデル名は `DR_LLM_MODEL`(デフォルト `qwen3:14b`)。

```bash
ollama pull qwen3:14b
```

すでに別のモデルがある場合は、それを指定できます。まず名前を確認します:

```bash
curl -s localhost:11434/api/tags
```

クエリサービス(8102)と審査アシスト(8104)を起動するコマンドと**同じ行の先頭に** `DR_LLM_MODEL=<一覧にある名前>` を付けます(例: `DR_LLM_MODEL=gemma4:12b`)。
別の行に書いただけでは、`export` しない限りサービスに渡りません。指定したモデルが Ollama にないと 404 になり、回答は `degraded: [llm]` になります。

Ollama がなくても検索(`/api/rag/search`)とインデックス作成は動きます。回答は `degraded: [llm]` になります。

**⑤ 設計ドキュメント**

```bash
git clone https://github.com/ruke79/domain-analysis ~/domain-analysis
```

**⑥ 決済ゲートウェイのスタブ**(購入 API を試す場合のみ、`domain-rag/` で)

```bash
uvicorn domain_rag.payment_sandbox:app --port 8105
```

以降のコマンドはすべて `domain-rag/` で、venv を有効にして実行します。

`psql` は docker compose のコンテナのものを使います。SQL ファイルはコンテナの中にないので、`-f` ではなく標準入力(`-i` と `<`)で渡し、
接続ユーザー(`-U postgres`)を必ず付けます — 付けないと `role "root" does not exist` になります。
`-v ..._password=` に書くのは `postgres` のパスワードではなく、**そのスクリプトが作るアカウントに付けるパスワード**です(後で `DR_DB_URL` に書く値)。

## 3. 初回の起動

順序を守ります(スキーマ → アカウント → サービス → インデックス作成)。

```bash
python -m domain_rag.player migrate --sample
```

`--sample` は架空のサンプルデータです。本番 DB には付けません。

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v service_password='<決めた値>' < domain_rag/sql/player_service_role.sql
```

ホストに `psql` があり、DB が Docker でない場合: `psql -h localhost -U postgres -d rag -v service_password='<決めた値>' -f domain_rag/sql/player_service_role.sql`

```bash
DR_DOMAIN_ANALYSIS_DIR=$HOME/domain-analysis uvicorn domain_rag.ingest_app:app --port 8101
```

インデックスサービスは初回の起動時に `drag` スキーマを作成します。そのあとで読み取り用アカウントを作成します。

> **注意**: 次のコマンドは、インデックスサービスのログに `Application startup complete` が出てから実行します。
> 先に実行すると `ERROR:  schema "drag" does not exist` で止まります(アカウントは作成済みで、権限だけが付いていない状態)。
> その場合はインデックスサービスを起動してから同じコマンドをもう一度実行します — 何度実行しても構いません。最後に `GRANT` が出れば完了です。

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v reader_password='<決めた値>' < domain_rag/sql/reader_role.sql
```

ホストに `psql` があり、DB が Docker でない場合: `psql -h localhost -U postgres -d rag -v reader_password='<決めた値>' -f domain_rag/sql/reader_role.sql`

```bash
DR_DB_URL=postgresql://drag_reader:<値>@localhost:5432/rag uvicorn domain_rag.query_app:app --port 8102
```

```bash
DR_DB_URL=postgresql://player_service:<値>@localhost:5432/rag uvicorn domain_rag.player_app:app --port 8103
```

```bash
uvicorn domain_rag.review_app:app --port 8104
```

`qwen3:14b` 以外のモデルを使う場合は、上の 8102 と 8104 のコマンドの先頭に `DR_LLM_MODEL=<モデル名>` を付けます(2 節 ④)。

> **注意**: インデックス作成の前に、model-serving(8000)が起動していることを確認します(`curl localhost:8000/health`)。
> 落ちていると 503 が返り、何もインデックスされません(起動手順は 2 節 ③)。ソースの `failed` に `(読み取り失敗)` が出た場合は
> `DR_DOMAIN_ANALYSIS_DIR` が実際のクローン先を指しているかを確認します。

```bash
curl -X POST localhost:8101/api/admin/ingest
```

パスワードには、ドキュメントの例(`drag_reader` など)をそのまま使わないでください。8101 · 8103 · 8104 は外部に公開しません — `User-Role` · `User-Id` ヘッダーは
ゲートウェイが認証したあとに付ける値であり、サービスはそのヘッダーをそのまま信頼します。

### 2 回目からはまとめて起動する

パスワードと設定を `.env` に書いておけば、8000 と 8101 〜 8104 を 1 つのコマンドで起動できます(PostgreSQL と Ollama は先に起動しておきます)。リポジトリの直下で:

```bash
cp .env.example .env && chmod 600 .env    # 初回だけ。CHANGE_ME を本物のパスワードに変える
```

```bash
ops/run-services.sh start                 # 停止は stop · 状態は status · 設定を変えたら restart
```

書ける設定とその説明は [.env.example](../.env.example) にあります。`.env` を読むのは `ops/run-services.sh` だけで、上のように 1 つずつ起動したときや、`python -m …` のコマンドには効きません。

## 4. 正常性の確認

```bash
for p in 8000 8101 8102 8103 8104; do curl -s -o /dev/null -w "$p %{http_code}\n" localhost:$p/health; done
```

```bash
curl -s localhost:8101/api/admin/index/stats
```

```bash
curl -s -X POST localhost:8102/api/rag/ask -H 'Content-Type: application/json' -d '{"question":"返金されたときEntitlementは削除しますか"}'
```

正常: `degraded` が空のリスト、`sources` が 1 件以上、回答に `[1]` のような引用がある。`degraded` に何か入っていれば 5 節へ。

## 5. 症状別の対応

| 症状 | 意味 | 確認 | 措置 |
|---|---|---|---|
| 回答の `degraded: [embedding, rerank]` | model-serving に到達できない | `curl localhost:8000/health` | model-serving を再起動。30 秒後に試行呼び出し 3 回が成功すれば自動的に復帰 |
| `degraded: [llm_busy]` | 回答の同時リクエストが `DR_LLM_MAX_CONCURRENT`(既定 2)を超えた。LLM は動いている | `/api/rag/ask` の同時数、LLM の応答時間 | 一時的なら対応不要(検索結果は返っている)。続くなら LLM が遅い — 下の行と同じ確認をする。上限を上げる場合もスレッド数(40)より十分小さくする |
| `degraded: [llm]` · 審査の `LLM_UNAVAILABLE` | Ollama に到達できない、または遅い | `curl localhost:11434/api/tags` | Ollama を再起動 · モデルのロードを確認。`DR_LLM_TIMEOUT_S` |
| 同上で、クエリのログに `404 Not Found ... /api/chat` | 指定したモデルが Ollama にない | `curl localhost:11434/api/tags` の一覧 | `DR_LLM_MODEL` を一覧にある名前にして 8102 · 8104 を再起動、または `ollama pull` |
| 審査の `SCREENSHOT_UNREAD`、画面に「モデルが画像に対応していません」 | 読み取るモデルが画像を扱えない | `curl -s localhost:11434/api/show -d '{"model":"<モデル名>"}'` の `capabilities` に `vision` があるか | `DR_VISION_MODEL` に画像を扱えるモデルを指定して 8104 を再起動。その間も文章だけの提案は出る |
| 審査の `SCREENSHOT_UNREAD`、画面に「AIが利用できません」 | 読み取りの呼び出しに失敗、または時間切れ | 8104 のログ、Ollama | Ollama を確認。画像は遅いので `DR_LLM_TIMEOUT_S`。人は原本を見て審査を続ける |
| 画像の添付が 415 · 413 · 409 | PNG · JPEG でない、壊れている、2,500 万画素を超える / 5 MB 超 / 5 枚超か判定済み | レスポンスの `detail` | 仕様どおり。上限は `DR_ATTACHMENT_MAX_BYTES` · `DR_ATTACHMENT_MAX_PIXELS` · `DR_ATTACHMENT_MAX_PER_REPORT` |
| `degraded: [lookup]` | player サービスの障害 | `curl localhost:8103/health` · player のログ | player を再起動。その間、回答はドキュメントだけで返される |
| `degraded: [router]` | 照会を選ぶ LLM の呼び出しに失敗 | Ollama と同じ | 上と同じ |
| クエリ 503 | インデックスを読めない(DB) | `pg_isready` · クエリのログ | DB を復旧。サービスの再起動は不要 |
| 回答が「資料にない」ばかりになる | インデックスが空、またはロールがない | `index/stats`、リクエストの `User-Role` | インデックス作成を実行。通報事例は CS ロールだけが閲覧できる |
| インデックス作成結果の `failed` にドキュメントがある | そのドキュメントの埋め込みに失敗 | インデックスのログ | 原因を解消してからインデックス作成を再実行 — 古いインデックスは残っている |
| インデックス作成結果に `(読み取り失敗)` | フォルダーがない、またはビューの照会に失敗。`gns-reports` だけならマスク用の名前一覧がない | `DR_DOMAIN_ANALYSIS_DIR`、DB の権限、`player migrate` を実行したか | 直してから再実行。そのソースのインデックスは消えていない |
| インデックス作成 503 | model-serving に接続できない | `curl localhost:8000/health` | model-serving を起動してから再実行。文書は変わっていない(閲覧ロールの設定だけは反映済み) |
| インデックス作成 409 | すでに実行中 | — | 終わるのを待つ |
| 購入が 202 のまま残る | ゲートウェイの応答を受け取れなかった | 6 節 | 6 節 |
| 返金 503 | ゲートウェイに到達できない | ゲートウェイの状態 | 復旧後に再リクエスト。何も変更されていない |
| 審査の提案の `NO_PRECEDENT` | 類似の判定事例がない | `gns-reports` のインデックス | 正常な場合もある。人が判断する |
| 判定したのに事例に出てこない | インデックス作成を再実行していない | — | `curl -X POST 'localhost:8101/api/admin/ingest?source=gns-reports'` |

サーキットブレーカー: 直近 20 回のうち 10 回以上を観測し、その半分以上が失敗すると 30 秒間呼び出しません。そのあと試行呼び出し 3 回がすべて成功すれば閉じます。
再起動するとブレーカーの状態は初期化されます。
埋め込みとリランクのブレーカーは別です — リランクだけが失敗しても(GPU メモリ不足など)、ベクトル検索は続きます(`degraded: [rerank]`)。

## 6. 決済 — pending の整理

購入は ① pending を記録 → ② ゲートウェイに請求 → ③ 完了 + 所有権付与。② の応答を受け取れなかった場合は、**失敗として記録せず** pending のままにします
(請求されている可能性があります)。pending の間は同じ商品を再度購入できません(409 `PURCHASE_IN_PROGRESS`)。

古い pending を探します:

```sql
SELECT id, player_id, store_item_id, amount, created_at FROM player.transactions
 WHERE status = 'pending' AND created_at < now() - interval '2 minutes' ORDER BY id;
```

整理します — ゲートウェイに請求番号(`tx-<id>`)で問い合わせ、承認なら完了 + 所有権、拒否なら失敗、未知の請求なら同じ番号で再請求します:

```bash
python -m domain_rag.player reconcile 120
```

結果の `pending` が 0 でなければ、ゲートウェイがまだ応答していないか、承認 · 拒否のどちらでもない状態(審査中など)を返しているということです。
何日も pending のままの決済は、同じ商品の買い直しもふさぎます。ゲートウェイの管理画面で `tx-<id>` の状態を確かめ、事業者側で決着させてから reconcile します
(決着させる手順はゲートウェイごとに違うので、ここには書けません)。このコマンドを 1〜5 分ごとに実行するよう設定しておきます(スケジューラーはこのリポジトリにありません)。

**禁止事項**: pending を SQL で直接 `failed` · `completed` に書き換えないでください。お金は出ていったのに所有権がない、またはその逆の状態になります。

### 二重所有 (ログに「手動での返金が必要」)

決済は承認されたのに、その間に同じ商品の所有権が別の経路(無料配布など)で作られたケースです。決済は pending のまま残り、reconcile でも解消されません。
ゲートウェイで `tx-<id>` を返金したあと、担当者 2 人の確認のもとでその決済を `refunded` に書き換えます。まれなケースなので自動化していません。

### 返金

```bash
curl -X POST localhost:8103/api/player/transactions/<id>/refund -H 'Content-Type: application/json' -H 'User-Role: CS' -H 'User-Id: <社員番号>' -d '{"reason":"<10 文字以上の理由>"}'
```

ゲートウェイで返金 → `status=refunded` + 所有権の `revoked_at`。所有権の行は削除されません。ゲートウェイでの返金は成功したのに DB への記録前に
落ちた場合は、同じリクエストをもう一度送ります(同じ番号の返金は 1 回しか行われません)。

## 7. 定期作業

| 何を | 周期 | コマンド |
|---|---|---|
| インデックス作成 | 設計ドキュメント · 商品が変わったとき、最低でも 1 日 1 回 | `POST /api/admin/ingest` |
| 判定事例のインデックス作成 | 審査がある日は頻繁に | `POST /api/admin/ingest?source=gns-reports` |
| pending の整理 | 1〜5 分 | `python -m domain_rag.player reconcile 120` |
| 証拠画像の保存期間 | 1 日 1 回 | `python -m domain_rag.retention` — 先に日数を決める。下の「証拠画像の削除」 |
| 審査の一致率 | 週 1 回 | `GET /api/review/stats?days=7` — 低すぎる、または 100% に近い場合は調べる |
| 検索の評価 | モデル · チャンクの設定を変えるとき | 下の「検索 · 回答の評価」 |

### 証拠画像の削除

**1 枚だけ消すとき**(関係のない人の個人情報が写っていた、など)は、`http://localhost:8104/` で通報を開き、画像の「画像を削除」を押して理由を入れます。元に戻せません。
判定済みの通報は画面に出ないので、API で消します(番号は `GET localhost:8103/api/player/reports/<通報>` の `attachments`):

```bash
curl -X POST localhost:8104/api/review/reports/4/attachments/1/delete -H 'User-Role: CS' -H 'User-Id: 9001' -H 'Content-Type: application/json' -d '{"reason":"第三者の氏名が写っていた"}'
```

`readingsDeleted` が `false` なら、画像は消えましたが AI の読み取りが残っています。同じコマンドをもう一度実行するか、下の定期の削除に任せます。
理由は記録と監査ログに残るので、写っていた個人情報そのものは書きません。

**保存期間で消すとき**は、`domain-rag/` で、まず件数だけを見ます。90 は例です — 日数は法務 · 個人情報の担当と決めてください:

```bash
DR_ATTACHMENT_RETENTION_DAYS=90 python3 -m domain_rag.retention --dry-run
```

`images` が消える画像の数です。よければ `--dry-run` を外します(元に戻せません):

```bash
DR_ATTACHMENT_RETENTION_DAYS=90 python3 -m domain_rag.retention
```

cron などで 1 日 1 回実行します。日数を指定しなくても、消した画像の読み取りが残っていれば片付けるので、実行する意味があります(通報者が自分で消した画像の読み取りは、このコマンドで消えます)。
両方のスキーマに書くので、`player_service` ではなく、`migrate` と同じ DB アカウントで実行します。

消す前に取った DB のバックアップには画像が残っています。バックアップの保存期間も合わせて決めます。DB のファイルからも、`VACUUM` が領域を使い回すまで消えません。

### 検索 · 回答の評価

クエリサービス(8102)と model-serving が起動し、インデックスが作成済みの状態で、**リポジトリのルート**で実行します。検索だけを測るので LLM は使いません。

```bash
python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-domain-analysis-ja.jsonl
```

```bash
python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-gns-ja.jsonl
```

`ASK=1` を付けると、質問ごとに実際に回答を作らせて拒否と引用も測ります(質問ごとに数秒〜数十秒)。

```bash
ASK=1 python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-domain-analysis-ja.jsonl
```

| 指標 | 意味 | 見方 |
|---|---|---|
| `hit@10` · `recall@10` | 正解のドキュメントが上位 10 件に入ったか | 1 に近いほどよい |
| `mrr@10` · `ndcg@10` | 正解がどれだけ上位に出たか | 1 に近いほどよい |
| `degraded` | 縮退したまま答えた質問の数 | **0 でなければ、数値を信じる前に 5 節で原因を直す** |
| `answer_refusal_rate` | 答えがある質問を拒否した割合(`ASK=1`) | 0 に近いほどよい |
| `unanswerable_refused` | 答えがない質問を正しく拒否した割合(`ASK=1`) | 1 に近いほどよい |
| `citation_precision` | 引用が正解のドキュメントを指した割合(`ASK=1`) | 1 に近いほどよい |

結果は `build/rag-eval/run-<日時>.jsonl` に残ります。モデルやチャンクの設定を変えたら、前後の 2 つの結果を比べます:

```bash
python3 -I ops/tools/rag-eval.py compare build/rag-eval/run-<A>.jsonl build/rag-eval/run-<B>.jsonl
```

- `golden-gns-ja.jsonl` は `USER_ROLE` を付けずに実行します — ロールなしでは通報事例が見つからないことを確認する質問が入っています。
- model-serving がテスト用バックエンド(`hash` · `lexical`)の場合、数値は実質的にキーワード検索の成績です。
- 質問は 13 件と 9 件だけです。1 問の違いで数値が大きく動くので、傾向を見る目安として使います。

## 8. デプロイ · ロールバック

- スキーマの変更は `sql/<スキーマ>/NNN_*.sql` を追加します。適用済みのファイルは書き換えません(`schema_migrations` に名前で記録されます)。
- 順序: `player migrate` → アカウント SQL の再実行(権限が増えている可能性があります) → サービスの再起動。マイグレーションには元に戻すスクリプトがありません — 元に戻す場合は新しい番号で書きます。
- 埋め込みモデルを変えるとドキュメントのハッシュが変わり、次回のインデックス作成ですべて入れ直します(手順は下の「bge-m3 に切り替えるとき」)。次元が変わる場合は `drag` スキーマを作り直す必要があります。
- インデックスは捨てても構いません(元データから作り直せます)。`player` · `review` スキーマは元データです — バックアップ対象。通報の画像は `player` スキーマの中にあるので、バックアップが大きくなります。

### 個人情報のマスクを入れた版に上げるとき

`player migrate` を先に実行します(名前の一覧 `player.rag_mask_names` ができます)。実行しないと `gns-reports` は `(読み取り失敗)` になり、**隠す前の古いインデックスが残ります**。

```bash
python3 -m domain_rag.player migrate
```

インデックスサービス(8101)を再起動してから、インデックスを作り直します。隠すものがあったドキュメントだけが入れ直されます。

```bash
curl -X POST localhost:8101/api/admin/ingest
```

`failed` が空で、`masked` に件数が出ていれば完了です(隠すものがなければ `{}`)。以前に取った DB のバックアップには隠す前の文章が残っています。

### スクリーンショットの読み取りを入れた版に上げるとき

`domain-rag/` の仮想環境で、画像の検査に使う Pillow を入れます(入れないと 8103 · 8104 が起動しません):

```bash
pip install -r requirements.txt
```

テーブルを追加します(`player.report_attachments`):

```bash
python3 -m domain_rag.player migrate
```

player サービスのアカウントに、画像を追加する権限を付けます(パスワードは今のものを指定します):

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v service_password='<今の値>' < domain_rag/sql/player_service_role.sql
```

実行しないと、画像の添付が 500 になります。そのあと player サービス(8103)と審査アシスト(8104)を再起動します。8104 は起動時に自分のテーブルを追加します。

読み取りには、画像を扱えるモデルが必要です。Ollama の一覧で `capabilities` に `vision` があるものを選びます:

```bash
curl -s localhost:11434/api/tags
```

`DR_LLM_MODEL` がそのようなモデルなら、何も足す必要はありません。別のモデルで読む場合だけ、8104 のコマンドの先頭に `DR_VISION_MODEL=<モデル名>` を付けます。
読み取りを使わない場合は `DR_REVIEW_MAX_SCREENSHOTS=0` を付けます(画像は画面に出ますが、AI は読みません)。

確認(通報 4 にサンプルの画像を添付し、提案を作ります):

```bash
curl -X POST localhost:8103/api/player/reports/4/attachments -H 'User-Role: PLAYER' -H 'User-Id: 1' -H 'Content-Type: image/png' --data-binary @../ops/samples/report-4-chat.png
```

```bash
curl -s -X POST localhost:8104/api/review/reports/4/suggestion -H 'User-Role: CS' -H 'User-Id: 9001'
```

`screenshots` の `status` が `read` で、`lines` に画像の中の文字が出ていれば動いています。**読み取りが画像と合っているかは、`http://localhost:8104/` で元の画像と見比べて確かめます。**
1 枚目の読み取りには数十秒かかることがあります(2 回目からは控えを使います)。

### 画像の削除を入れた版に上げるとき

`domain-rag/` で、**サービスを新しい版に替える前に**テーブルを変更します(古い版のサービスは、変更後もそのまま動きます):

```bash
python3 -m domain_rag.player migrate
```

player サービスのアカウントに、画像の中身を消す権限を付けます。実行しないと、画像の削除が失敗します(画面では 503):

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v service_password='<今の値>' < domain_rag/sql/player_service_role.sql
```

そのあと 8103 と 8104 を再起動します。

### テスト用バックエンドから bge-m3 に切り替えるとき

埋め込みを `hash` から `bge-m3`、リランクを `lexical` から `bge-reranker-v2-m3` に替えます。次元は同じ 1024 なので、スキーマの変更は要りません。

> **注意**: 手順 3 で model-serving を替えてから手順 4 が終わるまで、質問とインデックスのベクトルが別のモデルのものになります。**`degraded` には何も出ないまま**
> 検索の順位が崩れるので、その間はクエリサービス(8102)を止めておきます。

**1. 切り替える前の数値を残す(リポジトリのルートで。比べる必要がなければ省略)**

```bash
python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-domain-analysis-ja.jsonl
```

**2. bge-m3 を Ollama に入れる**

```bash
ollama pull bge-m3
```

```bash
curl -s localhost:11434/api/embed -d '{"model":"bge-m3","input":"test"}' | head -c 120
```

`embeddings` に数字が並べば使えます。

**3. model-serving を起動し直す(テスト用のものは Ctrl+C で止め、`model-serving/` の仮想環境で)**

```bash
pip install -r requirements-gpu.txt
```

```bash
uvicorn app.main:app --port 8000
```

`MS_EMBED_BACKEND` · `MS_RERANK_BACKEND` は付けません(`export` してある場合は `unset` します)。初回はリランクのモデル(約 2 GB)を Hugging Face から取得するので時間がかかります。
取得したあとは `HF_HUB_OFFLINE=1` を先頭に付ければ、外部に接続せずに起動できます。GPU によっては、先に対応する PyTorch を入れる必要があります(`requirements-gpu.txt` のコメント)。

GPU のメモリを LLM と分け合って足りないとき(Ollama が LLM と bge-m3 をリクエストごとに入れ替え、検索が数秒遅くなる)は、`MS_EMBED_DEVICE=cpu`(埋め込みを CPU に)と `MS_RERANK_DTYPE=fp16`(リランカーを半精度に)を先頭に付けます。`MS_RERANK_MAX_LENGTH` は縮めません(下の表)。`MS_RERANK_DEVICE=cpu` は検索 1 回が約 19 秒かかるので勧めません(測定はルートの README「検証環境」)。まず埋め込みだけを替えるなら、`requirements-gpu.txt` なしで次のように起動できます:

```bash
MS_RERANK_BACKEND=lexical uvicorn app.main:app --port 8000
```

切り替わったことを確認します:

```bash
curl -s localhost:8000/health
```

`"embed":"ollama:bge-m3"`、`"rerank":"cross-encoder:BAAI/bge-reranker-v2-m3"` になっていれば切り替わっています。この確認は設定を返すだけで、Ollama に bge-m3 がなくても `UP` になります — 実際に使えるかは手順 2 と 4 で確かめます。

**4. インデックスを作り直す**

```bash
curl -X POST localhost:8101/api/admin/ingest
```

モデル名がハッシュに含まれるので、すべてのドキュメントが自動的に入れ直されます(`skipped` は 0)。**どのソースも `failed` が空であることを確認します** — 失敗したドキュメントは古いモデルのベクトルのまま残ります。

```bash
docker exec rag-pgvector psql -U postgres -d rag -c "SELECT embed_model, count(*) FROM drag.document GROUP BY 1"
```

`ollama:bge-m3` の 1 行だけなら完了です。ほかの行が残っていれば、インデックスのログで原因を直してから作り直します。

**5. クエリサービスを起動し直し、比べる**

手順 1 と同じ評価をもう一度実行し、2 つの結果を `compare` で比べます(7 節「検索 · 回答の評価」)。`degraded` が 0 であることを先に確認します。

元に戻すときは、テスト用バックエンドで起動し直してから(2 節 ③)、手順 4 をもう一度行います。

### リランクのモデルだけを替えるとき

リランクは質問のたびに計算するので、**インデックスの作り直しは要りません**。替えるのは model-serving だけで、クエリサービス(8102)とインデックスサービス(8101)は起動したままで構いません。

**1. 替える前の数値を残す(リポジトリのルートで。比べる必要がなければ省略)**

```bash
python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-domain-analysis-ja.jsonl
```

**2. 今の埋め込みの設定を控える**

```bash
curl -s localhost:8000/health
```

`embed` の値を控えます。手順 3 で起動し直したあとも**同じ値でなければなりません** — 埋め込みが変わると、インデックスのベクトルと合わなくなります(`degraded` には出ません)。
テスト用の埋め込みで動かしているなら、手順 3 のコマンドの先頭に `MS_EMBED_BACKEND=hash` を付けたままにします。

**3. model-serving を起動し直す(今のものは Ctrl+C で止め、`model-serving/` の仮想環境で)**

```bash
pip install -r requirements-gpu.txt
```

```bash
uvicorn app.main:app --port 8000
```

`MS_RERANK_BACKEND` を付けなければ `bge-reranker-v2-m3` になります(`export` してある場合は `unset` します)。初回はモデル(約 2 GB)を Hugging Face から取得します。
取得したあとは `HF_HUB_OFFLINE=1` を先頭に付ければ、外部に接続せずに起動できます。GPU によっては、先に対応する PyTorch を入れる必要があります(`requirements-gpu.txt` のコメント)。
変えたいものだけを、コマンドの先頭に付けます:

| 変数 | 意味 |
|---|---|
| `MS_RERANK_BACKEND` | `cross-encoder`(デフォルト) · `lexical`(テスト用、単語の重なり) · `none`(リランクしない) |
| `MS_RERANK_MODEL` | Hugging Face のモデル名。デフォルトは `BAAI/bge-reranker-v2-m3`。別のモデルにする場合は、日本語に対応したものを選ぶ |
| `MS_RERANK_DEVICE` | `auto`(デフォルト、あれば GPU) · `cpu` · `cuda`。`cpu` は検索 1 回が約 19 秒かかる(12 コアで測定) — メモリが足りないときは先に下の 2 つを使う |
| `MS_RERANK_MAX_LENGTH` | リランクに渡す長さの上限(トークン、デフォルト 512)。長いチャンクは後ろが切られる。256 に縮めると、本文が後ろにあるチャンクが上位から外れ、110 問のうち 2 問で回答を拒否した(ドキュメント単位の指標には出ない)。VRAM を空けるなら `MS_RERANK_DTYPE=fp16` を使う |
| `MS_EMBED_DEVICE` | `auto`(デフォルト、Ollama に任せる) · `cpu`(Ollama に `num_gpu=0` を渡す)。LLM と bge-m3 が VRAM に一緒に載らないときは `cpu` — 質問 1 件の埋め込みは CPU でも約 0.02 秒の差 |
| `DR_LLM_KEEP_LOADED` | `1` がデフォルト。クエリサービスの起動時に LLM を載せ、下ろされないようにし、終了時に下ろす。GPU メモリ(`gemma4:12b` で約 7 GiB)を使い続けるので、GPU をほかの用途に使うときはサービスを止める。強制終了(`kill -9`)では下りない — `ollama ps` で確かめ、`ollama stop <モデル>` で下ろす。`0` にすると、LLM が下りたあとの最初の回答のたびに検索も約 7 秒止まりうる。載ったかは `/health` の `llm`(`loading` · `loaded` · `failed`)で見る |
| `MS_EMBED_NUM_THREAD` · `DR_LLM_NUM_THREAD` | 未設定がデフォルト(Ollama が物理コアの数を使う)。埋め込みを CPU で動かし、LLM の一部の層も CPU に残る構成で、それぞれが使う CPU スレッドの数。両方が全部のコアを使うと取り合って、どちらも遅くなる。物理コア 12 個の CPU では `DR_LLM_NUM_THREAD=6` で、回答と重なったときの検索の p50 が 302〜811 ms → 208 ms(experiments/05-llm-degradation)。LLM の設定なので、変えたら 8102 と 8104 を両方再起動する |
| `DR_LLM_NUM_GPU` | 未設定がデフォルト。LLM を GPU に載せる層の数。未設定なら Ollama が空き VRAM で決め、回答の文面と速さが読み込みごとに変わりうる。測定を比べるときは固定する。**リランカーなどと GPU を分け合うなら、運用でも固定して余裕を残す** — 未設定だと Ollama が空きいっぱいまで載せ、あとからリランカーのメモリが増えたときに LLM が `CUDA error: out of memory` で落ち、載せ直すあいだ検索も約 10 秒止まった(2026-12-30、12GB の GPU、47/49 層) |

**4. 切り替わったことを確認する**

```bash
curl -s -X POST localhost:8000/rerank -H 'Content-Type: application/json' -d '{"query":"返金","documents":["返金するとEntitlementのrevoked_atを埋める","トロフィーの一覧"]}'
```

手順 2 の `/health` をもう一度見て、`rerank` が替わり、`embed` が同じであることを確認します。上のコマンドで、1 つ目の文書(`index` 0)のスコアが高ければ動いています(テスト用の `lexical` は日本語の文を単語に分けられないので、どちらも 0 になります)。

止めていた間の質問は `degraded: [embedding, rerank]`(キーワード検索のみ)で返ります。起動し直したあと、30 秒ほどで自動的に戻ります(5 節のサーキットブレーカー)。

**5. 比べる**

手順 1 と同じ評価をもう一度実行し、`compare` で比べます(7 節「検索 · 回答の評価」)。`degraded` が 0 であることを先に確認します — ブレーカーが開いている間に測ると、リランクなしの数値になります。
変わるのは順位(`mrr` · `ndcg`)です。リランクはすでに見つかった候補を並べ替えるだけなので、候補に入っていないドキュメントは出てきません。
回答の `score` の値はモデルごとに尺度が違うので、替える前後の値どうしは比べられません。

元に戻すときは、前のコマンドで model-serving を起動し直すだけです。

## 9. 記録

| ロガー | 何を | 注意 |
|---|---|---|
| `audit.rag` | 誰がどのロールでどのドキュメントを受け取ったか | 質問の本文は記録しない |
| `audit.player` | 定型照会 · 通報の閲覧 · 画像の添付 · 閲覧 · 削除 · 判定 · 購入 · 返金 | 対象のユーザー名 · 社員番号が含まれる — アクセスを制限する |

どちらも stderr に出力されます。収集 · 保存期間は運用側で決めます。

## 10. 既知の制限

- 認証がありません。ヘッダーを付けるゲートウェイの背後でのみ使います。
- 決済ゲートウェイの契約(`payment_sandbox.py`)はこのリポジトリが決めたものです。実際のゲートウェイに合わせて `upstream.PaymentGateway` を書き換える必要があります。
- サブスクリプション · ウォレットチャージは販売しません。部分返金 · 返金期限のポリシーがありません。
- 措置の執行(利用停止)と異議申し立てがありません。判定で停止 · BAN を記録しても `players.status` は変わらず、そのプレイヤーは購入を続けられます。
  停止の期限を記録する列も、期限後に解除する処理もありません。措置を誰が適用し、誰が解除するかは決まっていません。
- 決済事業者の側で起きる返金 · チャージバックを受け取る口がありません。代金が戻っても、取引は `completed`、所有権は有効のまま残ります。
  気づいた場合は「返金」の手順で揃えますが、ゲートウェイが返金済みの請求への返金を受け付けることが前提です。
- 判定事例(`gns-reports`)は CS ロールにだけ見せます。ADMIN だけを持つ担当者が審査すると、事例があっても「類似の事例なし」と同じ表示になります。審査する担当者には CS ロールを付けます。
- この手順どおりに起動すると、審査アシスト · インデックスのサービスと `migrate` は DB の既定のユーザー(`postgres`)で動きます。専用の DB アカウントは `player_service` と `drag_reader` だけです。
- 返金でゲートウェイは成功し DB への記録に失敗した場合、それを見つける仕組みがありません(監査ログの返金の記録は成功後にしか書かれません)。
- スクリーンショットの読み取りは証拠の確認ではありません。加工された画像を見分けられず、読み間違えます。動画 · PNG と JPEG 以外の画像は扱いません。
  ウイルス検査もしません。
- 証拠画像の保存期間の日数は決まっていません(`DR_ATTACHMENT_RETENTION_DAYS` の既定は 0 = 期間では消さない)。画像を消しても、それを材料に AI が書いた提案の文章、人が書いた判定の根拠、DB のバックアップには内容が残りえます。
- 個人情報のマスクは形と名前の一覧で見分けられるものだけです。本名 · 詳しい住所 · SNS の ID は残ります([README.md](README.md) の「個人情報のマスク」)。
- 実際の埋め込みモデルと実際の LLM での測定は評価セット 2 つ(110 問)だけです。回答は拒否と引用だけを数え、文章の正しさは測っていません([README.md](README.md) の「検証状況」)。
