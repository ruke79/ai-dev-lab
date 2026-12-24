#!/usr/bin/env bash
# 質問 1 つ — 回答と引用された資料。--search なら LLM なしで検索結果のみ。
#   ops/03-ask.sh "新しいサービスを追加するとき、何を登録する必要がありますか?"
#   ops/03-ask.sh --search "pgvector インストール"
# 環境変数: QUERY_URL(http://localhost:8102) · TOP_K(空ならサービスの設定)
#           USER_ROLE(ゲートウェイが付けるロールヘッダーを模倣する — 空なら全員に公開されたドキュメントのみ。例: USER_ROLE=CS)
set -euo pipefail
URL="${QUERY_URL:-http://localhost:8102}"
path=/api/rag/ask
if [[ "${1:-}" == "--search" ]]; then path=/api/rag/search; shift; fi
[[ $# -ge 1 ]] || { echo "使い方: $0 [--search] \"質問\"" >&2; exit 2; }
body=$(python3 -I -c 'import json,os,sys
b={"question":sys.argv[1]}
if os.environ.get("TOP_K"): b["topK"]=int(os.environ["TOP_K"])
print(json.dumps(b, ensure_ascii=False))' "$1")
read -r -d '' FORMAT <<'PY' || true
import json, sys
r = json.load(sys.stdin)
if "answer" in r:
    print(r["answer"])
    print()
    for s in r["sources"]:
        mark = "*" if s["cited"] else " "
        print(f"{mark} [{s['n']}] {s['source']}:{s['path']} — {s.get('heading') or ''}")
else:
    for i, h in enumerate(r["hits"], 1):
        print(f"{i:>2}. {h['score']:.3f} {h['source']}:{h['path']} — {h.get('heading') or ''}")
    print(f"\n単語 {r['terms']} · ベクトル {r['vectorHits']} · キーワード {r['keywordHits']} · リランク {r['reranked']}")
if r.get("degraded"):
    print("縮退した段階:", ", ".join(r["degraded"]))
print("ms:", r.get("timings"))
PY
role=()
[[ -n "${USER_ROLE:-}" ]] && role=(-H "User-Role: ${USER_ROLE}")
curl -fsS -X POST "$URL$path" -H 'Content-Type: application/json' "${role[@]}" --data-binary "$body" | python3 -I -c "$FORMAT"
