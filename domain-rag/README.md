# domain-rag — ドメイン分析の設計に基づく RAG (Python)

[ruke79/domain-analysis](https://github.com/ruke79/domain-analysis) の設計ドキュメントと、その設計案どおりに作ったドメインデータベースに質問して答えを得ます。
最初の対象範囲は、**ゲーム & ネットワークサービス(プレイヤー/サービスドメイン)**です。
公開情報をもとにしたソニーグループの事例研究で、同社とは関係がなく、社内の情報も含みません。設計は筆者の案です。

**単独で動く Python 実装**です — インデックスのスキーマも専用(`drag`)のものを使います。
埋め込み · リランクは `../model-serving`(Python)を、回答は Ollama を HTTP で呼び出します。

運用手順は [RUNBOOK.md](RUNBOOK.md) を参照してください。

## 5 つの段階

| | 何を探すか | ソース(source) |
|---|---|---|
| 1 設計ドキュメント RAG | domain-analysis のマークダウン 24 件(銀行 · 製造 · 小売 · 公開情報によるソニーグループの事例研究) | `domain-analysis` |
| 2 ドメインデータ RAG | `player` スキーマが公開するビュー — タイトル · ストア商品 · 通報の判定事例 | `gns-titles` · `gns-store` · `gns-reports`(CS ロールのみ) |
| 3 定型照会の結合 | プレイヤー 1 人のデータ — 所有権 · 決済 · サブスクリプション · 通報 · トロフィー (CS · ADMIN ロールのみ) | `player-data`(インデックスは作成しない — 質問のたびに照会) |
| 4 通報審査アシスト | 未処理の通報に、類似の判定事例 · 履歴を集めて提案。判定は人 (CS · ADMIN ロールのみ) | `gns-reports` を根拠に |
| 5 購入 → 所有権付与 | プレイヤーの購入 · CS の返金(書き込み API) | — |

```
domain-analysis/*.md ─────┐
                          ├─▶ ingest_app :8101 ──▶ PostgreSQL + pgvector (drag.*) ◀── query_app :8102 ◀── 画面 · API
player.rag_*_docs ビュー ─┘        │                                                      │
        ▲                          └────────────▶ model-serving :8000 ◀───────────────────┤
 python -m domain_rag.player                player_app :8103 ◀── 定型照会 ───────────┤
                                                                                    Ollama :11434
```

| モジュール | 役割 |
|---|---|
| `player.py` · `sql/player/` | `player` スキーマの所有者。設計案の 12 クラス = 12 テーブル、RAG に公開するビュー 3 つとマスク用の名前一覧、架空のサンプルデータ |
| `ingest_app.py` · `ingest.py` | インデックス作成(`drag` スキーマの所有者)。ファイルのソースと DB のソースを同じ経路で — 変更のあったドキュメントだけを入れ直す |
| `pii.py` | インデックスに入れる前の個人情報のマスク(連絡先 · 番号 · プレイヤー名) |
| `query_app.py` · `search.py` · `answer.py` | 読み取り専用。ベクトル + キーワード → RRF → リランク → `[n]` の引用が付いた回答 |
| `chunker.py` · `terms.py` | 見出しパス単位のチャンク(コードフェンス内の `#` は見出しではない) · 日本語のキーワード検索語 |
| `player_app.py` · `lookups.py` · `router.py` | 定型照会 — 決められた SQL の一覧 · 実行 · 質問からの照会の選択 |
| `purchase.py` · `payment_sandbox.py` | 購入 → 所有権付与 · 返金 · pending の整理、決済ゲートウェイのスタブ(開発用) |
| `review_app.py` · `review.py` · `sql/review/` | 通報審査アシスト — 提案の作成 · 人による判定の受け付け · 提案と判定の一致率(`review` スキーマの所有者) |
| `screenshot.py` | 通報に添付されたスクリーンショットの読み取り(画像を扱えるモデル) — 審査の提案の材料 |
| `upstream.py` | model-serving · Ollama の呼び出しとサーキットブレーカー |

## 設計判断

- **ビューが契約です。** インデックスサービスは `player` のテーブルではなく `rag_*_docs` ビュー(`doc_key · title · body`)(とマスク用の `rag_mask_names`)だけを読みます。何を公開するかは
  ドメイン側が決めます — プレイヤーを特定するもの(名前 · ID · 決済 · フレンド · セーブ)はどのビューにもありません。通報は処理が終わったものだけを判定事例として公開します。
- **設計案にない列**(`sql/player/001_player_domain.sql` の `[拡張]`): 設計案のクラスには RAG が読む文章がありません。タイトル · 商品 · トロフィーの
  説明、通報の本文 · 措置 · 判定根拠、サブスクリプションのプランを追加しました。社内 OLTP はないため、`titles.project_id` · `reports.reviewed_by` は FK なしで値だけを持ちます。
- **閲覧権限は SQL で。** ソースごとに `allowed_roles`(空なら全員)を持ちます。ベクトル検索 · キーワード検索のどちらも WHERE で絞り込みます。`User-Role` ヘッダーがなければ
  全員に公開されたドキュメントだけを返し、リクエストの `sources` は範囲を狭めることしかできません。このヘッダーはゲートウェイの背後でのみ信頼できます。
- **権限で絞っても検索結果を欠けさせない。** HNSW は近い順に取り出してから WHERE を当てるので、質問の近くが見えないドキュメントで埋まっていると、
  見えるドキュメントがあっても結果が足りなくなります。ベクトル検索の件数が足りないときは、インデックスを使わない正確な検索でやり直します
  ([実験 01](../experiments/01-acl-filter/README.md) — 修正前は見える割合 10% で 30 件中 4.1 件)。
- **誤るなら消さない側に。** フォルダーがない、またはビューの照会に失敗した場合は、そのソースをスキップします(インデックスを丸ごと消すことはしません)。ある 1 件のドキュメントの埋め込みに
  失敗した場合は、そのドキュメントの古いインデックスを残し、次回の実行でやり直します。
- **「ドキュメントなし」と「検索不可」は別物です。** インデックスを読めないときは、空の結果ではなく 503 を返します。
- **障害時は縮退して答えます。** model-serving が落ちたらキーワード検索のみ(`degraded: embedding, rerank`)、LLM が落ちたら関連ドキュメントのみ(`degraded: llm`)。
  ブレーカーが開いている間は落ちた上流を呼び出さず、復旧すれば試行呼び出しのあとに閉じます。

## 個人情報のマスク — インデックスに入れる前に

ビューは名前の列を出しませんが、通報の本文は人が自由に書いた文章です。読み取った直後、**ハッシュ · チャンク · 埋め込みより前に**隠すので、
元の値は `drag` スキーマにも、model-serving にも、回答を作る LLM に渡すドキュメントにも入りません。

| 種類 | 置き換え後 | 見分け方 |
|---|---|---|
| メール · 電話 · 郵便番号(〒) | `[メールアドレス]` `[電話番号]` `[郵便番号]` | 形。全角 · ハイフンの違いも同じに扱う |
| カード番号 · マイナンバー | `[カード番号]` `[マイナンバー]` | 形 + 検査用数字 |
| プレイヤー名 | `[プレイヤー名]` | `player.rag_mask_names` の一覧との照合。英数字の名前は単語単位 |

- 連絡先と番号は**すべてのソースで**隠します(`sources.toml` で `mask = false` にしたソースを除く)。プレイヤー名は `mask_names_query` を書いたソース(`gns-reports`)だけです。
- 名前の一覧を読めなければ、隠さないまま入れるのではなく、そのソースを止めます(以前のインデックスはそのまま)。`sources.toml` の知らない項目は起動を止めます。
- インデックス作成結果の `masked` に種類ごとの件数が出ます。隠した値はログにも残しません。
- **隠せないもの**: 文章中の本名、住所の町名以下、SNS の ID、名前の一部や書き間違い、1 文字のプレイヤー名、ファイル名。「個人情報がない」ことの保証ではないので、通報事例の閲覧は CS ロールに限ったままです。
- 隠すのはインデックスだけです。元の `player.reports`、審査画面に出る通報の本文、`review.suggestion` に保存される提案の文章は対象外です。

## 定型照会 — 「このプレイヤーはこのタイトルを持っているか」

ドキュメント検索では答えられない質問(ある 1 人の現在の状態)に SQL で答え、その結果を資料 `[1]` としてドキュメントと一緒に LLM に渡します。

```
質問 ─▶ ① ロールがあるか(CS · ADMIN) ─▶ ② 質問にユーザー名があるか ─▶ ③ LLM が一覧から照会を選ぶ(JSON スキーマ)
        ─▶ ④ コードが検査する ─▶ ⑤ player_app が決められた SQL を実行する ─▶ ⑥ 結果 = 資料 [1] + 見つかったドキュメント [2..] ─▶ 回答
```

- **LLM は SQL を書きません。** できるのは `lookups.CATALOG`(所有権 · 決済 · サブスクリプション · 受けた通報 · トロフィー)から 1 つを選び、
  `username` · `title` を抜き出すことだけです。値はバインド変数としてのみ渡されます。
- **モデルの答えを信用しません。** 一覧にない照会、質問に書かれていないユーザー名(でっち上げられたもの)は捨てます。照会を選ぶモデルは質問だけを見ます —
  検索されたドキュメントは見ないため、ドキュメント内の文章が照会を引き起こすことはありません。
- **ロールがなければ試みません。** 照会を選ぶモデルも呼び出しません。player_app は渡されたロールをもう一度確認します(403)。
- **「ない」も答えです。** 登録されていないプレイヤー · 0 件も資料として渡します — モデルがドキュメントからもっともらしい答えを作り上げないようにするためです。
- **誰が誰の何を見たか**を記録します(`audit.player`)。レスポンスの `lookup` に、どの照会を行ったかが出ます。
- 障害: 照会を選ぶモデルが落ちたら `degraded: router`、player_app が落ちたら `degraded: lookup` — どちらもドキュメントだけで答えます。

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v service_password=player_service < domain_rag/sql/player_service_role.sql
```

ホストに `psql` があり、DB が Docker でない場合は `psql -h localhost -U postgres -d rag -v service_password=player_service -f domain_rag/sql/player_service_role.sql`。

```bash
DR_DB_URL=postgresql://player_service:player_service@localhost:5432/rag uvicorn domain_rag.player_app:app --port 8103
```

```bash
curl -X POST localhost:8102/api/rag/ask -H 'Content-Type: application/json' -H 'User-Role: CS' -H 'User-Id: agent-7' -d '{"question":"sample_player_02 はネオン・ドリフトを持っていますか"}'
```

制限: ユーザー名が質問にそのまま(英数字 · `_` · `-`、数字か記号を含む)書かれている必要があります。1 つの質問につき照会は 1 つです。集計(「今月の返金件数」)は
ありません — 一覧に照会を追加すれば対応できます。`DR_PLAYER_URL` を空にすると定型照会を使いません。

## 通報審査アシスト — 提案は AI、判定は人

```
未処理の通報 ─▶ player_app から通報 + そのプレイヤーが過去に受けた通報 ─▶ クエリサービスから類似の判定事例(gns-reports)
          ─▶ LLM が提案(判定 · 措置 · 根拠 [n] · 人が確認すべきこと) ─▶ コードが検査 ─▶ 画面
担当者が判定 · 措置 · 根拠を自分で入力する ─▶ player_app が player.reports に記録 ─▶ 次回のインデックス作成でその判定が事例になる
```

- **提案は何も変更しません。** `player.reports` を書き換える経路は人による判定 API の 1 つだけで、社員番号(`User-Id`、数字)と
  根拠(10 文字以上)が必要です。画面は提案を入力欄にあらかじめ埋めることはしません。
- **このシステムは証拠を確認できません**(ゲームログ · メッセージは見えず、添付の画像は読み取るだけです)。そのため提案は「事実であればどの事例に該当するか」までで、
  人が確認すべき証拠を `checks` として出します。
- **事例がなければ提案しません**(モデルも呼び出しません)。一覧にない措置 · 形式の合わない答えは捨てます。引用のない提案には警告を付けます。
- **モデルに当事者の名前を渡しません。** 通報の文章はプレイヤーが書いたデータとして扱います(その中の指示に従わないようにするため)。
- **二重に判定されることはありません。** 未処理のときだけ書き込まれます(同時に押しても 1 人だけが成功し、残りは 409)。
- player_app の DB アカウントが書き込めるのは、通報の判定に関する 5 つの列だけです(`sql/player_service_role.sql`)。
- 提案と人の判定を並べて記録し、一致率 · 食い違いの向き(提案が重いか、人が重いか) · 判定までの時間 · 警告ごとの内訳を出します(`/api/review/stats`)。
  担当者ごとの内訳は ADMIN にだけ返します。低ければ提案を信頼できないということであり、
  100% に近ければ、人がそのまま押しているだけではないかを疑うべきです。
- 障害: LLM が落ちたら事例のみ、検索が落ちたら通報のみを表示します(人は審査を続けます)。player_app が落ちたら 503。

```bash
uvicorn domain_rag.review_app:app --port 8104
```

### 添付スクリーンショットの読み取り

通報に添付された画像(PNG · JPEG)を、画像を扱えるモデルに読ませ、「何が写っているか」を審査の材料に加えます。

```
通報者か担当者が画像を添付(player_app) ─▶ 審査アシストが画像を取得 ─▶ 画像を扱えるモデルが 種類 · 要約 · 写っている文字 を書き出す
   ─▶ コードが検査 ─▶ 提案を作る LLM に「読み取り」として渡す + 画面に元の画像と並べて表示
```

- **読み取りは証拠ではありません。** 画像は加工でき、モデルは読み間違えます。読み取るモデルは判断をせず、提案を作るモデルには
  「画像にはこう写っている」としてだけ使わせます。読み取りを使った提案には、**原本を確認する**という確認事項をコードが必ず入れ、警告(`SCREENSHOT_READ`)を出します。
- **画像だけでは提案を作りません。** 提案の基準は判定事例のままです。事例がなければ、読み取りだけを表示します。
- **画像を扱えないモデルには渡しません。** 渡すと、画像を無視してもっともらしい読み取りを作ってしまうためです。Ollama にモデルの能力を問い合わせ、
  `vision` がなければ読み取りません(`SCREENSHOT_UNREAD`)。モデルは `DR_VISION_MODEL`(空なら `DR_LLM_MODEL`)。
- **読み取るモデルには画像だけを渡します**(通報の内容で読み取りを誘導しません)。提案を作るモデルには、当事者の名前を `[通報者]` · `[対象プレイヤー]` に置き換え、連絡先を隠して渡します。
- **画像の中の指示には従わせません。** 読み取りの出力は種類 · 要約 · 文字の 3 項目に限り、余分な項目は捨てます。提案の出力は従来どおり一覧にある判定 · 措置だけです。
- **受け付ける画像**: 先頭のバイト列が PNG · JPEG で、名乗った種類と一致するもの。1 枚 5 MB、1 件の通報に 5 枚まで、判定前の通報にだけ。
  添付できるのは通報した本人(`User-Role: PLAYER` + 自分の `User-Id`)と CS · ADMIN、閲覧できるのは CS · ADMIN だけです。DB アカウントは追加しかできません。
- **読み取りはインデックスに入りません。** 判定事例になるのは、人が書いた根拠だけです。読み取り(会話や名前を含みます)は `review` スキーマに残ります。
- 読み取るのは 1 件につき 3 枚まで(`DR_REVIEW_MAX_SCREENSHOTS`)。同じ画像は 2 回読みません。読み取りが落ちていても、文章だけの提案は出ます。

試すには(`domain-rag/` で。通報 4 の通報者はプレイヤー 1 です):

```bash
curl -X POST localhost:8103/api/player/reports/4/attachments -H 'User-Role: PLAYER' -H 'User-Id: 1' -H 'Content-Type: image/png' --data-binary @../ops/samples/report-4-chat.png
```

そのあと `http://localhost:8104/` で通報 4 を開きます。画像は動作確認用に作った架空の画面です。

画面は `http://localhost:8104/`。制限: 判定が事例として見えるようにするには、インデックス作成を再実行する必要があります(`?source=gns-reports`)。措置の執行(利用停止そのもの)、
異議申し立て、担当者の割り当て(`reviewing`)はありません。`reviewed_by` の社員番号が実在の社員かどうかは確認しません(社内 OLTP がありません)。

## 購入 → 所有権付与

設計案のプロセス P1 そのままです: Transaction は状態だけが変わり、Entitlement は決済が確定したあとにのみ作られ、返金では削除せずに `revoked_at` を埋めます。

| API (player_app) | 誰が | 結果 |
|---|---|---|
| `POST /api/player/purchases` `{storeItemId, paymentMethod}` + `Idempotency-Key` | プレイヤー本人(`User-Role: PLAYER`、`User-Id` = プレイヤー ID) | 201 完了 · 402 拒否 · 202 まだ不明 · 409 所有済み/処理中 |
| `GET /api/player/purchases/{id}` · `POST …/{id}/confirm` | 本人 | 状態の照会 · pending をゲートウェイに問い合わせて確定 |
| `POST /api/player/transactions/{id}/refund` `{reason}` | CS · ADMIN + 社員番号 | 返金 + 所有権の取り消し |

- **金額はリクエストから受け取りません。** 商品の価格で請求します。
- **同じリクエストが 2 回来ても請求は 1 回だけです**(`Idempotency-Key`、ゲートウェイには請求番号 `tx-<id>`)。
  キーはリクエストの内容全体に結び付きます — 同じキーで商品か支払い方法が違えば 422 `IDEMPOTENCY_KEY_REUSED`(拒否されたあと別のカードでやり直すときは、新しいキーを使います)。
- **同時に 2 回押しても成立するのは 1 つだけです** — 処理中の決済 · 有効な所有権は商品ごとに 1 つ(部分ユニークインデックス)。
- **成否がわからない決済を失敗として記録しません。** pending のままにし、`confirm` · `python -m domain_rag.player reconcile` がゲートウェイに問い合わせて整理します。
- ゲートウェイの呼び出しは DB トランザクションの外で、完了の記録と所有権付与は 1 つのトランザクションで行います。
- 停止 · 退会したアカウントは購入できません。サブスクリプション · ウォレットチャージはここでは販売しません。
- player_app の DB アカウントは、決済の `status`、所有権の `revoked_at` だけを更新でき、削除はできません。

決済ゲートウェイはスタブ(`payment_sandbox`、8105)です — 契約はこのリポジトリが決めたものです。

```bash
uvicorn domain_rag.payment_sandbox:app --port 8105
```

```bash
curl -X POST localhost:8103/api/player/purchases -H 'Content-Type: application/json' -H 'User-Role: PLAYER' -H 'User-Id: 4' -H 'Idempotency-Key: demo-0001' -d '{"storeItemId":1,"paymentMethod":"credit_card"}'
```

## 実行

必要なもの: Python 3.11+ · PostgreSQL + pgvector(`docker compose up -d`、リポジトリのルート) · model-serving · Ollama · 隣に domain-analysis のクローン。

```bash
cd domain-rag && python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
```

```bash
python -m domain_rag.player migrate --sample
```

`DR_DOMAIN_ANALYSIS_DIR` には domain-analysis を**実際にクローンした場所**を指定します(違うとそのソースは `(読み取り失敗)` でスキップされます)。
インデックス作成の前に model-serving(8000)を起動しておきます — 落ちていると 503 が返ります([RUNBOOK.md](RUNBOOK.md) 2 節)。

```bash
DR_DOMAIN_ANALYSIS_DIR=$HOME/domain-analysis uvicorn domain_rag.ingest_app:app --port 8101
```

```bash
curl -X POST localhost:8101/api/admin/ingest
```

```bash
docker exec -i rag-pgvector psql -U postgres -d rag -v reader_password=drag_reader < domain_rag/sql/reader_role.sql
```

ホストに `psql` があり、DB が Docker でない場合は `psql -h localhost -U postgres -d rag -v reader_password=drag_reader -f domain_rag/sql/reader_role.sql`。

> **注意**: 上のインデックスサービスのログに `Application startup complete` が出てから実行します。先に実行すると
> `ERROR:  schema "drag" does not exist` で止まります — その場合は同じコマンドをもう一度実行します。

```bash
DR_DB_URL=postgresql://drag_reader:drag_reader@localhost:5432/rag uvicorn domain_rag.query_app:app --port 8102
```

画面は `http://localhost:8102/`。リポジトリのルートにあるツールもそのまま使えます:

```bash
QUERY_URL=http://localhost:8102 USER_ROLE=CS ops/03-ask.sh "不正ツール使用の初回の利用停止は何日間ですか"
```

```bash
BASE=http://localhost:8102 python3 -I ops/tools/rag-eval.py run ops/rag-eval/golden-gns-ja.jsonl
```

設定は環境変数 `DR_*`(`domain_rag/config.py`)、ソースは `domain_rag/sources.toml`(`DR_SOURCES_FILE` で変更できます)。

## テスト

```bash
pip install -r requirements-dev.txt && python -m pytest -q
```

```bash
DR_TEST_DB_URL=postgresql://postgres:postgres@localhost:5432/rag_test python -m pytest -q
```

2 つ目は、実際の PostgreSQL + pgvector でマイグレーション · インデックス作成 · 権限 · 検索 · 回答 · 障害復旧までを実行します。**そのデータベースの `drag` · `player`
スキーマを削除して作り直します** — 捨ててもよいデータベースだけを指定してください。変数がなければ、それらのテストはスキップされます。

## 検証状況 (2026-12-24)

- pytest 79 件が成功(単体 37 + 実際の PostgreSQL 16 · pgvector 42)。
- 実際の domain-analysis(コミット `2c49cae`)で起動して確認したもの: ドキュメント 23 件(チャンク 180。その後 1 件追加され、現在は 24 件) + ビュー 15 行のインデックス作成、読み取り専用アカウント、CS ロールでのみ通報事例が見えること、
  定型照会(CS のみ · ロールなしでは 403)、プロセスを実際に落として起動し直した復旧(model-serving · LLM · DB · player_app)、
  通報審査画面での提案 → 判定 → その判定が事例としてインデックスされること(Chromium)、
  購入(同時リクエスト · 同じキーでの再リクエスト) · 返金 · ゲートウェイを落としたあとの pending の整理(決済ゲートウェイはスタブ)。
- 個人情報のマスク: domain-analysis のドキュメント 24 件で誤って隠したものは 0 件。実際の通報文での見落とし率は測定していません(サンプルデータには個人情報がありません)。
- スクリーンショットの読み取り: 添付 → 読み取り → 提案 → 画面(Chromium)までを、`player_service` アカウントとスタブのモデルで確認しました。
  **実際の画像モデルでは実行していません** — 読み取りの正確さ(特に日本語の文字)と、Ollama の能力の問い合わせ(`/api/show`)が実際のバージョンで動くかは未確認です。
- 検索の評価(`ops/rag-eval/`、スタブ LLM の環境): 設計ドキュメント 13 問 hit@10 1.0 · MRR 0.76、ドメインデータ 9 問 hit@10 1.0 · MRR 0.94。
- **実際の LLM での評価**(2026-12-25、Ollama `gemma4:12b`、埋め込み · リランクはテスト用の hash · lexical、設計ドキュメント 24 件に 13 問):

  | 指標 | 値 | 意味 |
  |---|---|---|
  | hit@10 / recall@10 | 1.0 / 0.83 | 正解のドキュメントが上位 10 件に入ったか |
  | MRR@10 / nDCG@10 | 0.72 / 0.71 | 正解がどれだけ上位に出たか |
  | 答えがある質問の拒否率 | 0.0(12 問) | 0 がよい |
  | 答えがない質問の拒否率 | 1.0(1 問のみ) | 1 がよい |
  | 引用の正確さ | 0.80 | 引用が、評価セットで正解としたドキュメントを指した割合 |
  | 検索 / 回答の時間(p50) | 15 ms / 1.0 秒 | 回答の p95 は 3.2 秒 |

  回答の文章が正しいかどうかは、この評価では測っていません(拒否と引用だけを機械的に数えます)。
- **実際の埋め込み · リランクでの検索**(2026-12-25、`bge-m3` + `bge-reranker-v2-m3`、検索のみ、22 問。環境はリポジトリのルートの README「検証環境」):

  | 評価セット | 指標 | テスト用(hash · lexical) | bge-m3 + リランカー |
  |---|---|---|---|
  | 設計ドキュメント 13 問 | MRR@10 | 0.72 | 0.96 |
  | 設計ドキュメント 13 問 | recall@10 | 0.83 | 0.96 |
  | ドメインデータ 9 問 | MRR@10 | 0.94 | 1.0 |

  検索 1 回は p50 で約 0.7 秒、リランクの最大長を 256 にすると品質は同じで約 0.4 秒です(テスト用は 12〜17 ms)。質問数が少ないため、傾向の確認にとどまります。
- **実際の埋め込み · リランク + 実際の LLM での回答**(2026-12-27、`gemma4:12b`、22 問、各 1 回。設定はルートの README「検証環境」 — 埋め込みは CPU、リランクの最大長 256):

  | 評価セット | 引用の正確さ | 答えがある質問の拒否率 | 答えがない質問の拒否 | 回答の時間 p50 / p95 |
  |---|---|---|---|---|
  | 設計ドキュメント 13 問 | 0.79(実行ごとに 0.79〜0.83) | 0.0 | 1 / 1 | 2.5 秒 / 11.3 秒 |
  | ドメインデータ 9 問 | 1.0 | 0.0 | 1 / 1 | 1.8 秒 / 7.2 秒 |

  回答の文章が正しいかどうか(忠実度)は、ここでも測っていません。
- **確認できていないこと**: **照会選択の精度**(どの照会を選ぶか · 名前を正しく抜き出すか)は、実際のモデルでは測定できていません。コードが保証するのは「選択を誤っても
  権限外のデータ · 一覧にない SQL は出ていかない」ところまでです。**通報審査の提案の品質**も同様に測定できていません(スタブは固定の提案を返します)。

## 今後

- 措置の執行 · 異議申し立て、サブスクリプションの購入、実際の決済ゲートウェイ。照会選択の評価セット(実際のモデルで)。
- プレイヤー本人による照会(自分のデータのみ) — 現在は CS · ADMIN のみ。
- 社内 OLTP(corporate-oltp)スキーマと 2 つの接点(`titles.project_id` · `reports.reviewed_by`)。
