# ai-dev-lab

AI を業務に組み込むための実験リポジトリです。

## domain-rag — ドメイン分析の設計に基づく RAG (Python)

[ruke79/domain-analysis](https://github.com/ruke79/domain-analysis) の設計ドキュメントと、その設計案どおりに作ったドメインデータベース
(ゲーム&ネットワークサービスのプレイヤー/サービスドメイン)に質問して答えるシステムです。

| 段階 | 内容 |
|---|---|
| 1 設計ドキュメント RAG | 設計ドキュメント(Markdown)を検索して、引用付きで答える |
| 2 ドメインデータ RAG | タイトル・ストア商品・通報の判定事例を DB のビューからインデックス化 |
| 3 定型照会の結合 | プレイヤー1人のデータ(所有権・決済など)を決められた SQL で照会し、ドキュメントと合わせて答える |
| 4 通報審査アシスト | 類似の判定事例を根拠に AI が提案し、担当者が判定する |
| 5 購入 → 所有権付与 | 購入・返金の書き込み API |

- 説明: [domain-rag/README.md](domain-rag/README.md)
- 運用手順(ランブック): [domain-rag/RUNBOOK.md](domain-rag/RUNBOOK.md)

## 構成

| ディレクトリ | 内容 |
|---|---|
| `domain-rag/` | FastAPI サービス(インデックス作成・質問応答・player・通報審査)とテスト |
| `model-serving/` | 埋め込み・リランクのサーバー(GPU なしで動くテスト用バックエンド付き) |
| `ops/` | 実モデルでの測定(`measure-real-models.sh`)、検索・回答の評価(`tools/rag-eval.py`)、照会選択の評価(`tools/router-eval.py`)、評価セット、CI のスモーク(`ci/eval-smoke.sh`)、質問スクリプト |
| `experiments/` | 測って確かめた記録 — 1 つの問いにつき 1 フォルダー([一覧](experiments/README.md)) |
| `docker-compose.yml` | ローカル開発用の PostgreSQL + pgvector |

## CI

プルリクエストごとに、テスト(model-serving · domain-rag · 評価ツール)と**検索評価のゲート**を実行します。
ゲートは、テスト用バックエンドでサンプルデータをインデックスして評価し、基準値(`ops/rag-eval/baseline-ci-gns.json`)より下がれば失敗します
([実験 00](experiments/00-ci-baseline/README.md))。実際のモデルの品質を測るものではありません。

## 注意

- サンプルデータ(タイトル・価格・通報事例・プレイヤー)はすべて架空のものです。実在のゲーム・サービス・人物とは関係ありません。
- 決済ゲートウェイはスタブです。実際の決済は行いません。
- 認証はありません。`User-Role`・`User-Id` ヘッダーを付けるゲートウェイの内側で使う前提です。
- 検証は PostgreSQL 16 + pgvector、テスト用の埋め込み、スタブの LLM で行いました。実際の埋め込みモデル・LLM での回答品質は未検証です。
- ドキュメント中のパスワードは開発用の例です。そのまま使わないでください。
