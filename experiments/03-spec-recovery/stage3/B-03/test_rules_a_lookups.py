import re

import pytest

from domain_rag import lookups
from h_b03 import ADMIN, PLAYER4, STAFF, add_report, audit, execute, lookup, msgs, rows  # noqa: F401

NAMES = ("entitlements", "transactions", "subscriptions", "reports_against", "trophies")


def _alpha(env):
    """タイトル名と商品名が別々の語を持つ商品(Alpha Quest / Bravo Bundle)を player 4 に持たせる。"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, 'Alpha Quest', 'PS5')")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES (50, 50, 'game', 1234.50, 'JPY', 'Bravo Bundle')")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (50, 4, 50, 1234.50, 'JPY', 'credit_card', 'completed', '2026-07-01 10:00+09')")
    execute(env, "INSERT INTO player.entitlements (id, player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                 " VALUES (50, 4, 50, 50, 'purchase', '2026-07-01 10:00+09')")


def test_rule_1(env):
    """定型照会の名前が CATALOG(entitlements / transactions / subscriptions / reports_against / trophies)にないとき、404 を返す"""
    assert set(lookups.CATALOG) == set(NAMES)
    for n in NAMES:
        assert lookup(env, n).status_code == 200
    for n in ("friends", "players", "save_data", "Entitlements", "reports"):
        assert lookup(env, n).status_code == 404


def test_rule_2(env):
    """定型照会は User-Role に CS または ADMIN を含まないとき 403 で拒否される"""
    for n in NAMES:
        for h in ({}, {"User-Role": "PLAYER", "User-Id": "1"}, {"User-Role": "HR"}, {"User-Role": "ROLE_USER,PLAYER"}, {"User-Role": ""}):
            assert lookup(env, n, headers=h).status_code == 403, (n, h)
        for h in ({"User-Role": "CS"}, {"User-Role": "ADMIN"}, {"User-Role": "ROLE_CS"}, {"User-Role": "PLAYER,ADMIN"}):
            assert lookup(env, n, headers=h).status_code == 200, (n, h)


def test_rule_3(env):
    """定型照会の username が [A-Za-z0-9_-]{3,32} に合わないとき、リクエストは検証エラーで拒否される"""
    for ok in ("abc", "a" * 32, "sample_player_01", "A-b_9"):
        assert lookup(env, "entitlements", username=ok).status_code == 200, ok
    for bad in ("ab", "", "a" * 33, "bad name!", "sample_player_01'; --", "名前abc", "abc\n"):
        assert lookup(env, "entitlements", username=bad).status_code == 422, bad


def test_rule_4(env):
    """定型照会の title(絞り込み)は指定するなら 1〜100 文字でなければ拒否される"""
    assert lookup(env, "entitlements").status_code == 200
    assert lookup(env, "entitlements", title="a").status_code == 200
    assert lookup(env, "entitlements", title="a" * 100).status_code == 200
    assert lookup(env, "entitlements", title="a" * 101).status_code == 422
    assert env.player.post("/api/player/lookups/entitlements", json={"username": "sample_player_01", "title": ""}, headers=STAFF).status_code == 422


def test_rule_5(env):
    """定型照会で username のプレイヤーが player.players に存在しないとき、照会 SQL を実行せず found=false・rows 空で返す(エラーにはしない)"""
    for n in NAMES:
        r = lookup(env, n, username="no_such_player")
        assert r.status_code == 200
        assert r.json()["found"] is False and r.json()["rows"] == [] and r.json()["truncated"] is False
    r = lookup(env, "entitlements", username="sample_player_04")
    assert r.json()["found"] is True and r.json()["rows"] == []


def test_rule_6(env):
    """定型照会の結果は最大 50 行(MAX_ROWS)までしか返さず、それを超えるとき truncated=true になる"""
    assert lookups.MAX_ROWS == 50
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1000 + g, 1, 2, 'spam', 'open', timestamptz '2026-01-01' + g * interval '1 hour' FROM generate_series(1, 50) g")
    j = lookup(env, "reports_against", username="sample_player_02").json()
    assert len(j["rows"]) == 50 and j["truncated"] is False
    add_report(env, 2000, reporter=1, reported=2)
    j = lookup(env, "reports_against", username="sample_player_02").json()
    assert len(j["rows"]) == 50 and j["truncated"] is True
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 3000 + g, 1, 2, 'spam', 'open', now() FROM generate_series(1, 100) g")
    j = lookup(env, "reports_against", username="sample_player_02").json()
    assert len(j["rows"]) == 50 and j["truncated"] is True


def test_rule_7(env, audit):
    """定型照会を実行するたびに、照会名・対象 username・実行者の User-Id(改行を除き先頭 64 文字、無ければ "-")・取得行数を監査ログに残す"""
    lookup(env, "entitlements")
    assert msgs(audit)[-1] == "lookup=entitlements target=sample_player_01 by=9003 rows=2"
    lookup(env, "trophies", username="no_such_player", headers={"User-Role": "CS"})
    assert msgs(audit)[-1] == "lookup=trophies target=no_such_player by=- rows=0"
    lookup(env, "reports_against", username="sample_player_03", headers={"User-Role": "ADMIN", "User-Id": "x" * 100})
    assert msgs(audit)[-1] == "lookup=reports_against target=sample_player_03 by=" + "x" * 64 + " rows=2"
    assert len(msgs(audit)) == 3
    r = lookup(env, "subscriptions", headers={"User-Role": "CS", "User-Id": "a\nb\n" + "c" * 100})
    assert r.status_code == 200
    assert msgs(audit)[-1] == "lookup=subscriptions target=sample_player_01 by=" + ("a b " + "c" * 100)[:64] + " rows=1"
    assert len(msgs(audit)) == 4


def test_rule_8(env):
    """定型照会の title 絞り込みは ILIKE(大文字小文字を区別しない)で行い、entitlements と transactions ではタイトル名または商品名のどちらかに一致すれば対象になる"""
    _alpha(env)
    for n in ("entitlements", "transactions"):
        for t in ("Alpha", "alpha", "ALPHA QUEST", "Bravo", "bRAVO", "bundle", "lpha Que"):
            j = lookup(env, n, username="sample_player_04", title=t).json()
            assert [r[0] for r in j["rows"]] == ["Bravo Bundle"], (n, t)
        assert lookup(env, n, username="sample_player_04", title="zulu").json()["rows"] == []
    # 日本語のタイトル名だけに一致(商品名「ミッドナイト・ハーバー」、タイトル名も同じ) / 商品名だけに一致(通常版)
    assert [r[0] for r in lookup(env, "entitlements", title="通常版").json()["rows"]] == ["星降る王国 通常版"]


def test_rule_9(env):
    """subscriptions の照会では title 絞り込みは商品名(item_name)だけに、reports_against と trophies の照会ではタイトル名(title_name)だけに適用される"""
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, 'Alpha Quest', 'PS5')")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES (51, 50, 'subscription', 500, 'JPY', 'Bravo Plan')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (4, 51, '2026-07-01', true, 'active')")
    assert len(lookup(env, "subscriptions", username="sample_player_04", title="bravo").json()["rows"]) == 1
    assert lookup(env, "subscriptions", username="sample_player_04", title="alpha").json()["rows"] == []
    assert lookup(env, "subscriptions", username="sample_player_04", title="active").json()["rows"] == []
    # reports_against: タイトル名だけ
    assert len(lookup(env, "reports_against", username="sample_player_03", title="ネオン").json()["rows"]) == 2
    for t in ("cheating", "harassment", "warning", "actioned", "暴言"):
        assert lookup(env, "reports_against", username="sample_player_03", title=t).json()["rows"] == [], t
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES (52, 2, 'dlc', 500, 'JPY', 'Zulu Pack')")
    assert lookup(env, "reports_against", username="sample_player_03", title="zulu").json()["rows"] == []
    # trophies: タイトル名だけ
    assert len(lookup(env, "trophies", title="星降る").json()["rows"]) == 1
    for t in ("最初の一歩", "bronze", "チュートリアル", "通常版"):
        assert lookup(env, "trophies", title=t).json()["rows"] == [], t


def test_rule_10(env):
    """定型照会の結果は新しい順(取得日時・決済日時・開始日・通報日時・獲得日時の降順)に並ぶため、50 行を超えたとき残るのは新しい側である"""
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at) VALUES"
                 " (60, 1, 3, 2480, 'JPY', 'wallet', 'failed', '2026-01-05 10:00+09'), (61, 1, 4, 7480, 'JPY', 'wallet', 'completed', '2026-08-05 10:00+09')")
    execute(env, "INSERT INTO player.entitlements (id, player_id, store_item_id, transaction_id, acquisition_type, acquired_at) VALUES"
                 " (60, 1, 4, 61, 'purchase', '2026-08-05 10:00+09'), (61, 1, 5, NULL, 'giveaway', '2025-12-24 10:00+09')")
    execute(env, "INSERT INTO player.subscriptions (id, player_id, store_item_id, start_date, end_date, auto_renew, status) VALUES"
                 " (60, 1, 8, '2024-01-01', '2024-12-31', false, 'expired'), (61, 1, 7, '2026-09-01', NULL, true, 'active')")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (1, 1, '2026-09-01 11:00+09'), (1, 3, '2026-01-01 11:00+09'), (1, 5, '2026-05-01 11:00+09')")
    add_report(env, 60, reporter=2, reported=1, created="2026-01-02 10:00+09")
    add_report(env, 61, reporter=4, reported=1, created="2026-09-02 10:00+09")
    for n, col in (("entitlements", 3), ("transactions", 6), ("subscriptions", 2), ("reports_against", 5), ("trophies", 3)):
        j = lookup(env, n).json()
        vals = [r[col] for r in j["rows"]]
        assert len(vals) >= 3, n
        assert vals == sorted(vals, reverse=True) and len(set(vals)) == len(vals), (n, vals)
    # 50 行を超えたとき — 新しい側が残る
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1000 + g, 1, 2, 'spam', 'open', timestamptz '2026-01-01 00:00+00' + mod(g * 37, 60) * interval '1 day' FROM generate_series(1, 60) g")
    j = lookup(env, "reports_against", username="sample_player_02").json()
    newest = [r[0] for r in rows(env, "SELECT id FROM player.reports WHERE reported_id = 2 ORDER BY created_at DESC LIMIT 50")]
    assert j["truncated"] is True and [r[0] for r in j["rows"]] == newest


def test_rule_11(env):
    """entitlements の照会は取り消された所有権(revoked_at あり)も除外せず、取消日時と元の決済の状態を付けて返す"""
    j = lookup(env, "entitlements", username="sample_player_02").json()
    assert j["columns"][4:] == ["取消日時", "決済の状態"]
    assert len(j["rows"]) == 1
    row = j["rows"][0]
    assert row[0] == "ネオン・ドリフト" and row[4] is not None and row[4].startswith("2026-04-05") and row[5] == "refunded"
    j = lookup(env, "entitlements").json()
    assert sorted((r[0], r[4], r[5]) for r in j["rows"]) == [("ミッドナイト・ハーバー", None, None), ("星降る王国 通常版", None, "completed")]


def test_rule_12(env):
    """reports_against の照会は通報番号・理由・状態・措置・対象タイトル・通報日時・審査日時だけを返し、通報者と通報の本文(detail)・判定の根拠は返さない"""
    j = lookup(env, "reports_against", username="sample_player_03").json()
    assert j["columns"] == ["通報番号", "理由の分類", "状態", "措置", "対象タイトル", "通報日時", "審査日時"]
    assert set(j.keys()) == {"found", "columns", "rows", "truncated"}
    assert len(j["rows"]) == 2
    for r in j["rows"]:
        assert len(r) == 7
    by_id = {r[0]: r for r in j["rows"]}
    assert by_id[1][1:5] == ["cheating", "actioned", "7day_suspension", "ネオン・ドリフト"]
    assert by_id[1][5].startswith("2026-05-01") and by_id[1][6].startswith("2026-05-03")
    text = str(j)
    for leak in ("sample_player_01", "sample_player_02", "壁をすり抜け", "暴言", "走行ログ", "メッセージ履歴", "9001"):
        assert leak not in text, leak


def test_rule_13(env):
    """照会結果の値は、小数部がゼロの金額は小数点なしで、日時は分までの精度で返す"""
    _alpha(env)
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (70, 4, 9, 3000.00, 'JPY', 'wallet', 'completed', '2026-07-02 10:11:12.345+09')")
    j = lookup(env, "transactions", username="sample_player_04").json()
    amounts = sorted(r[2] for r in j["rows"])
    assert amounts == ["1234.50", "2480", "3000"]
    minute = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d([+-]\d\d:\d\d)?$")
    for r in j["rows"]:
        assert minute.match(r[6]), r[6]
    for n, cols in (("entitlements", (3,)), ("reports_against", (5, 6)), ("trophies", (3,))):
        for u in ("sample_player_01", "sample_player_03", "sample_player_04"):
            for r in lookup(env, n, username=u).json()["rows"]:
                for c in cols:
                    assert r[c] is None or minute.match(r[c]), (n, r[c])


def test_rule_14(env):
    """利用できる定型照会の一覧(allowed)は、照会ごとの roles と利用者のロールが重なるものだけになる"""
    assert [x.name for x in lookups.allowed(["CS"])] == list(lookups.CATALOG)
    assert [x.name for x in lookups.allowed(["ADMIN", "HR"])] == list(lookups.CATALOG)
    assert lookups.allowed([]) == []
    assert lookups.allowed(["PLAYER", "HR"]) == []
    for x in lookups.CATALOG.values():
        assert (x in lookups.allowed(["CS"])) == bool(set(x.roles) & {"CS"})


def test_rule_15(env):
    """照会結果を文章にするとき、プレイヤーが未登録なら「登録されていません」、0 行なら件数 0 と「該当するデータはありません」とし、NULL の値は「なし」と表示する"""
    for n in NAMES:
        spec = lookups.CATALOG[n]
        t = lookups.render(spec, "no_such_player", None, lookup(env, n, username="no_such_player").json())
        assert "登録されていません" in t
    t = lookups.render(lookups.CATALOG["entitlements"], "sample_player_04", None, lookup(env, "entitlements", username="sample_player_04").json())
    assert "件数: 0" in t and "該当するデータはありません" in t and "登録されていません" not in t
    t = lookups.render(lookups.CATALOG["entitlements"], "sample_player_01", None, lookup(env, "entitlements").json())
    assert "取消日時: なし" in t and "決済の状態: なし" in t and "None" not in t and "件数: 2" in t


def test_rule_16(env):
    """照会結果が打ち切られた(truncated)とき、文章の末尾に「新しい順に一部だけを表示」の注記を付ける"""
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1000 + g, 1, 2, 'spam', 'open', timestamptz '2026-01-01' + g * interval '1 hour' FROM generate_series(1, 51) g")
    spec = lookups.CATALOG["reports_against"]
    j = lookup(env, "reports_against", username="sample_player_02").json()
    assert j["truncated"] is True
    t = lookups.render(spec, "sample_player_02", None, j)
    last = t.rstrip().splitlines()[-1]
    assert "新しい順に一部だけを表示" in last
    j2 = lookup(env, "reports_against", username="sample_player_03").json()
    assert "新しい順に一部だけを表示" not in lookups.render(spec, "sample_player_03", None, j2)
