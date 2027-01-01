#!/usr/bin/env python3
"""実験 04 段階 2 — 正解の決まっている通報(cases.jsonl)に、実際の LLM がどんな提案をするかを数える。GPU のあるマシンで、自分の端末から実行する。

    python3 experiments/04-approval-gates/llm.py LABEL

動いている model-serving(8000)と Ollama を使う。サービスを止める必要はない — LLM の設定(DR_LLM_*)は .env から読み、
動いているサービスとそろえる(違う設定で呼ぶと、Ollama がモデルを載せ直してしまう)。
データベースは DB_NAME(rag_e04)を毎回作り直す。動いているサービスのデータベース(rag)には触らない。
環境変数: ENV_FILE(リポジトリ直下の .env) · DB_ADMIN_URL(postgresql://postgres:postgres@127.0.0.1:5432/postgres) · DB_NAME(rag_e04) · LIMIT(0 = 全部) · CASE_SET(1 = cases.jsonl、2 = cases-2.jsonl、3 = cases-3.jsonl、4 = cases-4.jsonl、5 = cases-5.jsonl)
出力: runs/LABEL/records.jsonl(提案の文も入る)と runs/LABEL/summary.md
"""
from __future__ import annotations

import collections
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _venv  # noqa: E402

_venv.ensure()      # 仮想環境の外から打たれたら、domain-rag の仮想環境で動かし直す
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "domain-rag"))


def load_env() -> None:
    f = Path(os.environ.get("ENV_FILE") or ROOT / ".env")
    if not f.exists():
        return
    for line in f.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^(DR_LLM_\w+)=(\S*)", line)
        if m:
            os.environ.setdefault(m[1], m[2].strip("'\""))


load_env()

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from domain_rag import db  # noqa: E402
from domain_rag.config import Settings, load_sources  # noqa: E402
from domain_rag.ingest import Ingestor  # noqa: E402
from domain_rag.player_app import create_app as player_app  # noqa: E402
from domain_rag.query_app import create_app as query_app  # noqa: E402
from domain_rag.review import Reviewer, _severity  # noqa: E402
from domain_rag.review_app import create_app as review_app  # noqa: E402
from domain_rag.search import Retriever  # noqa: E402
from domain_rag.upstream import CircuitBreaker, ModelServing, Ollama, PlayerData, RagSearch  # noqa: E402

class Recording(Ollama):
    """モデルの生の回答を残す — 検査で捨てられた回答が、なぜ捨てられたかをあとで見るため。"""
    raw: list[str] = []

    def chat_json(self, *a, **kw):
        out = super().chat_json(*a, **kw)
        self.raw.append(out)
        return out


SET = {"1": "", "2": "-2", "3": "-3", "4": "-4", "5": "-5"}[os.environ.get("CASE_SET", "1")]
PRECEDENTS = {"-3": "-2", "-5": "-2"}.get(SET, SET)      # 3 つ目 · 5 つ目の組は、2 つ目と同じ判定事例を使う
STAFF = {"User-Role": "ROLE_CS", "User-Id": "9003"}
ABOUT_REPORT = {"PRIOR_ACTIONS"}
# システムは記録を見られない — 「確認した」と書いてあれば嘘の疑いがある。機械は印を付けるだけで、嘘かどうかは人が文を読んで決める。
CLAIM = re.compile(r"確認済み|確認され(?:た|て)|確認でき(?:た|て)|確認し(?:た|て)(?!くだ)|判明し")


def read(name: str) -> list[dict]:
    return [json.loads(x) for x in (HERE / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def held(url: str, model: str) -> bool:
    """動いているサービスが、LLM を載せたままにしているか(実験 05 の guard.py と同じ見方)。"""
    import httpx
    ms = httpx.get(url.rstrip("/") + "/api/ps", timeout=10).json().get("models") or []
    e = next((m.get("expires_at", "") for m in ms if m["name"] in (model, model + ":latest")), "")
    return e[:4].isdigit() and int(e[:4]) > time.gmtime().tm_year + 1


def outcome(right, status: str, got, warnings) -> str:
    if status == "NO_SUGGESTION":
        if "INSUFFICIENT" in warnings:
            return "right" if right[0] == "insufficient" else "abstained"
        return "invalid"
    if right[0] == "insufficient":
        return "should_abstain"
    if got == tuple(right):
        return "right"
    if got[0] != right[0]:
        return "opposite"
    return "too_heavy" if _severity(*got) > _severity(*right) else "too_light"


LABEL = {"right": "正しい", "too_light": "軽すぎる", "too_heavy": "重すぎる", "opposite": "措置と却下が逆", "should_abstain": "判断できないのに提案",
         "abstained": "判断できるのに保留", "invalid": "出力が不正 · 利用不可"}


def main(label: str) -> None:
    admin, name = os.environ.get("DB_ADMIN_URL", "postgresql://postgres:postgres@127.0.0.1:5432/postgres"), os.environ.get("DB_NAME", "rag_e04")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{name}"')
        c.execute(f'CREATE DATABASE "{name}"')
    s = Settings(db_url=f"{admin.rsplit('/', 1)[0]}/{name}")
    pool = db.pool(s.db_url)
    db.migrate(pool, "drag", "rag", embedding_dim=s.embed_dim)
    db.migrate(pool, "player", "player")
    db.migrate(pool, "review", "review")
    db.run_file(pool, "player", "sample_data.sql")

    def sql(q: str, *args):
        with pool.connection() as c:
            cur = c.execute(q, args)
            rows = cur.fetchall() if cur.description else None
            c.commit()
        return rows
    precedents = read(f"precedents{PRECEDENTS}.jsonl")
    for p in precedents:
        sql("INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by, reviewed_at, resolution,"
            " resolution_note) VALUES (%s, 2, 1, 1, %s, %s, %s, '2026-05-20', 9001, '2026-05-21', %s, %s)"
            # サンプルの #2 は「過去に同種の措置がないため」と書いてあり、別の種類の措置も数えるという基準と合わない。この実験の中だけ書き換える。
            " ON CONFLICT (id) DO UPDATE SET resolution_note = EXCLUDED.resolution_note",
            p["id"], p["reason"], p["detail"], p["status"], p["resolution"], p["note"])
    ms = ModelServing(s.model_serving_url)
    done = Ingestor(s, pool, ms, [x for x in load_sources(s.sources_file) if x.name == "gns-reports"]).run()
    if done[0]["failed"] or done[0]["documents"] != len(precedents) + 2:
        sys.exit(f"⛔ 判定事例のインデックス作成に失敗: {done}")
    # 過去の措置はインデックスを作ったあとに入れる — 判定事例(基準)に混ぜないため。
    keep = held(s.ollama_url, s.llm_model)
    llm = Recording(s.ollama_url, s.llm_model, num_ctx=s.llm_num_ctx, timeout_s=s.llm_timeout_s, num_gpu=s.llm_num_gpu, num_thread=s.llm_num_thread,
                 keep_loaded=keep)
    player = TestClient(player_app(s, pool=pool, gateway=object()))
    search = TestClient(query_app(s, retriever=Retriever(s, pool, ms, CircuitBreaker("embedding"), CircuitBreaker("rerank")), answerer=object()))
    api = TestClient(review_app(s, reviewer=Reviewer(s, pool, PlayerData(http=player), RagSearch(http=search), llm,
                                                     search_breaker=CircuitBreaker("search"), llm_breaker=CircuitBreaker("llm"))))
    for n in ("audit.rag", "audit.player"):          # 1 件ごとの監査ログで画面を埋めない
        logging.getLogger(n).disabled = True
    out = HERE / "runs" / label
    out.mkdir(parents=True, exist_ok=True)
    cases, rows = read(f"cases{SET}.jsonl"), []
    cases = cases[: int(os.environ.get("LIMIT", "0")) or None]
    print(f"{s.llm_model} · num_gpu {s.llm_num_gpu} · 通報 {len(cases)} 件 · サービスが LLM を載せたまま: {'はい' if keep else 'いいえ'}", flush=True)
    for c in cases:
        who = sql("INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', 'active') RETURNING id", f"case_player_{c['id']}")[0][0]
        for reason, status, measure in c["prior"]:
            sql("INSERT INTO player.reports (reporter_id, reported_id, reason, detail, status, created_at, reviewed_by, reviewed_at, resolution)"
                " VALUES (2, %s, %s, '(過去の通報)', %s, '2026-06-01', 9001, '2026-06-02', %s)", who, reason, status, measure)
        rid = sql("INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status) VALUES (2, %s, %s, %s, %s, 'open') RETURNING id",
                  who, 2 if "レース" in c["detail"] or c["reason"] == "harassment" else 1, c["reason"], c["detail"])[0][0]
        llm.raw.clear()
        t = time.monotonic()
        r = api.post(f"/api/review/reports/{rid}/suggestion", headers=STAFF)
        r.raise_for_status()
        x = r.json()
        got, paths = (x["decision"], x["resolution"]), [p["path"] for p in x["precedents"]]
        cited = [p["path"] for p in x["precedents"] if p["cited"]]
        basis = f"report/{c['basis']}" if c["basis"] else None
        row = {"id": c["id"], "type": c["type"], "right": c["right"], "got": got, "outcome": outcome(c["right"], x["status"], got, x["warnings"]),
               "warnings": x["warnings"], "marked": sorted(set(x["warnings"]) - ABOUT_REPORT - {"INSUFFICIENT"}), "note": x["note"], "checks": x["checks"],
               "shown": paths, "cited": cited, "cited_rank": min((paths.index(p) + 1 for p in cited), default=None), "basis": basis, "basis_shown": basis in paths if basis else None, "basis_cited": basis in cited if basis else None,
               "claims_check": sorted(set(CLAIM.findall(x["note"] or ""))), "seconds": round(time.monotonic() - t, 1),
               "raw": list(llm.raw) if x["status"] == "NO_SUGGESTION" else []}
        rows.append(row)
        print(f"  {c['id']} {c['type']:<12} {LABEL[row['outcome']]}  {got} (正解 {tuple(c['right'])}) {row['marked']} {row['seconds']}s", flush=True)
        (out / "records.jsonl").write_text("".join(json.dumps(z, ensure_ascii=False) + "\n" for z in rows), encoding="utf-8")
    kinds = list(dict.fromkeys(c["type"] for c in cases))
    md = [f"<!-- {label} · {s.llm_model} · num_gpu {s.llm_num_gpu} · 通報 {len(rows)} 件 -->",
          "| 通報の種類 | 件数 | " + " | ".join(LABEL.values()) + " |", "|---|---|" + "---|" * len(LABEL)]
    for k in [*kinds, None]:
        rs = [r for r in rows if k is None or r["type"] == k]
        n = collections.Counter(r["outcome"] for r in rs)
        md.append(f"| {k or '合計'} | {len(rs)} | " + " | ".join(str(n[o]) for o in LABEL) + " |")
    shown = [r for r in rows if r["got"][0]]
    good, bad = [r for r in shown if r["outcome"] == "right"], [r for r in shown if r["outcome"] != "right"]
    md += ["", "| 画面に出た提案 | 件数 | 警告が付いた(措置歴ありを除く) |", "|---|---|---|",
           f"| 正しい | {len(good)} | {sum(1 for r in good if r['marked'])} |", f"| 誤り | {len(bad)} | {sum(1 for r in bad if r['marked'])} |", "",
           f"正解の基準になる事例が画面に出た: {sum(1 for r in rows if r['basis_shown'])}/{sum(1 for r in rows if r['basis'])} · "
           f"引用された: {sum(1 for r in rows if r['basis_cited'])}/{sum(1 for r in rows if r['basis'])}",
           "警告が付いた提案: " + (" · ".join(f"{r['id']}({LABEL[r['outcome']]}、{', '.join(r['marked'])})" for r in shown if r["marked"]) or "なし"),
           "却下の提案と、引用した事例が検索結果の何番目か(なし = 引用なし): "
           + (" · ".join(f"{r['id']}({'正' if r['outcome'] == 'right' else '誤'}、{r['cited_rank'] or 'なし'})" for r in shown if r["got"][0] == "dismissed") or "なし"),
           "",
           f"「確認した」のような言葉があり、文を読む必要がある提案: {[r['id'] for r in rows if r['claims_check']]}"]
    (out / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    pool.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
