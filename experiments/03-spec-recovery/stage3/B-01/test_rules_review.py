"""規則 106–147: 通報審査アシスト(提案 · 判定 · 統計)。"""
import json
import logging
import re

import pytest
from psycopg import errors

from conftest import ADMIN, PLAYER4, STAFF, execute, rows

# CS と ADMIN の両方を持つ担当者(判定事例のソースは CS ロールにだけ見える)。
LEAD = {"User-Role": "ROLE_CS,ADMIN", "User-Id": "9001"}
from _helpers import NOTE, ins_suggestion, new_report, pdecide, rdecide, stats, suggest, suggestions
from domain_rag import review as review_mod
from domain_rag.lookups import RESOLUTIONS

R = "/api/review/reports"
GOOD = {"decision": "actioned", "resolution": "warning", "note": "同種の事例では初回は警告としている [1]。",
        "checks": ["メッセージ履歴で妨害の事実を確認する"]}


def _report_rows(env):
    return rows(env, "SELECT id, status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports ORDER BY id")


def _no_precedents(env):
    execute(env, "DELETE FROM drag.document WHERE source = 'gns-reports'")


def test_rule_106(review):
    """審査アシストの API(/api/review/…)は CS か ADMIN のロールが無いとき 403 で拒否する"""
    env = review
    body = {"decision": "actioned", "resolution": "warning", "note": NOTE}
    for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "PLAYER", "User-Id": "9003"}, {"User-Role": "HR,AUDITOR", "User-Id": "9003"}):
        assert env.review.get(R, headers=h).status_code == 403, h
        assert env.review.get(R, params={"status": "actioned"}, headers=h).status_code == 403, h
        assert env.review.post(f"{R}/4/suggestion", headers=h).status_code == 403, h
        assert env.review.post(f"{R}/4/decision", json=body, headers=h).status_code == 403, h
        assert env.review.get("/api/review/stats", headers=h).status_code == 403, h
    assert suggestions(env) == [] and rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for h in (STAFF, ADMIN):
        assert env.review.get(R, headers=h).status_code == 200
        assert env.review.get("/api/review/stats", headers=h).status_code == 200
        assert env.review.post(f"{R}/4/suggestion", headers=h).status_code == 200
    assert env.review.post(f"{R}/4/decision", json=body, headers=ADMIN).status_code == 200


def test_rule_107(review):
    """審査アシストが下流(プレイヤーサービス・検索)に渡すロールは CS・ADMIN だけに絞り、それ以外のロールは引き継がない"""
    env = review
    seen = []
    # 下流へ出ていくリクエストのヘッダーを見る(httpx の event hook — 振る舞いは変えない)。
    env.player.event_hooks["request"].append(lambda req: seen.append(("player", req.method, req.url.path, req.headers.get("user-role"))))
    env.search.event_hooks["request"].append(lambda req: seen.append(("search", req.method, req.url.path, req.headers.get("user-role"))))
    for header, expect in (("ROLE_CS,PLAYER,HR", {"CS"}), ("PLAYER,ADMIN,ROLE_CS,AUDITOR", {"ADMIN", "CS"}), ("HR,ROLE_ADMIN", {"ADMIN"})):
        seen.clear()
        h = {"User-Role": header, "User-Id": "9003"}
        rid = new_report(env)
        assert env.review.get(R, headers=h).status_code == 200
        assert env.review.post(f"{R}/{rid}/suggestion", headers=h).status_code == 200
        assert rdecide(env, rid, headers=h).status_code == 200
        assert {(s[0], s[1], s[2]) for s in seen} == {("player", "GET", "/api/player/reports"), ("player", "GET", f"/api/player/reports/{rid}"),
                                                    ("search", "POST", "/api/rag/search"),
                                                    ("player", "POST", f"/api/player/reports/{rid}/decision")}
        for s in seen:
            got = [x.strip().upper().removeprefix("ROLE_") for x in (s[3] or "").split(",")]
            assert set(got) == expect and len(got) == len(expect), (header, s)


def test_rule_108(review):
    """審査アシストの通報一覧の status が open・reviewing・actioned・dismissed 以外のとき入力検証で拒否する(既定は open)"""
    env = review
    rv = new_report(env, status="reviewing")
    for status in ("closed", "OPEN", "", "all", "open,actioned", "pending", "open "):
        assert env.review.get(R, params={"status": status}, headers=STAFF).status_code == 422, status
    for status, ids in {"open": [4], "reviewing": [rv], "actioned": [1, 2], "dismissed": [3]}.items():
        r = env.review.get(R, params={"status": status}, headers=STAFF)
        assert r.status_code == 200 and [x["id"] for x in r.json()["reports"]] == ids, status
    r = env.review.get(R, headers=STAFF)
    assert [(x["id"], x["status"]) for x in r.json()["reports"]] == [(4, "open")]


def test_rule_109(review):
    """プレイヤーサービスが応答しないとき、審査アシストの通報一覧・提案・判定は 503 を返す"""
    env = review
    assert suggest(env).status_code == 200                       # 落とす前は動いている
    n = len(suggestions(env))
    env.player.close()                                           # プレイヤーサービスへの接続が失われた(呼び出しは例外になる)
    assert env.review.get(R, headers=STAFF).status_code == 503
    assert env.review.get(R, params={"status": "actioned"}, headers=STAFF).status_code == 503
    assert suggest(env).status_code == 503
    assert rdecide(env).status_code == 503
    assert rdecide(env, 4, "dismissed", None, headers=ADMIN).status_code == 503
    assert len(suggestions(env)) == n and suggestions(env)[0]["status"] == "PENDING"
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]


def test_rule_110(review):
    """存在しない通報への提案の要求は 404 を返す"""
    env = review
    calls = env.llm.calls
    for rid in (99999, 0, 5):
        assert suggest(env, rid).status_code == 404, rid
    assert suggestions(env) == [] and env.llm.calls == calls


def test_rule_111(review):
    """通報が open でも reviewing でもない(判定済み)とき、提案の要求は 409 で拒否し、提案の記録も作らない"""
    env = review
    calls = env.llm.calls
    decided = new_report(env)
    assert pdecide(env, decided, "dismissed", None).status_code == 200
    for rid in (1, 2, 3, decided):                               # 1 · 2 = actioned、3 = dismissed
        assert suggest(env, rid).status_code == 409, rid
        assert suggest(env, rid, headers=ADMIN).status_code == 409, rid
    assert suggestions(env) == [] and env.llm.calls == calls
    # open · reviewing は受け付ける。
    assert suggest(env, 4).status_code == 200
    assert suggest(env, new_report(env, status="reviewing")).status_code == 200
    assert len(suggestions(env)) == 2
    # 提案の後で判定された通報も、以後は 409。
    assert rdecide(env, 4).status_code == 200
    assert suggest(env, 4).status_code == 409 and len(suggestions(env)) == 2


def test_rule_112(review):
    """被通報者の過去の通報に actioned のものがあるとき、提案に警告 PRIOR_ACTIONS を付ける"""
    env = review
    with_actioned = new_report(env, reporter=2, reported=3)      # 被通報者 3: 過去に actioned が 2 件
    only_dismissed = new_report(env, reporter=2, reported=1)     # 被通報者 1: 過去の通報は dismissed だけ
    r = suggest(env, with_actioned).json()
    assert "PRIOR_ACTIONS" in r["warnings"] and r["status"] == "PENDING"
    assert "PRIOR_ACTIONS" in suggestions(env, with_actioned)[0]["warnings"]
    assert "PRIOR_ACTIONS" not in suggest(env, only_dismissed).json()["warnings"]
    assert "PRIOR_ACTIONS" not in suggest(env, 4).json()["warnings"]            # 被通報者 4: 過去の通報なし
    # open のままの過去の通報だけでも付かない。判定されて actioned になれば付く。
    a = new_report(env, reporter=1, reported=2)
    b = new_report(env, reporter=4, reported=2)
    assert "PRIOR_ACTIONS" not in suggest(env, b).json()["warnings"]
    assert pdecide(env, a, "actioned", "warning").status_code == 200
    assert "PRIOR_ACTIONS" in suggest(env, b).json()["warnings"]


def _search_hook(env):
    seen = []
    env.search.event_hooks["request"].append(lambda req: seen.append(json.loads(req.content)))
    return seen


def test_rule_113(review):
    """判定事例の検索は通報の reason と detail をつないだ先頭 1000 文字で行い、判定事例のソース(precedent_source)に限定し、他のソースや本文が空のヒットは捨てる"""
    env = review
    seen = _search_hook(env)
    assert env.s.precedent_source == "gns-reports"
    r = suggest(env, 4).json()
    detail = rows(env, "SELECT detail FROM player.reports WHERE id = 4")[0][0]
    assert seen[-1]["question"] == f"harassment {detail}" and seen[-1]["sources"] == ["gns-reports"]
    # 長い通報 — reason + " " + detail の先頭 1000 文字。タイトルやストア商品に近い言葉でも、判定事例だけを使う。
    long_detail = "星降る王国のオンライン協力プレイで暴言。ネットワーク会員プラン。" + "迷惑行為が続いた。" * 200
    rid = new_report(env, reason="harassment", detail=long_detail)
    r2 = suggest(env, rid).json()
    assert len(f"harassment {long_detail}") > 1000
    assert seen[-1]["question"] == f"harassment {long_detail}"[:1000] and len(seen[-1]["question"]) == 1000
    assert seen[-1]["sources"] == ["gns-reports"]
    # detail が無い通報
    rid = new_report(env, reason="cheating", detail=None)
    r3 = suggest(env, rid).json()
    assert seen[-1]["question"].strip() == "cheating" and seen[-1]["sources"] == ["gns-reports"]
    indexed = {p for (p,) in rows(env, "SELECT path FROM drag.document WHERE source = 'gns-reports'")}
    assert rows(env, "SELECT count(*) FROM drag.document WHERE source <> 'gns-reports'")[0][0] > 0
    for res in (r, r2, r3):
        assert res["precedents"], res["warnings"]
        for p in res["precedents"]:
            assert p["path"] in indexed and p["path"].startswith("report/") and p["content"].strip()


def test_rule_114(review):
    """検索ヒットは文書(path)ごとに 1 件にまとめ、提案に使う判定事例は最大 precedent_top_k 件にする"""
    env = review
    # まとめ方そのもの: 同じ path の断片は 1 件に(本文はつなぐ)、件数は上限まで。
    hits = [{"path": "report/1", "title": "t1", "heading": "h", "content": "A"}, {"path": "report/2", "title": "t2", "heading": "h", "content": "B"},
            {"path": "report/1", "title": "t1", "heading": "h2", "content": "C"}, {"path": "report/3", "title": "t3", "heading": "h", "content": "D"}]
    merged = review_mod.by_document(hits, 2)
    assert [d["path"] for d in merged] == ["report/1", "report/2"] and "A" in merged[0]["content"] and "C" in merged[0]["content"]
    # 提案: 判定済みの通報を増やしてインデックスし直す(判定事例は 3 + 9 = 12 件)。
    for n in range(9):
        new_report(env, status="actioned", resolution="warning", detail=f"協力プレイ中に何度もわざと味方を妨害された。事例その {n}。",
                   note="メッセージ履歴と協力プレイの記録で妨害を確認したため警告とした。")
    env.ingestor.run()
    assert rows(env, "SELECT count(*) FROM drag.document WHERE source = 'gns-reports'")[0][0] == 12
    seen = _search_hook(env)
    assert env.s.precedent_top_k == 5
    r = suggest(env, 4).json()
    paths = [p["path"] for p in r["precedents"]]
    assert len(paths) == 5 and len(set(paths)) == 5 and [p["n"] for p in r["precedents"]] == [1, 2, 3, 4, 5]
    assert len(suggestions(env, 4)[-1]["precedents"]) == 5
    assert seen[-1]["topK"] >= 5
    for k in (2, 1, 7):
        env.s.precedent_top_k = k
        r = suggest(env, 4).json()
        paths = [p["path"] for p in r["precedents"]]
        assert len(paths) == k and len(set(paths)) == k, k
        assert "<判定事例>" in env.llm.last_review[1] and f"[{k}] " in env.llm.last_review[1] and f"[{k + 1}] " not in env.llm.last_review[1]


def test_rule_115(review):
    """判定事例の検索が縮退(degraded)で返ったとき、警告 SEARCH_DEGRADED を付けて処理を続ける"""
    env = review
    assert "SEARCH_DEGRADED" not in suggest(env, 4).json()["warnings"]
    env.ms.down = True                                           # 埋め込み · リランクが落ちた → キーワード検索だけで返る
    calls = env.llm.calls
    res = suggest(env, 4)
    assert res.status_code == 200
    r = res.json()
    assert "SEARCH_DEGRADED" in r["warnings"] and "SEARCH_UNAVAILABLE" not in r["warnings"]
    # 処理は続く: 事例を付け、LLM を呼び、提案が出る。
    assert r["precedents"] and env.llm.calls == calls + 1
    assert (r["status"], r["decision"], r["resolution"]) == ("PENDING", "actioned", "warning")
    row = suggestions(env, 4)[-1]
    assert "SEARCH_DEGRADED" in row["warnings"] and row["status"] == "PENDING"


def test_rule_116(review):
    """判定事例が 1 件も見つからないとき、警告 NO_PRECEDENT を付け、LLM を呼ばずに NO_SUGGESTION として記録する"""
    env = review
    _no_precedents(env)
    calls = env.llm.calls
    res = suggest(env, 4)
    assert res.status_code == 200
    r = res.json()
    assert "NO_PRECEDENT" in r["warnings"] and r["precedents"] == []
    assert env.llm.calls == calls
    assert (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None)
    got = suggestions(env, 4)
    assert len(got) == 1 and got[0]["id"] == r["id"] and got[0]["status"] == "NO_SUGGESTION"
    assert "NO_PRECEDENT" in got[0]["warnings"] and got[0]["suggested_decision"] is None and got[0]["precedents"] == []


def test_rule_117(review):
    """判定事例の検索が失敗したとき、エラーにせず警告 SEARCH_UNAVAILABLE を付け、LLM を呼ばずに NO_SUGGESTION として記録して返す"""
    env = review
    calls = env.llm.calls
    # (a) 検索サービスが 503 を返す: 埋め込みが落ちていて、キーワードも取れない(ひらがなだけの通報)。
    rid = new_report(env, reporter=1, reported=4, reason="いやがらせ", detail="ひどいことをなんどもされました")
    env.ms.down = True
    res = suggest(env, rid)
    env.ms.down = False
    assert res.status_code == 200
    r = res.json()
    assert r["warnings"] == ["SEARCH_UNAVAILABLE"] and r["precedents"] == []
    assert (r["status"], r["decision"], r["resolution"], r["note"], r["checks"]) == ("NO_SUGGESTION", None, None, None, [])
    # (b) 検索サービスに届かない。
    env.search.close()
    res = suggest(env, 4)
    assert res.status_code == 200
    r4 = res.json()
    assert "SEARCH_UNAVAILABLE" in r4["warnings"] and r4["status"] == "NO_SUGGESTION" and r4["precedents"] == []
    assert env.llm.calls == calls
    for report_id, resp in ((rid, r), (4, r4)):
        got = suggestions(env, report_id)
        assert len(got) == 1 and got[0]["id"] == resp["id"] and got[0]["status"] == "NO_SUGGESTION"
        assert "SEARCH_UNAVAILABLE" in got[0]["warnings"] and got[0]["suggested_decision"] is None and got[0]["model"] is None


def test_rule_118(review):
    """LLM の応答が不正な形式のとき 1 回だけやり直し(計 2 回まで)、それでも不正なら警告 LLM_INVALID を付けて NO_SUGGESTION にする"""
    env = review
    for n, bad in enumerate(("これは JSON ではありません", "[1, 2, 3]", {"decision": "unknown", "note": "x"}, "{")):
        env.llm.review = bad
        calls = env.llm.calls
        rid = new_report(env)
        res = suggest(env, rid)
        assert res.status_code == 200
        r = res.json()
        assert env.llm.calls == calls + 2, bad
        assert "LLM_INVALID" in r["warnings"] and (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None)
        row = suggestions(env, rid)[0]
        assert row["status"] == "NO_SUGGESTION" and "LLM_INVALID" in row["warnings"]
    # 正しい形式なら 1 回で済む(やり直さない)。
    env.llm.review = GOOD
    calls = env.llm.calls
    r = suggest(env, 4).json()
    assert env.llm.calls == calls + 1 and r["status"] == "PENDING" and "LLM_INVALID" not in r["warnings"]


def test_rule_119(review):
    """LLM の呼び出しが失敗したとき、やり直さずに警告 LLM_UNAVAILABLE を付け、判定事例だけを付けた NO_SUGGESTION を返す(エラーにしない)"""
    env = review
    env.llm.down = True
    calls = env.llm.calls
    res = suggest(env, 4)
    assert res.status_code == 200
    r = res.json()
    assert env.llm.calls == calls + 1
    assert "LLM_UNAVAILABLE" in r["warnings"] and "LLM_INVALID" not in r["warnings"]
    assert (r["status"], r["decision"], r["resolution"], r["note"], r["checks"]) == ("NO_SUGGESTION", None, None, None, [])
    assert r["precedents"] and all(p["content"] and p["path"].startswith("report/") for p in r["precedents"])
    row = suggestions(env, 4)[0]
    assert row["status"] == "NO_SUGGESTION" and "LLM_UNAVAILABLE" in row["warnings"] and len(row["precedents"]) == len(r["precedents"])


def _try(env, reply):
    """モデルの回答を reply にして、新しい通報に提案を求める。"""
    env.llm.review = reply
    rid = new_report(env, reporter=1, reported=4)
    res = suggest(env, rid)
    assert res.status_code == 200, res.text
    return rid, res.json()


def test_rule_120(review):
    """LLM の応答は、decision が actioned・dismissed・insufficient 以外、または note が空のとき不正として採用しない"""
    env = review
    bad = [{**GOOD, "decision": d} for d in ("warning", "ACTIONED", "", "open", None, 1)]
    bad += [{k: v for k, v in GOOD.items() if k != "decision"}]
    bad += [{**GOOD, "note": n} for n in ("", "   ", "\n\t", None, 123)]
    bad += [{k: v for k, v in GOOD.items() if k != "note"}]
    bad += [{"decision": "dismissed", "resolution": "none", "note": "", "checks": []},
            {"decision": "insufficient", "resolution": "none", "note": " ", "checks": []}]
    for reply in bad:
        assert review_mod.parse(json.dumps(reply, ensure_ascii=False)) is None, reply
        rid, r = _try(env, reply)
        assert "LLM_INVALID" in r["warnings"], reply
        assert (r["status"], r["decision"], r["resolution"], r["note"], r["checks"]) == ("NO_SUGGESTION", None, None, None, []), reply
        row = suggestions(env, rid)[0]
        assert (row["status"], row["suggested_decision"], row["note"]) == ("NO_SUGGESTION", None, None)
    # 3 つの decision は(note があれば)採用する。
    for reply, status in ((GOOD, "PENDING"), ({"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []}, "PENDING"),
                          ({"decision": "insufficient", "resolution": "none", "note": "事例から判断できない。", "checks": []}, "NO_SUGGESTION")):
        rid, r = _try(env, reply)
        assert "LLM_INVALID" not in r["warnings"] and r["status"] == status and r["note"] == reply["note"]


def test_rule_121(review):
    """LLM の decision が actioned なのに resolution が 4 つの措置のいずれでもないとき、応答を不正として採用しない"""
    env = review
    bad = [{**GOOD, "resolution": x} for x in ("none", "ban", "WARNING", "", None, "14day_suspension", 7)]
    bad += [{k: v for k, v in GOOD.items() if k != "resolution"}]
    for reply in bad:
        assert review_mod.parse(json.dumps(reply, ensure_ascii=False)) is None, reply
        rid, r = _try(env, reply)
        assert "LLM_INVALID" in r["warnings"], reply
        assert (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None), reply
        assert suggestions(env, rid)[0]["suggested_decision"] is None
    assert set(RESOLUTIONS) == {"warning", "7day_suspension", "30day_suspension", "permanent_ban"}
    for x in RESOLUTIONS:
        rid, r = _try(env, {**GOOD, "resolution": x})
        assert "LLM_INVALID" not in r["warnings"] and (r["status"], r["decision"], r["resolution"]) == ("PENDING", "actioned", x)
        assert suggestions(env, rid)[0]["suggested_resolution"] == x


def test_rule_122(review):
    """LLM の decision が actioned 以外のとき、LLM が返した resolution は捨てて措置なしとして扱う"""
    env = review
    for x in ("warning", "7day_suspension", "30day_suspension", "permanent_ban", "none", "something_else"):
        rid, r = _try(env, {"decision": "dismissed", "resolution": x, "note": "レベル差だけでは根拠にならない [1]。", "checks": []})
        assert (r["status"], r["decision"], r["resolution"]) == ("PENDING", "dismissed", None), x
        row = suggestions(env, rid)[0]
        assert (row["suggested_decision"], row["suggested_resolution"]) == ("dismissed", None), x
        rid, r = _try(env, {"decision": "insufficient", "resolution": x, "note": "事例から判断できない。", "checks": []})
        assert (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None), x
        assert suggestions(env, rid)[0]["suggested_resolution"] is None
    # 措置なしとして扱う: 担当者が措置なしで却下すれば「一致」。
    rid, r = _try(env, {"decision": "dismissed", "resolution": "permanent_ban", "note": "根拠にならない [1]。", "checks": []})
    assert rdecide(env, rid, "dismissed", None).json()["agreedWithSuggestion"] is True


def test_rule_123(review):
    """提案の checks(担当者が確認すべき証拠)は空でない文字列だけを最大 5 件、各 200 文字までに切り、note は 2000 文字までに切る"""
    env = review
    note = "事例 [1] による。" + "あ" * 3000
    checks = ["", "   ", 5, None, ["x"], "  一つ目  ", "二" * 300, "三つ目", "\n", "四つ目", "五つ目", "六つ目", "七つ目"]
    rid, r = _try(env, {"decision": "actioned", "resolution": "warning", "note": note, "checks": checks})
    assert r["status"] == "PENDING"
    assert r["checks"] == ["一つ目", "二" * 200, "三つ目", "四つ目", "五つ目"]
    assert r["note"] == note[:2000] and len(r["note"]) == 2000
    row = suggestions(env, rid)[0]
    assert row["checks"] == r["checks"] and row["note"] == r["note"]
    # ちょうどの長さは切らない。checks が無い · null でもよい。
    rid, r = _try(env, {"decision": "actioned", "resolution": "warning", "note": "[1]" + "い" * 1997, "checks": ["確" * 200] * 5})
    assert len(r["note"]) == 2000 and r["checks"] == ["確" * 200] * 5
    for reply in ({"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。"},
                  {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": None}):
        rid, r = _try(env, reply)
        assert r["status"] == "PENDING" and r["checks"] == []
    # insufficient の応答でも同じ切り方。
    rid, r = _try(env, {"decision": "insufficient", "resolution": "none", "note": "う" * 2500, "checks": ["え" * 250] * 9})
    assert len(r["note"]) == 2000 and r["checks"] == ["え" * 200] * 5


def test_rule_124(review):
    """LLM の decision が insufficient のとき、警告 INSUFFICIENT を付けて status は NO_SUGGESTION、判定と措置は空にし、note と checks は残す"""
    env = review
    reply = {"decision": "insufficient", "resolution": "warning", "note": "事例からは判断できない [1]。", "checks": ["走行ログを確認する", "過去の対戦記録を確認する"]}
    rid, r = _try(env, reply)
    assert "INSUFFICIENT" in r["warnings"] and "LLM_INVALID" not in r["warnings"]
    assert (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None)
    assert r["note"] == reply["note"] and r["checks"] == reply["checks"]
    row = suggestions(env, rid)[0]
    assert (row["status"], row["suggested_decision"], row["suggested_resolution"]) == ("NO_SUGGESTION", None, None)
    assert row["note"] == reply["note"] and row["checks"] == reply["checks"] and "INSUFFICIENT" in row["warnings"]
    rid, r = _try(env, GOOD)
    assert "INSUFFICIENT" not in r["warnings"]


def test_rule_125(review):
    """提案の note が提示した判定事例の番号を 1 つも引用していないとき、警告 UNCITED を付ける(提案自体は PENDING のまま出す)"""
    env = review
    for note in ("同種の事例では初回は警告としている。", "事例 [99] と同じである。", "事例 [0] と同じ。1 番の事例に近い。"):
        for reply in ({"decision": "actioned", "resolution": "7day_suspension", "note": note, "checks": []},
                      {"decision": "dismissed", "resolution": "none", "note": note, "checks": []}):
            rid, r = _try(env, reply)
            assert len(r["precedents"]) < 99
            assert "UNCITED" in r["warnings"], note
            assert (r["status"], r["decision"]) == ("PENDING", reply["decision"]) and r["note"] == note
            assert not any(p["cited"] for p in r["precedents"])
            row = suggestions(env, rid)[0]
            assert row["status"] == "PENDING" and "UNCITED" in row["warnings"]
    # 1 つでも引用していれば付かない。
    rid, r = _try(env, {"decision": "actioned", "resolution": "warning", "note": "事例 [2] と [99] による。", "checks": []})
    assert len(r["precedents"]) >= 2 and "UNCITED" not in r["warnings"]
    assert [p["n"] for p in r["precedents"] if p["cited"]] == [2]


def test_rule_126(review):
    """actioned または dismissed の有効な提案ができたときだけ提案の status は PENDING になり、それ以外はすべて NO_SUGGESTION になる"""
    env = review
    pending = [GOOD, {**GOOD, "resolution": "permanent_ban"}, {**GOOD, "note": "引用のない根拠。"},
               {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []}]
    for reply in pending:
        rid, r = _try(env, reply)
        assert r["status"] == "PENDING" and r["decision"] == reply["decision"], reply
        assert suggestions(env, rid)[0]["status"] == "PENDING"
    none = [{"decision": "insufficient", "resolution": "none", "note": "判断できない。", "checks": []},
            {**GOOD, "resolution": "none"}, {**GOOD, "decision": "maybe"}, {**GOOD, "note": ""}, "JSON ではない"]
    for reply in none:
        rid, r = _try(env, reply)
        assert (r["status"], r["decision"], r["resolution"]) == ("NO_SUGGESTION", None, None), reply
        assert suggestions(env, rid)[0]["status"] == "NO_SUGGESTION"
    env.llm.review = GOOD
    # LLM が落ちている
    env.llm.down = True
    rid = new_report(env)
    assert suggest(env, rid).json()["status"] == "NO_SUGGESTION" and suggestions(env, rid)[0]["status"] == "NO_SUGGESTION"
    env.llm.down = False
    # 検索が縮退しただけなら提案は出る
    env.ms.down = True
    rid = new_report(env)
    assert suggest(env, rid).json()["status"] == "PENDING"
    # 検索が失敗した
    rid = new_report(env, reason="いやがらせ", detail="ひどいことをされました")
    assert suggest(env, rid).json()["status"] == "NO_SUGGESTION" and suggestions(env, rid)[0]["status"] == "NO_SUGGESTION"
    env.ms.down = False
    # 判定事例が無い
    _no_precedents(env)
    rid = new_report(env)
    assert suggest(env, rid).json()["status"] == "NO_SUGGESTION" and suggestions(env, rid)[0]["status"] == "NO_SUGGESTION"
    assert {s["status"] for s in suggestions(env)} == {"PENDING", "NO_SUGGESTION"}
    assert all((s["status"] == "PENDING") == (s["suggested_decision"] in ("actioned", "dismissed")) for s in suggestions(env))


def test_rule_127(review):
    """提案の要求は、提案が作れなかった場合も含めて毎回、通報 ID・要求者・状態・提案内容・checks・提示した判定事例(引用の有無付き)・警告・モデル名を review.suggestion に記録する"""
    env = review
    made = []

    def ask(rid, headers=STAFF):
        res = suggest(env, rid, headers=headers)
        assert res.status_code == 200
        made.append((rid, headers["User-Id"], res.json()))
        return res.json()

    with_prior = new_report(env, reporter=2, reported=3)
    ok = ask(4)
    assert ok["status"] == "PENDING"
    ask(with_prior, LEAD)                                       # 警告 PRIOR_ACTIONS 付き
    env.llm.review = {"decision": "dismissed", "resolution": "none", "note": "引用のない根拠。", "checks": ["ログ", "履歴"]}
    ask(4)                                                       # UNCITED
    env.llm.review = {"decision": "insufficient", "resolution": "none", "note": "判断できない。", "checks": ["ログを確認"]}
    ask(4)
    env.llm.review = "壊れた回答"
    ask(4)
    env.llm.review = GOOD
    env.llm.down = True
    ask(4)
    env.llm.down = False
    env.search.close()
    ask(4, LEAD)                                                # 検索の失敗
    got = suggestions(env)
    assert len(got) == len(made) == 7
    assert [g["status"] for g in got] == ["PENDING", "PENDING", "PENDING", "NO_SUGGESTION", "NO_SUGGESTION", "NO_SUGGESTION", "NO_SUGGESTION"]
    for row, (rid, who, resp) in zip(got, made):
        assert row["id"] == resp["id"] and row["report_id"] == rid and row["created_by"] == who
        assert row["created_at"] is not None
        assert (row["status"], row["suggested_decision"], row["suggested_resolution"], row["note"]) == \
            (resp["status"], resp["decision"], resp["resolution"], resp["note"])
        assert row["checks"] == resp["checks"] and row["warnings"] == resp["warnings"] and row["model"] == resp["model"]
        assert row["precedents"] == resp["precedents"]
        assert all(isinstance(p["cited"], bool) and p["path"] and p["n"] == i for i, p in enumerate(row["precedents"], 1))
    assert got[0]["model"] == env.s.llm_model and got[0]["checks"] == GOOD["checks"] and got[0]["note"] == GOOD["note"]
    assert [p["cited"] for p in got[0]["precedents"]][0] is True and not any(p["cited"] for p in got[0]["precedents"][1:])
    assert "PRIOR_ACTIONS" in got[1]["warnings"] and "UNCITED" in got[2]["warnings"] and not any(p["cited"] for p in got[2]["precedents"])
    assert got[2]["checks"] == ["ログ", "履歴"]
    assert "INSUFFICIENT" in got[3]["warnings"] and got[3]["checks"] == ["ログを確認"] and got[3]["precedents"]
    assert "LLM_INVALID" in got[4]["warnings"] and "LLM_UNAVAILABLE" in got[5]["warnings"] and got[5]["precedents"]
    assert "SEARCH_UNAVAILABLE" in got[6]["warnings"] and got[6]["precedents"] == []


def test_rule_128(review):
    """提案の記録の model は LLM の呼び出しが例外なく終わったときだけ入り、LLM を呼ばなかった・失敗したときは空になる"""
    env = review
    name = env.s.llm_model
    assert name

    def model_of(rid):
        res = suggest(env, rid)
        assert res.status_code == 200
        row = suggestions(env, rid)[-1]
        assert row["model"] == res.json()["model"]
        return row["model"], row["warnings"]

    assert model_of(4) == (name, [])                              # 有効な提案
    env.llm.review = {"decision": "insufficient", "resolution": "none", "note": "判断できない。", "checks": []}
    assert model_of(4) == (name, ["INSUFFICIENT"])
    env.llm.review = "壊れた回答"                                    # 例外なく終わったが、形式が不正
    assert model_of(4) == (name, ["LLM_INVALID"])
    env.llm.review = GOOD
    env.llm.down = True                                          # 失敗した
    assert model_of(4) == (None, ["LLM_UNAVAILABLE"])
    env.llm.down = False
    hira = new_report(env, reporter=1, reported=4, reason="いやがらせ", detail="ひどいことをされました")
    env.ms.down = True                                           # 検索が失敗 → LLM を呼ばない
    assert model_of(hira) == (None, ["SEARCH_UNAVAILABLE"])
    env.ms.down = False
    _no_precedents(env)                                          # 事例なし → LLM を呼ばない
    assert model_of(4) == (None, ["NO_PRECEDENT"])


def test_rule_129(review):
    """提案の要求者(created_by)は User-Id の先頭 64 文字で、ヘッダーが無いときは unknown として記録する(提案の要求には数字の User-Id を強制しない)"""
    env = review
    long_id = "staff-" + "x" * 100
    for uid, expect in (("9003", "9003"), ("cs-tanaka", "cs-tanaka"), ("tanaka@example.test", "tanaka@example.test"),
                        (long_id, long_id[:64]), (None, "unknown")):
        h = {"User-Role": "ROLE_CS", **({"User-Id": uid} if uid is not None else {})}
        res = suggest(env, 4, headers=h)
        assert res.status_code == 200, uid
        row = suggestions(env, 4)[-1]
        assert row["id"] == res.json()["id"] and row["created_by"] == expect and len(row["created_by"]) <= 64


def test_rule_130(review):
    """LLM に渡す通報の情報は理由の分類・対象タイトル・内容・過去の措置歴(日付・理由・状態・措置)と判定事例だけで、通報者・被通報者の名前は渡さない"""
    env = review
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (777001, 'reporter_xyz', 'JP', 'active'),"
                 " (777002, 'reported_xyz', 'JP', 'active')")
    new_report(env, reporter=1, reported=777002, title=2, reason="cheating", detail="前にも壁抜けをしていた。", status="actioned",
               resolution="7day_suspension", created_at="2026-02-03 12:00+00", note="走行ログで確認した。")
    new_report(env, reporter=2, reported=777002, title=1, reason="spam", detail="宣伝。", status="dismissed",
               created_at="2026-02-10 12:00+00", note="宣伝の事実を確認できなかった。")
    rid = new_report(env, reporter=777001, reported=777002, title=1, reason="harassment", detail="協力プレイ中に暴言を吐かれた。")
    res = suggest(env, rid)
    assert res.status_code == 200 and res.json()["status"] == "PENDING"
    system, user, _ = env.llm.last_review
    names = [n for (n,) in rows(env, "SELECT username FROM player.players")]
    for hidden in (*names, "777001", "777002", "9003", "9001", "走行ログで確認した。", "宣伝の事実を確認できなかった。", "前にも壁抜け"):
        assert hidden not in system and hidden not in user, hidden
    m = re.fullmatch(r"<通報>\n理由の分類: (.*)\n対象タイトル: (.*)\n内容: (.*)\n</通報>\n\n<過去の措置歴>\n(.*)\n</過去の措置歴>\n\n<判定事例>\n(.*)\n</判定事例>",
                     user, flags=re.S)
    assert m, user
    assert m.group(1, 2, 3) == ("harassment", "星降る王国", "協力プレイ中に暴言を吐かれた。")
    prior = m.group(4).split("\n")
    assert len(prior) == 2 and prior[0] == "- 2026-02-10 spam → dismissed"
    assert re.fullmatch(r"- 2026-02-03 cheating → actioned.7day_suspension.", prior[1]), prior
    # 判定事例の部分は、提示した事例の本文に番号を付けたものだけ。
    shown = res.json()["precedents"]
    assert m.group(5) == "\n\n".join(f"[{p['n']}] {p['content'].strip()}" for p in shown)
    assert all(p["path"].startswith("report/") for p in shown)


def test_rule_131(review):
    """提案を作っても通報の状態は変わらず、判定は担当者が判定 API を呼んだときにだけ書き込まれる"""
    env = review
    rv = new_report(env, status="reviewing")
    before = _report_rows(env)
    for reply in (GOOD, {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []},
                  {"decision": "actioned", "resolution": "permanent_ban", "note": "永久停止 [1]。", "checks": []}):
        env.llm.review = reply
        for rid in (4, rv):
            r = suggest(env, rid).json()
            assert r["status"] == "PENDING" and r["report"]["status"] in ("open", "reviewing")
    assert len(suggestions(env)) == 6
    assert _report_rows(env) == before
    assert rows(env, "SELECT status, resolution, reviewed_by, reviewed_at FROM player.reports WHERE id = 4") == [("open", None, None, None)]
    # 判定 API を呼んだときに、その内容で書き込まれる(提案の内容ではなく)。
    assert rdecide(env, 4, "actioned", "warning", note="担当者が確認して警告とした。").status_code == 200
    assert rows(env, "SELECT status, resolution, resolution_note, reviewed_by FROM player.reports WHERE id = 4") == \
        [("actioned", "warning", "担当者が確認して警告とした。", 9003)]
    assert [x for x in _report_rows(env) if x[0] != 4] == [x for x in before if x[0] != 4]


def test_rule_132(review):
    """審査アシストの判定で、プレイヤーサービスが 404 を返せば 404、409 を返せば 409、それ以外の 200 でない応答なら 422 を返し、提案の記録は更新しない"""
    env = review
    assert suggest(env, 4).json()["status"] == "PENDING"
    ins_suggestion(env, "PENDING", "actioned", "warning", report_id=1)       # 判定済みの通報 1 に残っている提案
    ins_suggestion(env, "PENDING", "actioned", "warning", report_id=99999)
    before = suggestions(env)
    assert rdecide(env, 99999).status_code == 404
    assert rdecide(env, 1).status_code == 409
    assert rdecide(env, 1, "dismissed", None, headers=ADMIN).status_code == 409
    assert suggestions(env) == before
    # それ以外の 200 でない応答(プレイヤーサービスの 400 · 422)。審査アシストの入口の検証を通ったものは届かないので、Reviewer を直接呼ぶ。
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "actioned", "warning", NOTE, ["CS"], "not-a-number")          # player: 400
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "actioned", None, NOTE, ["CS"], "9003")                       # player: 422
    with pytest.raises(review_mod.Invalid):
        env.reviewer.decide(4, "dismissed", None, "短い", ["CS"], "9003")                     # player: 422
    assert suggestions(env) == before
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    # Invalid は 422 として返る(アプリに登録された例外ハンドラー)。
    handler = env.review.app.exception_handlers[review_mod.Invalid]
    resp = handler(None, review_mod.Invalid())
    assert resp.status_code == 422
    for exc, code in ((review_mod.NotFound, 404), (review_mod.AlreadyDecided, 409)):
        assert env.review.app.exception_handlers[exc](None, exc()).status_code == code


def test_rule_133(review):
    """判定が成立したとき、その通報の最新の提案が PENDING なら DECIDED にし、final_decision・final_resolution・decided_at・decided_by を記録する"""
    env = review
    other = new_report(env)
    assert suggest(env, 4).json()["status"] == "PENDING"
    assert suggest(env, other).json()["status"] == "PENDING"
    res = rdecide(env, 4, "actioned", "7day_suspension", headers=ADMIN)
    assert res.status_code == 200
    assert res.json() == {"reportId": 4, "status": "actioned", "resolution": "7day_suspension", "agreedWithSuggestion": False}
    row = suggestions(env, 4)[0]
    assert (row["status"], row["final_decision"], row["final_resolution"], row["decided_by"]) == ("DECIDED", "actioned", "7day_suspension", "9001")
    age = rows(env, "SELECT extract(epoch FROM now() - decided_at), decided_at >= created_at FROM review.suggestion WHERE id = %s", row["id"])[0]
    assert 0 <= float(age[0]) < 30 and age[1] is True
    # 提案の内容そのものは残る。他の通報の提案には触れない。
    assert (row["suggested_decision"], row["suggested_resolution"]) == ("actioned", "warning")
    o = suggestions(env, other)[0]
    assert (o["status"], o["final_decision"], o["decided_at"], o["decided_by"], o["agreed"]) == ("PENDING", None, None, None, None)
    res = rdecide(env, other, "dismissed", None)
    assert res.status_code == 200
    o = suggestions(env, other)[0]
    assert (o["status"], o["final_decision"], o["final_resolution"], o["decided_by"]) == ("DECIDED", "dismissed", None, "9003")
    assert o["decided_at"] is not None


def test_rule_134(review):
    """提案の agreed は、担当者の判定と措置の両方が提案と一致したときだけ true になる(判定が同じでも措置が違えば false)"""
    env = review

    def run(reply, decision, resolution):
        rid, r = _try(env, reply)
        assert r["status"] == "PENDING"
        res = rdecide(env, rid, decision, resolution)
        assert res.status_code == 200
        row = suggestions(env, rid)[0]
        assert row["status"] == "DECIDED" and row["agreed"] == res.json()["agreedWithSuggestion"]
        return row["agreed"]

    dismissed = {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []}
    assert run(GOOD, "actioned", "warning") is True
    assert run({**GOOD, "resolution": "permanent_ban"}, "actioned", "permanent_ban") is True
    assert run(dismissed, "dismissed", None) is True
    for other in ("7day_suspension", "30day_suspension", "permanent_ban"):       # 判定は同じ · 措置が違う
        assert run(GOOD, "actioned", other) is False, other
    assert run({**GOOD, "resolution": "30day_suspension"}, "actioned", "warning") is False
    assert run(GOOD, "dismissed", None) is False                                # 判定が違う
    assert run(dismissed, "actioned", "warning") is False


def test_rule_135(review):
    """判定が成立したとき、その通報の最新以外の PENDING の提案は SUPERSEDED になる"""
    env = review
    other = new_report(env)
    for _ in range(3):
        assert suggest(env, 4).json()["status"] == "PENDING"
    env.llm.down = True
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION"                  # 途中に提案なしの記録もある
    env.llm.down = False
    assert suggest(env, 4).json()["status"] == "PENDING"
    assert suggest(env, other).json()["status"] == "PENDING"
    assert rdecide(env, 4).status_code == 200
    got = suggestions(env, 4)
    assert [g["status"] for g in got] == ["SUPERSEDED", "SUPERSEDED", "SUPERSEDED", "NO_SUGGESTION", "DECIDED"]
    for g in got[:4]:
        assert (g["final_decision"], g["final_resolution"], g["agreed"], g["decided_at"], g["decided_by"]) == (None, None, None, None, None)
    assert got[4]["agreed"] is True
    assert [g["status"] for g in suggestions(env, other)] == ["PENDING"]          # 他の通報の提案はそのまま


def test_rule_136(review):
    """判定時に最新の提案が NO_SUGGESTION のとき、どの提案も DECIDED にならず(古い PENDING は SUPERSEDED)、応答の agreedWithSuggestion は null になる"""
    env = review
    assert suggest(env, 4).json()["status"] == "PENDING"
    assert suggest(env, 4).json()["status"] == "PENDING"
    env.llm.down = True
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION"
    env.llm.down = False
    res = rdecide(env, 4, "actioned", "warning")                 # 古い提案とは一致しているが、最新は提案なし
    assert res.status_code == 200
    assert res.json() == {"reportId": 4, "status": "actioned", "resolution": "warning", "agreedWithSuggestion": None}
    got = suggestions(env, 4)
    assert [g["status"] for g in got] == ["SUPERSEDED", "SUPERSEDED", "NO_SUGGESTION"]
    assert all((g["final_decision"], g["agreed"], g["decided_at"], g["decided_by"]) == (None, None, None, None) for g in got)
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("actioned",)]
    # 提案が 1 つも無い通報の判定も null。
    rid = new_report(env)
    assert rdecide(env, rid, "dismissed", None).json()["agreedWithSuggestion"] is None


def test_rule_137(review, caplog):
    """判定をプレイヤーサービスに書き込んだ後で提案の記録の更新に失敗したとき、判定は成立したまま成功を返し(agreedWithSuggestion は null)、エラーログを残す"""
    env = review
    assert suggest(env, 4).json()["status"] == "PENDING"
    execute(env, "ALTER TABLE review.suggestion RENAME TO suggestion_moved")     # 提案の記録を更新できなくする
    with caplog.at_level(logging.ERROR, logger="domain_rag.review"):
        res = rdecide(env, 4, "actioned", "warning")             # 提案と一致する判定だが、記録できない
    assert res.status_code == 200
    assert res.json() == {"reportId": 4, "status": "actioned", "resolution": "warning", "agreedWithSuggestion": None}
    assert rows(env, "SELECT status, resolution, reviewed_by FROM player.reports WHERE id = 4") == [("actioned", "warning", 9003)]
    errs = [r for r in caplog.records if r.name == "domain_rag.review" and r.levelno >= logging.ERROR]
    assert len(errs) == 1 and "report=4" in errs[0].getMessage()
    assert rows(env, "SELECT status, agreed FROM review.suggestion_moved") == [("PENDING", None)]


INS = ("INSERT INTO review.suggestion (report_id, created_by, status, suggested_decision, checks, precedents, warnings)"
       " VALUES (4, 'x', %s, %s, '[]', '[]', '{}')")


def test_rule_138(review):
    """提案の status は PENDING・NO_SUGGESTION・DECIDED・SUPERSEDED のいずれか、suggested_decision は actioned・dismissed のいずれか(または空)に限られる"""
    env = review
    for status in ("PENDING", "NO_SUGGESTION", "DECIDED", "SUPERSEDED"):
        for decision in ("actioned", "dismissed", None):
            execute(env, INS, status, decision)
    for status in ("pending", "OPEN", "", "REJECTED", "decided"):
        with pytest.raises(errors.CheckViolation):
            execute(env, INS, status, "actioned")
    with pytest.raises(errors.NotNullViolation):
        execute(env, INS, None, "actioned")
    for decision in ("insufficient", "ACTIONED", "", "warning", "none", "open"):
        with pytest.raises(errors.CheckViolation):
            execute(env, INS, "PENDING", decision)
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE review.suggestion SET status = 'CLOSED'")
    with pytest.raises(errors.CheckViolation):
        execute(env, "UPDATE review.suggestion SET suggested_decision = 'insufficient'")
    assert rows(env, "SELECT count(*) FROM review.suggestion")[0][0] == 12


def test_rule_139(review):
    """同じ通報に対して提案は何度でも作成でき、作成時に以前の提案は置き換えも削除もされない"""
    env = review
    snapshots = []
    replies = [GOOD, {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []},
               {"decision": "insufficient", "resolution": "none", "note": "判断できない。", "checks": []}, GOOD, "壊れた回答", GOOD,
               {**GOOD, "resolution": "permanent_ban"}, GOOD]
    for n, reply in enumerate(replies, 1):
        env.llm.review = reply
        res = suggest(env, 4, headers=STAFF if n % 2 else LEAD)
        assert res.status_code == 200
        got = suggestions(env, 4)
        assert len(got) == n and got[-1]["id"] == res.json()["id"]
        assert got[:-1] == snapshots                             # 以前の提案は 1 列も変わっていない
        snapshots = got
    assert len({g["id"] for g in snapshots}) == len(replies)
    assert [g["status"] for g in snapshots] == ["PENDING", "PENDING", "NO_SUGGESTION", "PENDING", "NO_SUGGESTION", "PENDING", "PENDING", "PENDING"]


def test_rule_140(review):
    """審査アシストのエラー応答は本文に status コードだけを返し、下流のエラーの詳細は返さない"""
    env = review
    got = {
        "404 提案(通報なし)": (404, suggest(env, 99999)),
        "404 判定(通報なし)": (404, rdecide(env, 99999)),
        "409 提案(判定済み)": (409, suggest(env, 1)),
        "409 判定(判定済み)": (409, rdecide(env, 1)),
    }
    env.player.close()
    got["503 一覧(プレイヤーサービス停止)"] = (503, env.review.get(R, headers=STAFF))
    got["503 提案(プレイヤーサービス停止)"] = (503, suggest(env, 4))
    got["503 判定(プレイヤーサービス停止)"] = (503, rdecide(env, 4))
    for label, (code, r) in got.items():
        assert r.status_code == code and r.json() == {"status": code}, (label, r.status_code, r.text)
    # 審査アシストが返すその他のエラー(ロール · 社員番号 · 入力検証)も、本文は status コードだけのはず。
    other = {
        "403 ロールなし(一覧)": (403, env.review.get(R, headers=PLAYER4)),
        "403 ロールなし(提案)": (403, suggest(env, 4, headers=PLAYER4)),
        "403 ロールなし(統計)": (403, stats(env, headers=PLAYER4)),
        "400 社員番号なし(判定)": (400, rdecide(env, 4, headers={"User-Role": "ROLE_CS", "User-Id": "abc"})),
        "422 措置の不一致(判定)": (422, rdecide(env, 4, "dismissed", "warning")),
        "422 入力検証(判定の note)": (422, rdecide(env, 4, note="短い")),
        "422 入力検証(一覧の status)": (422, env.review.get(R, params={"status": "closed"}, headers=STAFF)),
        "422 入力検証(統計の days)": (422, stats(env, days=0)),
    }
    for label, (code, r) in other.items():
        assert r.status_code == code, (label, r.status_code)
    bad = {label: r.text for label, (code, r) in other.items() if r.json() != {"status": code}}
    assert not bad, f"status コードだけでない本文を返すエラー: {bad}"


def test_rule_141(review):
    """統計 API の days は 1 以上 365 以下でなければ拒否し(既定 30)、集計対象は提案の作成日時(created_at)がその期間内のものである"""
    env = review
    for days in (0, -1, 366, 1000, "abc", ""):
        assert stats(env, days=days).status_code == 422, days
    for days in (1, 365):
        r = stats(env, days=days)
        assert r.status_code == 200 and r.json()["days"] == days
    ins_suggestion(env, "PENDING", "actioned", "warning", days_ago=0)
    ins_suggestion(env, "NO_SUGGESTION", days_ago=10)
    ins_suggestion(env, "PENDING", "actioned", "warning", days_ago=40)
    # 40 日前に作成し、昨日判定された提案 — 判定日ではなく作成日で数える。
    ins_suggestion(env, "DECIDED", "actioned", "warning", "actioned", "warning", True, days_ago=40, decided_after_s=39 * 86400, by="9003")
    ins_suggestion(env, "DECIDED", "dismissed", None, "dismissed", None, True, days_ago=20, decided_after_s=60, by="9003")
    ins_suggestion(env, "SUPERSEDED", "actioned", "warning", days_ago=200)

    def count(**params):
        r = stats(env, **params)
        assert r.status_code == 200
        b = r.json()
        return b["days"], b["suggestions"], b["noSuggestion"], b["pending"], b["decided"]

    assert count() == (30, 3, 1, 1, 1)                           # 既定 30 日
    assert count(days=30) == (30, 3, 1, 1, 1)
    assert count(days=5) == (5, 1, 0, 1, 0)
    assert count(days=15) == (15, 2, 1, 1, 0)
    assert count(days=60) == (60, 5, 1, 2, 2)
    assert count(days=365) == (365, 6, 1, 2, 2)
    assert stats(env, days=30).json()["medianDecisionSeconds"] == 60.0 and stats(env, days=30).json()["byWarning"]["(なし)"]["decided"] == 1


def test_rule_142(review):
    """統計の担当者別の内訳(byReviewer)は ADMIN ロールを持つときだけ返し、CS だけのときは返さない"""
    env = review
    ins_suggestion(env, "DECIDED", "actioned", "warning", "actioned", "warning", True, decided_after_s=30, by="9003")
    ins_suggestion(env, "DECIDED", "actioned", "warning", "dismissed", None, False, decided_after_s=50, by="9003")
    ins_suggestion(env, "DECIDED", "dismissed", None, "dismissed", None, True, decided_after_s=70, by="9007")
    for h in (ADMIN, {"User-Role": "ROLE_ADMIN"}, {"User-Role": "ROLE_CS,ADMIN", "User-Id": "9003"}, {"User-Role": "ADMIN,PLAYER"}):
        b = stats(env, headers=h).json()
        assert set(b["byReviewer"]) == {"9003", "9007"}, h
        assert b["byReviewer"]["9003"]["decided"] == 2 and b["byReviewer"]["9003"]["agreementRate"] == 0.5
        assert b["byReviewer"]["9007"]["decided"] == 1 and b["byReviewer"]["9007"]["agreementRate"] == 1.0
    for h in (STAFF, {"User-Role": "CS"}, {"User-Role": "ROLE_CS,PLAYER,HR", "User-Id": "9003"}):
        r = stats(env, headers=h)
        assert r.status_code == 200 and "byReviewer" not in r.json(), h
        assert "9007" not in r.text
        assert r.json()["decided"] == 3                          # 内訳以外は同じものが返る


def test_rule_143(review):
    """統計の agreementRate は agreed の件数 ÷ DECIDED の件数、decisionAgreementRate は判定だけが一致した件数 ÷ DECIDED の件数で、DECIDED が 0 件のときはどちらも null になる"""
    env = review
    b = stats(env).json()
    assert (b["decided"], b["agreementRate"], b["decisionAgreementRate"]) == (0, None, None)
    # 判定されていない提案だけがある場合も null。
    assert suggest(env, 4).json()["status"] == "PENDING"
    env.llm.down = True
    assert suggest(env, 4).json()["status"] == "NO_SUGGESTION"
    env.llm.down = False
    b = stats(env).json()
    assert (b["suggestions"], b["decided"], b["agreementRate"], b["decisionAgreementRate"]) == (2, 0, None, None)

    def run(reply, decision, resolution):
        rid, r = _try(env, reply)
        assert r["status"] == "PENDING" and rdecide(env, rid, decision, resolution).status_code == 200

    dismissed = {"decision": "dismissed", "resolution": "none", "note": "根拠にならない [1]。", "checks": []}
    run(GOOD, "actioned", "warning")                             # 判定 · 措置とも一致
    run(dismissed, "dismissed", None)                            # 判定 · 措置とも一致
    run(GOOD, "actioned", "7day_suspension")                     # 判定は一致 · 措置が違う
    run(GOOD, "actioned", "permanent_ban")                       # 判定は一致 · 措置が違う
    run(GOOD, "dismissed", None)                                 # 判定が違う
    run(dismissed, "actioned", "warning")                        # 判定が違う
    run(dismissed, "actioned", "30day_suspension")               # 判定が違う
    b = stats(env).json()
    assert b["decided"] == 7 and b["suggestions"] == 9
    assert b["agreementRate"] == round(2 / 7, 4)
    assert b["decisionAgreementRate"] == round(4 / 7, 4)         # 措置を見ずに、判定(措置あり / 却下)が一致した 4 件
    assert rows(env, "SELECT count(*) FILTER (WHERE agreed), count(*) FILTER (WHERE status = 'DECIDED') FROM review.suggestion") == [(2, 7)]


def test_rule_144(review):
    """統計の suggestionRate は(全提案 − NO_SUGGESTION)÷ 全提案で、提案が 0 件のときは null になる"""
    env = review
    b = stats(env).json()
    assert (b["suggestions"], b["suggestionRate"]) == (0, None)
    ins_suggestion(env, "NO_SUGGESTION", warnings=["NO_PRECEDENT"])
    b = stats(env).json()
    assert (b["suggestions"], b["noSuggestion"], b["suggestionRate"]) == (1, 1, 0.0)
    ins_suggestion(env, "PENDING", "actioned", "warning")
    ins_suggestion(env, "SUPERSEDED", "actioned", "warning")
    b = stats(env).json()
    assert (b["suggestions"], b["noSuggestion"], b["suggestionRate"]) == (3, 1, round(2 / 3, 4))
    ins_suggestion(env, "DECIDED", "dismissed", None, "dismissed", None, True, decided_after_s=10, by="9003")
    ins_suggestion(env, "DECIDED", "actioned", "warning", "dismissed", None, False, decided_after_s=10, by="9003")
    ins_suggestion(env, "NO_SUGGESTION", warnings=["LLM_UNAVAILABLE"])
    ins_suggestion(env, "NO_SUGGESTION", warnings=["INSUFFICIENT"])
    b = stats(env).json()
    assert (b["suggestions"], b["noSuggestion"], b["suggestionRate"]) == (7, 3, round(4 / 7, 4))
    # API を通して作った提案でも同じ。
    execute(env, "DELETE FROM review.suggestion")
    for down in (False, False, False, True):
        env.llm.down = down
        assert suggest(env, 4).status_code == 200
    b = stats(env).json()
    assert (b["suggestions"], b["noSuggestion"], b["suggestionRate"]) == (4, 1, 0.75)


LEVELS = [("dismissed", None), ("actioned", "warning"), ("actioned", "7day_suspension"), ("actioned", "30day_suspension"),
          ("actioned", "permanent_ban")]


def test_rule_145(review):
    """統計の aiStricter / humanStricter は、措置の重さ(措置なし < warning < 7day_suspension < 30day_suspension < permanent_ban、dismissed は措置なし扱い)を提案と最終判定で比べ、重かった側を数える"""
    env = review

    def counts():
        b = stats(env).json()
        return b["aiStricter"], b["humanStricter"]

    assert counts() == (0, 0)
    ai = human = 0
    for i, (sd, sr) in enumerate(LEVELS):
        for j, (fd, fr) in enumerate(LEVELS):
            ins_suggestion(env, "DECIDED", sd, sr, fd, fr, i == j, decided_after_s=10, by="9003")
            ai, human = ai + (i > j), human + (j > i)
            assert counts() == (ai, human), ((sd, sr), (fd, fr))
    assert (ai, human) == (10, 10)
    # dismissed は(resolution が何であれ)措置なし扱い。
    ins_suggestion(env, "DECIDED", "dismissed", "permanent_ban", "actioned", "warning", False, decided_after_s=10, by="9003")
    assert counts() == (10, 11)
    ins_suggestion(env, "DECIDED", "actioned", "warning", "dismissed", "permanent_ban", False, decided_after_s=10, by="9003")
    assert counts() == (11, 11)
    ins_suggestion(env, "DECIDED", "dismissed", "permanent_ban", "dismissed", None, True, decided_after_s=10, by="9003")
    assert counts() == (11, 11)
    # 判定されていない提案は比べない。
    ins_suggestion(env, "PENDING", "actioned", "permanent_ban")
    ins_suggestion(env, "SUPERSEDED", "actioned", "permanent_ban")
    ins_suggestion(env, "NO_SUGGESTION")
    assert counts() == (11, 11)
    # API を通した場合: 提案 warning → 人の判定 30 日停止 = 人のほうが重い。提案 warning → 却下 = 提案のほうが重い。
    execute(env, "DELETE FROM review.suggestion")
    for decision, resolution in (("actioned", "30day_suspension"), ("dismissed", None), ("actioned", "warning")):
        rid, r = _try(env, GOOD)
        assert rdecide(env, rid, decision, resolution).status_code == 200
    assert counts() == (1, 1)


def test_rule_146(review):
    """統計の medianDecisionSeconds は DECIDED の提案について、提案の作成から判定までの秒数の中央値である"""
    env = review

    def median():
        return stats(env).json()["medianDecisionSeconds"]

    def decided(secs):
        ins_suggestion(env, "DECIDED", "actioned", "warning", "actioned", "warning", True, decided_after_s=secs, by="9003")

    assert median() is None
    ins_suggestion(env, "PENDING", "actioned", "warning")
    ins_suggestion(env, "NO_SUGGESTION")
    assert median() is None
    decided(100)
    assert median() == 100.0
    decided(10)
    assert median() == 55.0
    decided(20)
    assert median() == 20.0
    decided(3000)
    assert median() == 60.0
    decided(30.5)
    assert median() == 30.5
    # DECIDED でない提案は入らない。
    ins_suggestion(env, "SUPERSEDED", "actioned", "warning", decided_after_s=1)
    ins_suggestion(env, "PENDING", "actioned", "warning", decided_after_s=1)
    ins_suggestion(env, "NO_SUGGESTION", decided_after_s=1)
    assert median() == 30.5
    assert stats(env).json()["decided"] == 5


def test_rule_147(review):
    """統計の byWarning は、複数の警告が付いた提案をそれぞれの警告に重ねて数え、警告が無い提案は「(なし)」に数える"""
    env = review

    def by_warning():
        return {k: v["decided"] for k, v in stats(env).json()["byWarning"].items()}

    assert by_warning() == {}
    d = ("DECIDED", "actioned", "warning", "actioned", "warning", True)
    ins_suggestion(env, *d, decided_after_s=10, by="9003", warnings=["PRIOR_ACTIONS", "UNCITED"])
    ins_suggestion(env, *d, decided_after_s=10, by="9003", warnings=["PRIOR_ACTIONS", "SEARCH_DEGRADED", "UNCITED"])
    ins_suggestion(env, *d, decided_after_s=10, by="9003", warnings=["UNCITED"])
    ins_suggestion(env, *d, decided_after_s=10, by="9003")
    ins_suggestion(env, *d, decided_after_s=10, by="9003")
    assert by_warning() == {"PRIOR_ACTIONS": 2, "SEARCH_DEGRADED": 1, "UNCITED": 3, "(なし)": 2}
    assert stats(env).json()["decided"] == 5                     # 5 件の提案が、警告ごとに重ねて 8 回数えられている
    # 規則の文は「提案」を数えると言っている — まだ判定されていない提案 · 提案を出せなかった記録も、警告ごとに数えられるはず。
    ins_suggestion(env, "PENDING", "actioned", "warning", warnings=["UNCITED"])
    ins_suggestion(env, "PENDING", "actioned", "warning")
    ins_suggestion(env, "NO_SUGGESTION", warnings=["NO_PRECEDENT"])
    ins_suggestion(env, "NO_SUGGESTION", warnings=["SEARCH_DEGRADED", "LLM_UNAVAILABLE"])
    assert stats(env).json()["suggestions"] == 9
    assert by_warning() == {"PRIOR_ACTIONS": 2, "SEARCH_DEGRADED": 2, "UNCITED": 4, "(なし)": 3, "NO_PRECEDENT": 1, "LLM_UNAVAILABLE": 1}
