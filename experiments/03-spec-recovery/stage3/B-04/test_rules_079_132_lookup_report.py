import json
import re

from conftest import PLAYER4, STAFF, ADMIN, rows, execute
from domain_rag import lookups
from domain_rag.config import load_sources
from domain_rag.config import Settings
from _rulehelp import TS, NOTE, P1, buy, lookup, decide, rdecide, add_report, audit, blocked

NAMES = ("entitlements", "transactions", "subscriptions", "reports_against", "trophies")
NOROLE = (PLAYER4, {}, {"User-Id": "9003"}, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "PLAYER,HR"})


def test_rule_79(env):
    """定型照会の名前がカタログ(entitlements・transactions・subscriptions・reports_against・trophies)に無いとき、404 になる"""
    assert set(lookups.CATALOG) == set(NAMES)
    for n in NAMES:
        assert lookup(env, n, "sample_player_01").status_code == 200
    for n in ("players", "friendships", "save_data", "reports", "ENTITLEMENTS", "x"):
        assert lookup(env, n, "sample_player_01").status_code == 404, n
        assert lookup(env, n, "sample_player_01", headers=ADMIN).status_code == 404, n


def test_rule_80(env):
    """User-Role に CS も ADMIN も含まれないとき、定型照会は 403 で拒否される"""
    for n in NAMES:
        for h in NOROLE:
            assert lookup(env, n, "sample_player_01", headers=h).status_code == 403, (n, h)
        for h in (STAFF, ADMIN, {"User-Role": "CS"}, {"User-Role": "PLAYER,ROLE_ADMIN"}):
            assert lookup(env, n, "sample_player_01", headers=h).status_code == 200


def test_rule_81(env):
    """利用できる定型照会の一覧には、利用者のロールと照会の roles が重なるものだけが含まれる"""
    for roles in (["CS"], ["ADMIN"], ["PLAYER"], [], ["HR", "PLAYER"], ["PLAYER", "CS"]):
        got = [x.name for x in lookups.allowed(roles)]
        assert got == [x.name for x in lookups.CATALOG.values() if set(x.roles) & set(roles)]
    assert {x.name for x in lookups.allowed(["CS"])} == set(NAMES) == {x.name for x in lookups.allowed(["ADMIN"])}
    assert lookups.allowed(["PLAYER"]) == [] and lookups.allowed([]) == []


def test_rule_82(env):
    """定型照会の username に [A-Za-z0-9_-] が 3 文字以上続く部分が無いとき、検証エラーで拒否される(パターンに ^ と $ が無く、全体一致までは強制されていない)"""
    for u in ("", "ab", "a!b!c", "a b c d", "あいうえお", "!!!", "ab cd ef"):
        assert lookup(env, "trophies", u).status_code == 422, u
    assert env.player.post("/api/player/lookups/trophies", json={}, headers=STAFF).status_code == 422
    # 全体一致までは強制されていない: 3 文字以上続く部分があれば通る
    for u in ("abc", "abc!!", "!! abc !!", "a b abc", "x" * 40, "sample_player_01'; --"):
        r = lookup(env, "trophies", u)
        assert r.status_code == 200 and r.json()["found"] is False, u


def test_rule_83(env):
    """定型照会の title は省略でき、指定するなら 1〜100 文字でなければ検証エラーで拒否される"""
    assert lookup(env, "entitlements", "sample_player_01").status_code == 200
    assert lookup(env, "entitlements", "sample_player_01", raw={"username": "sample_player_01", "title": None}).status_code == 200
    assert lookup(env, "entitlements", "sample_player_01", title="").status_code == 422
    assert lookup(env, "entitlements", "sample_player_01", title="x" * 101).status_code == 422
    assert lookup(env, "entitlements", "sample_player_01", title="星").status_code == 200
    assert lookup(env, "entitlements", "sample_player_01", title="x" * 100).status_code == 200


def test_rule_84(env):
    """定型照会は SQL が固定で、利用者の入力は username と title のパラメーターとしてだけ渡される"""
    for spec in lookups.CATALOG.values():
        assert set(re.findall(r"%\((\w+)\)s", spec.sql)) <= {"username", "title"}
        assert "%s" not in spec.sql and "{" not in spec.sql
    before = rows(env, "SELECT (SELECT count(*) FROM player.players), (SELECT count(*) FROM player.transactions), (SELECT count(*) FROM player.reports)")
    for n in NAMES:
        for title in ("' OR '1'='1", "x'; DROP TABLE player.transactions; --", "%' OR 1=1 --", "\\", "'", "%(username)s"):
            r = lookup(env, n, "sample_player_01", title=title)
            assert r.status_code == 200 and r.json()["rows"] == [], (n, title)
        for u in ("abc' OR '1'='1", "sample_player_01' --", "abc'; DELETE FROM player.reports; --"):
            r = lookup(env, n, u)
            assert r.status_code == 200 and r.json() == {"found": False, "columns": list(lookups.CATALOG[n].columns), "rows": [], "truncated": False}
    assert rows(env, "SELECT (SELECT count(*) FROM player.players), (SELECT count(*) FROM player.transactions), (SELECT count(*) FROM player.reports)") == before


def test_rule_85(env):
    """定型照会のプレイヤーは username の完全一致で特定される"""
    execute(env, "INSERT INTO player.players (username, region, status) VALUES ('sample_player_011', 'JP', 'active')")
    for n in NAMES:
        r = lookup(env, n, "sample_player_01")
        assert r.json()["found"] is True and len(r.json()["rows"]) >= 1
        for u in ("sample_player_0", "sample_player", "SAMPLE_PLAYER_01", "Sample_Player_01", "sample_player_01x", "sample%", "sample_player___"):
            assert lookup(env, n, u).json() == {"found": False, "columns": list(lookups.CATALOG[n].columns), "rows": [], "truncated": False}, (n, u)
        r = lookup(env, n, "sample_player_011")      # 別のプレイヤー — 前方一致で player 01 のデータを拾わない
        assert r.json()["found"] is True and r.json()["rows"] == []


def test_rule_86(env):
    """定型照会で title を指定したとき、大文字小文字を区別しない ILIKE で絞り込まれる(パターンの作り方は like_pattern にあり、このソースには無い)"""
    execute(env, "UPDATE player.titles SET title_name = 'Starfall Kingdom' WHERE id = 1")
    execute(env, "UPDATE player.titles SET title_name = 'Neon Drift' WHERE id = 2")
    execute(env, "UPDATE player.store_items SET item_name = 'Network Plan Monthly' WHERE id = 7")
    cases = (("entitlements", "sample_player_01", 1), ("transactions", "sample_player_01", 1), ("trophies", "sample_player_01", 1))
    for n, u, cnt in cases:
        for t in ("Starfall Kingdom", "starfall kingdom", "STARFALL", "fall king"):
            assert len(lookup(env, n, u, title=t).json()["rows"]) == cnt, (n, t)
        assert lookup(env, n, u, title="neon").json()["rows"] == []
    for t in ("Neon Drift", "neon drift", "NEON", "on dr"):
        assert len(lookup(env, "reports_against", "sample_player_03", title=t).json()["rows"]) == 2
    assert lookup(env, "reports_against", "sample_player_03", title="starfall").json()["rows"] == []
    for t in ("network plan", "NETWORK", "Monthly"):
        assert len(lookup(env, "subscriptions", "sample_player_01", title=t).json()["rows"]) == 1
    assert lookup(env, "subscriptions", "sample_player_01", title="yearly").json()["rows"] == []


def test_rule_87(env):
    """entitlements と transactions の照会の title 絞り込みは、タイトル名(title_name)または商品名(item_name)のどちらかに当たれば一致とする"""
    # item 3「追加シナリオ「北の灯台」」(タイトル: 星降る王国) — 商品名にタイトル名を含まない
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 3, 'giveaway', now())")
    for n in ("entitlements", "transactions"):
        assert len(lookup(env, n, "sample_player_04").json()["rows"]) == 1
        by_title = lookup(env, n, "sample_player_04", title="星降る王国").json()["rows"]     # タイトル名だけに当たる
        by_item = lookup(env, n, "sample_player_04", title="北の灯台").json()["rows"]        # 商品名だけに当たる
        assert len(by_title) == 1 and len(by_item) == 1 and by_title == by_item, n
        assert by_title[0][0] == "追加シナリオ「北の灯台」" and by_title[0][1] == "星降る王国"
        assert lookup(env, n, "sample_player_04", title="ネオン").json()["rows"] == []


def test_rule_88(env):
    """subscriptions の照会の title 絞り込みは商品名(item_name)に対して行われ、reports_against と trophies はタイトル名(title_name)に対して行われる"""
    # subscriptions: タイトルを持つ商品(item 3)の契約を作り、タイトル名では当たらず商品名では当たることを確かめる
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 3, '2026-01-01', false, 'active')")
    assert len(lookup(env, "subscriptions", "sample_player_04", title="北の灯台").json()["rows"]) == 1
    assert lookup(env, "subscriptions", "sample_player_04", title="星降る王国").json()["rows"] == []
    assert len(lookup(env, "subscriptions", "sample_player_01", title="1か月").json()["rows"]) == 1
    assert lookup(env, "subscriptions", "sample_player_01", title="12か月").json()["rows"] == []
    # reports_against: タイトル名
    assert len(lookup(env, "reports_against", "sample_player_03", title="ネオン・ドリフト").json()["rows"]) == 2
    assert lookup(env, "reports_against", "sample_player_03", title="星降る").json()["rows"] == []
    assert lookup(env, "reports_against", "sample_player_03", title="cheating").json()["rows"] == []      # reason には当たらない
    # trophies: タイトル名(トロフィー名には当たらない)
    assert len(lookup(env, "trophies", "sample_player_01", title="星降る王国").json()["rows"]) == 1
    assert lookup(env, "trophies", "sample_player_01", title="最初の一歩").json()["rows"] == []
    assert lookup(env, "trophies", "sample_player_01", title="ネオン").json()["rows"] == []


def test_rule_89(env):
    """定型照会の username のプレイヤーが登録されていないとき、照会の SQL は実行されず found = false・rows は空で返る"""
    for n in NAMES:
        for title in (None, "星降る"):
            r = lookup(env, n, "nobody_here", title=title)
            assert r.status_code == 200
            assert r.json() == {"found": False, "columns": list(lookups.CATALOG[n].columns), "rows": [], "truncated": False}


def _many_reports(env, n, reported=3, start=1000, status="open", reporter=1):
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at)"
                 " SELECT %s + g, %s, %s, 2, 'spam', 'bulk', %s, now() - make_interval(days => (g * 7) %% 11, mins => g %% 3)"
                 " FROM generate_series(1, %s) g", start, reporter, reported, status, n)


def test_rule_90(env):
    """定型照会の結果が 50 行を超えるとき、先頭 50 行だけが返り truncated = true になる"""
    _many_reports(env, 48)          # sample の 2 件と合わせて 50 件
    r = lookup(env, "reports_against", "sample_player_03").json()
    assert len(r["rows"]) == 50 and r["truncated"] is False
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at) VALUES (2000, 1, 3, 'spam', 'open', '2020-01-01')")
    r = lookup(env, "reports_against", "sample_player_03").json()
    assert len(r["rows"]) == 50 and r["truncated"] is True
    expected = [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE reported_id = 3 ORDER BY created_at DESC, id DESC LIMIT 50")]
    assert [x[0] for x in r["rows"]] == expected and 2000 not in expected       # 先頭 50 行
    _many_reports(env, 100, start=3000)
    r = lookup(env, "reports_against", "sample_player_03").json()
    assert len(r["rows"]) == 50 and r["truncated"] is True


def test_rule_91(env):
    """定型照会の結果は新しい順(取得日時・決済日時・開始日・通報日時・獲得日時の降順)に並ぶ"""
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES"
                 " (1, 4, 'giveaway', '2025-01-01'), (1, 5, 'giveaway', '2026-09-01'), (1, 3, 'giveaway', '2026-04-01')")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at) VALUES"
                 " (1, 4, 1, 'JPY', 'wallet', 'failed', '2025-02-01'), (1, 5, 1, 'JPY', 'wallet', 'failed', '2026-10-01'), (1, 3, 1, 'JPY', 'wallet', 'failed', '2026-05-05')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES"
                 " (1, 8, '2024-01-01', false, 'expired'), (1, 7, '2026-08-01', true, 'active'), (1, 8, '2025-06-01', false, 'cancelled')")
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at) VALUES"
                 " (2, 1, 'spam', 'open', '2024-03-03'), (2, 1, 'spam', 'open', '2026-11-11'), (2, 1, 'spam', 'open', '2026-01-01')")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 1, '2026-12-01'), (1, 3, '2026-01-15'), (1, 4, '2026-07-07')")
    for n, col in (("entitlements", "取得日時"), ("transactions", "日時"), ("subscriptions", "開始日"), ("reports_against", "通報日時"), ("trophies", "獲得日時")):
        r = lookup(env, n, "sample_player_01").json()
        vals = [x[r["columns"].index(col)] for x in r["rows"]]
        assert len(vals) >= 4 and len(set(vals)) == len(vals), (n, vals)
        assert vals == sorted(vals, reverse=True), (n, vals)


def test_rule_92(env, caplog):
    """定型照会を実行したとき、照会名・対象 username・実行者の User-Id(無ければ -、改行は空白、先頭 64 文字)・行数が監査ログに記録される"""
    with audit(caplog) as msgs:
        lookup(env, "entitlements", "sample_player_01")
        lookup(env, "trophies", "nobody_here", headers={"User-Role": "CS"})
        lookup(env, "reports_against", "sample_player_03", headers={"User-Role": "ADMIN", "User-Id": "90\n03"})
        lookup(env, "subscriptions", "sample_player_04", headers={"User-Role": "CS", "User-Id": "u" * 100})
        lookup(env, "transactions", "sample_player_01", headers=PLAYER4)       # 403 — 実行されていない
        m = [x for x in msgs() if x.startswith("lookup=")]
    assert m == ["lookup=entitlements target=sample_player_01 by=9003 rows=2",
                 "lookup=trophies target=nobody_here by=- rows=0",
                 "lookup=reports_against target=sample_player_03 by=90 03 rows=2",
                 "lookup=subscriptions target=sample_player_04 by=" + "u" * 64 + " rows=0"]


def test_rule_93(env):
    """reports_against の照会は通報者(reporter)・通報の detail・resolution_note を返さない"""
    r = lookup(env, "reports_against", "sample_player_03").json()
    assert r["columns"] == ["通報番号", "理由の分類", "状態", "措置", "対象タイトル", "通報日時", "審査日時"]
    assert len(r["rows"]) == 2 and all(len(x) == 7 for x in r["rows"])
    text = json.dumps(r, ensure_ascii=False)
    src = rows(env, "SELECT p.username, r.detail, r.resolution_note, r.reporter_id FROM player.reports r JOIN player.players p ON p.id = r.reporter_id WHERE r.reported_id = 3")
    assert len(src) == 2
    for username, detail, note, _ in src:
        assert username not in text and detail not in text and note not in text
    assert "壁をすり抜け" not in text and "走行ログ" not in text and "sample_player_01" not in text and "sample_player_02" not in text


def test_rule_94(env):
    """transactions と entitlements の照会は取引 id・プレイヤー id・idempotency_key を返さない"""
    key = "secret-idem-key-7777"
    tx_id = buy(env, item=5, key=key).json()["transactionId"]
    t = lookup(env, "transactions", "sample_player_04").json()
    e = lookup(env, "entitlements", "sample_player_04").json()
    assert t["columns"] == ["商品", "対象タイトル", "金額", "通貨", "支払い方法", "状態", "日時"]
    assert e["columns"] == ["商品", "対象タイトル", "取得方法", "取得日時", "取消日時", "決済の状態"]
    assert len(t["rows"]) == 2 and len(e["rows"]) == 1
    for res in (t, e):
        text = json.dumps(res, ensure_ascii=False)
        assert key not in text
        for row in res["rows"]:
            assert len(row) == len(res["columns"])
            assert tx_id not in row and str(tx_id) not in row and 4 not in row and "4" not in row


def test_rule_95(env):
    """定型照会と通報の応答で、日時は分単位までの ISO 形式、整数値の金額は小数部なしで返る"""
    buy(env, item=5)
    t = lookup(env, "transactions", "sample_player_01").json()["rows"][0]
    assert t[2] == "8980" and re.match(TS, t[6]), t
    for row in lookup(env, "transactions", "sample_player_04").json()["rows"]:
        assert row[2] in ("2480", "1200") and re.match(TS, row[6]), row       # 今作った取引(秒・マイクロ秒を持つ)も分まで
    e = lookup(env, "entitlements", "sample_player_02").json()["rows"][0]
    assert re.match(TS, e[3]) and re.match(TS, e[4])
    assert all(re.match(TS, x[3]) for x in lookup(env, "entitlements", "sample_player_04").json()["rows"])
    r = lookup(env, "reports_against", "sample_player_03").json()["rows"][0]
    assert re.match(TS, r[5]) and re.match(TS, r[6])
    assert re.match(TS, lookup(env, "trophies", "sample_player_01").json()["rows"][0][3])
    # 通報の応答
    assert decide(env, 4).status_code == 200
    for st in ("actioned", "dismissed"):
        for rep in env.player.get("/api/player/reports", params={"status": st}, headers=STAFF).json()["reports"]:
            assert re.match(TS, rep["createdAt"]) and re.match(TS, rep["reviewedAt"]), rep
    d = env.player.get("/api/player/reports/1", headers=STAFF).json()
    assert re.match(TS, d["createdAt"]) and re.match(TS, d["reviewedAt"]) and all(re.match(TS, p["createdAt"]) for p in d["prior"])


def _render(env, name, username, title=None):
    res = lookup(env, name, username, title=title).json()
    return res, lookups.render(lookups.CATALOG[name], username, title, res)


def test_rule_96(env):
    """定型照会の表示文は、プレイヤーが登録されていないとき「プレイヤー「…」は登録されていません。」になる"""
    for n in NAMES:
        res, text = _render(env, n, "nobody_here")
        assert res["found"] is False
        assert text.endswith("プレイヤー「nobody_here」は登録されていません。")
        assert "件数" not in text and "該当するデータはありません" not in text


def test_rule_97(env):
    """定型照会の表示文は、プレイヤーはいるが該当行が無いとき、件数 0 と「該当するデータはありません。」になる"""
    for n, u in (("subscriptions", "sample_player_04"), ("trophies", "sample_player_04"), ("entitlements", "sample_player_04"),
                 ("reports_against", "sample_player_02"), ("transactions", "sample_player_03")):
        res, text = _render(env, n, u)
        assert res["found"] is True and res["rows"] == []
        assert "- 件数: 0" in text and text.endswith("該当するデータはありません。") and "登録されていません" not in text


def test_rule_98(env):
    """定型照会の表示文では、値が NULL の項目は「なし」と表示される"""
    res, text = _render(env, "subscriptions", "sample_player_01")
    assert res["rows"][0][3] is None and "終了日: なし" in text
    res, text = _render(env, "entitlements", "sample_player_01")
    assert "取消日時: なし" in text and "決済の状態: なし" in text         # 無料配布の所有権は取引を持たない
    res, text = _render(env, "reports_against", "sample_player_04")
    assert "措置: なし" in text and "審査日時: なし" in text
    assert "None" not in text and "null" not in text


def test_rule_99(env):
    """定型照会の表示文は、結果が切り詰められた(truncated)とき、新しい順に一部だけを表示している旨の注記が付く"""
    res, text = _render(env, "reports_against", "sample_player_03")
    assert res["truncated"] is False and "一部だけ" not in text
    _many_reports(env, 60)
    res, text = _render(env, "reports_against", "sample_player_03")
    assert res["truncated"] is True
    assert "新しい順に一部だけを表示しています" in text and "- 件数: 50" in text


def test_rule_100(env):
    """User-Role に CS も ADMIN も含まれないとき、通報の一覧・詳細・判定(/api/player/reports…)は 403 で拒否される"""
    for h in NOROLE + (P1,):
        assert env.player.get("/api/player/reports", headers=h).status_code == 403, h
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 403, h
        assert env.player.get("/api/player/reports/999", headers=h).status_code == 403, h
        assert decide(env, 4, headers=h).status_code == 403, h
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for h in (STAFF, ADMIN):
        assert env.player.get("/api/player/reports", headers=h).status_code == 200
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 200
    assert decide(env, 4, headers=ADMIN).status_code == 200


def test_rule_101(env):
    """通報一覧の status が open・reviewing・actioned・dismissed 以外のとき 422 になり、省略時は open になる"""
    add_report(env, 200, status="reviewing")
    for st in ("closed", "OPEN", "", "all", "pending"):
        assert env.player.get("/api/player/reports", params={"status": st}, headers=STAFF).status_code == 422, st
    for st, ids in (("open", [4]), ("reviewing", [200]), ("actioned", [1, 2]), ("dismissed", [3])):
        r = env.player.get("/api/player/reports", params={"status": st}, headers=STAFF)
        assert r.status_code == 200 and [x["id"] for x in r.json()["reports"]] == ids
        assert all(x["status"] == st for x in r.json()["reports"])
    r = env.player.get("/api/player/reports", headers=STAFF).json()["reports"]
    assert [x["id"] for x in r] == [4] and r[0]["status"] == "open"


def test_rule_102(env):
    """通報一覧は created_at の古い順(同時刻は id 順)に並び、件数は limit を 1〜200 に丸めた数(既定 50)までである"""
    _many_reports(env, 230, reported=2)
    execute(env, "UPDATE player.reports SET created_at = '2026-01-01 00:00+00' WHERE id IN (1230, 1007, 1100, 1003)")   # 同時刻
    expected = [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE status = 'open' ORDER BY created_at, id")]
    assert len(expected) == 231 and expected[:4] == [1003, 1007, 1100, 1230]

    def ids(**params):
        r = env.player.get("/api/player/reports", params=params, headers=STAFF)
        assert r.status_code == 200
        return [x["id"] for x in r.json()["reports"]]
    assert ids() == expected[:50]
    assert ids(limit=200) == expected[:200]
    assert ids(limit=201) == expected[:200] and ids(limit=100000) == expected[:200]
    assert ids(limit=1) == expected[:1] and ids(limit=0) == expected[:1] and ids(limit=-10) == expected[:1]
    assert ids(limit=7) == expected[:7] and ids(limit=199) == expected[:199]


def test_rule_103(env):
    """通報詳細で report_id の通報が存在しないとき、404 になる"""
    assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
    assert env.player.get("/api/player/reports/999999", headers=ADMIN).status_code == 404
    assert env.player.get("/api/player/reports/0", headers=STAFF).status_code == 404
    assert env.player.get("/api/player/reports/4", headers=STAFF).status_code == 200


def test_rule_104(env):
    """通報詳細には、同じ被通報者に対する他の通報(その通報自身を除く)が新しい順に最大 50 件、prior として付く"""
    d = env.player.get("/api/player/reports/1", headers=STAFF).json()
    assert [p["id"] for p in d["prior"]] == [2]
    assert [p["id"] for p in env.player.get("/api/player/reports/2", headers=STAFF).json()["prior"]] == [1]
    assert env.player.get("/api/player/reports/4", headers=STAFF).json()["prior"] == []
    assert env.player.get("/api/player/reports/3", headers=STAFF).json()["prior"] == []
    _many_reports(env, 20, reported=3, start=1000, status="open")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at, reviewed_at)"
                 " SELECT 2000 + g, 2, 3, 'spam', 'dismissed', now() + make_interval(days => g %% 5), now() FROM generate_series(1, 40) g")
    _many_reports(env, 10, reported=1, start=5000, reporter=2)         # 別の被通報者 — 含まれない
    for rid in (1, 1010, 2040):
        expected = [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE reported_id = 3 AND id <> %s ORDER BY created_at DESC, id DESC", rid)]
        assert len(expected) == 61
        got = [p["id"] for p in env.player.get(f"/api/player/reports/{rid}", headers=STAFF).json()["prior"]]
        assert rid not in got and len(got) == 50 and got == expected[:50]


def test_rule_105(env):
    """通報詳細の prior には id・reason・status・resolution・createdAt だけが含まれ、通報者・detail・resolution_note は含まれない"""
    for rid in (1, 2):
        d = env.player.get(f"/api/player/reports/{rid}", headers=STAFF).json()
        assert len(d["prior"]) == 1
        for p in d["prior"]:
            assert set(p) == {"id", "reason", "status", "resolution", "createdAt"}
            src = rows(env, "SELECT u.username, r.detail, r.resolution_note FROM player.reports r JOIN player.players u ON u.id = r.reporter_id WHERE r.id = %s", p["id"])[0]
            text = json.dumps(p, ensure_ascii=False)
            assert all(s not in text for s in src)


def test_rule_106(env):
    """通報の応答では通報者と被通報者は username で示され、プレイヤーの内部 id(reporter_id・reported_id)は含まれない"""
    execute(env, "UPDATE player.reports SET reporter_id = 2 WHERE id = 4")
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (777001, 'inner_id_reporter', 'JP', 'active'), (777002, 'inner_id_reported', 'JP', 'active')")
    add_report(env, 300, reporter=777001, reported=777002)
    keys = {"id", "reason", "detail", "status", "createdAt", "title", "resolution", "resolutionNote", "reviewedAt", "reviewedBy", "reporter", "reported"}
    lst = env.player.get("/api/player/reports", headers=STAFF).json()["reports"]
    det = env.player.get("/api/player/reports/300", headers=STAFF).json()
    one = [x for x in lst if x["id"] == 300][0]
    assert set(one) == keys and set(det) == keys | {"prior"}
    for body in (one, det):
        assert (body["reporter"], body["reported"]) == ("inner_id_reporter", "inner_id_reported")
        text = json.dumps(body)
        assert "777001" not in text and "777002" not in text and "reporter_id" not in text and "reported_id" not in text
    for st in ("actioned", "dismissed"):
        for x in env.player.get("/api/player/reports", params={"status": st}, headers=STAFF).json()["reports"]:
            assert set(x) == keys and x["reporter"].startswith("sample_player_") and x["reported"].startswith("sample_player_")
    d = decide(env, 300).json()
    assert "777001" not in json.dumps(d) and "777002" not in json.dumps(d)


def test_rule_107(env, caplog):
    """通報詳細を参照したとき、通報 id と参照者の User-Id(無ければ -、改行は空白、先頭 64 文字)が監査ログに記録される(存在しない通報では記録されない)"""
    with audit(caplog) as msgs:
        env.player.get("/api/player/reports/4", headers=STAFF)
        env.player.get("/api/player/reports/1", headers={"User-Role": "CS"})
        env.player.get("/api/player/reports/2", headers={"User-Role": "ADMIN", "User-Id": "ta\nna\nka"})
        env.player.get("/api/player/reports/3", headers={"User-Role": "CS", "User-Id": "z" * 100})
        assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
        assert env.player.get("/api/player/reports/4", headers=PLAYER4).status_code == 403
        m = [x for x in msgs() if x.startswith("report=")]
    assert m == ["report=4 by=9003", "report=1 by=-", "report=2 by=ta na ka", "report=3 by=" + "z" * 64]


def _report_row(env, rid):
    return rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at FROM player.reports WHERE id = %s", rid)[0]


def test_rule_108(env):
    """通報の判定で User-Id が数字(社員番号)でないとき、400 で拒否される"""
    for h in ({"User-Role": "CS", "User-Id": "tanaka"}, {"User-Role": "CS"}, {"User-Role": "ADMIN", "User-Id": "90x3"},
              {"User-Role": "CS", "User-Id": "9003-1"}):
        assert decide(env, 4, headers=h).status_code == 400, h
    assert _report_row(env, 4) == ("open", None, None, None, None)
    assert decide(env, 4, headers={"User-Role": "CS", "User-Id": "9003"}).status_code == 200


def test_rule_109(review):
    """通報の判定の decision は actioned か dismissed のどちらかでなければ検証エラーで拒否される"""
    env = review
    for d in ("open", "reviewing", "insufficient", "ACTIONED", "", "actioned ", "banned"):
        assert decide(env, 4, decision=d).status_code == 422, d
        assert rdecide(env, 4, decision=d).status_code == 422, d
    assert env.player.post("/api/player/reports/4/decision", json={"note": NOTE}, headers=STAFF).status_code == 422
    assert env.review.post("/api/review/reports/4/decision", json={"note": NOTE}, headers=STAFF).status_code == 422
    assert _report_row(env, 4)[0] == "open"
    add_report(env, 200)
    assert decide(env, 4, decision="actioned").status_code == 200
    assert rdecide(env, 200, decision="dismissed", resolution=None).status_code == 200


def test_rule_110(review):
    """通報の判定の note は 10〜2000 文字でなければ検証エラーで拒否される"""
    env = review
    for note in ("", "短い", "x" * 9, "y" * 2001):
        assert decide(env, 4, note=note).status_code == 422
        assert rdecide(env, 4, note=note).status_code == 422
    assert _report_row(env, 4)[0] == "open"
    for i, (fn, note) in enumerate(((decide, "x" * 10), (decide, "y" * 2000), (rdecide, "x" * 10), (rdecide, "y" * 2000))):
        add_report(env, 200 + i)
        assert fn(env, 200 + i, note=note).status_code == 200
        assert rows(env, "SELECT length(resolution_note) FROM player.reports WHERE id = %s", 200 + i) == [(len(note),)]


def test_rule_111(review):
    """decision が actioned なのに resolution が無いとき、判定は 422 で拒否される"""
    env = review
    assert decide(env, 4, decision="actioned", resolution=None).status_code == 422
    assert rdecide(env, 4, decision="actioned", resolution=None).status_code == 422
    body = {"decision": "actioned", "resolution": None, "note": NOTE}
    assert env.player.post("/api/player/reports/4/decision", json=body, headers=STAFF).status_code == 422
    assert env.review.post("/api/review/reports/4/decision", json=body, headers=STAFF).status_code == 422
    assert _report_row(env, 4) == ("open", None, None, None, None)


def test_rule_112(review):
    """decision が dismissed なのに resolution が指定されているとき、判定は 422 で拒否される"""
    env = review
    for res in ("warning", "7day_suspension", "30day_suspension", "permanent_ban", "none", ""):
        assert decide(env, 4, decision="dismissed", resolution=res).status_code == 422, res
        assert rdecide(env, 4, decision="dismissed", resolution=res).status_code == 422, res
    assert _report_row(env, 4) == ("open", None, None, None, None)
    assert decide(env, 4, decision="dismissed", resolution=None).status_code == 200


def test_rule_113(review):
    """resolution が warning・7day_suspension・30day_suspension・permanent_ban 以外のとき、判定は 422 で拒否される"""
    env = review
    for res in ("ban", "none", "WARNING", "14day_suspension", "warning "):
        assert decide(env, 4, decision="actioned", resolution=res).status_code == 422, res
        assert rdecide(env, 4, decision="actioned", resolution=res).status_code == 422, res
    assert _report_row(env, 4) == ("open", None, None, None, None)
    for i, res in enumerate(("warning", "7day_suspension", "30day_suspension", "permanent_ban")):
        add_report(env, 200 + i)
        add_report(env, 300 + i)
        assert decide(env, 200 + i, resolution=res).status_code == 200
        assert rdecide(env, 300 + i, resolution=res).status_code == 200
    # 空文字列も 4 つの措置のどれでもない
    add_report(env, 400)
    got = (decide(env, 4, decision="actioned", resolution="").status_code, rdecide(env, 400, decision="actioned", resolution="").status_code)
    assert got == (422, 422), f"resolution='' が受け付けられた: {got} / {_report_row(env, 4)[:2]}"


def test_rule_114(env):
    """通報の status が open か reviewing のとき、判定によって status は actioned か dismissed になり、resolution・resolution_note(前後の空白を除く)・reviewed_by(User-Id)・reviewed_at(現在時刻)が記録される"""
    add_report(env, 200, status="reviewing")
    add_report(env, 201, status="reviewing")
    add_report(env, 202, status="open")
    note = "  \n 履歴を確認し、同種の事例に合わせて判定した。 \n "
    cases = ((4, "actioned", "7day_suspension", STAFF, 9003), (200, "dismissed", None, ADMIN, 9001),
             (201, "actioned", "permanent_ban", {"User-Role": "CS", "User-Id": " 9010 "}, 9010), (202, "dismissed", None, STAFF, 9003))
    for rid, dec, res, h, emp in cases:
        r = decide(env, rid, decision=dec, resolution=res, note=note, headers=h)
        assert r.status_code == 200 and r.json() == {"id": rid, "status": dec, "resolution": res}
        row = rows(env, "SELECT status, resolution, resolution_note, reviewed_by, abs(extract(epoch FROM now() - reviewed_at)) < 30"
                        " FROM player.reports WHERE id = %s", rid)[0]
        assert row == (dec, res, note.strip(), emp, True)


def test_rule_115(env):
    """通報がすでに actioned か dismissed のとき、判定は 409 で拒否され、通報は変更されない"""
    for rid in (1, 2, 3):
        before = _report_row(env, rid)
        assert decide(env, rid, decision="dismissed", resolution=None).status_code == 409
        assert decide(env, rid, decision="actioned", resolution="permanent_ban", headers=ADMIN).status_code == 409
        assert _report_row(env, rid) == before
    assert decide(env, 4).status_code == 200
    before = _report_row(env, 4)
    assert decide(env, 4, decision="dismissed", resolution=None, headers=ADMIN).status_code == 409
    assert _report_row(env, 4) == before


def test_rule_116(env):
    """判定の対象の通報が存在しないとき、404 になる"""
    assert decide(env, 999999).status_code == 404
    assert decide(env, 999999, decision="dismissed", resolution=None, headers=ADMIN).status_code == 404


def test_rule_117(env):
    """同じ通報に判定が同時に 2 つ届いたとき、1 つだけが反映され、もう 1 つは 409 になる"""
    out, alive = blocked("SELECT 1 FROM player.reports WHERE id = 4 FOR UPDATE",
                         [lambda: decide(env, 4, decision="actioned", resolution="warning", headers=STAFF, note="担当者 A の判定メモです。"),
                          lambda: decide(env, 4, decision="dismissed", resolution=None, headers=ADMIN, note="担当者 B の判定メモです。")])
    assert alive == [True, True]
    assert sorted(r.status_code for r in out) == [200, 409]
    row = _report_row(env, 4)
    if out[0].status_code == 200:
        assert row[:4] == ("actioned", "warning", "担当者 A の判定メモです。", 9003)
    else:
        assert row[:4] == ("dismissed", None, "担当者 B の判定メモです。", 9001)


def test_rule_118(env, caplog):
    """判定が反映されたとき、通報 id・status・resolution・判定者の User-Id が監査ログに記録される(拒否された判定は記録されない)"""
    add_report(env, 200)
    with audit(caplog) as msgs:
        assert decide(env, 1).status_code == 409
        assert decide(env, 999999).status_code == 404
        assert decide(env, 4, decision="dismissed", resolution="warning").status_code == 422
        assert decide(env, 4, headers={"User-Role": "CS", "User-Id": "tanaka"}).status_code == 400
        assert decide(env, 4, headers=PLAYER4).status_code == 403
        assert [x for x in msgs() if x.startswith("decision")] == []
        assert decide(env, 4, decision="actioned", resolution="30day_suspension").status_code == 200
        assert decide(env, 200, decision="dismissed", resolution=None, headers=ADMIN).status_code == 200
        assert decide(env, 4).status_code == 409
        m = [x for x in msgs() if x.startswith("decision")]
    assert m == ["decision report=4 status=actioned resolution=30day_suspension by=9003",
                 "decision report=200 status=dismissed resolution=None by=9001"]


def test_rule_119(review):
    """通報が actioned と判定されても、このシステムは被通報者の players.status を変更しない(停止や BAN は自動では適用されない)"""
    env = review
    before = rows(env, "SELECT id, status FROM player.players ORDER BY id")
    add_report(env, 200, reported=2)
    add_report(env, 201, reported=1, reporter=2)
    add_report(env, 202, reported=4, reporter=2)
    assert decide(env, 4, resolution="permanent_ban").status_code == 200                # reported = 4
    assert decide(env, 200, resolution="7day_suspension").status_code == 200
    assert rdecide(env, 201, resolution="30day_suspension").status_code == 200          # 審査アシスト経由
    assert rdecide(env, 202, resolution="permanent_ban").status_code == 200
    assert rows(env, "SELECT id, status FROM player.players ORDER BY id") == before
    assert dict(before)[4] == "active"


# ---- RAG に公開するビュー

def docs(env, view):
    return {r[0]: (r[1], r[2]) for r in rows(env, f"SELECT doc_key, title, body FROM player.{view}")}


def columns(env, view):
    return [r[0] for r in rows(env, "SELECT column_name FROM information_schema.columns WHERE table_schema = 'player' AND table_name = %s"
                                    " ORDER BY ordinal_position", view)]


def test_rule_120(env):
    """rag_report_docs(RAG に公開する通報事例)には、status が actioned か dismissed の判定済みの通報だけが現れる"""
    add_report(env, 200, status="reviewing")
    add_report(env, 201, status="open")
    assert set(docs(env, "rag_report_docs")) == {"report/1", "report/2", "report/3"}
    assert decide(env, 4).status_code == 200
    assert decide(env, 200, decision="dismissed", resolution=None).status_code == 200
    assert set(docs(env, "rag_report_docs")) == {"report/1", "report/2", "report/3", "report/4", "report/200"}
    decided = {f"report/{r[0]}" for r in rows(env, "SELECT id FROM player.reports WHERE status IN ('actioned', 'dismissed')")}
    assert set(docs(env, "rag_report_docs")) == decided


def test_rule_121(env):
    """rag_report_docs の文書には通報者・被通報者・審査担当者を示す列(reporter_id・reported_id・reviewed_by)が含まれない"""
    assert columns(env, "rag_report_docs") == ["doc_key", "title", "body"]
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (777001, 'inner_id_reporter', 'JP', 'active'), (777002, 'inner_id_reported', 'JP', 'active')")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, reviewed_by, reviewed_at, resolution, resolution_note)"
                 " VALUES (300, 777001, 777002, 1, 'spam', '同じ文を何度も送られた。', 'actioned', 888003, now(), 'warning', '履歴を確認した。')")
    title, body = docs(env, "rag_report_docs")["report/300"]
    for s in ("777001", "777002", "888003", "inner_id_reporter", "inner_id_reported"):
        assert s not in title and s not in body


def test_rule_122(env):
    """通報事例のソース gns-reports は、利用できるロールが CS だけに設定されている"""
    src = {s.name: s for s in load_sources(Settings().sources_file)}
    assert src["gns-reports"].allowed_roles == ("CS",)
    assert src["gns-reports"].query == "SELECT doc_key, title, body FROM player.rag_report_docs"


def test_rule_123(env):
    """タイトルのソース gns-titles とストア商品のソース gns-store にはロールの制限が設定されていない"""
    src = {s.name: s for s in load_sources(Settings().sources_file)}
    assert src["gns-titles"].allowed_roles == () and src["gns-store"].allowed_roles == ()
    assert "rag_title_docs" in src["gns-titles"].query and "rag_store_docs" in src["gns-store"].query


def test_rule_124(env):
    """rag_report_docs の文書は doc_key が report/<id>、タイトルが「通報事例 #<id> — <reason>」になる"""
    assert decide(env, 4, decision="dismissed", resolution=None).status_code == 200
    d = docs(env, "rag_report_docs")
    src = rows(env, "SELECT id, reason FROM player.reports WHERE status IN ('actioned', 'dismissed')")
    assert len(src) == 4 and len(d) == 4
    for rid, reason in src:
        assert d[f"report/{rid}"][0] == f"通報事例 #{rid} — {reason}"
    assert d["report/1"][0] == "通報事例 #1 — cheating" and d["report/2"][0] == "通報事例 #2 — harassment"


def test_rule_125(env):
    """rag_report_docs の判定の表示は、status が actioned なら「措置あり」、それ以外は「措置なし(却下)」になる"""
    d = docs(env, "rag_report_docs")
    for rid, st in rows(env, "SELECT id, status FROM player.reports WHERE status IN ('actioned', 'dismissed')"):
        lines = d[f"report/{rid}"][1].splitlines()
        assert ("- 判定: 措置あり" in lines) == (st == "actioned")
        assert ("- 判定: 措置なし(却下)" in lines) == (st == "dismissed")
    assert "- 判定: 措置あり" in d["report/1"][1] and "- 判定: 措置なし(却下)" in d["report/3"][1]


def test_rule_126(env):
    """rag_report_docs では、値が NULL の項目(措置・対象タイトル・通報内容・判定の根拠など)の行は本文から省かれる"""
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, reviewed_at, resolution, resolution_note)"
                 " VALUES (300, 1, 2, NULL, 'spam', NULL, 'dismissed', '2026-06-20 12:00+00', NULL, NULL)")
    d = docs(env, "rag_report_docs")
    assert d["report/300"][1] == "- 理由の分類: spam\n- 判定: 措置なし(却下)\n- 審査日: 2026-06-20"
    full = d["report/1"][1]
    for part in ("- 措置: 7day_suspension", "- 対象タイトル: ネオン・ドリフト", "## 通報内容", "## 判定の根拠", "- 審査日: 2026-05-03"):
        assert part in full
    b3 = d["report/3"][1]                     # 却下: 措置は NULL
    assert "- 措置:" not in b3 and "## 通報内容" in b3 and "## 判定の根拠" in b3 and "- 対象タイトル: 星降る王国" in b3
    for _, body in d.values():
        assert "None" not in body and "NULL" not in body


def test_rule_127(env):
    """rag_title_docs はすべてのタイトルを 1 件ずつ doc_key = title/<id> の文書にし、プラットフォーム・発売日・ジャンル・概要・トロフィー・ストア商品を本文に載せる(NULL の項目や該当の無い節は省かれる)"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, '無名のタイトル', 'PS5')")
    execute(env, "INSERT INTO player.titles (id, title_name, platform, genre) VALUES (51, '商品だけのタイトル', 'PS4', 'パズル')")
    execute(env, "INSERT INTO player.store_items (title_id, item_type, price, currency, item_name) VALUES (51, 'game', 500, 'JPY', 'パズル本編')")
    d = docs(env, "rag_title_docs")
    assert sorted(d) == sorted(f"title/{r[0]}" for r in rows(env, "SELECT id FROM player.titles")) and len(d) == 5
    assert rows(env, "SELECT count(*), count(DISTINCT doc_key) FROM player.rag_title_docs") == [(5, 5)]
    title, body = d["title/1"]
    assert title == "星降る王国"
    for part in ("- プラットフォーム: PS5", "- 発売日: 2026年3月12日", "- ジャンル: アクションRPG", "## 概要", "星の力を失った王国を旅するアクションRPG",
                 "## トロフィー", "- 星を継ぐ者(プラチナ): すべてのトロフィーを獲得する。", "- 最初の一歩(", "- 灯台守(",
                 "## ストア商品", "- 星降る王国 通常版(game) 8,980 JPY", "- 追加シナリオ「北の灯台」(dlc) 2,480 JPY"):
        assert part in body, part
    assert "ネオン・ドリフト" not in body and "無敗の夜" not in body
    assert d["title/50"] == ("無名のタイトル", "- プラットフォーム: PS5")
    b51 = d["title/51"][1]
    assert b51 == "- プラットフォーム: PS4\n- ジャンル: パズル\n\n## ストア商品\n\n- パズル本編(game) 500 JPY"


def test_rule_128(env):
    """rag_title_docs のトロフィーのレア度は、platinum をプラチナ、gold をゴールド、silver をシルバー、それ以外をブロンズと表示する"""
    execute(env, "INSERT INTO player.trophies (title_id, trophy_name, rarity) VALUES (1, '銀の剣', 'silver')")
    body = docs(env, "rag_title_docs")["title/1"][1]
    for part in ("- 星を継ぐ者(プラチナ)", "- 灯台守(ゴールド)", "- 銀の剣(シルバー)", "- 最初の一歩(ブロンズ)"):
        assert part in body, part
    b2 = docs(env, "rag_title_docs")["title/2"][1]
    assert "- 無敗の夜(ゴールド)" in b2 and "- 初完走(ブロンズ)" in b2
    for w in ("platinum", "gold", "silver", "bronze"):
        assert w not in body


def test_rule_129(env):
    """RAG 文書の価格は 3 桁区切り・小数部なしの数値と通貨コードで表示される"""
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES"
                 " (50, 1, 'dlc', 1234567.25, 'USD', '高額な商品'), (51, 1, 'dlc', 0, 'JPY', '無料の商品'), (52, 1, 'dlc', 999, 'EUR', '三桁の商品')")
    store, titles = docs(env, "rag_store_docs"), docs(env, "rag_title_docs")
    expect = {1: "8,980 JPY", 2: "10,980 JPY", 3: "2,480 JPY", 7: "850 JPY", 9: "3,000 JPY", 50: "1,234,567 USD", 51: "0 JPY", 52: "999 EUR"}
    for i, text in expect.items():
        assert f"- 価格: {text}" in store[f"store-item/{i}"][1].splitlines(), i
    t1 = titles["title/1"][1].splitlines()
    for line in ("- 星降る王国 通常版(game) 8,980 JPY", "- 星降る王国 デラックス版(game) 10,980 JPY", "- 高額な商品(dlc) 1,234,567 USD",
                 "- 無料の商品(dlc) 0 JPY", "- 三桁の商品(dlc) 999 EUR"):
        assert line in t1, line
    for _, body in store.values():
        price = [x for x in body.splitlines() if x.startswith("- 価格: ")]
        assert len(price) == 1 and re.fullmatch(r"- 価格: \d{1,3}(,\d{3})* [A-Z]{3}", price[0]), price


def test_rule_130(env):
    """rag_store_docs はタイトルに紐づかない商品も含むすべてのストア商品を doc_key = store-item/<id> の文書にし、その場合は対象タイトルの行が省かれる"""
    d = docs(env, "rag_store_docs")
    items = rows(env, "SELECT si.id, si.item_name, t.title_name FROM player.store_items si LEFT JOIN player.titles t ON t.id = si.title_id")
    assert len(items) == 9 and sorted(d) == sorted(f"store-item/{i[0]}" for i in items)
    assert rows(env, "SELECT count(*), count(DISTINCT doc_key) FROM player.rag_store_docs") == [(9, 9)]
    for i, name, title in items:
        t, body = d[f"store-item/{i}"]
        assert t == name
        if title is None:
            assert "対象タイトル" not in body
        else:
            assert f"- 対象タイトル: {title}" in body.splitlines()
    assert sum(1 for i in items if i[2] is None) == 3


def test_rule_131(env):
    """rag_store_docs の種別は、game をゲーム本編、dlc を追加コンテンツ(DLC)、subscription をサブスクリプション、それ以外をウォレットチャージと表示する"""
    d = docs(env, "rag_store_docs")
    label = {"game": "ゲーム本編", "dlc": "追加コンテンツ(DLC)", "subscription": "サブスクリプション", "currency": "ウォレットチャージ"}
    seen = set()
    for i, typ in rows(env, "SELECT id, item_type FROM player.store_items"):
        assert d[f"store-item/{i}"][1].splitlines()[0] == f"- 種別: {label[typ]}"
        seen.add(typ)
    assert seen == set(label)


def test_rule_132(env):
    """rag_title_docs と rag_store_docs にはプレイヤー個人のデータ(プレイヤー・取引・所有権)が含まれない"""
    assert columns(env, "rag_title_docs") == ["doc_key", "title", "body"] == columns(env, "rag_store_docs")
    before = (docs(env, "rag_title_docs"), docs(env, "rag_store_docs"))
    for d in before:
        for title, body in d.values():
            assert "sample_player" not in title + body and "credit_card" not in body
    # プレイヤー・取引・所有権・トロフィー獲得・通報を増やしても文書は変わらない
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (777001, 'very_private_name', 'JP', 'active')")
    assert buy(env, item=3, headers={"User-Role": "PLAYER", "User-Id": "777001"}, method="secret_method").status_code == 201
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (777001, 1, now())")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (777001, 7, '2026-01-01', true, 'active')")
    add_report(env, 300, reporter=777001, reported=1)
    after = (docs(env, "rag_title_docs"), docs(env, "rag_store_docs"))
    assert after == before
    for d in after:
        text = json.dumps(d, ensure_ascii=False)
        assert "very_private_name" not in text and "777001" not in text and "secret_method" not in text
