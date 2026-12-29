#!/usr/bin/env python3
"""Ollama をほかの作業と取り合っていないかを確かめる。標準ライブラリだけ。実験 05 の STACK=real 用。

    python3 guard.py busy OLLAMA_URL [秒=12]        載っているモデルが使われていれば 1 で終わる(期限 expires_at が延びるかを見る)
    python3 guard.py held OLLAMA_URL MODEL          MODEL が載ったままの設定(keep_alive -1)でなければ 1 で終わる
"""
import datetime
import json
import re
import sys
import time
import urllib.request


def loaded(url: str) -> dict[str, str]:
    with urllib.request.urlopen(url.rstrip("/") + "/api/ps", timeout=10) as r:
        return {m["name"]: m.get("expires_at", "") for m in json.load(r).get("models") or []}


def main(argv: list[str]) -> int:
    if argv[0] == "busy":
        before = loaded(argv[1])
        if not before:                       # 1 つも載っていなくても、これから載せる作業があるかもしれない — それは held で見つける
            return 0
        time.sleep(float(argv[2]) if len(argv) > 2 else 12)
        after = loaded(argv[1])
        used = sorted(n for n in after if after[n] != before.get(n))
        if used:
            print(f"⛔ ほかの作業が Ollama を使っている: {', '.join(used)} — 終わってから実行する(モデルは下ろしていない)", file=sys.stderr)
        return 1 if used else 0
    expires = loaded(argv[1]).get(argv[2]) or loaded(argv[1]).get(argv[2] + ":latest") or ""
    year = re.match(r"\d{4}", expires)
    return 0 if year and int(year[0]) > datetime.date.today().year + 1 else 1


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("busy", "held"):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
