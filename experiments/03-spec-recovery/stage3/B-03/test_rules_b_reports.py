import threading
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from h_b03 import ADMIN, NOTE, PLAYER4, STAFF, add_report, audit, decide, execute, msgs, rows  # noqa: F401

NON_STAFF = ({}, {"User-Role": "PLAYER", "User-Id": "4"}, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "", "User-Id": "9003"})


def test_rule_17(env):
    """通報の一覧・詳細・判定(/api/player/reports 系)は User-Role に CS または ADMIN を含まないとき 403 で拒否される"""
    for h in NON_STAFF:
        assert env.player.get("/api/player/reports", headers=h).status_code == 403
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 403
        assert decide(env.player, 4, headers=h).status_code == 403
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    for h in (STAFF, ADMIN, {"User-Role": "PLAYER,CS", "User-Id": "9003"}):
        assert env.player.get("/api/player/reports", headers=h).status_code == 200
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 200
    assert decide(env.player, 4, headers=ADMIN).status_code == 200
    add_report(env, 500)
    assert decide(env.player, 500, headers=STAFF).status_code == 200


def test_rule_18(env):
    """通報一覧の status が open / reviewing / actioned / dismissed 以外のとき 422 を返し、指定がなければ open を対象にする"""
    add_report(env, 500, status="reviewing")
    for bad in ("closed", "OPEN", "", "all", "pending"):
        assert env.player.get("/api/player/reports", params={"status": bad}, headers=STAFF).status_code == 422, bad
    expect = {"open": [4], "reviewing": [500], "actioned": [1, 2], "dismissed": [3]}
    for s, ids in expect.items():
        r = env.player.get("/api/player/reports", params={"status": s}, headers=STAFF)
        assert r.status_code == 200 and [x["id"] for x in r.json()["reports"]] == ids
    r = env.player.get("/api/player/reports", headers=STAFF)
    assert [x["id"] for x in r.json()["reports"]] == [4] and all(x["status"] == "open" for x in r.json()["reports"])


def test_rule_19(env):
    """通報一覧の件数は limit を 1〜200 に丸めて適用し(既定 50)、古い順(created_at, id の昇順)に返す"""
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1300 - g, 1, 2, 'spam', 'open', timestamptz '2026-01-01 00:00+00' + mod(g, 7) * interval '1 day' FROM generate_series(1, 210) g")
    allrows = rows(env, "SELECT id, created_at FROM player.reports WHERE status = 'open'")
    order = [i for i, _ in sorted(allrows, key=lambda x: (x[1], x[0]))]
    assert len(order) == 211

    def ids(**p):
        r = env.player.get("/api/player/reports", params=p, headers=STAFF)
        assert r.status_code == 200, p
        return [x["id"] for x in r.json()["reports"]]
    assert ids() == order[:50]
    assert ids(limit=1) == order[:1]
    assert ids(limit=0) == order[:1]
    assert ids(limit=-10) == order[:1]
    assert ids(limit=200) == order[:200]
    assert ids(limit=201) == order[:200]
    assert ids(limit=100000) == order[:200]
    assert ids(limit=73) == order[:73]


def test_rule_20(env):
    """通報詳細で通報 id が存在しないとき 404 を返す"""
    assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
    assert env.player.get("/api/player/reports/4", headers=STAFF).status_code == 200


def _many_prior(env):
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1000 + g, 1, 3, 'spam', 'open', timestamptz '2026-01-01 00:00+00' + mod(g * 37, 60) * interval '1 day' FROM generate_series(1, 60) g")


def test_rule_21(env):
    """通報詳細には、同じ被通報者(reported_id)に対する他の通報を prior として新しい順に最大 50 件付ける"""
    j = env.player.get("/api/player/reports/1", headers=STAFF).json()
    assert [p["id"] for p in j["prior"]] == [2]           # 同じ被通報者(player 3)の他の通報だけ、自分自身は含まない
    assert env.player.get("/api/player/reports/4", headers=STAFF).json()["prior"] == []
    add_report(env, 500, reporter=2, reported=3, created="2026-07-01 10:00+09")
    j = env.player.get("/api/player/reports/500", headers=STAFF).json()
    assert [p["id"] for p in j["prior"]] == [2, 1]        # 新しい順
    _many_prior(env)
    j = env.player.get("/api/player/reports/1", headers=STAFF).json()
    expect = [r[0] for r in rows(env, "SELECT id FROM player.reports WHERE reported_id = 3 AND id <> 1 ORDER BY created_at DESC, id DESC")]
    assert len(expect) == 62
    assert [p["id"] for p in j["prior"]] == expect[:50]


def test_rule_22(env):
    """通報詳細の prior には id・reason・status・resolution・createdAt だけを含め、通報者や本文は含めない"""
    j = env.player.get("/api/player/reports/1", headers=STAFF).json()
    assert len(j["prior"]) == 1
    p = j["prior"][0]
    assert set(p.keys()) == {"id", "reason", "status", "resolution", "createdAt"}
    assert p["id"] == 2 and p["reason"] == "harassment" and p["status"] == "actioned" and p["resolution"] == "warning"
    assert p["createdAt"].startswith("2026-05-10")
    text = str(j["prior"])
    for leak in ("sample_player", "暴言", "メッセージ履歴"):
        assert leak not in text


def test_rule_23(env):
    """通報の応答では通報者・被通報者を username で返し、内部のプレイヤー id(reporter_id / reported_id)は返さない"""
    bodies = []
    for s in ("open", "actioned", "dismissed"):
        bodies += env.player.get("/api/player/reports", params={"status": s}, headers=STAFF).json()["reports"]
    bodies.append(env.player.get("/api/player/reports/1", headers=STAFF).json())
    assert len(bodies) == 5
    names = {r[0]: (r[1], r[2]) for r in rows(env, "SELECT r.id, a.username, b.username FROM player.reports r"
                                                   " JOIN player.players a ON a.id = r.reporter_id JOIN player.players b ON b.id = r.reported_id")}
    for b in bodies:
        assert (b["reporter"], b["reported"]) == names[b["id"]]
        for k in b:
            assert k.lower().replace("_", "") not in ("reporterid", "reportedid", "playerid"), k
        allowed = {"id", "reason", "detail", "status", "createdAt", "title", "resolution", "resolutionNote", "reviewedAt", "reviewedBy",
                   "reporter", "reported", "prior"}
        assert set(b) <= allowed
    d = decide(env.player, 4)
    assert set(d.json()) == {"id", "status", "resolution"}


def test_rule_24(env, audit):
    """通報詳細を返すたびに、通報 id と閲覧者の User-Id(改行を除き先頭 64 文字)を監査ログに残す(見つからず 404 のときは残さない)"""
    env.player.get("/api/player/reports/4", headers=STAFF)
    assert msgs(audit) == ["report=4 by=9003"]
    env.player.get("/api/player/reports/1", headers={"User-Role": "ADMIN", "User-Id": "y" * 90})
    assert msgs(audit)[-1] == "report=1 by=" + "y" * 64
    env.player.get("/api/player/reports/4", headers=STAFF)
    assert len(msgs(audit)) == 3
    assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
    assert len(msgs(audit)) == 3
    assert env.player.get("/api/player/reports/4", headers=PLAYER4).status_code == 403
    assert len(msgs(audit)) == 3
    env.player.get("/api/player/reports/2", headers={"User-Role": "CS", "User-Id": "a\nb\n" + "c" * 100})
    assert msgs(audit)[-1] == "report=2 by=" + ("a b " + "c" * 100)[:64] and len(msgs(audit)) == 4


def test_rule_25(env):
    """通報の判定は User-Id が数字(社員番号)でないとき 400 で拒否される"""
    for uid in ("abc", "9003a", "emp-9003", "9.5", None):
        h = {"User-Role": "CS"}
        if uid is not None:
            h["User-Id"] = uid
        assert decide(env.player, 4, headers=h).status_code == 400, uid
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    assert decide(env.player, 4, headers=STAFF).status_code == 200


def test_rule_26(env):
    """通報の判定の decision は actioned か dismissed のどちらかでなければ拒否される"""
    for bad in ("open", "reviewing", "ACTIONED", "actioned ", "banned", ""):
        r = env.player.post("/api/player/reports/4/decision", json={"decision": bad, "note": NOTE}, headers=STAFF)
        assert r.status_code == 422, bad
    r = env.player.post("/api/player/reports/4/decision", json={"note": NOTE}, headers=STAFF)
    assert r.status_code == 422
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    assert decide(env.player, 4, "dismissed", None).status_code == 200
    add_report(env, 500)
    assert decide(env.player, 500, "actioned", "warning").status_code == 200


def test_rule_27(env):
    """通報の判定で decision が actioned のとき resolution が必須で、dismissed のとき resolution を付けてはならず、違反すると 422 になる"""
    assert decide(env.player, 4, "actioned", None).status_code == 422
    assert decide(env.player, 4, "dismissed", "warning").status_code == 422
    assert env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "resolution": None, "note": NOTE}, headers=STAFF).status_code == 422
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    assert decide(env.player, 4, "actioned", "warning").status_code == 200
    add_report(env, 500)
    assert decide(env.player, 500, "dismissed", None).status_code == 200


def test_rule_28(env):
    """通報の判定の resolution は warning / 7day_suspension / 30day_suspension / permanent_ban のいずれかでなければ 422 になる"""
    for bad in ("ban", "none", "WARNING", "14day_suspension", "warning "):
        assert decide(env.player, 4, "actioned", bad).status_code == 422, bad
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    for i, ok in enumerate(("warning", "7day_suspension", "30day_suspension", "permanent_ban")):
        add_report(env, 500 + i)
        assert decide(env.player, 500 + i, "actioned", ok).status_code == 200, ok
        assert rows(env, "SELECT resolution FROM player.reports WHERE id = %s", 500 + i)[0][0] == ok


def test_rule_29(env):
    """通報の判定の note は 10〜2000 文字でなければ拒否され、前後の空白を除いて resolution_note に保存される"""
    assert decide(env.player, 4, note="あ" * 9).status_code == 422
    assert decide(env.player, 4, note="あ" * 2001).status_code == 422
    assert decide(env.player, 4, note="").status_code == 422
    assert env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "resolution": "warning"}, headers=STAFF).status_code == 422
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4")[0][0] == "open"
    assert decide(env.player, 4, note="あ" * 10).status_code == 200
    add_report(env, 500)
    assert decide(env.player, 500, note="い" * 2000).status_code == 200
    assert rows(env, "SELECT resolution_note FROM player.reports WHERE id = 500")[0][0] == "い" * 2000
    add_report(env, 501)
    assert decide(env.player, 501, note="  \n 前後に空白のある判定メモである。 \t ").status_code == 200
    assert rows(env, "SELECT resolution_note FROM player.reports WHERE id = 501")[0][0] == "前後に空白のある判定メモである。"


def test_rule_30(env):
    """通報は status が open または reviewing のときだけ actioned / dismissed に移せ、すでに判定済みの通報への判定は 409 になる"""
    add_report(env, 500, status="reviewing")
    add_report(env, 501, status="reviewing")
    assert decide(env.player, 4, "actioned", "warning").status_code == 200
    assert decide(env.player, 500, "dismissed", None).status_code == 200
    assert decide(env.player, 501, "actioned", "permanent_ban").status_code == 200
    add_report(env, 502)
    assert decide(env.player, 502, "dismissed", None).status_code == 200
    got = dict(rows(env, "SELECT id, status FROM player.reports WHERE id IN (4, 500, 501, 502)"))
    assert got == {4: "actioned", 500: "dismissed", 501: "actioned", 502: "dismissed"}
    before = rows(env, "SELECT id, status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports ORDER BY id")
    for rid in (1, 2, 3, 4, 500, 501, 502):       # actioned / dismissed のどちらからも動かせない
        assert decide(env.player, rid, "dismissed", None, note="あとから上書きしようとする判定。").status_code == 409, rid
        assert decide(env.player, rid, "actioned", "permanent_ban", note="あとから上書きしようとする判定。").status_code == 409, rid
    assert rows(env, "SELECT id, status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports ORDER BY id") == before


def test_rule_31(env):
    """判定の対象の通報 id が存在しないとき 404 を返す"""
    assert decide(env.player, 999999).status_code == 404
    assert decide(env.player, 999999, "dismissed", None).status_code == 404


def test_rule_32(env):
    """通報を判定すると、status・resolution・resolution_note とともに reviewed_by(判定者の User-Id)と reviewed_at(その時刻)が通報に記録される"""
    t0 = datetime.now(timezone.utc)
    assert decide(env.player, 4, "actioned", "7day_suspension", note="記録される判定メモである。").status_code == 200
    t1 = datetime.now(timezone.utc)
    r = rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports WHERE id = 4")[0]
    assert r[:4] == ("actioned", "7day_suspension", "記録される判定メモである。", 9003)
    assert t0 - timedelta(seconds=5) <= r[4] <= t1 + timedelta(seconds=5)
    add_report(env, 500)
    assert decide(env.player, 500, "dismissed", None, headers={"User-Role": "ADMIN", "User-Id": "9001"}).status_code == 200
    r = rows(env, "SELECT status, resolution, reviewed_by, reviewed_at FROM player.reports WHERE id = 500")[0]
    assert r[:3] == ("dismissed", None, 9001) and r[3] is not None


def test_rule_33(env):
    """同じ通報に判定が同時に届いたとき、status が open / reviewing であることを条件にした更新により 1 件だけが成功し、残りは 409 になる"""
    for rid, status in ((4, "open"), (500, "reviewing")):
        if rid == 500:
            add_report(env, 500, status="reviewing")
        n = 6
        barrier = threading.Barrier(n)
        out = [None] * n

        def run(i, rid=rid):
            barrier.wait()
            out[i] = decide(env.player, rid, "actioned", "warning", note=f"同時に届いた判定その {i} である。",
                            headers={"User-Role": "CS", "User-Id": str(9100 + i)}).status_code
        ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(out) == [200] + [409] * (n - 1), out
        winner = 9100 + out.index(200)
        assert rows(env, "SELECT status, reviewed_by FROM player.reports WHERE id = %s", rid)[0] == ("actioned", winner)
    # 行ロックで確実に重ねる: 先行の判定が未コミットの間に届いた判定は、コミット後に 409 になる
    add_report(env, 501)
    from conftest import URL
    with psycopg.connect(URL) as c:
        c.execute("UPDATE player.reports SET status = 'dismissed', reviewed_by = 1, reviewed_at = now() WHERE id = 501 AND status IN ('open','reviewing')")
        res = {}
        t = threading.Thread(target=lambda: res.setdefault("code", decide(env.player, 501).status_code))
        t.start()
        t.join(1.0)
        assert t.is_alive()        # 行ロックを待っている
        c.commit()
        t.join(10)
    assert res["code"] == 409
    assert rows(env, "SELECT status, reviewed_by FROM player.reports WHERE id = 501")[0] == ("dismissed", 1)


def test_rule_34(env, audit):
    """通報の判定が成功したとき、通報 id・status・resolution・判定者の User-Id を監査ログに残す"""
    assert decide(env.player, 4, "actioned", "30day_suspension").status_code == 200
    assert msgs(audit) == ["decision report=4 status=actioned resolution=30day_suspension by=9003"]
    assert decide(env.player, 4).status_code == 409
    assert decide(env.player, 999999).status_code == 404
    assert len(msgs(audit)) == 1
    add_report(env, 500)
    assert decide(env.player, 500, "dismissed", None, headers=ADMIN).status_code == 200
    assert msgs(audit)[-1] == "decision report=500 status=dismissed resolution=None by=9001" and len(msgs(audit)) == 2


def test_rule_35(env):
    """通報は reporter_id と reported_id が同じ(自分自身への通報)であってはならない"""
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 1, 'spam', 'open')")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reported_id = reporter_id WHERE id = 4")
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")


def test_rule_36(env):
    """通報の status は open / reviewing / actioned / dismissed のいずれかで、status が actioned または dismissed であることと reviewed_at が入っていることは常に一致する"""
    for bad in ("closed", "OPEN", "pending", ""):
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", bad)
    for s in ("open", "reviewing"):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", s)
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, now())", s)
    for s in ("actioned", "dismissed"):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, now())", s)
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", s)
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET status = 'actioned' WHERE id = 4")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reviewed_at = NULL WHERE id = 1")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET status = 'open' WHERE id = 1")
