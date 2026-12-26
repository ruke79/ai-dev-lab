import json
import logging

import pytest

from domain_rag import review as review_mod
from h import (ADMIN, NOTE, PLAYER4, STAFF, add_report, decide_player, decide_review, execute, rows, stats, sug, suggest)  # noqa: F401

RESOLUTIONS = ("warning", "7day_suspension", "30day_suspension", "permanent_ban")


def llm(decision="actioned", resolution="warning", note="同種の事例では初回は警告としている [1]。", checks=("メッセージ履歴を確認する",)):
    return {"decision": decision, "resolution": resolution, "note": note, "checks": list(checks)}


def last_row(env, cols="status"):
    return rows(env, f"SELECT {cols} FROM review.suggestion ORDER BY id DESC LIMIT 1")[0]


def n_rows(env):
    return rows(env, "SELECT count(*) FROM review.suggestion")[0][0]


def hook(client, seen):
    client.event_hooks["request"].append(lambda req: seen.append(req))


def test_rule_111(review):
    """審査アシストの API(一覧・提案・判定・統計)は User-Role に CS または ADMIN を含むときだけ使え、そうでなければ 403 になる"""
    env = review
    for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "PLAYER,HR", "User-Id": "9003"}):
        assert env.review.get("/api/review/reports", headers=h).status_code == 403, h
        assert suggest(env, 4, headers=h).status_code == 403, h
        assert decide_review(env, 4, headers=h).status_code == 403, h
        assert stats(env, headers=h).status_code == 403, h
    assert n_rows(env) == 0 and rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for h in (STAFF, ADMIN, {"User-Role": "CS", "User-Id": "9003"}, {"User-Role": "PLAYER,ADMIN", "User-Id": "9001"}):
        rid = add_report(env)
        assert env.review.get("/api/review/reports", headers=h).status_code == 200, h
        assert suggest(env, rid, headers=h).status_code == 200, h
        assert decide_review(env, rid, headers=h).status_code == 200, h
        assert stats(env, headers=h).status_code == 200, h


def test_rule_112(review):
    """審査アシストが player サービスや検索に渡すロールは CS・ADMIN だけで、ヘッダーにある他のロールは渡さない"""
    env = review
    seen = []
    hook(env.player, seen)
    hook(env.search, seen)
    for header, want in (("PLAYER,ROLE_CS,HR,ADMIN,AUDITOR", {"CS", "ADMIN"}), ("HR,ROLE_CS,PLAYER", {"CS"}), ("PLAYER,ADMIN,FINANCE", {"ADMIN"})):
        seen.clear()
        h = {"User-Role": header, "User-Id": "9003"}
        rid = add_report(env)
        assert env.review.get("/api/review/reports", headers=h).status_code == 200
        assert suggest(env, rid, headers=h).status_code == 200
        assert decide_review(env, rid, headers=h).status_code == 200
        paths = {r.url.path for r in seen}
        assert "/api/player/reports" in paths and f"/api/player/reports/{rid}" in paths
        assert f"/api/player/reports/{rid}/decision" in paths and "/api/rag/search" in paths
        for r in seen:
            assert set(r.headers["user-role"].split(",")) == want, (r.url.path, r.headers["user-role"])


def test_rule_113(review):
    """審査アシストの通報一覧の status が open・reviewing・actioned・dismissed 以外のとき、入力検証で拒否される"""
    env = review
    for bad in ("closed", "OPEN", "", "all", "open,actioned", "open "):
        assert env.review.get("/api/review/reports", params={"status": bad}, headers=STAFF).status_code == 422, bad
    for ok in ("open", "reviewing", "actioned", "dismissed"):
        assert env.review.get("/api/review/reports", params={"status": ok}, headers=STAFF).status_code == 200, ok
    assert [r["id"] for r in env.review.get("/api/review/reports", headers=STAFF).json()["reports"]] == [4]


def test_rule_114(review):
    """player サービスが応答しないとき、審査アシストの一覧・提案・判定は 503 になる"""
    env = review
    execute(env, "DROP SCHEMA player CASCADE")          # player サービスはどの要求にも応答できない(内部エラー)
    with pytest.raises(Exception):
        env.player.get("/api/player/reports", headers=STAFF)
    assert env.review.get("/api/review/reports", headers=STAFF).status_code == 503
    assert suggest(env, 4).status_code == 503
    assert decide_review(env, 4).status_code == 503
    assert n_rows(env) == 0


def test_rule_115(review):
    """存在しない通報の提案を求めたとき、404 になる"""
    env = review
    for h in (STAFF, ADMIN):
        assert suggest(env, 999999, headers=h).status_code == 404
    assert n_rows(env) == 0 and env.llm.calls == 0


def test_rule_116(review):
    """status が open・reviewing でない(判定済みの)通報の提案を求めたとき、409 になり提案は作られない"""
    env = review
    for rid in (1, 2, 3):                                # actioned · actioned · dismissed
        assert suggest(env, rid).status_code == 409, rid
    assert n_rows(env) == 0 and env.llm.calls == 0
    reviewing = add_report(env, status="reviewing")
    assert suggest(env, reviewing).status_code == 200
    assert suggest(env, 4).status_code == 200
    assert n_rows(env) == 2
    assert decide_review(env, 4).status_code == 200
    assert suggest(env, 4).status_code == 409
    assert n_rows(env) == 2


def test_rule_117(review):
    """提案の作成者は User-Id(前後の空白を除き 64 文字まで)で記録され、ヘッダーがなければ unknown になる(数字である必要はない)"""
    env = review
    assert suggest(env, 4, headers={"User-Role": "ROLE_CS", "User-Id": "cs-alice"}).status_code == 200
    assert last_row(env, "created_by") == ("cs-alice",)
    assert suggest(env, 4, headers={"User-Role": "ROLE_CS"}).status_code == 200
    assert last_row(env, "created_by") == ("unknown",)
    assert suggest(env, 4, headers={"User-Role": "ROLE_CS", "User-Id": "w" * 64 + "TAIL"}).status_code == 200
    assert last_row(env, "created_by") == ("w" * 64,)
    assert suggest(env, 4, headers={"User-Role": "ROLE_CS", "User-Id": "   9003   "}).status_code == 200
    assert last_row(env, "created_by") == ("9003",)
    assert suggest(env, 4, headers=STAFF).status_code == 200
    assert last_row(env, "created_by") == ("9003",)


def test_rule_118(review):
    """被通報者の過去の通報に actioned が 1 件でもあるとき、提案に警告 PRIOR_ACTIONS が付く"""
    env = review
    against3 = add_report(env, reported=3, reporter=1)           # プレイヤー 3: actioned が 2 件
    against1 = add_report(env, reported=1, reporter=2)           # プレイヤー 1: dismissed だけ
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (70, 'one_action', 'JP', 'active')")
    for i in range(6):
        add_report(env, reported=70, status="dismissed", note="根拠なし")
    add_report(env, reported=70, status="actioned", resolution="warning", note="確認した", created_at="2020-01-01")
    add_report(env, reported=70, status="open")
    against70 = add_report(env, reported=70)
    assert "PRIOR_ACTIONS" in suggest(env, against3).json()["warnings"]
    assert "PRIOR_ACTIONS" in suggest(env, against70).json()["warnings"]            # 1 件だけでも
    assert "PRIOR_ACTIONS" not in suggest(env, against1).json()["warnings"]
    assert "PRIOR_ACTIONS" not in suggest(env, 4).json()["warnings"]                # 過去の通報なし
    assert "PRIOR_ACTIONS" in last_row_for(env, against3)


def last_row_for(env, rid):
    return rows(env, "SELECT warnings FROM review.suggestion WHERE report_id = %s ORDER BY id DESC LIMIT 1", rid)[0][0]


def test_rule_119(review):
    """判定事例の検索は、通報の理由と本文をつないだ先頭 1000 文字を検索語にし、判定事例のソースだけを対象にする"""
    env = review
    seen = []
    hook(env.search, seen)
    detail = "味方を妨害された。" + "同じ行為が何度も続いた。" * 200
    assert len(detail) > 2000
    rid = add_report(env, reason="harassment", detail=detail)
    body = suggest(env, rid).json()
    assert len(seen) == 1 and seen[0].url.path == "/api/rag/search"
    sent = json.loads(seen[0].content)
    assert sent["question"] == f"harassment {detail}"[:1000] and len(sent["question"]) == 1000
    assert sent["sources"] == ["gns-reports"]
    assert body["precedents"] and all(p["path"].startswith("report/") for p in body["precedents"])
    seen.clear()
    assert suggest(env, 4).status_code == 200
    sent = json.loads(seen[0].content)
    assert sent["question"] == "harassment 協力プレイ中に何度もわざと味方を妨害された。" and sent["sources"] == ["gns-reports"]


def test_rule_120(review):
    """検索で得た断片は文書ごとにまとめられ、提案に使う判定事例は precedent_top_k 件までである"""
    env = review
    merged = review_mod.by_document([{"path": "report/1", "content": "a1", "source": "gns-reports"},
                                     {"path": "report/2", "content": "b1", "source": "gns-reports"},
                                     {"path": "report/1", "content": "a2", "source": "gns-reports"},
                                     {"path": "report/3", "content": "c1", "source": "gns-reports"}], 2)
    assert [d["path"] for d in merged] == ["report/1", "report/2"]
    assert "a1" in merged[0]["content"] and "a2" in merged[0]["content"]
    for i in range(8):
        add_report(env, status="actioned", resolution="warning", reason="harassment",
                   detail=f"協力プレイ中に味方を妨害された(事例 {i})。", note=f"ログで妨害を確認し、警告とした(事例 {i})。")
    long_id = add_report(env, status="actioned", resolution="warning", reason="harassment",
                         detail="協力プレイ中に何度もわざと味方を妨害された。" * 80, note="妨害を確認したため警告とした。" * 80)
    env.ingestor.run()
    assert rows(env, "SELECT count(*) FROM drag.chunk c JOIN drag.document d ON d.id = c.document_id WHERE d.path = %s",
                f"report/{long_id}")[0][0] > 1
    assert env.s.precedent_top_k == 5
    body = suggest(env, 4).json()
    paths = [p["path"] for p in body["precedents"]]
    assert len(paths) == len(set(paths))                 # 文書ごとに 1 件
    assert 1 <= len(paths) <= 5
    assert [p["n"] for p in body["precedents"]] == list(range(1, len(paths) + 1))
    assert env.llm.last_review[1].count("\n[") + env.llm.last_review[1].count(">\n[") >= 1
    env.s.precedent_top_k = 2
    body = suggest(env, 4).json()
    paths = [p["path"] for p in body["precedents"]]
    assert len(paths) == 2 and len(set(paths)) == 2
    env.s.precedent_top_k = 1
    assert len(suggest(env, 4).json()["precedents"]) == 1


def test_rule_121(review):
    """検索が縮退(degraded)で返ったとき、提案に警告 SEARCH_DEGRADED が付く"""
    env = review
    assert "SEARCH_DEGRADED" not in suggest(env, 4).json()["warnings"]
    env.ms.down = True                                   # 埋め込み · リランクが落ちる → キーワード検索だけで返る(degraded)
    r = suggest(env, 4)
    assert r.status_code == 200
    assert "SEARCH_DEGRADED" in r.json()["warnings"] and "SEARCH_UNAVAILABLE" not in r.json()["warnings"]
    assert "SEARCH_DEGRADED" in last_row(env, "warnings")[0]


def test_rule_122(review):
    """判定事例が 1 件も見つからないとき、警告 NO_PRECEDENT が付き、LLM は呼ばれず提案は NO_SUGGESTION になる"""
    env = review
    execute(env, "DELETE FROM drag.document WHERE source = 'gns-reports'")
    r = suggest(env, 4)
    assert r.status_code == 200
    body = r.json()
    assert "NO_PRECEDENT" in body["warnings"] and body["precedents"] == []
    assert body["status"] == "NO_SUGGESTION" and body["decision"] is None and body["resolution"] is None
    assert env.llm.calls == 0
    assert last_row(env, "status, warnings") == ("NO_SUGGESTION", body["warnings"])
    # ADMIN だけのロールでは判定事例(CS 限定)が見えない → 同じく提案なし
    body = suggest(env, 4, headers=ADMIN).json()
    assert "NO_PRECEDENT" in body["warnings"] and body["status"] == "NO_SUGGESTION" and env.llm.calls == 0


def test_rule_123(review):
    """判定事例の検索が失敗したとき、エラーにせず警告 SEARCH_UNAVAILABLE を付け、LLM は呼ばず NO_SUGGESTION として返す"""
    env = review
    execute(env, "DROP SCHEMA drag CASCADE")             # 検索はベクトルもキーワードも読めない → 503
    assert env.search.post("/api/rag/search", json={"question": "暴言"}, headers=STAFF).status_code == 503
    r = suggest(env, 4)
    assert r.status_code == 200
    body = r.json()
    assert "SEARCH_UNAVAILABLE" in body["warnings"]
    assert body["status"] == "NO_SUGGESTION" and body["decision"] is None and body["precedents"] == []
    assert env.llm.calls == 0
    assert last_row(env, "status") == ("NO_SUGGESTION",) and "SEARCH_UNAVAILABLE" in last_row(env, "warnings")[0]


def test_rule_124(review):
    """LLM の出力が不正なとき 1 回だけやり直し、2 回とも不正なら警告 LLM_INVALID を付けて NO_SUGGESTION にする"""
    env = review
    for bad in ("これは JSON ではない", "{", json.dumps({"decision": "maybe", "note": "x"}), json.dumps(["actioned"])):
        env.llm.review = bad
        before = env.llm.calls
        r = suggest(env, 4)
        assert r.status_code == 200
        body = r.json()
        assert env.llm.calls - before == 2, bad                     # 最初の 1 回 + やり直し 1 回
        assert "LLM_INVALID" in body["warnings"]
        assert body["status"] == "NO_SUGGESTION" and body["decision"] is None and body["resolution"] is None
        assert last_row(env, "status") == ("NO_SUGGESTION",)
    env.llm.review = llm()
    before = env.llm.calls
    body = suggest(env, 4).json()
    assert env.llm.calls - before == 1 and "LLM_INVALID" not in body["warnings"] and body["status"] == "PENDING"


def test_rule_125(review):
    """LLM の呼び出しが失敗したとき、エラーにせず警告 LLM_UNAVAILABLE を付け、判定事例だけを付けた NO_SUGGESTION を返す"""
    env = review
    env.llm.down = True
    r = suggest(env, 4)
    assert r.status_code == 200
    body = r.json()
    assert "LLM_UNAVAILABLE" in body["warnings"]
    assert body["status"] == "NO_SUGGESTION" and body["decision"] is None and body["resolution"] is None and body["note"] is None
    assert body["precedents"] and all(p["content"] and p["path"].startswith("report/") for p in body["precedents"])
    row = last_row(env, "status, precedents, warnings")
    assert row[0] == "NO_SUGGESTION" and len(row[1]) == len(body["precedents"]) and "LLM_UNAVAILABLE" in row[2]


def test_rule_126(review):
    """LLM の出力は、decision が actioned・dismissed・insufficient のいずれかで note が空でないときだけ有効とされる"""
    env = review
    ok = lambda **kw: review_mod.parse(json.dumps(llm(**kw), ensure_ascii=False))          # noqa: E731
    for d in ("actioned", "dismissed", "insufficient"):
        assert ok(decision=d) is not None and ok(decision=d)["decision"] == d
    for d in ("banned", "ACTIONED", "", "open", "warning", None, 1):
        assert ok(decision=d) is None, d
    for note in ("", "   ", "\n\t", None, 5, ["x"]):
        for d in ("actioned", "dismissed", "insufficient"):
            assert ok(decision=d, note=note) is None, (d, note)
    assert review_mod.parse(json.dumps({"decision": "dismissed"})) is None                 # note なし
    assert review_mod.parse(json.dumps({"note": "根拠 [1]"})) is None                       # decision なし
    assert review_mod.parse(json.dumps({"decision": "dismissed", "note": "根拠 [1]"})) is not None
    # 提案の API を通しても同じ
    for review_out, valid in ((llm(decision="banned"), False), (llm(note="  "), False), (llm(decision="dismissed", resolution="none"), True),
                              (llm(decision="insufficient", resolution="none"), True), (llm(), True)):
        env.llm.review = review_out
        assert ("LLM_INVALID" not in suggest(env, 4).json()["warnings"]) is valid, review_out


def test_rule_127(review):
    """LLM の decision が actioned なのに resolution が定められた 4 種の措置でないとき、出力は無効とされる"""
    env = review
    for res in ("none", "ban", "WARNING", "", None, "14day_suspension", "dismissed"):
        assert review_mod.parse(json.dumps(llm(resolution=res))) is None, res
        env.llm.review = llm(resolution=res)
        body = suggest(env, 4).json()
        assert "LLM_INVALID" in body["warnings"] and body["status"] == "NO_SUGGESTION" and body["resolution"] is None, res
    for res in RESOLUTIONS:
        env.llm.review = llm(resolution=res)
        body = suggest(env, 4).json()
        assert "LLM_INVALID" not in body["warnings"] and body["status"] == "PENDING" and body["resolution"] == res, res
    # actioned 以外では resolution が何であっても無効にはならない
    assert review_mod.parse(json.dumps(llm(decision="dismissed", resolution="ban"))) is not None


def test_rule_128(review):
    """LLM の decision が actioned 以外のとき、LLM が返した resolution は捨てられ null になる"""
    env = review
    for decision in ("dismissed", "insufficient"):
        for res in (*RESOLUTIONS, "none", "ban"):
            assert review_mod.parse(json.dumps(llm(decision=decision, resolution=res)))["resolution"] is None, (decision, res)
            env.llm.review = llm(decision=decision, resolution=res)
            body = suggest(env, 4).json()
            assert body["resolution"] is None, (decision, res)
            assert last_row(env, "suggested_resolution") == (None,)
    env.llm.review = llm(decision="dismissed", resolution="permanent_ban")
    body = suggest(env, 4).json()
    assert (body["status"], body["decision"], body["resolution"]) == ("PENDING", "dismissed", None)
    env.llm.review = llm(decision="actioned", resolution="permanent_ban")
    assert suggest(env, 4).json()["resolution"] == "permanent_ban"


def test_rule_129(review):
    """提案の checks は最大 5 件・各 200 文字まで、note は 2000 文字までに切り詰められる"""
    env = review
    note = "事例 [1] による。" + "あ" * 3000
    checks = [f"{i}:" + "c" * 300 for i in range(8)]
    env.llm.review = llm(decision="dismissed", resolution="none", note=note, checks=checks)
    body = suggest(env, 4).json()
    assert body["status"] == "PENDING"
    assert body["note"] == note[:2000] and len(body["note"]) == 2000
    assert body["checks"] == [c[:200] for c in checks[:5]] and len(body["checks"]) == 5
    assert all(len(c) == 200 for c in body["checks"])
    row = last_row(env, "note, checks")
    assert row[0] == note[:2000] and row[1] == [c[:200] for c in checks[:5]]
    # 上限ちょうどはそのまま
    env.llm.review = llm(note="[1]" + "い" * 1997, checks=["d" * 200] * 5)
    body = suggest(env, 4).json()
    assert len(body["note"]) == 2000 and body["checks"] == ["d" * 200] * 5


def test_rule_130(review):
    """LLM が insufficient と答えたとき、警告 INSUFFICIENT が付き提案は NO_SUGGESTION になる(decision と resolution は null、note と checks は残る)"""
    env = review
    env.llm.review = llm(decision="insufficient", resolution="7day_suspension", note="事例 [1] からは判断できない。",
                         checks=["走行ログを確認する", "メッセージ履歴を確認する"])
    r = suggest(env, 4)
    assert r.status_code == 200
    body = r.json()
    assert "INSUFFICIENT" in body["warnings"]
    assert body["status"] == "NO_SUGGESTION" and body["decision"] is None and body["resolution"] is None
    assert body["note"] == "事例 [1] からは判断できない。"
    assert body["checks"] == ["走行ログを確認する", "メッセージ履歴を確認する"]
    row = last_row(env, "status, suggested_decision, suggested_resolution, note, checks, warnings")
    assert row[:5] == ("NO_SUGGESTION", None, None, "事例 [1] からは判断できない。", ["走行ログを確認する", "メッセージ履歴を確認する"])
    assert "INSUFFICIENT" in row[5]
    env.llm.review = llm(decision="dismissed", resolution="none")
    assert "INSUFFICIENT" not in suggest(env, 4).json()["warnings"]


def test_rule_131(review):
    """提案の note が判定事例の番号を 1 つも引用していないとき、警告 UNCITED が付く(提案自体は PENDING のまま出る)"""
    env = review
    for decision, resolution in (("actioned", "warning"), ("dismissed", "none")):
        for note in ("同種の事例では警告としている。", "事例 [99] と同じ扱いとする。", "事例 [0] による。", "事例 1 による。"):
            env.llm.review = llm(decision=decision, resolution=resolution, note=note)
            body = suggest(env, 4).json()
            assert "UNCITED" in body["warnings"], note
            assert body["status"] == "PENDING" and body["decision"] == decision, note
            assert last_row(env, "status") == ("PENDING",)
            assert not any(p["cited"] for p in body["precedents"])
        env.llm.review = llm(decision=decision, resolution=resolution, note="事例 [1] と同じ扱いとする。")
        body = suggest(env, 4).json()
        assert "UNCITED" not in body["warnings"] and body["status"] == "PENDING"


def test_rule_132(review):
    """有効な actioned / dismissed の提案ができたとき status は PENDING、それ以外は NO_SUGGESTION で保存される"""
    env = review
    cases = [(llm(), "PENDING")] + [(llm(resolution=r), "PENDING") for r in RESOLUTIONS] + [
        (llm(decision="dismissed", resolution="none"), "PENDING"),
        (llm(decision="actioned", note="引用のない提案。"), "PENDING"),
        (llm(decision="insufficient", resolution="none"), "NO_SUGGESTION"),
        (llm(decision="actioned", resolution="none"), "NO_SUGGESTION"),
        ("not json", "NO_SUGGESTION"),
    ]
    for out, want in cases:
        env.llm.review = out
        body = suggest(env, 4).json()
        assert body["status"] == want, out
        assert last_row(env, "status") == (want,), out
    env.llm.review = llm()
    env.llm.down = True
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION" and last_row(env, "status") == ("NO_SUGGESTION",)
    env.llm.down = False
    execute(env, "DELETE FROM drag.document WHERE source = 'gns-reports'")
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION" and last_row(env, "status") == ("NO_SUGGESTION",)
    assert n_rows(env) == len(cases) + 2


def test_rule_133(review):
    """提案を求めるたびに(提案なしの場合も)、通報 ID・作成者・状態・提案内容・確認事項・提示した判定事例・警告・モデル名が review.suggestion に 1 行残る"""
    env = review
    cols = ("report_id, created_by, status, suggested_decision, suggested_resolution, note, checks, precedents, warnings, model,"
            " created_at > now() - interval '1 minute'")
    rid = add_report(env, reported=3)
    b1 = suggest(env, rid).json()                                    # 提案あり
    assert n_rows(env) == 1
    row = last_row(env, cols)
    assert row[:6] == (rid, "9003", "PENDING", "actioned", "warning", "同種の事例では初回は警告としている [1]。")
    assert row[6] == ["メッセージ履歴で妨害の事実を確認する"]
    assert [(p["n"], p["path"]) for p in row[7]] == [(p["n"], p["path"]) for p in b1["precedents"]] and row[7]
    assert all(p["content"] and "title" in p for p in row[7])
    assert row[8] == b1["warnings"] == ["PRIOR_ACTIONS"]
    assert row[9] == env.s.llm_model and row[10] is True
    env.llm.review = llm(decision="insufficient", resolution="none", note="判断できない [1]。", checks=["確認 A"])
    b2 = suggest(env, 4, headers=ADMIN | {"User-Role": "ADMIN,CS"}).json()    # 提案なし(insufficient)
    assert n_rows(env) == 2
    row = last_row(env, cols)
    assert row[:6] == (4, "9001", "NO_SUGGESTION", None, None, "判断できない [1]。") and row[6] == ["確認 A"]
    assert len(row[7]) == len(b2["precedents"]) > 0 and row[8] == ["INSUFFICIENT"] and row[9] == env.s.llm_model
    env.llm.down = True
    b3 = suggest(env, 4).json()                                      # 提案なし(LLM 障害)
    assert n_rows(env) == 3
    row = last_row(env, cols)
    assert row[:6] == (4, "9003", "NO_SUGGESTION", None, None, None) and row[6] == []
    assert len(row[7]) == len(b3["precedents"]) > 0 and row[8] == ["LLM_UNAVAILABLE"]
    env.llm.down = False
    execute(env, "DELETE FROM drag.document WHERE source = 'gns-reports'")
    suggest(env, 4)                                                  # 提案なし(事例なし)
    assert n_rows(env) == 4
    row = last_row(env, cols)
    assert row[:6] == (4, "9003", "NO_SUGGESTION", None, None, None) and row[6] == [] and row[7] == [] and row[8] == ["NO_PRECEDENT"]
    ids = [r[0] for r in rows(env, "SELECT id FROM review.suggestion ORDER BY id")]
    assert len(set(ids)) == 4 and b1["id"] == ids[0]


def test_rule_134(review):
    """提示した判定事例には、提案の note が引用したかどうか(cited)が 1 件ずつ記録される"""
    env = review
    env.llm.review = llm(note="事例 [2] と [3] に当たる。[2] を重く見る。[7] は無関係。")
    body = suggest(env, 4).json()
    assert len(body["precedents"]) == 3
    assert [(p["n"], p["cited"]) for p in body["precedents"]] == [(1, False), (2, True), (3, True)]
    assert [(p["n"], p["cited"]) for p in last_row(env, "precedents")[0]] == [(1, False), (2, True), (3, True)]
    env.llm.review = llm(note="事例 [1] による。")
    body = suggest(env, 4).json()
    assert [p["cited"] for p in body["precedents"]] == [True, False, False]
    env.llm.review = llm(note="引用なし。")
    body = suggest(env, 4).json()
    assert [p["cited"] for p in body["precedents"]] == [False, False, False]
    assert all(isinstance(p["cited"], bool) for p in last_row(env, "precedents")[0])


def test_rule_135(review):
    """提案の作成は通報の状態を変えず、判定は担当者の判定操作でだけ書き込まれる"""
    env = review
    reviewing = add_report(env, status="reviewing")
    for rid in (4, reviewing):
        before = rows(env, "SELECT * FROM player.reports WHERE id = %s", rid)
        for out in (llm(), llm(resolution="permanent_ban"), llm(decision="dismissed", resolution="none"), llm(decision="insufficient")):
            env.llm.review = out
            assert suggest(env, rid).status_code == 200
            assert rows(env, "SELECT * FROM player.reports WHERE id = %s", rid) == before
        assert env.review.get("/api/review/reports", headers=STAFF).status_code == 200
        assert stats(env).status_code == 200
        assert rows(env, "SELECT * FROM player.reports WHERE id = %s", rid) == before
    assert decide_review(env, 4, decision="dismissed", resolution=None).status_code == 200
    assert rows(env, "SELECT status, resolution, reviewed_by FROM player.reports WHERE id = 4") == [("dismissed", None, 9003)]
    assert rows(env, "SELECT status FROM player.reports WHERE id = %s", reviewing) == [("reviewing",)]


def test_rule_136(review):
    """LLM に渡す内容は通報の理由・対象タイトル・本文・過去の措置歴・判定事例だけで、通報者・被通報者のユーザー名は渡さない"""
    env = review
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7777701, 'reporter_zq9x', 'JP', 'active'),"
                 " (7777702, 'reported_zq9x', 'JP', 'active')")
    add_report(env, reporter=7777701, reported=7777702, status="actioned", resolution="7day_suspension", reason="cheating",
               detail="壁抜けをしていた。", note="ログで確認した。", created_at="2026-02-03 10:00+09", reviewed_by=8888801)
    rid = add_report(env, reporter=7777701, reported=7777702, reason="harassment", detail="対戦後に暴言を送られた件。", title_id=2)
    assert suggest(env, rid).status_code == 200
    system, user, _ = env.llm.last_review
    assert "理由の分類: harassment" in user and "対象タイトル: ネオン・ドリフト" in user and "内容: 対戦後に暴言を送られた件。" in user
    assert "2026-02-03 cheating → actioned(7day_suspension)" in user                   # 過去の措置歴
    precedents = last_row(env, "precedents")[0]
    assert precedents and all(p["content"].strip() in user for p in precedents)           # 判定事例
    for forbidden in ("reporter_zq9x", "reported_zq9x", "7777701", "7777702", "8888801", "sample_player"):
        assert forbidden not in user and forbidden not in system, forbidden
    # 渡した内容は上の 5 種類の区画だけでできている
    import re
    rest = re.sub(r"<通報>\n理由の分類: .*\n対象タイトル: .*\n内容: .*\n</通報>", "", user)
    rest = re.sub(r"<過去の措置歴>\n(- .*\n)*</過去の措置歴>", "", rest)
    rest = re.sub(r"<判定事例>\n[\s\S]*\n</判定事例>", "", rest)
    assert rest.strip() == ""


def test_rule_137(review):
    """判定事例の検索語には通報の理由と本文だけが使われ、通報者・被通報者のユーザー名は含まれない"""
    env = review
    seen = []
    hook(env.search, seen)
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (7777701, 'reporter_zq9x', 'JP', 'active'),"
                 " (7777702, 'reported_zq9x', 'JP', 'active')")
    rid = add_report(env, reporter=7777701, reported=7777702, reason="cheating", detail="ランキングで不正な記録を出していた。", title_id=2)
    assert suggest(env, rid).status_code == 200
    assert suggest(env, 4).status_code == 200
    q1, q2 = (json.loads(r.content)["question"] for r in seen)
    assert q1 == "cheating ランキングで不正な記録を出していた。"
    assert q2 == "harassment 協力プレイ中に何度もわざと味方を妨害された。"
    for q in (q1, q2):
        for forbidden in ("reporter_zq9x", "reported_zq9x", "sample_player", "7777701", "7777702", "ネオン・ドリフト", "星降る王国"):
            assert forbidden not in q, forbidden


def test_rule_138(review):
    """審査アシスト経由の判定で、player サービスが 404 を返せば 404、409 を返せば 409、その他の 200 以外は 422 になる"""
    env = review
    assert decide_review(env, 999999).status_code == 404
    for rid in (1, 3):
        assert decide_review(env, rid).status_code == 409
    # その他の 200 以外(player サービスの 400 · 422): API の入力検証を通らない値は Reviewer に直接渡して確かめる
    roles = ["CS"]
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "actioned", "warning", NOTE, roles, "not-a-number")        # player: 400
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "actioned", None, NOTE, roles, "9003")                     # player: 422
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "actioned", "warning", "短い", roles, "9003")              # player: 422
    with pytest.raises(review_mod.NotFound):
        env.reviewer.decide(999999, "actioned", "warning", NOTE, roles, "9003")
    with pytest.raises(review_mod.AlreadyDecided):
        env.reviewer.decide(1, "actioned", "warning", NOTE, roles, "9003")
    handlers = env.review.app.exception_handlers
    assert handlers[review_mod.Invalid](None, review_mod.Invalid()).status_code == 422
    assert handlers[review_mod.NotFound](None, review_mod.NotFound()).status_code == 404
    assert handlers[review_mod.AlreadyDecided](None, review_mod.AlreadyDecided()).status_code == 409
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    assert decide_review(env, 4).status_code == 200


def test_rule_139(review):
    """判定が成立したとき、その通報の最新の提案が PENDING なら DECIDED になり、最終判定・最終措置・判定日時・判定者が記録される"""
    env = review
    sid = suggest(env, 4).json()["id"]
    assert last_row(env, "status, final_decision, final_resolution, decided_at, decided_by") == ("PENDING", None, None, None, None)
    r = decide_review(env, 4, decision="actioned", resolution="7day_suspension", headers={"User-Role": "ROLE_CS", "User-Id": "9007"})
    assert r.status_code == 200
    row = rows(env, "SELECT status, final_decision, final_resolution, decided_at IS NOT NULL, decided_at > now() - interval '1 minute',"
                    " decided_by FROM review.suggestion WHERE id = %s", sid)[0]
    assert row == ("DECIDED", "actioned", "7day_suspension", True, True, "9007")
    rid = add_report(env)
    sid = suggest(env, rid).json()["id"]
    assert decide_review(env, rid, decision="dismissed", resolution=None).status_code == 200
    assert rows(env, "SELECT status, final_decision, final_resolution, decided_at IS NOT NULL, decided_by FROM review.suggestion"
                     " WHERE id = %s", sid)[0] == ("DECIDED", "dismissed", None, True, "9003")


def test_rule_140(review):
    """agreed は、最終判定と提案の decision が同じで、かつ resolution も同じ(両方 NULL を含む)ときだけ true になる"""
    env = review
    cases = [
        (("actioned", "warning"), ("actioned", "warning"), True),
        (("actioned", "permanent_ban"), ("actioned", "permanent_ban"), True),
        (("dismissed", "none"), ("dismissed", None), True),                  # 両方 NULL
        (("actioned", "warning"), ("actioned", "7day_suspension"), False),   # 判定だけ同じ
        (("actioned", "warning"), ("dismissed", None), False),
        (("dismissed", "none"), ("actioned", "warning"), False),
        (("actioned", "30day_suspension"), ("actioned", "permanent_ban"), False),
    ]
    for (sd, sr), (fd, fr), want in cases:
        rid = add_report(env)
        env.llm.review = llm(decision=sd, resolution=sr)
        sid = suggest(env, rid).json()["id"]
        r = decide_review(env, rid, decision=fd, resolution=fr)
        assert r.status_code == 200
        assert r.json()["agreedWithSuggestion"] is want, (sd, sr, fd, fr)
        assert rows(env, "SELECT agreed FROM review.suggestion WHERE id = %s", sid) == [(want,)], (sd, sr, fd, fr)


def test_rule_141(review):
    """判定が成立したとき、その通報の残りの PENDING の提案(古い提案)はすべて SUPERSEDED になる"""
    env = review
    ids = [suggest(env, 4).json()["id"] for _ in range(4)]
    other = add_report(env)
    other_sid = suggest(env, other).json()["id"]
    assert {r[0] for r in rows(env, "SELECT status FROM review.suggestion")} == {"PENDING"}
    assert decide_review(env, 4).status_code == 200
    got = dict(rows(env, "SELECT id, status FROM review.suggestion WHERE report_id = 4"))
    assert got == {ids[0]: "SUPERSEDED", ids[1]: "SUPERSEDED", ids[2]: "SUPERSEDED", ids[3]: "DECIDED"}
    assert rows(env, "SELECT status FROM review.suggestion WHERE id = %s", other_sid) == [("PENDING",)]     # 別の通報は触らない
    assert rows(env, "SELECT count(*) FROM review.suggestion WHERE report_id = 4 AND status = 'PENDING'")[0][0] == 0


def test_rule_142(review):
    """通報の最新の提案が PENDING でない(NO_SUGGESTION など)とき、どの提案も DECIDED にならず agreedWithSuggestion は null で返る"""
    env = review
    first = suggest(env, 4).json()
    assert first["status"] == "PENDING"
    env.llm.down = True
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION"             # 最新は NO_SUGGESTION
    env.llm.down = False
    r = decide_review(env, 4)
    assert r.status_code == 200 and r.json()["agreedWithSuggestion"] is None
    assert rows(env, "SELECT count(*) FROM review.suggestion WHERE status = 'DECIDED'")[0][0] == 0
    assert rows(env, "SELECT count(*) FROM review.suggestion WHERE agreed IS NOT NULL OR final_decision IS NOT NULL")[0][0] == 0
    # 提案が 1 件もない通報 · insufficient だけの通報も同じ
    none = add_report(env)
    r = decide_review(env, none)
    assert r.status_code == 200 and r.json()["agreedWithSuggestion"] is None
    insufficient = add_report(env)
    env.llm.review = llm(decision="insufficient", resolution="none")
    suggest(env, insufficient)
    r = decide_review(env, insufficient, decision="dismissed", resolution=None)
    assert r.status_code == 200 and r.json()["agreedWithSuggestion"] is None
    assert rows(env, "SELECT count(*) FROM review.suggestion WHERE status = 'DECIDED'")[0][0] == 0


def test_rule_143(review, caplog):
    """判定を player サービスに書き込んだあと提案の記録の更新に失敗したとき、判定は成功として返り(agreedWithSuggestion は null)、エラーログだけが残る"""
    env = review
    assert suggest(env, 4).json()["status"] == "PENDING"
    execute(env, "DROP SCHEMA review CASCADE")                               # 提案の記録を更新できない
    with caplog.at_level(logging.ERROR, logger="domain_rag.review"):
        r = decide_review(env, 4)
    assert r.status_code == 200
    assert r.json() == {"reportId": 4, "status": "actioned", "resolution": "warning", "agreedWithSuggestion": None}
    assert rows(env, "SELECT status, resolution, reviewed_by FROM player.reports WHERE id = 4") == [("actioned", "warning", 9003)]
    errors = [x for x in caplog.records if x.name == "domain_rag.review" and x.levelno >= logging.ERROR]
    assert len(errors) == 1 and "4" in errors[0].getMessage()


def test_rule_144(review):
    """統計の days は 1〜365(既定 30)で、提案の作成日時がその日数以内のものだけを集計する"""
    env = review
    for bad in (0, -1, 366, 1000):
        assert stats(env, days=bad).status_code == 422, bad
    assert stats(env, days="x").status_code == 422
    for ok in (1, 30, 365):
        assert stats(env, days=ok).json()["days"] == ok
    assert stats(env).json()["days"] == 30
    for age in (0, 0, 2, 29, 31, 40, 364, 400):
        sug(env, status="PENDING", age_days=age)
    sug(env, status="DECIDED", fd="actioned", fr="warning", agreed=True, age_days=45)
    assert stats(env).json()["suggestions"] == 4                   # 既定 30 日: 0 · 0 · 2 · 29
    assert stats(env, days=1).json()["suggestions"] == 2
    assert stats(env, days=3).json()["suggestions"] == 3
    assert stats(env, days=35).json()["suggestions"] == 5
    assert stats(env, days=60).json()["suggestions"] == 7
    assert stats(env, days=365).json()["suggestions"] == 8
    # DECIDED の集計も作成日時で区切る
    assert stats(env).json()["decided"] == 0 and stats(env).json()["agreementRate"] is None
    assert stats(env, days=60).json()["decided"] == 1 and stats(env, days=60).json()["agreementRate"] == 1.0


def test_rule_145(review):
    """統計の担当者別内訳(byReviewer)は ADMIN ロールを持つときだけ返る"""
    env = review
    sug(env, fd="actioned", fr="warning", agreed=True, by="9003")
    sug(env, fd="dismissed", fr=None, agreed=False, by="9004")
    for h in (STAFF, {"User-Role": "CS"}, {"User-Role": "PLAYER,CS,HR"}):
        body = stats(env, headers=h).json()
        assert "byReviewer" not in body and "9004" not in json.dumps(body), h
    for h in (ADMIN, {"User-Role": "CS,ADMIN"}, {"User-Role": "ROLE_ADMIN"}):
        body = stats(env, headers=h).json()
        assert set(body["byReviewer"]) == {"9003", "9004"}, h
        assert body["byReviewer"]["9003"]["decided"] == 1 and body["byReviewer"]["9003"]["agreementRate"] == 1.0
        assert body["byReviewer"]["9004"]["agreementRate"] == 0.0


def test_rule_146(review):
    """agreementRate は判定と措置の両方が一致した件数を DECIDED の件数で割った値で、DECIDED が 0 件なら null になる"""
    env = review
    assert stats(env).json()["agreementRate"] is None                      # 提案が 0 件
    sug(env, status="PENDING")
    sug(env, status="NO_SUGGESTION", sd=None, sr=None)
    sug(env, status="SUPERSEDED")
    body = stats(env).json()
    assert body["decided"] == 0 and body["agreementRate"] is None          # DECIDED が 0 件
    sug(env, fd="actioned", fr="warning", agreed=True)                     # 判定 · 措置とも一致
    sug(env, fd="actioned", fr="7day_suspension", agreed=False)            # 判定だけ一致
    sug(env, fd="dismissed", fr=None, agreed=False)
    sug(env, sd="dismissed", sr=None, fd="actioned", fr="warning", agreed=False)
    body = stats(env).json()
    assert body["decided"] == 4 and body["agreementRate"] == 0.25
    sug(env, sd="dismissed", sr=None, fd="dismissed", fr=None, agreed=True)
    sug(env, sd="dismissed", sr=None, fd="dismissed", fr=None, agreed=True)
    assert stats(env).json()["agreementRate"] == 0.5                       # 3 / 6
    # 実際の流れで作った 1 件でも同じ(一致 1 / 判定 1)
    execute(env, "TRUNCATE review.suggestion")
    from h import suggest as _s
    _s(env, 4)
    assert decide_review(env, 4).json()["agreedWithSuggestion"] is True
    rid = add_report(env)
    _s(env, rid)
    assert decide_review(env, rid, resolution="permanent_ban").json()["agreedWithSuggestion"] is False
    assert stats(env).json()["agreementRate"] == 0.5


def test_rule_147(review):
    """decisionAgreementRate は措置を問わず判定(actioned / dismissed)だけが一致した件数を DECIDED の件数で割った値である"""
    env = review
    assert stats(env).json()["decisionAgreementRate"] is None
    sug(env, status="PENDING")
    sug(env, status="NO_SUGGESTION", sd=None, sr=None)
    sug(env, fd="actioned", fr="warning", agreed=True)                     # 判定 · 措置とも一致
    sug(env, fd="actioned", fr="permanent_ban", agreed=False)              # 措置は違うが判定は一致
    sug(env, fd="actioned", fr="7day_suspension", agreed=False)            # 同上
    sug(env, fd="dismissed", fr=None, agreed=False)                        # 判定が違う
    sug(env, sd="dismissed", sr=None, fd="actioned", fr="warning", agreed=False)
    body = stats(env).json()
    assert body["decided"] == 5
    assert body["decisionAgreementRate"] == 0.6 and body["agreementRate"] == 0.2
    sug(env, sd="dismissed", sr=None, fd="dismissed", fr=None, agreed=True)
    sug(env, sd="dismissed", sr=None, fd="dismissed", fr=None, agreed=True)
    sug(env, sd="dismissed", sr=None, fd="dismissed", fr=None, agreed=True)
    assert stats(env).json()["decisionAgreementRate"] == 0.75              # 6 / 8


def test_rule_148(review):
    """suggestionRate は NO_SUGGESTION 以外の件数を全提案件数で割った値で、提案が 0 件なら null になる"""
    env = review
    assert stats(env).json()["suggestionRate"] is None and stats(env).json()["suggestions"] == 0
    sug(env, status="NO_SUGGESTION", sd=None, sr=None)
    assert stats(env).json()["suggestionRate"] == 0.0
    sug(env, status="NO_SUGGESTION", sd=None, sr=None)
    sug(env, status="PENDING")
    sug(env, status="SUPERSEDED")
    sug(env, fd="dismissed", fr=None, agreed=False)
    body = stats(env).json()
    assert body["suggestions"] == 5 and body["noSuggestion"] == 2 and body["suggestionRate"] == 0.6
    sug(env, status="PENDING", age_days=100)                               # 期間外は数えない
    assert stats(env).json()["suggestionRate"] == 0.6
    for _ in range(3):
        sug(env, status="PENDING")
    assert stats(env).json()["suggestionRate"] == 0.75                     # 6 / 8


def test_rule_149(review):
    """厳しさは dismissed(0)< warning < 7day_suspension < 30day_suspension < permanent_ban の順で比べ、提案の方が重ければ aiStricter、担当者の方が重ければ humanStricter に数える"""
    env = review
    ladder = [("dismissed", None), ("actioned", "warning"), ("actioned", "7day_suspension"), ("actioned", "30day_suspension"),
              ("actioned", "permanent_ban")]
    for i, low in enumerate(ladder):
        for j, high in enumerate(ladder):
            execute(env, "TRUNCATE review.suggestion")
            sug(env, sd=high[0], sr=high[1], fd=low[0], fr=low[1], agreed=(i == j))       # 提案 = high、担当者 = low
            body = stats(env).json()
            want = (1, 0) if j > i else (0, 1) if j < i else (0, 0)
            assert (body["aiStricter"], body["humanStricter"]) == want, (high, low)
    execute(env, "TRUNCATE review.suggestion")
    sug(env, sd="actioned", sr="permanent_ban", fd="dismissed", fr=None, agreed=False)     # 提案が重い
    sug(env, sd="actioned", sr="30day_suspension", fd="actioned", fr="7day_suspension", agreed=False)
    sug(env, sd="dismissed", sr=None, fd="actioned", fr="warning", agreed=False)           # 担当者が重い
    sug(env, sd="actioned", sr="warning", fd="actioned", fr="warning", agreed=True)
    sug(env, status="PENDING", sd="actioned", sr="permanent_ban")                          # 判定前は数えない
    body = stats(env).json()
    assert (body["aiStricter"], body["humanStricter"]) == (2, 1)


def test_rule_150(review):
    """medianDecisionSeconds は DECIDED の提案について作成から判定までの秒数の中央値で、対象がなければ null になる"""
    env = review
    assert stats(env).json()["medianDecisionSeconds"] is None
    sug(env, status="PENDING", secs=5000)
    sug(env, status="NO_SUGGESTION", sd=None, sr=None, secs=7000)
    sug(env, status="SUPERSEDED", secs=9000)
    assert stats(env).json()["medianDecisionSeconds"] is None            # DECIDED がない
    for secs in (100, 10, 20):
        sug(env, fd="actioned", fr="warning", agreed=True, secs=secs)
    assert stats(env).json()["medianDecisionSeconds"] == 20.0            # 奇数件: 中央の値
    sug(env, fd="actioned", fr="warning", agreed=True, secs=30)
    assert stats(env).json()["medianDecisionSeconds"] == 25.0            # 偶数件: 中央 2 件の平均
    sug(env, fd="actioned", fr="warning", agreed=True, secs=3600.5)
    assert stats(env).json()["medianDecisionSeconds"] == 30.0
    # 実際の流れ: 作成から判定までの時間
    execute(env, "TRUNCATE review.suggestion")
    from h import suggest as _s
    _s(env, 4)
    execute(env, "UPDATE review.suggestion SET created_at = created_at - interval '90 seconds'")
    assert decide_review(env, 4).status_code == 200
    assert 90 <= stats(env).json()["medianDecisionSeconds"] < 100


def test_rule_151(review):
    """統計の byWarning は DECIDED の提案を警告ごとに集計し、警告のない提案は「(なし)」にまとめる"""
    env = review
    assert stats(env).json()["byWarning"] == {}
    sug(env, fd="actioned", fr="warning", agreed=True, warnings=[], secs=10)
    sug(env, fd="dismissed", fr=None, agreed=False, warnings=[], secs=30)
    sug(env, fd="actioned", fr="warning", agreed=True, warnings=["UNCITED"], secs=50)
    sug(env, fd="dismissed", fr=None, agreed=False, warnings=["UNCITED", "PRIOR_ACTIONS"], secs=70)
    sug(env, status="PENDING", warnings=["SEARCH_DEGRADED"])                 # DECIDED 以外は集計しない
    sug(env, status="NO_SUGGESTION", sd=None, sr=None, warnings=["NO_PRECEDENT"])
    sug(env, status="SUPERSEDED", warnings=[])
    by = stats(env).json()["byWarning"]
    assert set(by) == {"(なし)", "UNCITED", "PRIOR_ACTIONS"}
    assert by["(なし)"]["decided"] == 2 and by["(なし)"]["agreementRate"] == 0.5
    assert by["UNCITED"]["decided"] == 2 and by["UNCITED"]["agreementRate"] == 0.5
    assert by["PRIOR_ACTIONS"]["decided"] == 1 and by["PRIOR_ACTIONS"]["agreementRate"] == 0.0
