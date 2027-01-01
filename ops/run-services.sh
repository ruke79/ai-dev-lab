#!/usr/bin/env bash
# model-serving(8000)と domain-rag の 4 サービス(8101 〜 8104)をまとめて起動 · 停止する。
#
#   ops/run-services.sh start    動いていないものだけ起動(すでに待ち受けているポートは触らない)
#   ops/run-services.sh stop     このスクリプトが起動したものだけ停止(build/run/*.pid)
#   ops/run-services.sh restart  stop → start
#   ops/run-services.sh status   ポートごとの状態
#   ops/run-services.sh start query player   名前を並べると、そのサービスだけ(model ingest query player review)
#
# 接続先のパスワードはここに書かない。リポジトリ直下の .env(git には入らない)から読む:
#   QUERY_DB_URL=postgresql://drag_reader:<値>@localhost:5432/rag       # 8102(読み取り専用アカウント)
#   PLAYER_DB_URL=postgresql://player_service:<値>@localhost:5432/rag   # 8103
#   DR_LLM_MODEL=gemma4:12b                                              # 任意
#   DR_LLM_KEEP_LOADED=0                                                 # 任意。LLM を GPU に載せたままにしない(既定は 8102 の起動で載せ、停止で下ろす)
#   DR_LLM_NUM_THREAD=6                                                  # 任意。LLM の CPU スレッド数(物理コアの半分くらい。埋め込みとの取り合いを減らす)
#   DR_LLM_NUM_GPU=40                                                    # 任意。GPU に載せる層の数を固定する(測定を比べるとき)
#   DR_DOMAIN_ANALYSIS_DIR=$HOME/domain-analysis                         # 任意(8101)
#   MS_VENV=/path/to/model-serving/.venv                                 # 任意(別の場所の仮想環境を使うとき)
# 8101 · 8104 は DR_DB_URL(なければ設定のデフォルト)を使う。
# model-serving は、12GB の GPU で LLM と同居できる設定(埋め込みは CPU · リランクは fp16)をデフォルトにする — .env で上書きできる。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$ROOT/build/run"; LOGS="$ROOT/build/logs"
mkdir -p "$RUN" "$LOGS"
if [ -f "$ROOT/.env" ]; then set -a; . "$ROOT/.env"; set +a; fi

DR_VENV="${DR_VENV:-$ROOT/domain-rag/.venv}"
MS_VENV="${MS_VENV:-$ROOT/model-serving/.venv}"
ALL=(model ingest query player review)

port_of() { case "$1" in model) echo 8000;; ingest) echo 8101;; query) echo 8102;; player) echo 8103;; review) echo 8104;; *) echo "不明なサービス: $1" >&2; exit 2;; esac; }
listening() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
# pid ファイルは再起動のあとも残り、同じ番号を無関係なプロセスが使っていることがある — このサービスの uvicorn かどうかまで確かめる。
alive() {
  local pid port; port="$(port_of "$1")"
  pid="$(cat "$RUN/$1.pid" 2>/dev/null)" || return 1
  [[ $pid =~ ^[0-9]+$ ]] || return 1
  [[ "$(tr '\0' ' ' 2>/dev/null < "/proc/$pid/cmdline")" == *uvicorn*" --port $port "* ]]
} 2>/dev/null

launch() {  # launch <名前> <作業ディレクトリ> <uvicorn> <アプリ> [VAR=値 ...]
  local name="$1" dir="$2" uv="$3" app="$4"; shift 4
  local port; port="$(port_of "$name")"
  [ -x "$uv" ] || { echo "⛔ $name: $uv がない(仮想環境を作るか、.env の DR_VENV · MS_VENV を設定)"; return 1; }
  # setsid は自分で fork することがあり、$! が実際のプロセスと食い違う — 新しいセッションの中で自分の pid を書いてから exec する。
  ( cd "$dir" && PIDFILE="$RUN/$name.pid" nohup setsid env "$@" sh -c 'echo $$ > "$PIDFILE"; exec "$@"' sh "$uv" "$app" --port "$port" \
      > "$LOGS/$name.log" 2>&1 < /dev/null & )
  sleep 0.3
}

start_one() {
  local name="$1" port; port="$(port_of "$name")"
  if listening "$port"; then echo "・ $name($port) はすでに動いている — そのまま"; return 0; fi
  case "$name" in
    model)  launch model "$ROOT/model-serving" "$MS_VENV/bin/uvicorn" app.main:app \
              "MS_EMBED_DEVICE=${MS_EMBED_DEVICE:-cpu}" "MS_RERANK_DTYPE=${MS_RERANK_DTYPE:-fp16}" "HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1}" ;;
    ingest) launch ingest "$ROOT/domain-rag" "$DR_VENV/bin/uvicorn" domain_rag.ingest_app:app ;;
    query)  [ -n "${QUERY_DB_URL:-}" ] || { echo "⛔ query: .env に QUERY_DB_URL がない"; return 1; }
            launch query "$ROOT/domain-rag" "$DR_VENV/bin/uvicorn" domain_rag.query_app:app "DR_DB_URL=$QUERY_DB_URL" ;;
    player) [ -n "${PLAYER_DB_URL:-}" ] || { echo "⛔ player: .env に PLAYER_DB_URL がない"; return 1; }
            launch player "$ROOT/domain-rag" "$DR_VENV/bin/uvicorn" domain_rag.player_app:app "DR_DB_URL=$PLAYER_DB_URL" ;;
    review) launch review "$ROOT/domain-rag" "$DR_VENV/bin/uvicorn" domain_rag.review_app:app ;;
  esac || return 1
  for _ in $(seq 1 90); do  # model-serving はリランカーの読み込みに数十秒かかる
    listening "$port" && { echo "✅ $name($port) 起動"; return 0; }
    alive "$name" || break
    sleep 1
  done
  echo "⛔ $name($port) が起動しない — $LOGS/$name.log"; tail -n 5 "$LOGS/$name.log" 2>/dev/null | sed 's/^/     /'; return 1
}

stop_one() {
  local name="$1" port; port="$(port_of "$name")"
  if alive "$name"; then
    local pid; pid="$(cat "$RUN/$name.pid")"
    kill "$pid"; for _ in $(seq 1 20); do alive "$name" || break; sleep 0.5; done
    if alive "$name"; then kill -KILL "$pid"; fi
    echo "■ $name($port) 停止"
  elif listening "$port"; then
    echo "⚠️ $name($port) はこのスクリプトが起動したものではない — 止めない(止めるなら: pkill -f -- '--port $port')"
  else
    echo "・ $name($port) は動いていない"
  fi
  rm -f "$RUN/$name.pid"
}

status_one() {
  local name="$1" port; port="$(port_of "$name")"
  if listening "$port"; then
    if alive "$name"; then echo "✅ $name($port) pid $(cat "$RUN/$name.pid")"; else echo "✅ $name($port) 別の方法で起動されたもの"; fi
  else echo "－ $name($port) 停止中"; fi
}

cmd="${1:-status}"; shift || true
names=("$@"); [ ${#names[@]} -gt 0 ] || names=("${ALL[@]}")
for n in "${names[@]}"; do port_of "$n" >/dev/null; done
rc=0
case "$cmd" in
  start)   for n in "${names[@]}"; do start_one "$n" || rc=1; done ;;
  stop)    for ((i=${#names[@]}-1; i>=0; i--)); do stop_one "${names[i]}"; done ;;
  restart) for ((i=${#names[@]}-1; i>=0; i--)); do stop_one "${names[i]}"; done
           for n in "${names[@]}"; do start_one "$n" || rc=1; done ;;
  status)  for n in "${names[@]}"; do status_one "$n"; done ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
exit $rc
