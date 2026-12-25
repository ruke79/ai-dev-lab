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
| `ops/` | 検索評価ツール(`tools/rag-eval.py`)、評価セット、質問スクリプト |
| `docker-compose.yml` | ローカル開発用の PostgreSQL + pgvector |

## 検証環境

実際のモデル(埋め込み・リランク・LLM)を動かして測定した PC の構成です(2026-12-25 時点)。遅延の数値はこの構成でのものです。

| 項目 | 内容 |
|---|---|
| CPU | AMD Ryzen 9 5900X(12 コア / 24 スレッド) |
| メモリ | 128GB |
| GPU | NVIDIA GeForce RTX 5070(VRAM 12GB)、ドライバー 580.196.07 |
| ストレージ | NVMe SSD 2TB(Samsung 9100 PRO) |
| OS | Ubuntu 24.04.5 LTS(カーネル 7.0.0) |
| Python | 3.12.3 |
| PyTorch | 2.11.0 + CUDA 12.8(`cu128`)、sentence-transformers 6.3.0 |
| Ollama | 0.40.21(`bge-m3`・`gemma4:12b`) |
| Docker | 29.10.2(`pgvector/pgvector:pg17`) |

VRAM 12GB を埋め込み・リランカー・LLM で分け合います。足りない場合はリランカーを CPU で動かします(`MS_RERANK_DEVICE=cpu`)。

## 注意

- サンプルデータ(タイトル・価格・通報事例・プレイヤー)はすべて架空のものです。実在のゲーム・サービス・人物とは関係ありません。
- 決済ゲートウェイはスタブです。実際の決済は行いません。
- 認証はありません。`User-Role`・`User-Id` ヘッダーを付けるゲートウェイの内側で使う前提です。
- テスト(pytest)と手順の確認は PostgreSQL 16 + pgvector とテスト用の埋め込みで行いました(数値は [domain-rag/README.md](domain-rag/README.md) の「検証状況」)。`docker-compose.yml` のイメージは PostgreSQL 17(`pgvector/pgvector:pg17`)で、実際のモデルでの測定はこちらで行っています。
- 実際の埋め込み・リランク(`bge-m3` + `bge-reranker-v2-m3`)での検索は 2026-12-25 に評価セット 2 つ(22 問)だけで測りました。テスト用バックエンドと比べて、設計ドキュメントの 13 問は MRR@10 が 0.72 → 0.96、recall@10 が 0.83 → 0.96、サンプルデータの 9 問は MRR@10 が 0.94 → 1.0 です。検索 1 回は p50 で約 0.7 秒かかります(テスト用は 12〜17ms)。質問数が少ないため、傾向の確認にとどまります。
- 実際の LLM(`gemma4:12b`)での回答の評価は、テスト用の埋め込みで設計ドキュメントの 13 問だけです。実際の埋め込みと組み合わせた回答の品質は未検証です。
- ドキュメント中のパスワードは開発用の例です。そのまま使わないでください。
