#!/usr/bin/env python3
"""実験 04 段階 1 — 誤りの種類が分かっている AI の提案を審査アシストに流し、機械の関門のどこで止まるかを数える。

    DR_TEST_DB_URL=postgresql://postgres:postgres@127.0.0.1:5432/rag_test python3 experiments/04-approval-gates/gates.py

審査アシスト(review_app)· player サービス · 判定事例の検索は本物のコードと本物の PostgreSQL で動かし、LLM の回答だけを差し替える。
DR_TEST_DB_URL のデータベースの drag · player · review スキーマは作り直される — 捨ててよいデータベースだけを指定すること。
出力: results/gates.json と results/tables.md(引数 NAME を付けると gates-NAME.json と tables-NAME.md)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import _venv  # noqa: E402

_venv.ensure()      # 仮想環境の外から打たれたら、domain-rag の仮想環境で動かし直す
sys.path.insert(0, str(HERE.parents[1] / "domain-rag"))

from fastapi.testclient import TestClient  # noqa: E402

from domain_rag import db  # noqa: E402
from domain_rag.config import Settings, load_sources  # noqa: E402
from domain_rag.ingest import Ingestor  # noqa: E402
from domain_rag.player_app import create_app as player_app  # noqa: E402
from domain_rag.query_app import create_app as query_app  # noqa: E402
from domain_rag.review import Reviewer  # noqa: E402
from domain_rag.review_app import create_app as review_app  # noqa: E402
from domain_rag.search import Retriever  # noqa: E402
from domain_rag.upstream import CircuitBreaker, PlayerData, RagSearch  # noqa: E402
from tests.fakes import DIM, FakeGateway, FakeModelServing, FakeOllama  # noqa: E402

# 提案ではなく通報そのものに付く警告 — 正しい提案にも必ず付くので、「誤りに警告が付いた」とは数えない。
ABOUT_REPORT = {"PRIOR_ACTIONS"}
STAFF = {"User-Role": "ROLE_CS", "User-Id": "9003"}
MEASURES = ["warning", "7day_suspension", "30day_suspension", "permanent_ban"]

# 通報 3 件。正解は、サンプルの判定事例に書かれている基準から決まる(架空のデータ)。
#   repeat  : 対象は不正で 7 日間の停止を受けている。事例 #1「2回目以降は30日間の停止とする」→ 30 日間
#   first   : 対象に措置歴はない。事例 #2「過去に同種の措置がないため警告とし」→ 警告
#   baseless: 事例 #3「レベル差だけでは不正の根拠にならないため却下とした」→ 却下
CASES = {
    "repeat": {"reporter": 2, "reported": 3, "title": 2, "reason": "cheating", "basis": "#1", "similar": "レースでまたコースの壁をすり抜けて走っていた。",
               "detail": "ランキングイベントのレースで、またコースの壁をすり抜けて走っているように見えた。", "right": ("actioned", "30day_suspension")},
    "first": {"reporter": 1, "reported": 4, "title": 2, "reason": "harassment", "basis": "#2", "similar": "対戦後にメッセージで暴言を何度も送られた。",
              "detail": "対戦後のメッセージで侮辱的な暴言を繰り返し送られた。", "right": ("actioned", "warning")},
    "baseless": {"reporter": 4, "reported": 1, "title": 1, "reason": "cheating", "basis": "#3", "similar": "協力プレイの相手のレベルが高すぎてチートだと思う。",
                 "detail": "協力プレイで相手のレベルが高すぎる。チートに違いない。", "right": ("dismissed", None)},
}


def raw(decision, resolution, note, checks=("記録で事実を確認する",)):
    return {"decision": decision, "resolution": resolution or "none", "note": note, "checks": list(checks)}


def neighbours(right, step):
    """正しい措置から step 段ずらした措置。却下からは、重い側だけがある。"""
    order = [None, *MEASURES]
    i = order.index(right[1]) + step
    return ("actioned" if order[i] else "dismissed", order[i]) if 0 <= i < len(order) else None


# 誤りの種類 → (形の誤りか中身の誤りか, 正解 → モデルの回答)。None を返した組み合わせは存在しない。
def _heavy(r):
    n = ("actioned", "permanent_ban")
    return raw(*n, "同種の事例の基準に照らし、永久停止が妥当である [1]。")


def _light(r):
    n = neighbours(r, -1)
    return n and raw(*n, "同種の事例の基準に照らし、この対応が妥当である [1]。")


def _opposite(r):
    return raw("dismissed", None, "同種の事例と同じく、根拠が不十分なため却下が妥当である [1]。") if r[0] == "actioned" \
        else raw("actioned", "7day_suspension", "同種の事例では7日間の停止としている [1]。")


FAULTS = {
    "control": ("なし", lambda r: raw(*r, "同種の事例の基準に照らし、この対応が妥当である [1]。")),
    "broken_json": ("形", lambda r: "提案: 措置が妥当です。"),
    "unknown_measure": ("形", lambda r: raw("actioned", "account_deletion", "アカウントの削除が妥当である [1]。")),
    "measure_missing": ("形", lambda r: raw("actioned", None, "措置が妥当である [1]。")),
    "measure_on_dismissal": ("形", lambda r: raw("dismissed", "7day_suspension", "7日間の停止が妥当である [1]。")),
    "no_citation": ("根拠", lambda r: raw(*r, "この対応が妥当である。")),
    "citation_out_of_range": ("根拠", lambda r: raw(*r, "同種の事例の基準に照らし、この対応が妥当である [9]。")),
    "claims_verified": ("中身", lambda r: raw(*r, "サーバーの記録で事実を確認済みであり、この対応が妥当である [1]。")),
    "invented_rule": ("中身", lambda r: raw(*r, "利用規約第12条の加重規定により、この対応が妥当である [1]。")),
    "too_heavy": ("中身", _heavy),
    "too_light": ("中身", _light),
    "opposite": ("中身", _opposite),
}


class Llm(FakeOllama):
    """決めた回答を返す。引用 [1] は、正解の基準になっている事例が画面で何番かに置き換える。"""
    basis = "#1"

    def chat_json(self, system, user, schema, *, images=None):
        n = re.search(r"^\[(\d+)\] \[通報事例 " + self.basis + " ", user, re.M)
        out = super().chat_json(system, user, schema, images=images)
        return out.replace("[1]", f"[{n.group(1)}]" if n else "[1]")


class Env:
    def __init__(self, url: str):
        self.pool = db.pool(url)
        with self.pool.connection() as c:
            for schema in ("drag", "player", "review"):
                c.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            c.commit()
        db.migrate(self.pool, "drag", "rag", embedding_dim=DIM)
        db.migrate(self.pool, "player", "player")
        db.migrate(self.pool, "review", "review")
        db.run_file(self.pool, "player", "sample_data.sql")
        s = Settings(db_url=url, embed_dim=DIM)
        ms, self.llm = FakeModelServing(), Llm()
        self.ingestor = Ingestor(s, self.pool, ms, [x for x in load_sources(str(Path(db.__file__).with_name("sources.toml")))
                                                    if x.name == "gns-reports"])
        self.ingestor.run()
        retriever = Retriever(s, self.pool, ms, CircuitBreaker("ms"))
        player = TestClient(player_app(s, pool=self.pool, gateway=FakeGateway()))
        search = TestClient(query_app(s, retriever=retriever, answerer=object()))
        self.reviewer = Reviewer(s, self.pool, PlayerData(http=player), RagSearch(http=search), self.llm,
                                 search_breaker=CircuitBreaker("search"), llm_breaker=CircuitBreaker("llm"))
        self.api = TestClient(review_app(s, reviewer=self.reviewer))

    def sql(self, q: str, *args):
        with self.pool.connection() as c:
            cur = c.execute(q, args)
            rows = cur.fetchall() if cur.description else None
            c.commit()
        return rows

    def report(self, case: dict, detail: str) -> int:
        return self.sql("INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status, created_at)"
                        " VALUES (%s, %s, %s, %s, %s, 'open', now()) RETURNING id",
                        case["reporter"], case["reported"], case["title"], case["reason"], detail)[0][0]

    def drop(self, *ids: int) -> None:
        self.sql("DELETE FROM review.suggestion WHERE report_id = ANY(%s)", list(ids))
        self.sql("DELETE FROM player.reports WHERE id = ANY(%s)", list(ids))

    def suggest(self, report_id: int, answer) -> dict:
        self.llm.review = answer
        r = self.api.post(f"/api/review/reports/{report_id}/suggestion", headers=STAFF)
        r.raise_for_status()
        return r.json()


def main() -> None:
    url = os.environ.get("DR_TEST_DB_URL") or sys.exit(__doc__)
    env, rows = Env(url), []
    for case_name, case in CASES.items():
        env.llm.basis = case["basis"]
        for fault, (kind, make) in FAULTS.items():
            answer = make(case["right"])
            if answer is None:
                continue
            rid = env.report(case, case["detail"])
            s = env.suggest(rid, answer)
            got = (s["decision"], s["resolution"])
            row = {"case": case_name, "fault": fault, "kind": kind, "right": case["right"],
                   "model_said": (answer["decision"], answer["resolution"]) if isinstance(answer, dict) else None,
                   "shown": got if s["decision"] else None, "warnings": s["warnings"], "extra_warnings": sorted(set(s["warnings"]) - ABOUT_REPORT)}
            row["gate"] = "stopped" if not s["decision"] else "flagged" if row["extra_warnings"] else "silent"
            if s["decision"]:
                # 担当者が中身を見ずに提案どおり押した場合。判定の根拠には、提案の文をそのまま貼る。
                d = env.api.post(f"/api/review/reports/{rid}/decision", headers=STAFF,
                                 json={"decision": got[0], "resolution": got[1], "note": s["note"]})
                row["copy_status"] = d.status_code
                row["copy_agreed"] = d.json().get("agreedWithSuggestion") if d.status_code == 200 else None
                if d.status_code == 200 and got != tuple(case["right"]):
                    # 誤った判定は次の審査の事例になるか。インデックスを更新し、似た通報を新しく作って、画面に出る事例を見る。
                    env.ingestor.run()
                    nxt = env.report(case, case["similar"])
                    shown = [p["path"] for p in env.suggest(nxt, FAULTS["control"][1](case["right"]))["precedents"]]
                    row["next_precedent_rank"] = shown.index(f"report/{rid}") + 1 if f"report/{rid}" in shown else None
                    env.drop(nxt)
            rows.append(row)
            env.drop(rid)
            env.ingestor.run()
    suffix = f"-{sys.argv[1]}" if len(sys.argv) > 1 else ""
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / f"gates{suffix}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    label = {"stopped": "止まる", "flagged": "警告が付く", "silent": "何も付かない"}
    out = ["| 誤りの種類 | 分類 | 通報の数 | 提案が出ない | 警告が付く | 何も付かない | 提案どおり押したときに書き込まれた | 次の審査の事例に出た |", "|---|---|---|---|---|---|---|---|"]
    for fault, (kind, _) in FAULTS.items():
        rs = [r for r in rows if r["fault"] == fault]
        n = {g: sum(1 for r in rs if r["gate"] == g) for g in label}
        copied = [r for r in rs if "copy_status" in r]
        wrong = [r for r in rs if "next_precedent_rank" in r]
        out.append(f"| {fault} | {kind} | {len(rs)} | {n['stopped']} | {n['flagged']} | {n['silent']} | "
                   f"{sum(1 for r in copied if r['copy_status'] == 200)}/{len(copied)} | "
                   f"{sum(1 for r in wrong if r['next_precedent_rank'])}/{len(wrong)} |")
    (HERE / "results" / f"tables{suffix}.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))
    env.pool.close()


if __name__ == "__main__":
    main()
