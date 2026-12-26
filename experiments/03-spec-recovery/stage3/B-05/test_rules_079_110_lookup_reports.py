import re
import threading
import time

from domain_rag.lookups import CATALOG, render
from h import (ADMIN, NOTE, PLAYER4, STAFF, add_report, audit_log, decide_player, decide_review, execute, lookup,  # noqa: F401
               new_client, owner_conn, rows)

P1, P3, P4 = "sample_player_01", "sample_player_03", "sample_player_04"
MINUTES = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d([+-]\d\d:\d\d|Z)?$")


def test_rule_79(env):
    """カタログにない照会名を指定したとき、404 になる"""
    for name in ("friends", "save_data", "players", "ENTITLEMENTS", "x"):
        for h in (STAFF, ADMIN):
            assert lookup(env, name, P1, headers=h).status_code == 404, name
    assert lookup(env, "entitlements", P1).status_code == 200


def test_rule_80(env):
    """定型照会は User-Role に CS または ADMIN を含むときだけ実行でき、そうでなければ 403 になる"""
    assert set(CATALOG) == {"entitlements", "transactions", "subscriptions", "reports_against", "trophies"}
    for name in CATALOG:
        for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "PLAYER,HR"}):
            assert lookup(env, name, P1, headers=h).status_code == 403, (name, h)
        for h in (STAFF, ADMIN, {"User-Role": "CS"}, {"User-Role": "PLAYER,ADMIN"}, {"User-Role": "role_cs"}):
            r = lookup(env, name, P1, headers=h)
            assert r.status_code == 200 and r.json()["found"] is True, (name, h)


def test_rule_81(env):
    """照会の username が [A-Za-z0-9_-]{3,32} のパターンに合わないとき、入力検証で拒否される"""
    for name in CATALOG:
        for bad in ("", "ab", "a!", "!!!!", "a b c", "あいうえお", "ab cd ef", "a.b.c"):
            assert lookup(env, name, bad).status_code == 422, (name, bad)
        assert env.player.post(f"/api/player/lookups/{name}", json={}, headers=STAFF).status_code == 422
        assert env.player.post(f"/api/player/lookups/{name}", json={"username": None}, headers=STAFF).status_code == 422
        for ok in ("abc", "A-b_9", "a" * 32, P1):
            assert lookup(env, name, ok).status_code == 200, (name, ok)


def test_rule_82(env):
    """照会の username のパターンには先頭・末尾の固定がないため、許可文字が 3 文字続く部分を含めば他の文字が混じっていても通る"""
    for name in CATALOG:
        for mixed in ("!!abc!!", "abc def", "あ" * 5 + "xyz", "x; DROP TABLE", "a" * 40, "sample_player_01' OR '1'='1"):
            r = lookup(env, name, mixed)
            assert r.status_code == 200, (name, mixed)
            assert r.json()["found"] is False and r.json()["rows"] == []
        for none in ("ab!cd!ef", "!!", "a b"):                       # 許可文字が 3 文字続く部分がない
            assert lookup(env, name, none).status_code == 422, (name, none)


def test_rule_83(env):
    """照会の title(絞り込み)は 1〜100 文字でなければならず、省略できる"""
    for name in CATALOG:
        assert lookup(env, name, P1).status_code == 200                       # 省略
        assert lookup(env, name, P1, title=None).status_code == 200
        assert lookup(env, name, P1, title="星").status_code == 200           # 1 文字
        assert lookup(env, name, P1, title="x" * 100).status_code == 200
        assert lookup(env, name, P1, title="").status_code == 422
        assert lookup(env, name, P1, title="x" * 101).status_code == 422


def test_rule_84(env):
    """照会対象の username が登録されていないとき、照会 SQL は実行されず found = false・行なしで返る(エラーにはならない)"""
    for name, spec in CATALOG.items():
        for title in ({}, {"title": "星降る"}):
            r = lookup(env, name, "no_such_player", **title)
            assert r.status_code == 200
            body = r.json()
            assert body["found"] is False and body["rows"] == [] and body["truncated"] is False
            assert body["columns"] == list(spec.columns)


def _trophies(env, n, start=1):
    execute(env, "INSERT INTO player.trophies (id, title_id, trophy_name, rarity) SELECT 1000 + g, 1, 'trophy ' || g, 'bronze'"
                 " FROM generate_series(%s::int, %s::int) g", start, n)
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) SELECT 1, 1000 + g,"
                 " '2026-01-01'::timestamptz + g * interval '1 hour' FROM generate_series(%s::int, %s::int) g", start, n)


def test_rule_85(env):
    """照会結果は最大 50 行までしか返さず、それより多いときは truncated = true になる"""
    _trophies(env, 49)                                            # サンプルの 1 件 + 49 = 50 件
    body = lookup(env, "trophies", P1).json()
    assert len(body["rows"]) == 50 and body["truncated"] is False
    _trophies(env, 50, start=50)                                  # 51 件
    body = lookup(env, "trophies", P1).json()
    assert len(body["rows"]) == 50 and body["truncated"] is True
    _trophies(env, 150, start=51)                                 # 151 件
    body = lookup(env, "trophies", P1).json()
    assert len(body["rows"]) == 50 and body["truncated"] is True
    # ほかの照会も同じ上限
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) SELECT 1, 4, 'spam', 'open' FROM generate_series(1, 60)")
    body = lookup(env, "reports_against", P4).json()
    assert len(body["rows"]) == 50 and body["truncated"] is True


def test_rule_86(env, audit_log):
    """定型照会を実行したとき、照会名・対象 username・実行者の User-Id(改行を除き 64 文字まで、なければ -)・行数が監査ログに残る"""
    assert lookup(env, "trophies", P1).status_code == 200
    m = [x for x in audit_log() if "lookup" in x][-1]
    assert "trophies" in m and P1 in m and "9003" in m and "rows=1" in m
    assert lookup(env, "reports_against", P3, headers={"User-Role": "ROLE_CS"}).status_code == 200
    m = [x for x in audit_log() if "lookup" in x][-1]
    assert "reports_against" in m and P3 in m and "by=-" in m and "rows=2" in m
    long_id = "u" * 64 + "TAIL"
    assert lookup(env, "entitlements", "no_such_player", headers={"User-Role": "ADMIN", "User-Id": long_id}).status_code == 200
    m = [x for x in audit_log() if "lookup" in x][-1]
    assert "entitlements" in m and "no_such_player" in m and "u" * 64 in m and "TAIL" not in m and "rows=0" in m
    assert len([x for x in audit_log() if "lookup" in x]) == 3
    # 拒否された照会は実行されていない
    assert lookup(env, "trophies", P1, headers=PLAYER4).status_code == 403
    assert len([x for x in audit_log() if "lookup" in x]) == 3


def test_rule_87(env):
    """照会は username の完全一致でプレイヤーを特定し、title の絞り込みは大文字小文字を区別しない ILIKE で行う"""
    execute(env, "UPDATE player.titles SET title_name = 'Neon Drift' WHERE id = 2")
    execute(env, "INSERT INTO player.players (id, username, region, status) VALUES (60, 'sample_player_033', 'JP', 'active')")
    add_report(env, reported=60, title_id=2)
    for name in CATALOG:
        for near in ("SAMPLE_PLAYER_03", "sample_player_0", "ample_player_03", "Sample_Player_03", "sample_player_0_", "sample_player_%"):
            assert lookup(env, name, near).json()["found"] is False, (name, near)
    assert len(lookup(env, "reports_against", P3).json()["rows"]) == 2            # 033 の通報は混ざらない
    assert len(lookup(env, "reports_against", "sample_player_033").json()["rows"]) == 1
    for title in ("Neon Drift", "neon drift", "NEON", "dRiFt"):
        assert len(lookup(env, "reports_against", P3, title=title).json()["rows"]) == 2, title
    assert lookup(env, "reports_against", P3, title="neon-drift").json()["rows"] == []
    # 所有権 · 決済履歴(タイトル名 / 商品名)、サブスクリプション(商品名)、トロフィー(タイトル名)でも大文字小文字を区別しない
    execute(env, "UPDATE player.store_items SET item_name = 'Neon Drift Standard' WHERE id = 4")
    execute(env, "UPDATE player.store_items SET item_name = 'Network Plan Monthly' WHERE id = 7")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 4, now())")
    assert len(lookup(env, "entitlements", "sample_player_02", title="neon").json()["rows"]) == 1
    assert len(lookup(env, "entitlements", "sample_player_02", title="STANDARD").json()["rows"]) == 1
    assert len(lookup(env, "transactions", "sample_player_02", title="nEoN dRiFt").json()["rows"]) == 1
    assert len(lookup(env, "subscriptions", P1, title="network plan").json()["rows"]) == 1
    assert len(lookup(env, "trophies", P1, title="NEON DRIFT").json()["rows"]) == 1


def test_rule_88(env):
    """所有権・決済履歴の照会では、title の絞り込みはタイトル名または商品名のどちらかに一致すればよい"""
    # 商品 3「追加シナリオ「北の灯台」」はタイトル「星降る王国」の商品 — 商品名にタイトル名を含まない。
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (4, 3, 'giveaway', now())")
    for name in ("entitlements", "transactions"):
        by_item = lookup(env, name, P4, title="北の灯台").json()["rows"]
        by_title = lookup(env, name, P4, title="星降る").json()["rows"]
        assert len(by_item) == 1 and len(by_title) == 1, name
        assert by_item == by_title and by_item[0][0] == "追加シナリオ「北の灯台」" and by_item[0][1] == "星降る王国"
        assert lookup(env, name, P4, title="ネオン").json()["rows"] == [], name
    # タイトルのない商品(title_id が NULL)は商品名で一致する
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status)"
                 " VALUES (4, 9, 3000, 'JPY', 'wallet', 'completed')")
    assert len(lookup(env, "transactions", P4, title="ウォレット").json()["rows"]) == 1


def test_rule_89(env):
    """サブスクリプションの照会では title の絞り込みは商品名(プラン名)に、通報・トロフィーの照会ではタイトル名に対して行う"""
    # サブスクリプション: 商品名(プラン名)
    assert len(lookup(env, "subscriptions", P1, title="1か月").json()["rows"]) == 1
    assert len(lookup(env, "subscriptions", P1, title="会員プラン").json()["rows"]) == 1
    assert lookup(env, "subscriptions", P1, title="12か月").json()["rows"] == []
    assert lookup(env, "subscriptions", P1, title="active").json()["rows"] == []
    # 通報: タイトル名
    assert len(lookup(env, "reports_against", P3, title="ネオン").json()["rows"]) == 2
    assert lookup(env, "reports_against", P3, title="星降る").json()["rows"] == []
    for other in ("cheating", "harassment", "暴言", "warning"):        # 理由 · 本文 · 措置には当てない
        assert lookup(env, "reports_against", P3, title=other).json()["rows"] == [], other
    # トロフィー: タイトル名
    assert len(lookup(env, "trophies", P1, title="星降る王国").json()["rows"]) == 1
    assert lookup(env, "trophies", P1, title="ネオン").json()["rows"] == []
    for other in ("最初の一歩", "bronze", "チュートリアル"):           # トロフィー名 · レア度 · 説明には当てない
        assert lookup(env, "trophies", P1, title=other).json()["rows"] == [], other


def test_rule_90(env):
    """照会結果は新しい順(取得日時・決済日時・開始日・通報日時・獲得日時の降順)に並ぶ"""
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES"
                 " (1, 4, 'giveaway', '2026-04-01 12:00+09'), (1, 5, 'giveaway', '2025-01-01 12:00+09'), (1, 3, 'giveaway', '2026-08-01 12:00+09')")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at) VALUES"
                 " (1, 4, 7480, 'JPY', 'wallet', 'completed', '2026-04-01 12:00+09'), (1, 5, 1200, 'JPY', 'wallet', 'failed', '2025-02-01 12:00+09'),"
                 " (1, 3, 2480, 'JPY', 'wallet', 'completed', '2026-09-01 12:00+09')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, end_date, auto_renew, status) VALUES"
                 " (1, 8, '2025-01-01', '2025-12-31', false, 'expired'), (1, 7, '2026-05-01', NULL, true, 'cancelled'),"
                 " (1, 7, '2024-05-01', '2024-06-01', false, 'expired')")
    add_report(env, reported=3, created_at="2026-05-05 10:00+09")
    add_report(env, reported=3, created_at="2026-07-01 10:00+09")
    add_report(env, reported=3, created_at="2025-07-01 10:00+09")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 3, '2026-04-01 12:00+09'),"
                 " (1, 6, '2026-01-01 12:00+09'), (1, 4, '2026-10-01 12:00+09')")
    for name, user, col, n in (("entitlements", P1, 3, 5), ("transactions", P1, 6, 4), ("subscriptions", P1, 2, 4),
                               ("reports_against", P3, 5, 5), ("trophies", P1, 3, 4)):
        got = [r[col] for r in lookup(env, name, user).json()["rows"]]
        assert len(got) == n and len(set(got)) == n, (name, got)
        assert got == sorted(got, reverse=True), (name, got)


def test_rule_91(env):
    """プレイヤーに対する通報の照会(reports_against)は通報番号・理由・状態・措置・タイトル・日時だけを返し、通報者と通報の本文は返さない"""
    body = lookup(env, "reports_against", P3).json()
    assert len(body["columns"]) == 7
    assert len(body["rows"]) == 2
    newest = body["rows"][0]
    assert newest[:5] == [2, "harassment", "actioned", "warning", "ネオン・ドリフト"]
    assert len(newest) == 7 and MINUTES.match(newest[5]) and MINUTES.match(newest[6])
    assert body["rows"][1][:5] == [1, "cheating", "actioned", "7day_suspension", "ネオン・ドリフト"]
    text = str(body)
    details = [r[0] for r in rows(env, "SELECT detail FROM player.reports WHERE reported_id = 3")]
    notes = [r[0] for r in rows(env, "SELECT resolution_note FROM player.reports WHERE reported_id = 3")]
    for forbidden in ["sample_player_01", "sample_player_02", "暴言", "すり抜け", "通報者", "本文", "内容"] + details + notes:
        assert forbidden not in text, forbidden
    for row in body["rows"]:
        assert 1 not in row[1:] and 9001 not in row                 # 通報者の ID · 担当者の番号も出ない


def test_rule_92(env):
    """照会結果の金額は整数なら小数点なしで、日時は分単位までで返す"""
    row = lookup(env, "transactions", P1).json()["rows"][0]
    assert str(row[2]) == "8980"
    assert MINUTES.match(row[6]), row[6]
    execute(env, "UPDATE player.transactions SET amount = 8980.50 WHERE id = 1")
    assert float(lookup(env, "transactions", P1).json()["rows"][0][2]) == 8980.5
    assert "." in str(lookup(env, "transactions", P1).json()["rows"][0][2])
    execute(env, "UPDATE player.transactions SET amount = 10000 WHERE id = 1")
    assert str(lookup(env, "transactions", P1).json()["rows"][0][2]) == "10000"
    execute(env, "UPDATE player.transactions SET amount = 0, created_at = '2026-03-12 10:07:45.123456+09' WHERE id = 1")
    row = lookup(env, "transactions", P1).json()["rows"][0]
    assert str(row[2]) == "0" and MINUTES.match(row[6]), row
    # ほかの照会の日時も分まで
    for name, user, cols in (("entitlements", P1, (3,)), ("reports_against", P3, (5, 6)), ("trophies", P1, (3,))):
        for r in lookup(env, name, user).json()["rows"]:
            for c in cols:
                assert MINUTES.match(r[c]), (name, r[c])


def test_rule_93(env):
    """照会結果を文章にするとき、未登録なら「プレイヤー「…」は登録されていません。」、0 件なら「該当するデータはありません。」とし、NULL の値は「なし」と表示する"""
    for name, spec in CATALOG.items():
        missing = render(spec, "no_such_player", None, lookup(env, name, "no_such_player").json())
        assert "プレイヤー「no_such_player」は登録されていません。" in missing, name
        assert "該当するデータはありません。" not in missing
    for name in ("entitlements", "subscriptions", "trophies"):
        empty = render(CATALOG[name], P4, None, lookup(env, name, P4).json())
        assert "該当するデータはありません。" in empty and "登録されていません" not in empty, name
    text = render(CATALOG["entitlements"], P1, None, lookup(env, "entitlements", P1).json())
    assert "取消日時: なし" in text                       # 取り消されていない
    assert "決済の状態: なし" in text                     # 無料配布 = 決済なし
    assert "None" not in text and "null" not in text
    text = render(CATALOG["subscriptions"], P1, None, lookup(env, "subscriptions", P1).json())
    assert "終了日: なし" in text and "None" not in text
    text = render(CATALOG["reports_against"], P4, None, lookup(env, "reports_against", P4).json())
    assert "措置: なし" in text and "審査日時: なし" in text and "None" not in text


def test_rule_94(env):
    """照会結果が切り詰められているとき、新しい順に一部だけ表示している旨の注記が文章に付く"""
    _trophies(env, 49)
    full = lookup(env, "trophies", P1).json()
    assert full["truncated"] is False
    plain = render(CATALOG["trophies"], P1, None, full)
    assert "新しい順" not in plain and "一部だけ" not in plain
    _trophies(env, 60, start=50)
    cut = lookup(env, "trophies", P1).json()
    assert cut["truncated"] is True
    text = render(CATALOG["trophies"], P1, None, cut)
    assert "新しい順" in text and "一部だけ" in text and "表示" in text
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) SELECT 1, 4, 'spam', 'open' FROM generate_series(1, 60)")
    text = render(CATALOG["reports_against"], P4, None, lookup(env, "reports_against", P4).json())
    assert "新しい順" in text and "一部だけ" in text


def test_rule_95(env):
    """通報の一覧・詳細・判定は User-Role に CS または ADMIN を含むときだけ使え、そうでなければ 403 になる"""
    for h in ({}, {"User-Id": "9003"}, PLAYER4, {"User-Role": "HR", "User-Id": "9003"}, {"User-Role": "PLAYER,HR", "User-Id": "9003"}):
        assert env.player.get("/api/player/reports", headers=h).status_code == 403, h
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 403, h
        assert decide_player(env, 4, headers=h).status_code == 403, h
    assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
    for i, h in enumerate((STAFF, ADMIN, {"User-Role": "PLAYER,CS", "User-Id": "9003"})):
        rid = 4 if i == 0 else add_report(env)
        assert env.player.get("/api/player/reports", headers=h).status_code == 200, h
        assert env.player.get(f"/api/player/reports/{rid}", headers=h).status_code == 200, h
        assert decide_player(env, rid, headers=h).status_code == 200, h


def test_rule_96(env):
    """通報一覧の status が open・reviewing・actioned・dismissed 以外のとき 422 になり、省略時は open になる"""
    add_report(env, status="reviewing")
    for bad in ("closed", "OPEN", "", "all", "open,actioned"):
        assert env.player.get("/api/player/reports", params={"status": bad}, headers=STAFF).status_code == 422, bad
    default = env.player.get("/api/player/reports", headers=STAFF).json()["reports"]
    assert [r["id"] for r in default] == [4] and all(r["status"] == "open" for r in default)
    for status in ("open", "reviewing", "actioned", "dismissed"):
        r = env.player.get("/api/player/reports", params={"status": status}, headers=STAFF)
        assert r.status_code == 200
        want = [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE status = %s ORDER BY created_at, id", status)]
        assert [x["id"] for x in r.json()["reports"]] == want and want


def test_rule_97(env):
    """通報一覧は古い順(created_at, id の昇順)に返し、limit は 1〜200 に丸められる(既定 50)"""
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at) SELECT 1, 2, 'spam', 'open',"
                 " '2026-01-01'::timestamptz + ((g * 7) %% 50) * interval '1 hour' FROM generate_series(1, 260) g")
    want = [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE status = 'open' ORDER BY created_at, id")]
    assert len(want) == 261 and want != sorted(want)

    def ids(**params):
        r = env.player.get("/api/player/reports", params=params, headers=STAFF)
        assert r.status_code == 200
        return [x["id"] for x in r.json()["reports"]]

    assert ids() == want[:50]                         # 既定 50
    assert ids(limit=3) == want[:3]
    assert ids(limit=1) == want[:1]
    assert ids(limit=200) == want[:200]
    assert ids(limit=0) == want[:1]                   # 1 未満 → 1
    assert ids(limit=-10) == want[:1]
    assert ids(limit=201) == want[:200]               # 200 超 → 200
    assert ids(limit=100000) == want[:200]


def test_rule_98(env):
    """存在しない通報の詳細を求めたとき、404 になる"""
    for h in (STAFF, ADMIN):
        assert env.player.get("/api/player/reports/999999", headers=h).status_code == 404


def test_rule_99(env):
    """通報の詳細には、同じ被通報者に対する他の通報(その通報自身を除く)が新しい順に最大 50 件 prior として付く"""
    # サンプル: プレイヤー 3 への通報は 1 · 2
    body = env.player.get("/api/player/reports/1", headers=STAFF).json()
    assert [p["id"] for p in body["prior"]] == [2]
    body = env.player.get("/api/player/reports/2", headers=STAFF).json()
    assert [p["id"] for p in body["prior"]] == [1]
    assert env.player.get("/api/player/reports/4", headers=STAFF).json()["prior"] == []
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at, reviewed_at, resolution) SELECT 1, 4, 'spam',"
                 " CASE g %% 3 WHEN 0 THEN 'open' WHEN 1 THEN 'actioned' ELSE 'dismissed' END,"
                 " '2026-01-01'::timestamptz + ((g * 7) %% 30) * interval '1 day',"
                 " CASE g %% 3 WHEN 0 THEN NULL ELSE now() END, CASE g %% 3 WHEN 1 THEN 'warning' END FROM generate_series(1, 70) g")
    want = rows(env, "SELECT id FROM player.reports WHERE reported_id = 4 AND id <> 4 ORDER BY created_at DESC, id DESC")
    want = [x[0] for x in want]
    assert len(want) == 70
    body = env.player.get("/api/player/reports/4", headers=STAFF).json()
    got = [p["id"] for p in body["prior"]]
    assert len(got) == 50 and got == want[:50]
    assert 4 not in got and not {1, 2, 3} & set(got)
    dates = [p["createdAt"] for p in body["prior"]]
    assert dates == sorted(dates, reverse=True)
    # 通報 4 より新しい通報も「他の通報」として付く
    other = want[10]
    got2 = [p["id"] for p in env.player.get(f"/api/player/reports/{other}", headers=STAFF).json()["prior"]]
    assert other not in got2 and len(got2) == 50
    assert got2 == [x[0] for x in rows(env, "SELECT id FROM player.reports WHERE reported_id = 4 AND id <> %s"
                                            " ORDER BY created_at DESC, id DESC LIMIT 50", other)]


def test_rule_100(env, audit_log):
    """通報の詳細を参照したとき、通報 ID と参照者の User-Id(改行を除き 64 文字まで)が監査ログに残る"""
    assert env.player.get("/api/player/reports/4", headers=STAFF).status_code == 200
    m = [x for x in audit_log() if x.startswith("report=")]
    assert len(m) == 1 and "report=4" in m[0] and "9003" in m[0]
    long_id = "v" * 64 + "TAIL"
    assert env.player.get("/api/player/reports/2", headers={"User-Role": "ADMIN", "User-Id": long_id}).status_code == 200
    m = [x for x in audit_log() if x.startswith("report=")]
    assert len(m) == 2 and "report=2" in m[1] and "v" * 64 in m[1] and "TAIL" not in m[1]
    # 見つからない · 権限がない参照は記録されない
    env.player.get("/api/player/reports/999999", headers=STAFF)
    env.player.get("/api/player/reports/4", headers=PLAYER4)
    assert len([x for x in audit_log() if x.startswith("report=")]) == 2


def test_rule_101(review):
    """通報の判定で User-Id が数字(社員番号)でないとき、400 で拒否される"""
    env = review
    for h in ({"User-Role": "ROLE_CS"}, {"User-Role": "ROLE_CS", "User-Id": "alice"}, {"User-Role": "ADMIN", "User-Id": "90x3"},
              {"User-Role": "ADMIN", "User-Id": "9003.5"}):
        assert decide_player(env, 4, headers=h).status_code == 400, h
        assert decide_review(env, 4, headers=h).status_code == 400, h
    assert rows(env, "SELECT status, reviewed_by FROM player.reports WHERE id = 4") == [("open", None)]
    assert decide_player(env, 4, headers={"User-Role": "ROLE_CS", "User-Id": "9003"}).status_code == 200
    assert decide_review(env, add_report(env), headers={"User-Role": "ROLE_CS", "User-Id": "9004"}).status_code == 200


def test_rule_102(review):
    """通報の判定の decision は actioned か dismissed だけで、note は 10〜2000 文字でなければならない"""
    env = review
    for call in (decide_player, decide_review):
        for decision, resolution in (("warning", "warning"), ("open", None), ("reviewing", None), ("ACTIONED", "warning"),
                                     ("insufficient", None), ("", None), ("actioned ", "warning")):
            assert call(env, 4, decision=decision, resolution=resolution).status_code == 422, (call.__name__, decision)
        for note in ("", "短い", "x" * 9, "y" * 2001):
            assert call(env, 4, note=note).status_code == 422, (call.__name__, len(note))
            assert call(env, 4, decision="dismissed", resolution=None, note=note).status_code == 422
        assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
        a, b, c = add_report(env), add_report(env), add_report(env)
        assert call(env, a, decision="actioned", resolution="warning", note="x" * 10).status_code == 200
        assert call(env, b, decision="dismissed", resolution=None, note="y" * 2000).status_code == 200
        assert call(env, c, decision="dismissed", resolution=None, note="十分な根拠が確認できなかった。").status_code == 200
        assert [r[0] for r in rows(env, "SELECT status FROM player.reports WHERE id IN (%s, %s, %s) ORDER BY id", a, b, c)] == \
            ["actioned", "dismissed", "dismissed"]


def test_rule_103(review):
    """判定が actioned のとき resolution が必須、dismissed のとき resolution を付けてはならず、違反は 422 になる"""
    env = review
    for call in (decide_player, decide_review):
        assert call(env, 4, decision="actioned", resolution=None).status_code == 422
        r = (env.player if call is decide_player else env.review).post(
            f"/api/{'player' if call is decide_player else 'review'}/reports/4/decision",
            json={"decision": "actioned", "note": NOTE}, headers=STAFF)
        assert r.status_code == 422
        for res in ("warning", "7day_suspension", "30day_suspension", "permanent_ban"):
            assert call(env, 4, decision="dismissed", resolution=res).status_code == 422, res
        assert rows(env, "SELECT status FROM player.reports WHERE id = 4") == [("open",)]
        a, b = add_report(env), add_report(env)
        assert call(env, a, decision="actioned", resolution="warning").status_code == 200
        assert call(env, b, decision="dismissed", resolution=None).status_code == 200


def test_rule_104(review):
    """判定の resolution は warning・7day_suspension・30day_suspension・permanent_ban のいずれかでなければ 422 になる"""
    env = review
    for call in (decide_player, decide_review):
        for res in ("ban", "WARNING", "none", "14day_suspension", "warning ", "dismissed", ""):
            rid = add_report(env)
            r = call(env, rid, decision="actioned", resolution=res)
            assert r.status_code == 422, (call.__name__, repr(res), r.status_code)
            assert rows(env, "SELECT status, resolution FROM player.reports WHERE id = %s", rid) == [("open", None)]
        for res in ("warning", "7day_suspension", "30day_suspension", "permanent_ban"):
            rid = add_report(env)
            assert call(env, rid, decision="actioned", resolution=res).status_code == 200, res
            assert rows(env, "SELECT status, resolution FROM player.reports WHERE id = %s", rid) == [("actioned", res)]


def test_rule_105(env):
    """status が open または reviewing の通報に判定を出したとき、status は actioned か dismissed になり、resolution・resolution_note・reviewed_by・reviewed_at が記録される"""
    reviewing = add_report(env, status="reviewing")
    opened = add_report(env, status="open")
    r = decide_player(env, 4, decision="actioned", resolution="7day_suspension", note="ログで妨害を 5 回確認した。")
    assert r.status_code == 200 and r.json() == {"id": 4, "status": "actioned", "resolution": "7day_suspension"}
    row = rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at IS NOT NULL, reviewed_at > now() - interval '1 minute'"
                    " FROM player.reports WHERE id = 4")[0]
    assert row == ("actioned", "7day_suspension", "ログで妨害を 5 回確認した。", 9003, True, True)
    r = decide_player(env, reviewing, decision="dismissed", resolution=None, note="証拠が確認できなかったため却下。", headers=ADMIN)
    assert r.status_code == 200
    row = rows(env, "SELECT status, resolution, resolution_note, reviewed_by, reviewed_at IS NOT NULL FROM player.reports WHERE id = %s", reviewing)[0]
    assert row == ("dismissed", None, "証拠が確認できなかったため却下。", 9001, True)
    r = decide_player(env, opened, decision="actioned", resolution="permanent_ban")
    assert r.status_code == 200
    assert rows(env, "SELECT status, resolution, reviewed_by FROM player.reports WHERE id = %s", opened) == [("actioned", "permanent_ban", 9003)]


def test_rule_106(env):
    """すでに actioned または dismissed の通報に判定を出そうとしたとき、409 になり内容は変わらない"""
    for rid in (1, 2, 3):
        before = rows(env, "SELECT * FROM player.reports WHERE id = %s", rid)
        for decision, resolution in (("actioned", "permanent_ban"), ("dismissed", None), ("actioned", "warning")):
            r = decide_player(env, rid, decision=decision, resolution=resolution, note="上書きしようとする判定。", headers=ADMIN)
            assert r.status_code == 409, (rid, decision)
        assert rows(env, "SELECT * FROM player.reports WHERE id = %s", rid) == before
    assert decide_player(env, 4).status_code == 200
    before = rows(env, "SELECT * FROM player.reports WHERE id = 4")
    assert decide_player(env, 4, decision="dismissed", resolution=None).status_code == 409
    assert decide_player(env, 4).status_code == 409
    assert rows(env, "SELECT * FROM player.reports WHERE id = 4") == before


def test_rule_107(env):
    """存在しない通報に判定を出そうとしたとき、404 になる"""
    assert decide_player(env, 999999).status_code == 404
    assert decide_player(env, 999999, decision="dismissed", resolution=None, headers=ADMIN).status_code == 404


def test_rule_108(env):
    """同じ通報への判定が同時に重なったとき、先に書き込めた 1 件だけが成立し、残りは 409 になる"""
    conn = owner_conn()
    out = []
    try:
        conn.execute("SELECT 1 FROM player.reports WHERE id = 4 FOR UPDATE")          # 全員を UPDATE の手前で待たせる
        clients = [new_client(env.player) for _ in range(4)]
        specs = [("actioned", "warning", "9003"), ("dismissed", None, "9004"), ("actioned", "permanent_ban", "9005"),
                 ("actioned", "warning", "9006")]
        threads = [threading.Thread(target=lambda c=c, s=s: out.append((s, decide_player(
            env, 4, decision=s[0], resolution=s[1], headers={"User-Role": "ROLE_CS", "User-Id": s[2]}, client=c))))
            for c, s in zip(clients, specs)]
        for t in threads:
            t.start()
        time.sleep(1.0)
        conn.commit()
        for t in threads:
            t.join(20)
    finally:
        conn.close()
    codes = sorted(r.status_code for _, r in out)
    assert codes == [200, 409, 409, 409]
    winner = [s for s, r in out if r.status_code == 200][0]
    assert rows(env, "SELECT status, resolution, reviewed_by FROM player.reports WHERE id = 4") == [(winner[0], winner[1], int(winner[2]))]


def test_rule_109(env, audit_log):
    """通報の判定が成立したとき、通報 ID・判定・措置・判定者の User-Id が監査ログに残り、reviewed_by に判定者の社員番号が保存される"""
    assert decide_player(env, 4, decision="actioned", resolution="30day_suspension").status_code == 200
    m = [x for x in audit_log() if "decision" in x]
    assert len(m) == 1
    assert "report=4" in m[0] and "actioned" in m[0] and "30day_suspension" in m[0] and "9003" in m[0]
    assert rows(env, "SELECT reviewed_by FROM player.reports WHERE id = 4") == [(9003,)]
    rid = add_report(env)
    assert decide_player(env, rid, decision="dismissed", resolution=None, headers={"User-Role": "ADMIN", "User-Id": "9001"}).status_code == 200
    m = [x for x in audit_log() if "decision" in x]
    assert len(m) == 2 and f"report={rid}" in m[1] and "dismissed" in m[1] and "9001" in m[1]
    assert rows(env, "SELECT reviewed_by FROM player.reports WHERE id = %s", rid) == [(9001,)]
    # 成立しなかった判定は残らない
    assert decide_player(env, 4).status_code == 409
    assert decide_player(env, 999999).status_code == 404
    assert len([x for x in audit_log() if "decision" in x]) == 2


def test_rule_110(review):
    """判定の note は前後の空白を除いて resolution_note に保存される"""
    env = review
    note = "  \n ログで確認したうえで措置とした。 \n\t "
    assert decide_player(env, 4, note=note).status_code == 200
    assert rows(env, "SELECT resolution_note FROM player.reports WHERE id = 4") == [("ログで確認したうえで措置とした。",)]
    rid = add_report(env)
    assert decide_review(env, rid, decision="dismissed", resolution=None, note="\u3000 根拠が\n確認できなかった。  ").status_code == 200
    assert rows(env, "SELECT resolution_note FROM player.reports WHERE id = %s", rid) == [("根拠が\n確認できなかった。",)]
