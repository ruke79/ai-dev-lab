# 実験 02 — 実際の埋め込み · リランク · LLM で、検索と回答はどれだけ正しいか

> 状態: **実行済み**(2026-12-27、RTX 5070 · Ollama 0.40.21 · コミット `f506725`)。各条件 1 回ずつ。

## 結果

| 条件 | 質問 | hit@10 | recall@10 | MRR@10 | nDCG@10 | 検索 p50 |
|---|---|---:|---:|---:|---:|---:|
| `embed-only` | ストア · 通報 | 1.000 | 1.000 | 0.938 | 0.954 | 23 ms |
| `embed-rerank`(GPU) | ストア · 通報 | 1.000 | 1.000 | 1.000 | 1.000 | 740 ms |
| `embed-only` | 設計ドキュメント | 1.000 | 0.963 | 0.917 | 0.892 | 20 ms |
| `embed-rerank`(GPU) | 設計ドキュメント | 1.000 | 0.963 | 0.958 | 0.941 | 742 ms |

採点の対象は、答えのある質問(8 問と 12 問)です。`full` · `full-gpu` · `full-gpu-free` の検索の指標は `embed-rerank` と同じでした。

| `full` の回答(`gemma4:12b`) | ストア · 通報 9 問 | 設計ドキュメント 13 問 |
|---|---:|---:|
| 答えのある質問を断った率 | 0.0 | 0.0 |
| 答えのない質問を断った率 | 0.0(1 問 — 下の 2) | 1.0(1 問) |
| 引用の適合率 | 1.0 | 0.8(下の 3) |
| 回答の時間 p50 / p95(リランクは CPU) | 27.4 秒 / 37.0 秒 | 28.6 秒 / 45.9 秒 |

### 読み取れること

1. **リランクの効果は小さく、時間は約 35 倍。** 埋め込みだけで、20 問すべてで正解の資料が少なくとも 1 つ 10 件以内に入っています。最初の正解の順位が変わったのは 4 問で、
   3 問(`gns-02` · `da-ps-05` · `da-bk-02`)が 2 位 → 1 位、1 問(`da-bk-01`)が 1 位 → 2 位です。この質問セットは埋め込みだけでほぼ満点なので、
   リランクの価値を測るには、もっと難しい質問(言い換え · 似た資料が多いもの)が要ります。
2. **「断れなかった 1 問」は、モデルの失敗ではなく評価の条件の問題。** `gns-acl-01` は「通報の記録を見られないロールでは答えがない」質問です。
   `run.sh` は CS ロールで聞いているので、記録は見えてよく、「7日間です」という回答は記録のとおりです。閲覧権限のない場合に断れるかは、**この実行では測っていません**。
   本当に答えのない質問は `da-none-01` の 1 問だけで、断る力についてはほとんど何も言えません。
3. **引用の適合率 0.8 は、正解データが狭いため。** 不適合とされた引用は 25 件中 5 件です(`da-ps-02` · `da-ps-03` · `da-so-01` · `da-bk-01` · `da-bk-02` に 1 件ずつ)。
   原文を読むと、5 件とも引用した文の根拠が書かれていました。正解データに載っていない別の資料にも、同じことが書いてあったということです。
4. **回答 22 件を原文と突き合わせ、誤りは見つかりませんでした。** 21 件は原文に沿った内容、1 件は正しい拒否です。採点は開発を手伝った AI が原文を見ながら 1 回行ったもので、
   人の確認はまだです。

### リランカーと LLM を同じ GPU に載せる(`full-gpu`)

`RERANK_DEVICE` を外して、リランクも GPU で動かした条件です(同じ日、1 回)。

| 中央値(p50) | `full`(リランクは CPU) | `full-gpu` |
|---|---:|---:|
| 検索: ストア · 通報 / 設計ドキュメント | 23.0 秒 / 21.1 秒 | 3.9 秒 / 4.0 秒 |
| 回答: ストア · 通報 / 設計ドキュメント | 27.4 秒 / 28.6 秒 | 11.5 秒 / 15.5 秒 |
| 回答 p95(設計ドキュメント) | 45.9 秒 | 43.6 秒 |
| GPU に載った LLM の層(49 層中) | 26〜31 | **3〜4** |

- メモリ不足で止まることはなく、回答の中央値は約半分になりました。品質の指標は同じです。回答 22 件のうち 17 件は一字一句同じで、残る 5 件も言い回しの違いだけで、内容の誤りは見つかりませんでした。
- **ただし「GPU に収まった」のではありません。** Ollama のログでは、LLM のほとんどの層が CPU に回っています。長い回答ほど遅く、`da-bk-02` は 43.6 秒で CPU リランクのときとほぼ同じです。
- **検索が 0.74 秒ではなく約 4 秒なのは、モデルの入れ替えのため。** 空きが足りず、Ollama は質問のたびに `bge-m3` と `gemma4:12b` を入れ替えていました(22 問で退避 43 回、`full` でも同じ)。
  この測定は 1 問ごとに検索と回答を交互に呼ぶので、入れ替えが毎回起きます。
- **測定中、別の何かが GPU のメモリを約 5 GiB 使っていた可能性が高い。** `full` ではリランカーが GPU にいないのに、LLM に使える空きは 11.5 GiB 中 約 6 GiB でした。

### GPU の空きを増やして測り直す(`full-gpu-free`)

GPU のメモリを空けてからの再測定です(同じ日、1 回)。設定は `full-gpu` と同じです。何を止めたかは記録していません。

| 中央値(p50) | `full-gpu` | `full-gpu-free` |
|---|---:|---:|
| 検索: ストア · 通報 / 設計ドキュメント | 3.9 秒 / 4.0 秒 | 3.9 秒 / 3.6 秒 |
| 回答: ストア · 通報 / 設計ドキュメント | 11.5 秒 / 15.5 秒 | 9.6 秒 / 12.8 秒 |
| 回答 p95(設計ドキュメント) | 43.6 秒 | 33.0 秒 |
| LLM に使える空き(リランカーを載せたあと) | 約 2.5 GiB | 約 3.6 GiB |
| GPU に載った LLM の層(49 層中) | 3〜4 | 11〜12 |

- 空きは約 1 GiB 増え、回答は 2 割前後速くなりました。品質の指標は同じで、回答 22 件のうち 20 件は `full-gpu` と一字一句同じ、残る 2 件も内容の誤りは見つかりませんでした。
- モデルの入れ替えは変わらず毎回起きています(退避 43 回)。検索が 4 秒近いままなのはこのためです。
- **ほかのプロセスをすべて止めても、いまの設定では 3 つのモデルは同時に載らない見込みです。** LLM 7.2 GiB + `bge-m3` 1.1 GiB(Ollama の見積もり)+ リランカー 約 3.5 GiB(`full` と `full-gpu` の空きの差)= 約 11.8 GiB で、
  使えるのは 11.5 GiB です。空きを増やすより、載せるものを減らすほうが先です。

## 次にすること

- 載せるものを減らして測る(`full-gpu-lean`、**未測定**): 埋め込みを CPU に移し(`EMBED_DEVICE=cpu`)、リランカーを半精度で読み込む(`RERANK_DTYPE=fp16`)。
  リランカーの重みは 2.12 GiB から半分になる計算。入れ替えがなくなるか、品質の指標が変わらないかを確かめる。
- `gns-acl-01` を、ロールなしでも聞く。答えのない質問を増やす。
- 言い換えの質問で、リランクあり · なしを比べる(`claude/measure-real-models` に質問セットがある)。
- 引用の正解データに、根拠になる別の資料(`also`)を足す。足すのは、次の測定の前。

## 問い

CI(実験 00)が測っているのは「検索の配線が壊れていないか」で、埋め込みは意味を理解しないテスト用のものです。
実際のモデルに替えたとき、(1) 検索はどれだけ当たるか、(2) リランクはどれだけ効くか、(3) LLM の回答は答えのない質問を断れるか、引用は正しいか。

## 条件

| ラベル | 埋め込み | リランク | LLM |
|---|---|---|---|
| `embed-only` | Ollama `bge-m3`(1024 次元) | なし | — |
| `embed-rerank` | 同上 | `BAAI/bge-reranker-v2-m3` | — |
| `full` | 同上 | 同上(CPU) | Ollama `gemma4:12b`(`ASK=1`) |
| `full-gpu` · `full-gpu-free` | 同上 | 同上(GPU) | 同上 |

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
RERANK_DEVICE=cpu ASK=1 experiments/02-real-models/run.sh full
ASK=1 experiments/02-real-models/run.sh full-gpu
EMBED_DEVICE=cpu RERANK_DTYPE=fp16 ASK=1 experiments/02-real-models/run.sh full-gpu-lean

python3 -I ops/tools/rag-eval.py compare experiments/02-real-models/runs/embed-only/gns.jsonl experiments/02-real-models/runs/embed-rerank/gns.jsonl
git add experiments/02-real-models/runs && git commit -m "Experiment 02: runs on the GPU host" && git push
```

`run.sh` は毎回データベース `rag_e02` を作り直し、設定(モデル · 次元 · GPU · コミット)を `runs/<ラベル>/config.json` に残します。
VRAM 12GB では、リランカーと LLM を同時に GPU に載せると足りなくなることがあります — そのときは `RERANK_DEVICE=cpu` を付けます。

仮想環境を `domain-rag/.venv` と `model-serving/.venv` に分けているときは、`PYTHON` と `MS_PYTHON` にそれぞれの python を指定します。

## 先にある測定との突き合わせ

- `claude/domain-rag-followup-179816686528229` の README(2026-12-25、同じ PC、同じ 22 問): `bge-m3` + `bge-reranker-v2-m3` の MRR@10 は設計ドキュメント 0.96 · サンプルデータ 1.0。
  **今回の `embed-rerank` と一致します。** 実際の埋め込みと LLM を組み合わせた回答は、そこでは未測定で、今回の `full` が最初です。
- そちらの「0.72 → 0.96」は、テスト用の埋め込みからの改善です。今回の `embed-only`(0.917)と並べると、**改善の大部分は埋め込みによるもの**で、リランクの分は 0.04 です。
- `claude/measure-real-models` の `ops/measure-real-models.sh`: 言い換えの質問 · 照会の選択も測る、より広い測定の道具。
