"""規則 75–105: 定型照会 · 通報の一覧 / 詳細 / 判定(player サービス。95–100 は審査アシストの入口も)。"""
import re
from datetime import datetime

import psycopg
import pytest

from conftest import ADMIN, PLAYER4, STAFF, URL, execute, rows
from _helpers import (DATE_COL, LOOKUPS, NAME_COL, NOTE, audit, buy, in_thread, lookup, new_client, new_report, pdecide, rdecide,
                      seed_bulk, wait_blocked)
from domain_rag import lookups

REPORTS = "/api/player/reports"
MINUTE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d(Z|[+-]\d\d:\d\d)?$")


def test_rule_75(env):
    """定型照会(POST /api/player/lookups/{name})は、カタログに無い照会名を指定したとき 404 を返す(任意の SQL は実行できない)"""
    n = rows(env, "SELECT count(*) FROM player.players")[0][0]
    for name in ("players", "friendships", "save_data", "ENTITLEMENTS", "entitlements2", "reports", "select",
                 "entitlements; DROP TABLE player.players", "SELECT * FROM player.players", "transactions UNION SELECT 1"):
        r = lookup(env, name, "sample_player_01")
        assert r.status_code == 404, (name, r.status_code)
    assert rows(env, "SELECT count(*) FROM player.players")[0][0] == n
    assert set(lookups.CATALOG) == set(LOOKUPS)
    for name in LOOKUPS:
        assert lookup(env, name, "sample_player_01").status_code == 200


def test_rule_76(env):
    """定型照会は、照会に許可されたロール(CS・ADMIN)を持たないとき 403 で拒否する"""
    for name in LOOKUPS:
        for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "PLAYER", "User-Id": "1"}, {"User-Role": "HR,PLAYER"},
                  {"User-Role": "ROLE_SUPPORT"}):
            assert lookup(env, name, "sample_player_01", headers=h).status_code == 403, (name, h)
        for h in (STAFF, ADMIN, {"User-Role": "CS"}, {"User-Role": "PLAYER,ROLE_ADMIN"}):
            assert lookup(env, name, "sample_player_01", headers=h).status_code == 200, (name, h)


def test_rule_77(env):
    """定型照会の username に [A-Za-z0-9_-] が 3 文字以上続く部分が無いとき入力検証で拒否する(パターンに ^ $ が無いので全体一致までは強制されない)"""
    for name in ("", "ab", "a b c", "!!!", "ａｂｃｄ", "a.b.c", "プレイヤー"):
        assert lookup(env, "entitlements", name).status_code == 422, name
    assert env.player.post("/api/player/lookups/entitlements", json={}, headers=STAFF).status_code == 422
    # 3 文字以上続く部分があれば、前後に他の文字があっても検証は通る(全体一致ではない)。
    for name in ("abc", "sample_player_01", "!!abc!!", "sample_player_01 と sample_player_02", "x" * 40):
        r = lookup(env, "entitlements", name)
        assert r.status_code == 200, (name, r.status_code)


def test_rule_78(env):
    """定型照会の title(絞り込み)は 1 文字以上 100 文字以下でなければ拒否する"""
    for name in LOOKUPS:
        for title in ("", "あ" * 101, "a" * 500):
            assert lookup(env, name, "sample_player_01", title=title).status_code == 422, (name, len(title))
        for title in ("星", "a", "あ" * 100, "a" * 100):
            assert lookup(env, name, "sample_player_01", title=title).status_code == 200, (name, len(title))


def test_rule_79(env, caplog):
    """定型照会の対象プレイヤーは username の完全一致で特定し、登録されていないときは found = false・0 行を返して本体の照会は実行しない"""
    for name in LOOKUPS:
        r = lookup(env, name, "sample_player_01").json()
        assert r["found"] is True
    assert len(lookup(env, "entitlements", "sample_player_01").json()["rows"]) == 2
    with audit(caplog) as messages:
        for username in ("sample_player_0", "sample_player_011", "SAMPLE_PLAYER_01", "Sample_Player_01", "ample_player_01",
                         "sample_player_01 ", " sample_player_01", "sample_player_0_", "sample_player_0%", "sample-player-01",
                         "no_such_player"):
            for name in LOOKUPS:
                r = lookup(env, name, username)
                assert r.status_code == 200, (name, username)
                assert r.json()["found"] is False and r.json()["rows"] == [] and r.json()["truncated"] is False, (name, username)
        assert messages() and all(m.endswith("rows=0") for m in messages())


def test_rule_80(env):
    """定型照会が返す行は最大 50 行で、それを超える分があるときは truncated = true を返す"""
    seed_bulk(env, "bulk_over", 51)
    seed_bulk(env, "bulk_many", 120)
    seed_bulk(env, "bulk_exact", 50)
    seed_bulk(env, "bulk_few", 3)
    for name in LOOKUPS:
        for user, n, truncated in (("bulk_over", 50, True), ("bulk_many", 50, True), ("bulk_exact", 50, False), ("bulk_few", 3, False)):
            r = lookup(env, name, user).json()
            assert (len(r["rows"]), r["truncated"]) == (n, truncated), (name, user)


def _when(v):
    return datetime.fromisoformat(v)


def test_rule_81(env):
    """定型照会の結果は新しい順(取得日時・決済日時・開始日・通報日時・獲得日時の降順)に並ぶため、打ち切られるのは古い行である"""
    seed = seed_bulk(env, "bulk_over", 53)                       # g が大きいほど新しい。古い 3 件が打ち切られるはず
    keys = {"entitlements": seed["items"], "transactions": seed["items"], "subscriptions": seed["items"],
            "reports_against": seed["reports"], "trophies": seed["trophies"]}
    for name in LOOKUPS:
        r = lookup(env, name, "bulk_over").json()
        assert r["truncated"] is True and len(r["rows"]) == 50
        dates = [_when(row[DATE_COL[name]]) for row in r["rows"]]
        assert dates == sorted(dates, reverse=True) and len(set(dates)) == 50, name
        got = [row[NAME_COL[name]] for row in r["rows"]]
        assert got == list(reversed(keys[name]))[:50], name      # 新しい 50 件が新しい順に
        assert not set(got) & set(keys[name][:3]), name          # 打ち切られたのは古い 3 件
    # 打ち切りがない場合も新しい順(サンプル: プレイヤー 1 の所有権は 2026-06-01 → 2026-03-12)。
    r = lookup(env, "entitlements", "sample_player_01").json()
    assert [row[0] for row in r["rows"]] == ["ミッドナイト・ハーバー", "星降る王国 通常版"]
    r = lookup(env, "reports_against", "sample_player_03").json()
    assert [row[0] for row in r["rows"]] == [2, 1]


def test_rule_82(env):
    """title の絞り込みは ILIKE(大文字小文字を区別しない)で、所有権・決済履歴ではタイトル名か商品名、サブスクリプションでは商品名、通報・トロフィーではタイトル名に対して行う"""
    with env.pool.connection() as c:
        pid = c.execute("INSERT INTO player.players (username, region, status) VALUES ('filter_user', 'JP', 'active') RETURNING id").fetchone()[0]
        t_alpha = c.execute("INSERT INTO player.titles (title_name, platform) VALUES ('Alpha Quest', 'PS5') RETURNING id").fetchone()[0]
        t_other = c.execute("INSERT INTO player.titles (title_name, platform) VALUES ('Omega Saga', 'PS5') RETURNING id").fetchone()[0]
        item = lambda title, kind, name: c.execute(  # noqa: E731
            "INSERT INTO player.store_items (title_id, item_type, price, currency, item_name) VALUES (%s, %s, 100, 'JPY', %s) RETURNING id",
            (title, kind, name)).fetchone()[0]
        i_alpha = item(t_alpha, "game", "Starter Edition")       # タイトル名だけが alpha に当たる
        i_beta = item(t_other, "dlc", "Beta Pack")               # 商品名だけが beta に当たる
        i_none = item(t_other, "dlc", "Plain Thing")
        i_plan = item(None, "subscription", "Gamma Plan")
        i_plan2 = item(None, "subscription", "Delta Plan")
        for i in (i_alpha, i_beta, i_none):
            c.execute("INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (%s, %s, 'giveaway', now())", (pid, i))
            c.execute("INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
                      " VALUES (%s, %s, 100, 'JPY', 'wallet', 'failed')", (pid, i))
        for i in (i_plan, i_plan2):
            c.execute("INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status)"
                      " VALUES (%s, %s, '2026-01-01', false, 'expired')", (pid, i))
        for t in (t_alpha, t_other):
            c.execute("INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, detail, status) VALUES (1, %s, %s, 'spam', 'Beta alpha gamma', 'open')", (pid, t))
            tr = c.execute("INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (%s, %s, 'bronze') RETURNING id",
                           (t, "Beta Trophy" if t == t_other else "First Step")).fetchone()[0]
            c.execute("INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (%s, %s, now())", (pid, tr))
        c.commit()

    def names(lookup_name, title, col=0):
        r = lookup(env, lookup_name, "filter_user", title=title)
        assert r.status_code == 200
        return sorted(str(row[col]) for row in r.json()["rows"])

    for name in ("entitlements", "transactions"):
        assert len(names(name, None)) == 3
        for q in ("alpha", "ALPHA", "Alpha Q", "pha qu"):        # タイトル名(大文字小文字を区別しない · 部分一致)
            assert names(name, q) == ["Starter Edition"], (name, q)
        for q in ("beta", "BETA", "Beta Pack", "eta pa"):        # 商品名
            assert names(name, q) == ["Beta Pack"], (name, q)
        assert names(name, "omega") == ["Beta Pack", "Plain Thing"]
        assert names(name, "zzz") == []
    assert names("subscriptions", "gamma") == names("subscriptions", "GAMMA PLAN") == ["Gamma Plan"]
    assert names("subscriptions", "plan") == ["Delta Plan", "Gamma Plan"]
    assert names("subscriptions", "alpha") == []
    # 通報 · トロフィーはタイトル名だけ(商品名 · トロフィー名 · 通報の内容には当てない)。
    assert names("reports_against", "alpha", col=4) == names("reports_against", "ALPHA QUEST", col=4) == ["Alpha Quest"]
    assert names("reports_against", "beta", col=4) == [] and names("reports_against", "gamma", col=4) == []
    assert names("trophies", "alpha") == names("trophies", "aLpHa") == ["Alpha Quest"]
    assert names("trophies", "omega") == ["Omega Saga"]
    assert names("trophies", "beta") == [] and names("trophies", "first") == []


def test_rule_83(env):
    """定型照会 reports_against は通報番号・理由の分類・状態・措置・対象タイトル・日時だけを返し、通報者と通報の内容(detail)は返さない"""
    r = lookup(env, "reports_against", "sample_player_03")
    body = r.json()
    assert set(body) == {"found", "columns", "rows", "truncated"}
    assert body["columns"][:5] == ["通報番号", "理由の分類", "状態", "措置", "対象タイトル"]
    assert all("日時" in c for c in body["columns"][5:]) and len(body["columns"]) <= 7
    assert all(len(row) == len(body["columns"]) for row in body["rows"]) and len(body["rows"]) == 2
    assert body["rows"][1][:5] == [1, "cheating", "actioned", "7day_suspension", "ネオン・ドリフト"]
    assert all(MINUTE.match(v) for row in body["rows"] for v in row[5:] if v is not None)
    details = [d[0] for d in rows(env, "SELECT detail FROM player.reports WHERE reported_id = 3")]
    notes = [d[0] for d in rows(env, "SELECT resolution_note FROM player.reports WHERE reported_id = 3")]
    assert len(details) == 2
    for hidden in (*details, *notes, "sample_player_01", "sample_player_02", "ランキングイベント", "暴言", "9001"):
        assert hidden not in r.text, hidden


def test_rule_84(env, caplog):
    """定型照会を実行したとき(対象が未登録でも)、照会名・対象 username・実行者の User-Id(無ければ -、改行を除き 64 文字まで)・行数を監査ログに残す"""
    with audit(caplog) as messages:
        assert lookup(env, "entitlements", "sample_player_01").status_code == 200
        assert lookup(env, "reports_against", "sample_player_03", headers=ADMIN).status_code == 200
        assert lookup(env, "transactions", "no_such_player").status_code == 200
        assert lookup(env, "trophies", "sample_player_01", headers={"User-Role": "ROLE_CS"}).status_code == 200
        assert lookup(env, "subscriptions", "sample_player_02", headers={"User-Role": "ROLE_CS", "User-Id": "u" * 100}).status_code == 200
        got = [m.split() for m in messages()]
        # 拒否した照会は「実行」ではない。
        lookup(env, "entitlements", "sample_player_01", headers=PLAYER4)
        assert len(messages()) == 5
    assert got == [["lookup=entitlements", "target=sample_player_01", "by=9003", "rows=2"],
                   ["lookup=reports_against", "target=sample_player_03", "by=9001", "rows=2"],
                   ["lookup=transactions", "target=no_such_player", "by=9003", "rows=0"],
                   ["lookup=trophies", "target=sample_player_01", "by=-", "rows=1"],
                   ["lookup=subscriptions", "target=sample_player_02", f"by={'u' * 64}", "rows=1"]]


def test_rule_85(env):
    """API が返す日時は分単位までに丸め、小数部が 0 の金額は整数として返す"""
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (50, 1, 5, 1234.50, 'JPY', 'wallet', 'failed', '2026-07-01 10:20:45.123456+00')")
    execute(env, "UPDATE player.reports SET created_at = '2026-06-18 14:00:59.9+00' WHERE id = 4")
    execute(env, "UPDATE player.player_trophies SET earned_at = '2026-03-12 02:00:31+00'")
    seen_dates = []
    # 定型照会
    tx = lookup(env, "transactions", "sample_player_01").json()["rows"]
    amounts = {row[0]: row[2] for row in tx}
    assert str(amounts["星降る王国 通常版"]) == "8980"                    # 8980.00 → 8980
    assert float(amounts["ネオン・ドリフト シーズンパス 第2期"]) == 1234.5 and "." in str(amounts["ネオン・ドリフト シーズンパス 第2期"])
    seen_dates += [row[6] for row in tx]
    seen_dates += [v for row in lookup(env, "entitlements", "sample_player_01").json()["rows"] for v in row[3:5] if v]
    seen_dates += [v for row in lookup(env, "entitlements", "sample_player_02").json()["rows"] for v in row[3:5] if v]
    seen_dates += [row[3] for row in lookup(env, "trophies", "sample_player_01").json()["rows"]]
    seen_dates += [v for row in lookup(env, "reports_against", "sample_player_03").json()["rows"] for v in row[5:] if v]
    # 通報の一覧 · 詳細
    for status in ("open", "actioned", "dismissed"):
        for rep in env.player.get(REPORTS, params={"status": status}, headers=STAFF).json()["reports"]:
            seen_dates += [v for v in (rep["createdAt"], rep["reviewedAt"]) if v]
    detail = env.player.get(f"{REPORTS}/1", headers=STAFF).json()
    seen_dates += [detail["createdAt"], detail["reviewedAt"], *[p["createdAt"] for p in detail["prior"]]]
    assert len(seen_dates) >= 15
    assert all(MINUTE.match(v) for v in seen_dates), [v for v in seen_dates if not MINUTE.match(v)]
    assert any(_when(v).minute == 20 for v in seen_dates)
    # 購入 API の応答の金額(2480.00)も、小数部が 0 なので整数のはず。
    r = buy(env, item=3)
    assert r.status_code == 201
    amount = r.json()["amount"]
    assert str(amount) == "2480", f"購入 API の amount が整数で返っていない: {amount!r}"
    assert str(env.player.get(f"/api/player/purchases/{r.json()['transactionId']}", headers=PLAYER4).json()["amount"]) == "2480"


def test_rule_86(env):
    """照会結果の文章化では、未登録のプレイヤーは 0 件ではなく「登録されていません」と表示し、値が無い項目は「なし」、打ち切りがあったときは一部だけ表示している旨を付ける"""
    spec = lookups.CATALOG["entitlements"]
    # 未登録
    text = lookups.render(spec, "no_such_player", None, lookup(env, "entitlements", "no_such_player").json())
    assert "登録されていません" in text and "no_such_player" in text
    assert "件数: 0" not in text and "0 件" not in text and "該当するデータはありません" not in text
    # 登録済みで 0 件 — こちらは「登録されていません」ではない。
    text = lookups.render(spec, "sample_player_04", None, lookup(env, "entitlements", "sample_player_04").json())
    assert "登録されていません" not in text and "件数: 0" in text
    # 値が無い項目(取消日時 · 無料配布の決済の状態)は「なし」。
    result = lookup(env, "entitlements", "sample_player_01").json()
    assert result["rows"][0][4] is None and result["rows"][0][5] is None
    text = lookups.render(spec, "sample_player_01", None, result)
    assert "取消日時: なし" in text and "決済の状態: なし" in text and "None" not in text and "null" not in text
    assert "一部" not in text
    # 打ち切り
    seed_bulk(env, "bulk_over", 51)
    for name in LOOKUPS:
        result = lookup(env, name, "bulk_over").json()
        assert result["truncated"] is True
        text = lookups.render(lookups.CATALOG[name], "bulk_over", None, result)
        assert "一部だけを表示" in text, name
        assert "None" not in text
    text = lookups.render(lookups.CATALOG["reports_against"], "bulk_over", None, lookup(env, "reports_against", "bulk_over").json())
    assert "措置: なし" in text and "審査日時: なし" in text


def test_rule_87(env):
    """通報の一覧・詳細・判定の API(/api/player/reports…)は CS か ADMIN のロールが無いとき 403 で拒否する"""
    for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "PLAYER", "User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}):
        assert env.player.get(REPORTS, headers=h).status_code == 403, h
        assert env.player.get(REPORTS, params={"status": "actioned"}, headers=h).status_code == 403, h
        assert env.player.get(f"{REPORTS}/4", headers=h).status_code == 403, h
        assert pdecide(env, 4, headers=h).status_code == 403, h
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for h in (STAFF, ADMIN):
        assert env.player.get(REPORTS, headers=h).status_code == 200
        assert env.player.get(f"{REPORTS}/4", headers=h).status_code == 200
    assert pdecide(env, 4, headers=ADMIN).status_code == 200


def test_rule_88(env):
    """通報一覧の status が open・reviewing・actioned・dismissed 以外のとき 422 で拒否し、指定が無ければ open を返す"""
    rv = new_report(env, status="reviewing")
    for status in ("closed", "OPEN", "", "all", "open,actioned", "pending"):
        assert env.player.get(REPORTS, params={"status": status}, headers=STAFF).status_code == 422, status
    expect = {"open": [4], "reviewing": [rv], "actioned": [1, 2], "dismissed": [3]}
    for status, ids in expect.items():
        r = env.player.get(REPORTS, params={"status": status}, headers=STAFF)
        assert r.status_code == 200 and [x["id"] for x in r.json()["reports"]] == ids
        assert all(x["status"] == status for x in r.json()["reports"])
    r = env.player.get(REPORTS, headers=STAFF)
    assert [x["id"] for x in r.json()["reports"]] == [4] and r.json()["reports"][0]["status"] == "open"


def test_rule_89(env):
    """通報一覧は古い順(created_at, id の昇順)に返し、件数は 1 以上 200 以下に丸める(既定 50)"""
    with env.pool.connection() as c:
        # id の順と作成日時の順を逆にし、同じ作成日時の組も作る。
        c.execute("INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at)"
                  " SELECT 1, 2, 'spam', 'open', timestamptz '2026-01-01 00:00+00' + make_interval(mins => (300 - g) / 2)"
                  " FROM generate_series(1, 210) g")
        c.commit()
    expect = [r[0] for r in rows(env, "SELECT id FROM player.reports WHERE status = 'open' ORDER BY created_at, id")]
    assert len(expect) == 211 and expect != sorted(expect)

    def ids(**params):
        r = env.player.get(REPORTS, params=params, headers=STAFF)
        assert r.status_code == 200
        return [x["id"] for x in r.json()["reports"]]

    assert ids() == expect[:50]
    assert ids(limit=10) == expect[:10]
    assert ids(limit=200) == expect[:200]
    assert ids(limit=201) == expect[:200] and ids(limit=100000) == expect[:200]
    assert ids(limit=1) == expect[:1]
    assert ids(limit=0) == expect[:1] and ids(limit=-7) == expect[:1]


def test_rule_90(env):
    """通報の詳細は、存在しない通報 ID のとき 404 を返す"""
    for rid in (99999, 0, 5):
        assert env.player.get(f"{REPORTS}/{rid}", headers=STAFF).status_code == 404, rid
    assert env.player.get(f"{REPORTS}/4", headers=STAFF).status_code == 200


def test_rule_91(env):
    """通報の詳細には、同じ被通報者に対する他の通報(その通報自身を除く)を新しい順に最大 50 件、prior として付ける"""
    # サンプル: 被通報者 3 に通報 1 · 2。
    d = env.player.get(f"{REPORTS}/1", headers=STAFF).json()
    assert [p["id"] for p in d["prior"]] == [2]
    assert [p["id"] for p in env.player.get(f"{REPORTS}/2", headers=STAFF).json()["prior"]] == [1]
    assert env.player.get(f"{REPORTS}/4", headers=STAFF).json()["prior"] == []      # 被通報者 4 への通報は他にない
    # 状態を問わず、この通報より新しいものも含めて、新しい順。
    with env.pool.connection() as c:
        c.execute("INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at, reviewed_at)"
                  " SELECT 1 + (g % 2), 3, 'spam', (ARRAY['open','reviewing','actioned','dismissed'])[1 + g % 4],"
                  " timestamptz '2026-01-01 00:00+00' + make_interval(days => (g * 37) % 400),"
                  " CASE WHEN g % 4 >= 2 THEN now() END FROM generate_series(1, 60) g")
        c.execute("INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (3, 1, 'spam', 'open')")   # 被通報者が別
        c.commit()
    expect = [r[0] for r in rows(env, "SELECT id FROM player.reports WHERE reported_id = 3 AND id <> 1 ORDER BY created_at DESC, id DESC")]
    assert len(expect) == 61
    d = env.player.get(f"{REPORTS}/1", headers=STAFF).json()
    got = [p["id"] for p in d["prior"]]
    assert len(got) == 50 and got == expect[:50] and 1 not in got
    assert len({p["status"] for p in d["prior"]}) == 4
    newest = expect[0]
    got = [p["id"] for p in env.player.get(f"{REPORTS}/{newest}", headers=STAFF).json()["prior"]]
    assert newest not in got and len(got) == 50
    assert got == [r[0] for r in rows(env, "SELECT id FROM player.reports WHERE reported_id = 3 AND id <> %s"
                                           " ORDER BY created_at DESC, id DESC LIMIT 50", newest)]


def test_rule_92(env):
    """通報詳細の prior(過去の通報)は id・reason・status・resolution・createdAt だけで、通報内容や通報者は含めない"""
    for rid in (1, 2):
        d = env.player.get(f"{REPORTS}/{rid}", headers=STAFF).json()
        assert len(d["prior"]) == 1
        for p in d["prior"]:
            assert set(p) == {"id", "reason", "status", "resolution", "createdAt"}
            other = rows(env, "SELECT r.detail, r.resolution_note, p.username FROM player.reports r"
                              " JOIN player.players p ON p.id = r.reporter_id WHERE r.id = %s", p["id"])[0]
            assert not [v for v in other if v in str(p)]
    p = env.player.get(f"{REPORTS}/2", headers=STAFF).json()["prior"][0]
    assert {k: p[k] for k in ("id", "reason", "status", "resolution")} == \
        {"id": 1, "reason": "cheating", "status": "actioned", "resolution": "7day_suspension"}


def test_rule_93(env):
    """通報の応答では通報者・被通報者を username で返し、プレイヤーの内部 ID(reporter_id・reported_id)は返さない"""
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (777001, 'reporter_xyz', 'JP', 'active'),"
                 " (777002, 'reported_xyz', 'JP', 'active')")
    rid = new_report(env, reporter=777001, reported=777002)
    older = new_report(env, reporter=777001, reported=777002, created_at="2026-01-01 00:00+00")
    listed = [x for x in env.player.get(REPORTS, headers=STAFF).json()["reports"] if x["id"] == rid][0]
    detail = env.player.get(f"{REPORTS}/{rid}", headers=STAFF)
    assert [p["id"] for p in detail.json()["prior"]] == [older]
    for body, text in ((listed, str(listed)), (detail.json(), detail.text)):
        assert body["reporter"] == "reporter_xyz" and body["reported"] == "reported_xyz"
        assert not [k for k in body if "id" in k.lower() and k != "id"], list(body)
        assert "777001" not in text and "777002" not in text
    decided = pdecide(env, rid)
    assert decided.status_code == 200 and "777001" not in decided.text and "777002" not in decided.text
    # サンプルの通報でも同じ(1 = 通報者 sample_player_01 → 被通報者 sample_player_03)。
    d = env.player.get(f"{REPORTS}/1", headers=STAFF).json()
    assert (d["reporter"], d["reported"]) == ("sample_player_01", "sample_player_03")
    assert set(d) == {"id", "reason", "detail", "status", "createdAt", "title", "resolution", "resolutionNote", "reviewedAt",
                      "reviewedBy", "reporter", "reported", "prior"}


def test_rule_94(env, caplog):
    """通報の詳細を表示したとき、通報 ID と閲覧者の User-Id(無ければ -、64 文字まで)を監査ログに残す"""
    with audit(caplog) as messages:
        assert env.player.get(f"{REPORTS}/4", headers=STAFF).status_code == 200
        assert env.player.get(f"{REPORTS}/1", headers=ADMIN).status_code == 200
        assert env.player.get(f"{REPORTS}/2", headers={"User-Role": "ROLE_CS"}).status_code == 200
        assert env.player.get(f"{REPORTS}/3", headers={"User-Role": "ROLE_CS", "User-Id": "v" * 100}).status_code == 200
        got = [m.split() for m in messages()]
        # 表示しなかった(404 · 403) · 一覧は、詳細の表示ではない。
        env.player.get(f"{REPORTS}/99999", headers=STAFF)
        env.player.get(f"{REPORTS}/4", headers=PLAYER4)
        assert len([m for m in messages() if m.startswith("report=")]) == 4
    assert got == [["report=4", "by=9003"], ["report=1", "by=9001"], ["report=2", "by=-"], ["report=3", f"by={'v' * 64}"]]


BAD_IDS = (None, "", "abc", "cs-9003", "9003a", "90.03")


def _staff(uid):
    return {"User-Role": "ROLE_CS", **({"User-Id": uid} if uid is not None else {})}


def test_rule_95(review):
    """通報の判定は User-Id が数字(社員番号)でないとき 400 で拒否する"""
    env = review
    for uid in BAD_IDS:
        assert pdecide(env, 4, headers=_staff(uid)).status_code == 400, ("player", uid)
        assert rdecide(env, 4, headers=_staff(uid)).status_code == 400, ("review", uid)
    assert rows(env, "SELECT status, reviewed_by FROM player.reports WHERE id = 4") == [("open", None)]
    assert pdecide(env, 4, headers=_staff("9003")).status_code == 200
    rid = new_report(env)
    assert rdecide(env, rid, headers=_staff("9003")).status_code == 200


def test_rule_96(review):
    """通報の判定の decision は actioned か dismissed でなければ入力検証で拒否する"""
    env = review
    for decision in ("open", "reviewing", "insufficient", "ACTIONED", "", "actioned ", "warning", None):
        for res in (None, "warning"):
            body = {"decision": decision, "note": NOTE, **({"resolution": res} if res else {})}
            if decision is None:
                del body["decision"]
            assert env.player.post(f"{REPORTS}/4/decision", json=body, headers=STAFF).status_code == 422, ("player", decision)
            assert env.review.post("/api/review/reports/4/decision", json=body, headers=STAFF).status_code == 422, ("review", decision)
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    assert pdecide(env, 4, "actioned", "warning").status_code == 200
    assert pdecide(env, new_report(env), "dismissed", None).status_code == 200
    assert rdecide(env, new_report(env), "actioned", "warning").status_code == 200
    assert rdecide(env, new_report(env), "dismissed", None).status_code == 200


def test_rule_97(review):
    """decision が actioned のとき resolution は必須で、無ければ 422 で拒否する"""
    env = review
    assert pdecide(env, 4, "actioned", None).status_code == 422
    assert rdecide(env, 4, "actioned", None).status_code == 422
    body = {"decision": "actioned", "resolution": None, "note": NOTE}
    assert env.player.post(f"{REPORTS}/4/decision", json=body, headers=STAFF).status_code == 422
    assert env.review.post("/api/review/reports/4/decision", json=body, headers=STAFF).status_code == 422
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    assert pdecide(env, 4, "actioned", "warning").status_code == 200
    assert rdecide(env, new_report(env), "actioned", "warning").status_code == 200


def test_rule_98(review):
    """decision が dismissed のとき resolution を付けると 422 で拒否する"""
    env = review
    for res in ("warning", "7day_suspension", "30day_suspension", "permanent_ban", "none"):
        assert pdecide(env, 4, "dismissed", res).status_code == 422, res
        assert rdecide(env, 4, "dismissed", res).status_code == 422, res
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    assert pdecide(env, 4, "dismissed", None).status_code == 200
    assert rdecide(env, new_report(env), "dismissed", None).status_code == 200


def test_rule_99(review):
    """resolution が warning・7day_suspension・30day_suspension・permanent_ban のいずれでもないとき 422 で拒否する"""
    env = review
    for res in ("ban", "WARNING", "14day_suspension", "none", "warning ", "7day"):
        assert pdecide(env, 4, "actioned", res).status_code == 422, res
        assert rdecide(env, 4, "actioned", res).status_code == 422, res
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for res in ("warning", "7day_suspension", "30day_suspension", "permanent_ban"):
        a, b = new_report(env), new_report(env)
        assert pdecide(env, a, "actioned", res).status_code == 200, res
        assert rdecide(env, b, "actioned", res).status_code == 200, res
        assert rows(env, "SELECT resolution FROM player.reports WHERE id IN (%s, %s)", a, b) == [(res,), (res,)]


def test_rule_100(review):
    """判定の note(根拠)は 10 文字以上 2000 文字以下でなければ拒否し、前後の空白を除いて保存する"""
    env = review
    for note in ("", "あ" * 9, "a" * 9, "あ" * 2001, "a" * 5000):
        assert pdecide(env, 4, note=note).status_code == 422, len(note)
        assert rdecide(env, 4, note=note).status_code == 422, len(note)
    assert env.player.post(f"{REPORTS}/4/decision", json={"decision": "dismissed"}, headers=STAFF).status_code == 422
    assert env.review.post("/api/review/reports/4/decision", json={"decision": "dismissed"}, headers=STAFF).status_code == 422
    assert rows(env, "SELECT status, resolution_note FROM player.reports WHERE id = 4") == [("open", None)]
    for decide in (pdecide, rdecide):
        for note, stored in (("あ" * 10, "あ" * 10), ("あ" * 2000, "あ" * 2000),
                             ("  \n 前後に空白がある判定の根拠。 途中の 空白は残す \t\n ", "前後に空白がある判定の根拠。 途中の 空白は残す")):
            rid = new_report(env)
            assert decide(env, rid, note=note).status_code == 200, (decide.__name__, len(note))
            assert rows(env, "SELECT resolution_note FROM player.reports WHERE id = %s", rid) == [(stored,)]


def test_rule_101(env):
    """通報は status が open か reviewing のときだけ actioned または dismissed に判定でき、既に判定済みの通報への判定は 409 で拒否する"""
    cases = []
    for status in ("open", "reviewing"):
        for decision, res in (("actioned", "7day_suspension"), ("dismissed", None)):
            rid = new_report(env, status=status)
            assert pdecide(env, rid, decision, res).status_code == 200, (status, decision)
            assert rows(env, "SELECT status, resolution FROM player.reports WHERE id = %s", rid) == [(decision, res)]
            cases.append(rid)
    # 判定済み(サンプルの 1 · 2 = actioned、3 = dismissed、および今判定したもの)への判定は 409。内容は変わらない。
    for rid in (1, 2, 3, *cases):
        before = rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports WHERE id = %s", rid)
        for decision, res in (("actioned", "permanent_ban"), ("dismissed", None)):
            assert pdecide(env, rid, decision, res, headers=ADMIN).status_code == 409, (rid, decision)
        assert rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports WHERE id = %s", rid) == before


def test_rule_102(env):
    """存在しない通報 ID への判定は 404 で拒否する"""
    for rid in (99999, 0, 5):
        assert pdecide(env, rid).status_code == 404, rid
        assert pdecide(env, rid, "dismissed", None).status_code == 404, rid


def test_rule_103(env):
    """通報を判定したとき、status・resolution・resolution_note と合わせて reviewed_by に判定者の社員番号、reviewed_at に現在時刻を記録する"""
    q = ("SELECT status, resolution, resolution_note, reviewed_by, extract(epoch FROM now() - reviewed_at) FROM player.reports WHERE id = %s")
    assert rows(env, "SELECT reviewed_by, reviewed_at FROM player.reports WHERE id = 4") == [(None, None)]
    assert pdecide(env, 4, "actioned", "30day_suspension", note="ログで妨害を 3 回確認した。", headers=STAFF).status_code == 200
    r = rows(env, q, 4)[0]
    assert r[:4] == ("actioned", "30day_suspension", "ログで妨害を 3 回確認した。", 9003)
    assert r[4] is not None and 0 <= float(r[4]) < 30
    rid = new_report(env, status="reviewing")
    assert pdecide(env, rid, "dismissed", None, note="証拠が無いため却下とした。", headers={"User-Role": "ADMIN", "User-Id": " 123456 "}).status_code == 200
    r = rows(env, q, rid)[0]
    assert r[:4] == ("dismissed", None, "証拠が無いため却下とした。", 123456) and 0 <= float(r[4]) < 30
    # 他の通報は変わらない。
    assert rows(env, "SELECT reviewed_by FROM player.reports WHERE id IN (1, 2, 3) ORDER BY id") == [(9001,), (9001,), (9002,)]


def test_rule_104(env):
    """同じ通報に 2 人が同時に判定したとき、先に更新した 1 件だけが成立し、もう 1 件は 409 になる(判定は上書きされない)"""
    locker = psycopg.connect(URL)
    try:
        locker.execute("SELECT 1 FROM player.reports WHERE id = 4 FOR UPDATE")
        c1, c2 = new_client(env), new_client(env)
        t1, b1 = in_thread(lambda: pdecide(env, 4, "actioned", "warning", note="担当者 A の判定の根拠です。", headers=STAFF, client=c1))
        t2, b2 = in_thread(lambda: pdecide(env, 4, "dismissed", None, note="担当者 B の判定の根拠です。", headers=ADMIN, client=c2))
        wait_blocked(2)
        locker.rollback()
        t1.join(20)
        t2.join(20)
    finally:
        locker.close()
    assert "error" not in b1 and "error" not in b2, (b1, b2)
    codes = (b1["value"].status_code, b2["value"].status_code)
    assert sorted(codes) == [200, 409]
    won = (("actioned", "warning", "担当者 A の判定の根拠です。", 9003) if codes[0] == 200
           else ("dismissed", None, "担当者 B の判定の根拠です。", 9001))
    assert rows(env, "SELECT status, resolution, resolution_note, reviewed_by FROM player.reports WHERE id = 4") == [won]
    # 続けて届いた 3 件目も上書きしない。
    assert pdecide(env, 4, "actioned", "permanent_ban", headers=ADMIN).status_code == 409
    assert rows(env, "SELECT status, resolution, resolution_note, reviewed_by FROM player.reports WHERE id = 4") == [won]


def test_rule_105(env, caplog):
    """通報の判定が成立したとき、通報 ID・判定・措置・判定者の社員番号を監査ログに残す"""
    rid = new_report(env)
    with audit(caplog) as messages:
        assert pdecide(env, 4, "actioned", "7day_suspension", headers=STAFF).status_code == 200
        assert pdecide(env, rid, "dismissed", None, headers=ADMIN).status_code == 200
        got = [m.split() for m in messages() if m.startswith("decision")]
        # 成立しなかった判定(409 · 404 · 422)は記録しない。
        assert pdecide(env, 4, "dismissed", None).status_code == 409
        assert pdecide(env, 99999).status_code == 404
        assert pdecide(env, 99999, "actioned", None).status_code == 422
        assert len([m for m in messages() if m.startswith("decision")]) == 2
    assert got == [["decision", "report=4", "status=actioned", "resolution=7day_suspension", "by=9003"],
                   ["decision", f"report={rid}", "status=dismissed", "resolution=None", "by=9001"]]
