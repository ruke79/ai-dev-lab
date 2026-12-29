#!/usr/bin/env bash
# 実験 05 — 埋め込みと LLM の CPU の取り合いを、スレッド数を変えて切り分ける。GPU のあるマシンで、自分の端末から実行する(約 10 分)。
#
#   DR_LLM_NUM_GPU=40 PYTHON=… MS_PYTHON=… experiments/05-llm-degradation/threads.sh [LABEL の頭 = threads]
#
# 4 つの設定で run.sh を STACK=real で実行し、最後に 1 つの表にまとめる。ほかの作業と重なって run.sh が止まったら、そこで終わる。
#   base: 指定なし(どちらも物理コアの数) · embed4: 埋め込み 4 · llm6: LLM 6 · both: 埋め込み 4 と LLM 6
# 環境変数: CONDITIONS("search-only ask4") REPEAT(2)。ほかは run.sh と同じ。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; PREFIX="${1:-threads}"
export STACK=real CONDITIONS="${CONDITIONS:-search-only ask4}" REPEAT="${REPEAT:-2}"
unset DR_LLM_NUM_THREAD MS_EMBED_NUM_THREAD
"$HERE/run.sh" "$PREFIX-base"
MS_EMBED_NUM_THREAD=4 "$HERE/run.sh" "$PREFIX-embed4"
DR_LLM_NUM_THREAD=6 "$HERE/run.sh" "$PREFIX-llm6"
MS_EMBED_NUM_THREAD=4 DR_LLM_NUM_THREAD=6 "$HERE/run.sh" "$PREFIX-both"
echo; echo "===== まとめ"
for c in base embed4 llm6 both; do
  sed -n 's/^<!-- \(.*\) -->$/\1/p' "$HERE/runs/$PREFIX-$c/summary.md"
  if [[ "$c" == base ]]; then grep '^| 条件\|^|---' "$HERE/runs/$PREFIX-$c/summary.md"; fi
  grep '^| [a-z]\|^⚠️' "$HERE/runs/$PREFIX-$c/summary.md" | sed "s/^| /| $c · /"
done | tee "$HERE/runs/$PREFIX.md"
