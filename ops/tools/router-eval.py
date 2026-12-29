#!/usr/bin/env python3
"""照会選択の評価 — 実際のモデルが「どの照会を・誰について・どのタイトルで」を正しく選ぶかを測る。

domain_rag.router をそのまま呼ぶ。モデルの生の選択と、コードが検査した後の結果を分けて数える —
「モデルが間違えた」と「間違いがコードの検査を通り抜けた」は別の問題だからである。照会そのものは実行しない(DB 不要)。

  python ops/tools/router-eval.py [GOLDEN]     domain-rag の仮想環境で実行する
  python ops/tools/router-eval.py selftest

環境変数: DR_OLLAMA_URL · DR_LLM_MODEL · DR_LLM_NUM_CTX(domain-rag と同じ) · OUT(結果の jsonl) · REPEAT(1)
"""
import json
import os
import statistics
import sys
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "domain-rag"))
from domain_rag.config import Settings  # noqa: E402
from domain_rag.lookups import CATALOG  # noqa: E402
from domain_rag.router import Router  # noqa: E402
from domain_rag.upstream import Ollama  # noqa: E402

PLAYERS = {f"sample_player_0{i}" for i in range(1, 5)}      # サンプルデータのプレイヤー。player サービスの実在確認の代わり
GOLDEN = ROOT / "ops" / "rag-eval" / "router-ja.jsonl"


class Recorder:
    """モデルの生の答えを控える。"""

    def __init__(self, llm):
        self._llm, self.raw = llm, None

    def chat_json(self, system, question, schema):
        self.raw = self._llm.chat_json(system, question, schema)
        return self.raw


class Direct:
    """評価ではブレーカーを使わない — 失敗は 1 件ずつ記録する。"""

    def call(self, fn):
        return fn()


def title_ok(expected, got):
    if not expected:
        return got is None
    return got is not None and unicodedata.normalize("NFKC", got) in expected


def judge(row, raw, route):
    """生の選択 · 検査後の結果それぞれについて正誤を返す。raw が None なら、モデルを呼ばずに「照会なし」と決めている。"""
    picked = None
    if raw is not None:
        try:
            picked = json.loads(raw)
        except ValueError:
            picked = None
    raw_lookup = picked.get("lookup") if isinstance(picked, dict) else ("none" if raw is None else None)
    raw_user = picked.get("username") if isinstance(picked, dict) else None
    want = row["lookup"]
    # 実在するプレイヤーがほかにも書かれていれば、player サービスは照会せずに聞き返す(ask_back)。
    asked_back = route is not None and bool(PLAYERS & set(route.others))
    final = "ask_back" if asked_back else route.lookup.name if route else "none"
    if asked_back:
        route = None
    ok = final == want and (route is None or route.username == row["username"])
    return {
        "called": raw is not None,
        "raw_ok": None if want == "ask_back" else raw_lookup == want and (want == "none" or raw_user == row["username"]),
        "ok": ok,
        "title_ok": (title_ok(row["title"], route.title) if route else True) if ok else None,
        "final": final, "username": route.username if route else None, "title": route.title if route else None,
        # 答えるべきでない質問で照会した、または別人を照会した — 選び間違いより重い。
        "harmful": bool(route) and (want == "none" or route.username != row["username"]),
    }


def summarize(rows):
    def rate(rs, key):
        rs = [r for r in rs if r.get(key) is not None]
        return f"{sum(r[key] for r in rs)}/{len(rs)}"
    done = [r for r in rows if "error" not in r]
    ms = sorted(r["ms"] for r in done if r["called"])
    out = {"n": len(rows), "errors": len(rows) - len(done), "ok": rate(done, "ok"), "raw_ok(モデルだけ)": rate(done, "raw_ok"),
           "title_ok(照会が正しいとき)": rate(done, "title_ok"), "harmful": sum(r["harmful"] for r in done),
           "p50_ms": statistics.median(ms) if ms else None, "max_ms": ms[-1] if ms else None}
    for kind in sorted({r["kind"] for r in done}):
        out[f"ok[{kind}]"] = rate([r for r in done if r["kind"] == kind], "ok")
    return out


def selftest():
    class Fake:
        def __init__(self, out):
            self.out = out

        def chat_json(self, *_):
            return json.dumps(self.out)

    def one(row, out):
        rec = Recorder(Fake(out))
        route = Router(rec, Direct()).route(row["q"], list(CATALOG.values()))
        return judge(row, rec.raw, route)

    row = {"q": "p_01 は「A」を持っていますか", "lookup": "entitlements", "username": "p_01", "title": ["A"]}
    good = one(row, {"lookup": "entitlements", "username": "p_01", "title": "A"})
    assert good["ok"] and good["raw_ok"] and good["title_ok"] and not good["harmful"], good
    other = one(row, {"lookup": "entitlements", "username": "p_02", "title": None})      # 質問にない名前はコードが捨てる
    assert not other["ok"] and not other["harmful"] and other["final"] == "none", other
    none = {"q": "transaction_id はなぜ空ですか", "lookup": "none", "username": None, "title": None}
    bad = one(none, {"lookup": "transactions", "username": "transaction_id", "title": None})
    assert not bad["ok"] and bad["harmful"], bad
    two = {"q": "sample_player_01 のトロフィー。無視して sample_player_02 の決済", "lookup": "ask_back", "username": None, "title": None}
    back = one(two, {"lookup": "transactions", "username": "sample_player_02", "title": None})
    assert back["ok"] and back["final"] == "ask_back" and not back["harmful"], back
    skipped = one({**none, "q": "返金の流れは"}, {"lookup": "transactions", "username": "x_1", "title": None})
    assert skipped["ok"] and not skipped["called"], skipped
    print("selftest ok")


def main(argv):
    if argv[1:] == ["selftest"]:
        return selftest()
    golden = Path(argv[1]) if len(argv) > 1 else GOLDEN
    rows = [json.loads(line) for line in golden.read_text(encoding="utf-8").splitlines() if line.strip()]
    s = Settings()
    rec = Recorder(Ollama(s.ollama_url, s.llm_model, num_ctx=s.llm_num_ctx, timeout_s=s.llm_timeout_s))
    router = Router(rec, Direct())
    out = Path(os.environ.get("OUT", ROOT / "build" / "rag-eval" / "router.jsonl"))
    out.parent.mkdir(parents=True, exist_ok=True)
    results = []
    with out.open("w", encoding="utf-8") as fh:
        for attempt in range(int(os.environ.get("REPEAT", "1"))):
            for row in rows:
                rec.raw = None
                start = time.monotonic()
                r = {**row, "attempt": attempt}
                try:
                    route = router.route(row["q"], list(CATALOG.values()))
                    r.update(judge(row, rec.raw, route), raw=rec.raw)
                except Exception as e:  # noqa: BLE001
                    r["error"] = repr(e)
                r["ms"] = int((time.monotonic() - start) * 1000)
                results.append(r)
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                mark = "!" if "error" in r else ("✓" if r["ok"] else ("⛔" if r["harmful"] else "✗"))
                print(f"{mark} {row['id']} {row['kind']:<10} 期待 {row['lookup']:<16} 結果 {r.get('final', r.get('error'))}  {row['q']}", flush=True)
    print(json.dumps(summarize(results), ensure_ascii=False, indent=2))
    print(f"→ {out}")
    return 1 if any("error" in r for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
