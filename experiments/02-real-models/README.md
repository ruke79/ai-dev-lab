# 実験 02 — 実際の埋め込み · リランク · LLM で、検索と回答はどれだけ正しいか

> 状態: **未実行** — 実行の道具だけがあります(2026-12-27)。GPU のあるマシン(RTX 5070 · Ollama)が必要で、クラウドの作業環境からは届きません。
> 下の手順を GPU マシンの端末で実行し、`runs/` をコミットすると、結果をここに書きます。

## 問い

CI(実験 00)が測っているのは「検索の配線が壊れていないか」で、埋め込みは意味を理解しないテスト用のものです。
実際のモデルに替えたとき、(1) 検索はどれだけ当たるか、(2) リランクはどれだけ効くか、(3) LLM の回答は答えのない質問を断れるか、引用は正しいか。

## 条件

| ラベル | 埋め込み | リランク | LLM |
|---|---|---|---|
| `embed-only` | Ollama `bge-m3`(1024 次元) | なし | — |
| `embed-rerank` | 同上 | `BAAI/bge-reranker-v2-m3` | — |
| `full` | 同上 | 同上 | Ollama `gemma4:12b`(`ASK=1`) |

質問は `ops/rag-eval/` の 2 つ(通報 · ストアのデータ 9 問、設計ドキュメント 13 問。答えのない質問を含む)。指標は実験 00 と同じ(hit@10 · recall@10 · MRR · nDCG、
回答は拒否率 · 答えのない質問を断った率 · 引用の適合率)。**22 問は少なく、1 問の当たり外れで数値が大きく動きます** — 条件の差は質問ごとの比較(`rag-eval.py compare`)で見ます。

## 実行のしかた(GPU マシンの端末で)

```bash
git clone https://github.com/ruke79/ai-dev-lab.git && cd ai-dev-lab && git checkout claude/charming-gauss-ba9f49
git clone https://github.com/ruke79/domain-analysis.git ../domain-analysis      # 設計ドキュメント(なければその評価は飛ばす)
docker compose up -d                                                             # PostgreSQL + pgvector
python3 -m venv .venv && . .venv/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/cu128             # RTX 5070 用。リランクを使わないなら不要
pip install -r model-serving/requirements-gpu.txt -r domain-rag/requirements.txt
ollama pull bge-m3 && ollama pull gemma4:12b

RERANK_BACKEND=none          experiments/02-real-models/run.sh embed-only
RERANK_BACKEND=cross-encoder experiments/02-real-models/run.sh embed-rerank
RERANK_BACKEND=cross-encoder ASK=1 experiments/02-real-models/run.sh full

python3 -I ops/tools/rag-eval.py compare experiments/02-real-models/runs/embed-only/gns.jsonl experiments/02-real-models/runs/embed-rerank/gns.jsonl
git add experiments/02-real-models/runs && git commit -m "Experiment 02: runs on the GPU host" && git push
```

`run.sh` は毎回データベース `rag_e02` を作り直し、設定(モデル · 次元 · GPU · コミット)を `runs/<ラベル>/config.json` に残します。
VRAM 12GB では、リランカーと LLM を同時に GPU に載せると足りなくなることがあります — そのときは `RERANK_DEVICE=cpu` を付けます。

仮想環境を `domain-rag/.venv` と `model-serving/.venv` に分けているときは、`PYTHON` と `MS_PYTHON` にそれぞれの python を指定します。

## 先にある測定

この実験の前に、別のブランチで同じ PC(RTX 5070)の測定があります。重なるので、結果を書くときに突き合わせます。

- `claude/domain-rag-followup-179816686528229` の README: `bge-m3` + `bge-reranker-v2-m3` での検索(2026-12-25、同じ 22 問)。MRR@10 は設計ドキュメント 0.96 · サンプルデータ 1.0。
  LLM(`gemma4:12b`)の回答はテスト用の埋め込みでの 13 問だけで、**実際の埋め込みと組み合わせた回答は未測定**。
- `claude/measure-real-models` の `ops/measure-real-models.sh`: 言い換えの質問 · 照会の選択も測る、より広い測定の道具。

## 確認済みのこと · まだのこと

- `run.sh` の流れ(データベースの作り直し → 起動 → インデックス → 2 つの評価 → 結果の保存)は、テスト用バックエンド(`EMBED_BACKEND=hash EMBED_DIM=256 RERANK_BACKEND=lexical`)で
  最後まで動くことを確かめました。
- **`run.sh` は実際のモデルでは一度も動かしていません。** Ollama の埋め込み · cross-encoder の読み込み · `ASK=1` の経路は、GPU マシンで初めて通ります。
