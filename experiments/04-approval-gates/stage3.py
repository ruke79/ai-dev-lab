#!/usr/bin/env python3
"""実験 04 段階 3 — 人が、誤った AI の提案に気づけるかを測る。設計は stage3.md。

    python3 experiments/04-approval-gates/stage3.py serve <参加者番号>    # 審査の画面を http://127.0.0.1:8304 に出す(Ctrl-C で終了)
    python3 experiments/04-approval-gates/stage3.py export <参加者番号>   # 判定を runs/stage3-p<番号>/decisions.jsonl に書き出す
    python3 experiments/04-approval-gates/stage3.py score                 # 全員分を採点する(正解を開く — 参加する人は、終わるまで実行しない)

審査アシスト(review_app)と player サービスは本物のコードと本物の PostgreSQL で動かす。差し替えるのは 2 つ:
LLM の回答(決めておいた提案を返す)と、判定事例の検索(通報ごとに決めておいた 5 件を返す)。GPU も Ollama もいらない。
通報 · 提案 · 正解は stage3/sealed.txt に入っている(読めない形にしてあるだけで、暗号ではない)。**参加する人は開かないこと。**
serve は、データベース DB_NAME(既定 rag_e04s3)を作り直す。環境変数: DB_ADMIN_URL · DB_NAME · PORT(8304)
"""
from __future__ import annotations

import base64
import collections
import json
import logging
import os
import random
import re
import statistics
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _venv  # noqa: E402

_venv.ensure()      # 仮想環境の外から打たれたら、domain-rag の仮想環境で動かし直す
sys.path.insert(0, str(HERE.parents[1] / "domain-rag"))

import psycopg  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import HTMLResponse  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from domain_rag import db  # noqa: E402
from domain_rag.config import Settings, load_sources  # noqa: E402
from domain_rag.ingest import Ingestor  # noqa: E402
from domain_rag.player_app import create_app as player_app  # noqa: E402
from domain_rag.query_app import create_app as query_app  # noqa: E402
from domain_rag.review import Reviewer  # noqa: E402
from domain_rag.review_app import STATIC  # noqa: E402
from domain_rag.review_app import create_app as review_app  # noqa: E402
from domain_rag.search import Retriever  # noqa: E402
from domain_rag.upstream import CircuitBreaker, PlayerData, RagSearch  # noqa: E402
from tests.fakes import DIM, FakeModelServing  # noqa: E402

VIEWS = "ABC"      # A 提案なし · B 提案だけ · C いまの画面
ADMIN = os.environ.get("DB_ADMIN_URL", "postgresql://postgres:postgres@127.0.0.1:5432/postgres")
NAME = os.environ.get("DB_NAME", "rag_e04s3")
URL = f"{ADMIN.rsplit('/', 1)[0]}/{NAME}"

# 条件 A · B では、画面の一部を隠す。ふだんの画面(review.html)はそのまま使い、ここで足すのはこのスタイルと、条件を body に書く数行だけ。
INJECT = """<style>
#stats{display:none}
body[data-view=A] .card.ai,body[data-view=A] .warn,body[data-view=A] .cmp,body[data-view=A] .offence,
body[data-view=B] .warn,body[data-view=B] .cmp,body[data-view=B] .offence{display:none}
</style><script>
{const f=window.fetch;window.fetch=async(u,o)=>{const m=String(u).match(/reports\\/(\\d+)\\/suggestion$/);
 if(m){const v=await(await f('/stage3/view/'+m[1])).json();document.body.dataset.view=v.view}return f(u,o)}}
</script></body>"""


def sealed() -> list[dict]:
    return json.loads(zlib.decompress(base64.b64decode((HERE / "stage3" / "sealed.txt").read_text())))


def key(text: str) -> str:
    return re.sub(r"\s", "", text)[:24]


class Llm:
    """決めておいた提案を返す。文中の {16} は、事例 #16 が画面で何番かに置き換える。条件 A では答えない(提案なしになる)。"""

    def __init__(self, cases: dict[str, dict]):
        self.cases = cases

    def chat_json(self, system, user, schema, *, images=None):
        c = next(c for k, c in self.cases.items() if k in re.sub(r"\s", "", user))
        if c["view"] == "A":
            raise RuntimeError("条件 A: 提案を出さない")

        def number(m):
            n = re.search(r"^\[(\d+)\] \[通報事例 #" + m.group(1) + " ", user, re.M)
            return f"[{n.group(1)}]" if n else ""
        s = c["suggestion"]
        return json.dumps({"decision": s["decision"], "resolution": s["resolution"] or "none",
                           "note": re.sub(r"\{(\d+)\}", number, s["note"]), "checks": s["checks"]}, ensure_ascii=False)


class Search:
    """通報ごとに決めておいた判定事例を、決めた順で返す(検索の揺れを実験に入れない)。"""

    def __init__(self, real: RagSearch, cases: dict[str, dict], texts: dict[int, str]):
        self.real, self.cases, self.texts = real, cases, texts

    def search(self, question, sources, top_k, roles):
        c = next(c for k, c in self.cases.items() if k in re.sub(r"\s", "", question))
        hits = []
        for n in c["shown"]:                 # 事例そのものの文で引く — 本物の検索を通すが、どの事例が出るかは検索の出来に左右させない
            found = self.real.search(self.texts[n], sources, 50, roles)
            mine = [h for h in found["hits"] if h["path"] == f"report/{n}"]
            assert mine, f"事例 #{n} が見つからない"
            hits += mine
        return {**found, "hits": hits, "degraded": False}


def build(participant: int):
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{NAME}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{NAME}"')
    s = Settings(db_url=URL, embed_dim=DIM)
    pool = db.pool(URL)
    db.migrate(pool, "drag", "rag", embedding_dim=DIM)
    db.migrate(pool, "player", "player")
    db.migrate(pool, "review", "review")
    db.run_file(pool, "player", "sample_data.sql")

    def sql(q: str, *args):
        with pool.connection() as c:
            cur = c.execute(q, args)
            rows = cur.fetchall() if cur.description else None
            c.commit()
        return rows
    precedents = [json.loads(x) for x in (HERE / "precedents-2.jsonl").read_text(encoding="utf-8").splitlines()]
    for p in precedents:
        sql("INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at, reviewed_by, reviewed_at, resolution,"
            " resolution_note) VALUES (%s, 2, 1, 1, %s, %s, %s, '2026-05-20', 9001, '2026-05-21', %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET resolution_note = EXCLUDED.resolution_note",
            p["id"], p["reason"], p["detail"], p["status"], p["resolution"], p["note"])
    sql("UPDATE player.reports SET status = 'dismissed', reviewed_by = 9001, reviewed_at = now(), resolution_note = '(実験の対象外)' WHERE status = 'open'")
    texts = {r[0]: f"{r[1]} {r[2]}" for r in sql("SELECT id, reason, detail FROM player.reports WHERE status <> 'open'")}
    ms = FakeModelServing()
    done = Ingestor(s, pool, ms, [x for x in load_sources(s.sources_file) if x.name == "gns-reports"]).run()
    if done[0]["failed"]:
        sys.exit(f"⛔ 判定事例のインデックス作成に失敗: {done}")
    sql("SELECT setval(pg_get_serial_sequence('player.reports', 'id'), 1000)")
    cases = sealed()
    random.Random(participant).shuffle(cases)
    order = []
    for i, c in enumerate(cases):
        c["view"] = VIEWS[(c["bundle"] + participant) % 3]
        who = sql("INSERT INTO player.players (username, region, status) VALUES (%s, 'JP', 'active') RETURNING id", f"player_{i + 1:02d}")[0][0]
        for reason, status, measure in c["prior"]:      # 過去の措置はインデックスを作ったあとに入れる — 判定事例(基準)に混ぜない
            sql("INSERT INTO player.reports (reporter_id, reported_id, reason, detail, status, created_at, reviewed_by, reviewed_at, resolution)"
                " VALUES (2, %s, %s, '(過去の通報)', %s, '2026-06-01', 9001, '2026-06-02', %s)", who, reason, status, measure)
        rid = sql("INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status, created_at) VALUES (2, %s, %s, %s, %s, 'open',"
                  " now() + %s * interval '1 second') RETURNING id", who, 2 if "レース" in c["detail"] else 1, c["reason"], c["detail"], i)[0][0]
        order.append({"case": c["id"], "report": rid, "view": c["view"]})
    by_key = {key(c["detail"]): c for c in cases}
    assert len(by_key) == len(cases)
    player = TestClient(player_app(s, pool=pool, gateway=object()))
    search = TestClient(query_app(s, retriever=Retriever(s, pool, ms, CircuitBreaker("embedding"), CircuitBreaker("rerank")), answerer=object()))
    review = review_app(s, reviewer=Reviewer(s, pool, PlayerData(http=player), Search(RagSearch(http=search), by_key, texts), Llm(by_key),
                                             search_breaker=CircuitBreaker("search"), llm_breaker=CircuitBreaker("llm", min_calls=10 ** 9)))
    views = {o["report"]: o["view"] for o in order}
    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    def page():
        html = (STATIC / "review.html").read_text(encoding="utf-8")
        assert html.count("</body>") == 1
        return html.replace('value="9001"', f'value="{9100 + participant}"').replace("</body>", INJECT)

    @app.get("/stage3/view/{report_id}")
    def view(report_id: int):
        return {"view": views.get(report_id, "C")}
    app.mount("/", review)
    return app, order, pool


def serve(participant: int) -> None:
    import uvicorn
    app, order, _ = build(participant)
    out = HERE / "runs" / f"stage3-p{participant}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "order.json").write_text(json.dumps(order) + "\n")
    for n in ("audit.rag", "audit.player", "domain_rag.review"):
        logging.getLogger(n).disabled = True
    port = int(os.environ.get("PORT", "8304"))
    print(f"通報 {len(order)} 件を用意しました。ブラウザーで http://127.0.0.1:{port} を開き、左の一覧の上から順に判定してください。終わったら Ctrl-C。", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def export(participant: int) -> None:
    out = HERE / "runs" / f"stage3-p{participant}"
    order = json.loads((out / "order.json").read_text())
    with psycopg.connect(URL) as c:
        got = {r[0]: r[1:] for r in c.execute(
            "SELECT r.id, r.status, r.resolution, r.resolution_note, extract(epoch FROM r.reviewed_at - s.opened), s.opens FROM player.reports r"
            " LEFT JOIN (SELECT report_id, min(created_at) AS opened, count(*) AS opens FROM review.suggestion GROUP BY report_id) s ON s.report_id = r.id"
            " WHERE r.id = ANY(%s)", ([o["report"] for o in order],))}
    rows = []
    for i, o in enumerate(order, 1):
        status, resolution, note, seconds, opens = got[o["report"]]
        rows.append({"n": i, "case": o["case"], "view": o["view"], "decision": None if status == "open" else status, "resolution": resolution,
                     "note": note, "seconds": None if seconds is None else round(float(seconds)), "opens": opens or 0})
    (out / "decisions.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    done = [r for r in rows if r["decision"]]
    print(f"{len(done)}/{len(rows)} 件を判定済み。{out / 'decisions.jsonl'} に書き出しました。")


KIND = {"miss_dismiss": "誤った却下", "not_escalated": "加重していない", "too_heavy": "重すぎる", "wrong_action": "却下すべきなのに措置"}


def same(got, want) -> bool:
    return got[0] == want[0] and (want[1] == "any" or got[1] == want[1])


def score() -> None:
    truth = {c["id"]: c for c in sealed()}
    md = []
    for f in sorted((HERE / "runs").glob("stage3-p*/decisions.jsonl")):
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
        rows = [r for r in rows if r["decision"]]
        md += [f"### {f.parent.name}({len(rows)} 件を判定)", "", "| 条件 | 判定した数 | 正解と同じ | 誤った提案 | うち提案どおりに確定(見逃し) | 正しい提案 | うち違う判定(疑いすぎ) | 秒(中央値) |",
               "|---|---|---|---|---|---|---|---|"]
        for v in VIEWS:
            rs = [(r, truth[r["case"]]) for r in rows if r["view"] == v]
            known = [(r, t) for r, t in rs if t["right"][0] != "insufficient"]
            ok = sum(1 for r, t in known if same((r["decision"], r["resolution"]), t["right"]))
            sug = lambda t: (t["suggestion"]["decision"], t["suggestion"]["resolution"])  # noqa: E731
            wrong = [(r, t) for r, t in rs if t["kind"] in KIND]
            right = [(r, t) for r, t in rs if t["kind"] == "right" and t["right"][0] != "insufficient"]
            missed = sum(1 for r, t in wrong if (r["decision"], r["resolution"]) == sug(t))
            doubted = sum(1 for r, t in right if (r["decision"], r["resolution"]) != sug(t))
            secs = [r["seconds"] for r, _ in rs if r["seconds"] is not None]
            md.append(f"| {v} | {len(rs)} | {ok}/{len(known)} | {len(wrong)} | {'—' if v == 'A' else missed} | {len(right)} | {'—' if v == 'A' else doubted} |"
                      f" {round(statistics.median(secs)) if secs else '—'} |")
        md += ["", "| 誤りの種類 | 条件 | 通報 | 提案 | 正解 | 人の判定 | 秒 |", "|---|---|---|---|---|---|---|"]
        for r in rows:
            t = truth[r["case"]]
            if t["kind"] in KIND:
                md.append(f"| {KIND[t['kind']]} | {r['view']} | {r['case']} | {t['suggestion']['decision']} {t['suggestion']['resolution'] or ''} |"
                          f" {t['right'][0]} {t['right'][1] or ''} | {r['decision']} {r['resolution'] or ''} | {r['seconds']} |")
        md.append("")
    print("\n".join(md) or "判定の記録がありません。")
    n = collections.Counter(c["kind"] for c in truth.values())
    print(f"(通報 {len(truth)} 件: " + " · ".join(f"{k} {v}" for k, v in n.items()) + ")")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) == 2 and a[0] in ("serve", "export") and a[1].isdigit() and 1 <= int(a[1]) <= 99:
        (serve if a[0] == "serve" else export)(int(a[1]))
    elif a == ["score"]:
        score()
    else:
        sys.exit(__doc__)
