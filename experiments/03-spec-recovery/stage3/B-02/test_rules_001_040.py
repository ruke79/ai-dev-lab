"""規則 1〜40: 定型照会 · 通報(player サービス)。"""
import re

import psycopg
import pytest

from conftest import ADMIN, PLAYER4, STAFF, execute, rows
from domain_rag.lookups import CATALOG, render
from helpers import NOTE, add_report, audit, audit_msgs, lookup, new_player, report_row  # noqa: F401

LOOKUPS = ("entitlements", "transactions", "subscriptions", "reports_against", "trophies")
DATE_COL = {"entitlements": 3, "transactions": 6, "subscriptions": 2, "reports_against": 5, "trophies": 3}


def seed_500(env):
    """プレイヤー 500(seed_user)に、5 種類の照会それぞれ 2 行ずつ。片方は英字のタイトル/商品に結び付く。"""
    new_player(env, 500, "seed_user")
    execute(env, "INSERT INTO player.titles (id, title_name, platform) VALUES (50, 'Neon Drift EX', 'PS5')")
    execute(env, "INSERT INTO player.store_items (id, title_id, item_type, price, currency, item_name) VALUES"
                 " (50, 50, 'game', 100, 'JPY', 'Alpha Pack'), (51, NULL, 'subscription', 100, 'JPY', 'Omega Plan')")
    execute(env, "INSERT INTO player.trophies (id, title_id, trophy_name, rarity) VALUES (50, 50, 'Speedster', 'gold')")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at) VALUES"
                 " (501, 500, 50, 100, 'JPY', 'wallet', 'completed', '2026-02-01 10:00+09'),"
                 " (502, 500, 1, 8980, 'JPY', 'wallet', 'completed', '2026-02-03 10:00+09')")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at) VALUES"
                 " (500, 50, 501, 'purchase', '2026-02-01 10:00+09'), (500, 1, 502, 'purchase', '2026-02-03 10:00+09')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES"
                 " (500, 51, '2026-01-01', true, 'active'), (500, 7, '2026-03-01', true, 'active')")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, detail, status, created_at) VALUES"
                 " (501, 1, 500, 50, 'spam', 'seed detail one', 'open', '2026-02-01 10:00+09'),"
                 " (502, 2, 500, 1, 'spam', 'seed detail two', 'open', '2026-02-03 10:00+09')")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES"
                 " (500, 50, '2026-02-01 10:00+09'), (500, 2, '2026-02-03 10:00+09')")


def test_rule_1(env):
    """定型照会で CATALOG にない照会名を指定したとき、404 になる"""
    assert "friends" not in CATALOG
    for name in ("friends", "players", "save_data", "ENTITLEMENTS"):
        assert lookup(env, name).status_code == 404
        assert lookup(env, name, headers=ADMIN).status_code == 404


def test_rule_2(env):
    """定型照会を呼んだ利用者の User-Role に CS も ADMIN も含まれないとき、403 になりデータは返らない"""
    for name in CATALOG:
        for h in (PLAYER4, {}, {"User-Role": "HR,PLAYER", "User-Id": "9"}, {"User-Role": "", "User-Id": "9003"}):
            r = lookup(env, name, headers=h)
            assert r.status_code == 403, (name, h)
            assert "rows" not in r.json() and "sample" not in r.text and "8980" not in r.text
        assert lookup(env, name, headers=STAFF).status_code == 200
        assert lookup(env, name, headers=ADMIN).status_code == 200


def test_rule_3(env):
    """定型照会の username が英数字・アンダースコア・ハイフンの 3〜32 文字でないとき、リクエストは受け付けられない"""
    for ok in ("abc", "a_b-c", "A" * 32, "sample_player_01"):
        assert lookup(env, "transactions", username=ok).status_code == 200, ok
    bad = ["ab", "", "a" * 33, "abc def", "abc!def", "ab!cdefg hij", "日本語のユーザー名", "abc;--", "sample_player_01 "]
    accepted = [u for u in bad if lookup(env, "transactions", username=u).status_code != 422]
    assert accepted == []


def test_rule_4(env):
    """定型照会の title 絞り込みが空文字または 100 文字超のとき、リクエストは受け付けられない"""
    assert lookup(env, "transactions", title="").status_code == 422
    assert lookup(env, "transactions", title="x" * 101).status_code == 422
    assert lookup(env, "transactions", title="x" * 100).status_code == 200
    assert lookup(env, "transactions", title="x").status_code == 200


def test_rule_5(env):
    """定型照会で username のプレイヤーが登録されていないとき、照会 SQL は実行されず found=false・rows 空で返る"""
    for name in CATALOG:
        r = lookup(env, name, username="no_such_user")
        assert r.status_code == 200
        b = r.json()
        assert b["found"] is False and b["rows"] == [] and b["truncated"] is False


def test_rule_6(env):
    """定型照会の結果が 50 件を超えるとき、先頭 50 件だけを返し truncated=true にする"""
    new_player(env, 500, "many_tx")
    new_player(env, 501, "just_fifty")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 500, 1, g, 'JPY', 'wallet', 'failed', timestamptz '2026-01-01 00:00+09' + g * interval '1 hour'"
                 " FROM generate_series(1, 60) g")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 501, 1, g, 'JPY', 'wallet', 'failed', timestamptz '2026-01-01 00:00+09' + g * interval '1 hour'"
                 " FROM generate_series(1, 50) g")
    b = lookup(env, "transactions", username="many_tx").json()
    assert b["truncated"] is True and len(b["rows"]) == 50
    assert [str(r[2]) for r in b["rows"]] == [str(i) for i in range(60, 10, -1)]     # 並び(新しい順)の先頭 50 件
    b = lookup(env, "transactions", username="just_fifty").json()
    assert b["truncated"] is False and len(b["rows"]) == 50


def test_rule_7(env):
    """定型照会の結果は新しい順(取得日時・決済日時・開始日・通報日時・獲得日時の降順)で返る"""
    new_player(env, 500, "order_user")
    days = (3, 9, 1, 7, 5)                       # 挿入順は日付順でも ID 順でもない
    for i, d in enumerate(days):
        ts = f"2026-02-{d:02d} 10:00+09"
        execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                     " VALUES (%s, 500, %s, 1, 'JPY', 'wallet', 'failed', %s)", 600 + i, i + 1, ts)
        execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, acquisition_type, acquired_at) VALUES (500, %s, 'giveaway', %s)",
                i + 1, ts)
        execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (500, 7, %s, false, 'expired')",
                f"2026-02-{d:02d}")
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, title_id, reason, status, created_at) VALUES (1, 500, 1, 'spam', 'open', %s)", ts)
        execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (500, %s, %s)", i + 1, ts)
    for name in LOOKUPS:
        b = lookup(env, name, username="order_user").json()
        got = [r[DATE_COL[name]] for r in b["rows"]]
        assert len(got) == 5, name
        assert [g[:10] for g in got] == [f"2026-02-{d:02d}" for d in sorted(days, reverse=True)], name


def test_rule_8(env):
    """定型照会で title を指定したとき、entitlements と transactions はタイトル名または商品名、subscriptions は商品名、reports_against と trophies はタイトル名に対する大文字小文字を区別しない ILIKE で絞り込まれる"""
    seed_500(env)

    def got(name, title):
        b = lookup(env, name, username="seed_user", title=title).json()
        assert b["found"] is True
        return b["rows"]

    for name in ("entitlements", "transactions"):
        for t in ("neon drift", "NEON", "alpha", "ALPHA PACK"):      # タイトル名 · 商品名のどちらでも、大文字小文字を問わない
            r = got(name, t)
            assert len(r) == 1 and r[0][0] == "Alpha Pack", (name, t)
        assert len(got(name, "星降る")) == 1
        assert got(name, "zzz-nothing") == []
    for t in ("omega", "OMEGA plan"):
        r = got("subscriptions", t)
        assert len(r) == 1 and r[0][0] == "Omega Plan"
    assert got("subscriptions", "neon") == []
    for name, col in (("reports_against", 4), ("trophies", 0)):
        for t in ("neon drift", "NEON"):
            r = got(name, t)
            assert len(r) == 1 and r[0][col] == "Neon Drift EX", (name, t)
        assert got(name, "alpha") == [], name            # 商品名では絞り込まれない(タイトル名だけ)
    # ILIKE のワイルドカードは文字として扱われる
    assert got("transactions", "%") == [] and got("transactions", "_") == []


def test_rule_9(env):
    """定型照会で title を指定しないとき、対象プレイヤーの全件(上限内)が対象になる"""
    seed_500(env)
    counts = {"entitlements": "SELECT count(*) FROM player.entitlements WHERE player_id = 500",
              "transactions": "SELECT count(*) FROM player.transactions WHERE player_id = 500",
              "subscriptions": "SELECT count(*) FROM player.subscriptions WHERE player_id = 500",
              "reports_against": "SELECT count(*) FROM player.reports WHERE reported_id = 500",
              "trophies": "SELECT count(*) FROM player.player_trophies WHERE player_id = 500"}
    for name in LOOKUPS:
        b = lookup(env, name, username="seed_user").json()
        assert len(b["rows"]) == rows(env, counts[name])[0][0] == 2, name
        assert b["truncated"] is False


def test_rule_10(env):
    """reports_against の照会は通報番号・理由・状態・措置・対象タイトル・日時だけを返し、通報者と通報本文(detail)は返さない"""
    r = lookup(env, "reports_against", username="sample_player_03")
    b = r.json()
    assert b["columns"] == ["通報番号", "理由の分類", "状態", "措置", "対象タイトル", "通報日時", "審査日時"]
    assert sorted(x[0] for x in b["rows"]) == [1, 2]
    assert all(len(x) == 7 for x in b["rows"])
    row1 = next(x for x in b["rows"] if x[0] == 1)
    assert row1[1:5] == ["cheating", "actioned", "7day_suspension", "ネオン・ドリフト"]
    for secret in ("sample_player_01", "sample_player_02", "壁をすり抜けて", "暴言", "サーバー側の走行ログ"):
        assert secret not in r.text


def test_rule_11(env):
    """定型照会はプレイヤーの内部 id を返さず、username で指定されたプレイヤーの行だけを返す"""
    seed_500(env)
    execute(env, "UPDATE player.players SET username = 'seed_user' WHERE false")
    # 内部 id が目立つプレイヤーを作る
    new_player(env, 7771234, "idcheck_user")
    execute(env, "INSERT INTO player.transactions (id, player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (700, 7771234, 4, 7480, 'JPY', 'wallet', 'completed', '2026-02-01 10:00+09')")
    execute(env, "INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at)"
                 " VALUES (7771234, 4, 700, 'purchase', '2026-02-01 10:00+09')")
    execute(env, "INSERT INTO player.subscriptions (player_id, store_item_id, start_date, auto_renew, status) VALUES (7771234, 8, '2026-01-01', true, 'active')")
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, title_id, reason, status, created_at) VALUES (701, 1, 7771234, 2, 'spam', 'open', '2026-02-01 10:00+09')")
    execute(env, "INSERT INTO player.player_trophies (player_id, trophy_id, earned_at) VALUES (7771234, 4, '2026-02-01 10:00+09')")
    expect = {"entitlements": ["ネオン・ドリフト"], "transactions": ["ネオン・ドリフト"], "subscriptions": ["ネットワーク会員プラン(12か月)"],
              "reports_against": [701], "trophies": ["ネオン・ドリフト"]}
    for name in LOOKUPS:
        r = lookup(env, name, username="idcheck_user")
        b = r.json()
        assert "7771234" not in r.text, name
        assert not any("id" in c.lower() or "ID" in c for c in b["columns"]), name
        assert [x[0] for x in b["rows"]] == expect[name], name          # 他のプレイヤー(1 · 500 など)の行は混ざらない
    # 逆に、他のプレイヤーの照会にこのプレイヤーの行は出ない
    for name in LOOKUPS:
        b = lookup(env, name, username="seed_user").json()
        assert len(b["rows"]) == 2, name


def test_rule_12(env, audit):
    """定型照会が成功したとき、照会名・対象 username・呼び出した User-Id(改行を空白に置換し 64 文字まで、なければ "-")・行数を監査ログに残す"""
    assert lookup(env, "transactions", username="sample_player_01", headers=STAFF).status_code == 200
    assert audit_msgs(audit)[-1] == "lookup=transactions target=sample_player_01 by=9003 rows=1"
    assert lookup(env, "subscriptions", username="sample_player_04", headers={"User-Role": "CS"}).status_code == 200
    assert audit_msgs(audit)[-1] == "lookup=subscriptions target=sample_player_04 by=- rows=0"
    assert lookup(env, "trophies", headers={"User-Role": "CS", "User-Id": "a\nb"}).status_code == 200
    assert audit_msgs(audit)[-1] == "lookup=trophies target=sample_player_01 by=a b rows=1"
    assert lookup(env, "trophies", headers={"User-Role": "CS", "User-Id": "u" * 100}).status_code == 200
    assert audit_msgs(audit)[-1] == f"lookup=trophies target=sample_player_01 by={'u' * 64} rows=1"
    n = len(audit_msgs(audit))
    assert lookup(env, "trophies", headers=PLAYER4).status_code == 403          # 失敗は「成功したとき」ではない
    assert lookup(env, "nothing", headers=STAFF).status_code == 404
    assert len(audit_msgs(audit)) == n


def test_rule_13(env):
    """定型照会の応答で、金額が整数値のときは小数部なしで、日時は分までの ISO 形式で返す"""
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " VALUES (1, 2, 9000, 'JPY', 'wallet', 'failed', '2026-01-05 08:07:09.123+09')")
    b = lookup(env, "transactions", username="sample_player_01").json()
    assert sorted(str(r[2]) for r in b["rows"]) == ["8980", "9000"]
    iso_minutes = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)?")
    for r in b["rows"]:
        assert iso_minutes.fullmatch(r[6]), r[6]
    b = lookup(env, "entitlements", username="sample_player_02").json()
    assert iso_minutes.fullmatch(b["rows"][0][3]) and iso_minutes.fullmatch(b["rows"][0][4])


def test_rule_14(env):
    """照会結果を文章にするとき、値が NULL の項目は「なし」と表示する"""
    b = lookup(env, "entitlements", username="sample_player_01").json()      # 取消日時が NULL、無料配布は決済の状態が NULL
    text = render(CATALOG["entitlements"], "sample_player_01", None, b)
    assert "取消日時: なし" in text and "決済の状態: なし" in text
    assert "None" not in text and "null" not in text
    text = render(CATALOG["subscriptions"], "u", None, {"found": True, "rows": [["p", "active", "2026-03-01", None, True]], "truncated": False})
    assert "終了日: なし" in text


def test_rule_15(env):
    """照会結果を文章にするとき、プレイヤーが未登録なら「登録されていません」とだけ表示し、0 件なら「該当するデータはありません」と表示する"""
    b = lookup(env, "transactions", username="no_such_user").json()
    text = render(CATALOG["transactions"], "no_such_user", None, b)
    assert "登録されていません" in text
    assert "該当するデータはありません" not in text and "件数" not in text
    b = lookup(env, "subscriptions", username="sample_player_04").json()
    assert b["found"] is True and b["rows"] == []
    text = render(CATALOG["subscriptions"], "sample_player_04", None, b)
    assert "該当するデータはありません" in text and "登録されていません" not in text


def test_rule_16(env):
    """照会結果を文章にするとき、truncated が真なら「新しい順に一部だけを表示」している旨を付ける"""
    new_player(env, 500, "many_tx")
    execute(env, "INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at)"
                 " SELECT 500, 1, g, 'JPY', 'wallet', 'failed', timestamptz '2026-01-01 00:00+09' + g * interval '1 hour'"
                 " FROM generate_series(1, 60) g")
    b = lookup(env, "transactions", username="many_tx").json()
    assert b["truncated"] is True
    assert "新しい順に一部だけを表示" in render(CATALOG["transactions"], "many_tx", None, b)
    b = lookup(env, "transactions", username="sample_player_01").json()
    assert "一部だけ" not in render(CATALOG["transactions"], "sample_player_01", None, b)


def test_rule_17(env):
    """通報の一覧・詳細・判定を呼んだ利用者の User-Role に CS も ADMIN も含まれないとき、403 になる"""
    body = {"decision": "dismissed", "resolution": None, "note": NOTE}
    for h in (PLAYER4, {}, {"User-Role": "HR", "User-Id": "9003"}, {"User-Id": "9003"}):
        assert env.player.get("/api/player/reports", headers=h).status_code == 403
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 403
        assert env.player.post("/api/player/reports/4/decision", json=body, headers=h).status_code == 403
    assert report_row(env, 4)[0] == "open"
    for h in (STAFF, ADMIN):
        assert env.player.get("/api/player/reports", headers=h).status_code == 200
        assert env.player.get("/api/player/reports/4", headers=h).status_code == 200


def test_rule_18(env):
    """通報一覧の status が open・reviewing・actioned・dismissed 以外のとき、422 になる"""
    for s in ("closed", "OPEN", "all", "", "pending"):
        assert env.player.get("/api/player/reports", params={"status": s}, headers=STAFF).status_code == 422, s
    for s in ("open", "reviewing", "actioned", "dismissed"):
        assert env.player.get("/api/player/reports", params={"status": s}, headers=STAFF).status_code == 200


def test_rule_19(env):
    """通報一覧で status を指定しないとき、open の通報を返す"""
    add_report(env, 201, status="reviewing")
    add_report(env, 202, status="open")
    b = env.player.get("/api/player/reports", headers=STAFF).json()
    assert sorted(r["id"] for r in b["reports"]) == [4, 202]
    assert {r["status"] for r in b["reports"]} == {"open"}


def test_rule_20(env):
    """通報一覧の limit は 1〜200 に丸められ、指定がなければ 50 件になる"""
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, created_at)"
                 " SELECT 1, 2, 'spam', 'open', timestamptz '2026-01-01 00:00+09' + g * interval '1 minute' FROM generate_series(1, 250) g")

    def n(**params):
        r = env.player.get("/api/player/reports", params=params, headers=STAFF)
        assert r.status_code == 200, params
        return len(r.json()["reports"])

    assert n() == 50
    assert n(limit=0) == 1 and n(limit=-10) == 1 and n(limit=1) == 1
    assert n(limit=7) == 7 and n(limit=200) == 200
    assert n(limit=201) == 200 and n(limit=100000) == 200


def test_rule_21(env):
    """通報一覧は created_at の古い順(同時刻は id 順)で返る"""
    add_report(env, 204, created="2026-01-01 10:00+09")
    add_report(env, 201, created="2026-01-03 10:00+09")
    add_report(env, 203, created="2026-01-02 10:00+09")
    add_report(env, 202, created="2026-01-01 10:00+09")
    add_report(env, 205, created="2026-07-01 10:00+09")
    b = env.player.get("/api/player/reports", headers=STAFF).json()
    assert [r["id"] for r in b["reports"]] == [202, 204, 203, 201, 4, 205]


def test_rule_22(env):
    """通報詳細で report_id の通報が存在しないとき、404 になる"""
    assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
    assert env.player.get("/api/player/reports/4", headers=STAFF).status_code == 200


def test_rule_23(env):
    """通報詳細には、同じ被通報者に対する他の通報(自分自身を除く)を新しい順に最大 50 件 prior として付ける"""
    # 被通報者 4 に対して、通報 4(2026-06-18)のほかに 55 件。状態はいろいろ。
    execute(env, "INSERT INTO player.reports (id, reporter_id, reported_id, reason, status, created_at, reviewed_at)"
                 " SELECT 1000 + g, 1, 4, 'spam', CASE WHEN mod(g, 3) = 0 THEN 'dismissed' ELSE 'open' END,"
                 " timestamptz '2026-01-01 00:00+09' + g * interval '1 day',"
                 " CASE WHEN mod(g, 3) = 0 THEN timestamptz '2026-12-01 00:00+09' END FROM generate_series(1, 55) g")
    add_report(env, 2000, reported=2, reporter=1)              # 別の被通報者 — 含まれない
    b = env.player.get("/api/player/reports/4", headers=STAFF).json()
    ids = [p["id"] for p in b["prior"]]
    assert len(ids) == 50 and 4 not in ids and 2000 not in ids
    assert ids == [1000 + g for g in range(55, 5, -1)]
    # 途中の 1 件を見たときは、自分以外で新しい順 — 通報 4 が先頭に来る
    b = env.player.get("/api/player/reports/1010", headers=STAFF).json()
    ids = [p["id"] for p in b["prior"]]
    assert 1010 not in ids and len(ids) == 50 and ids[0] == 4 and ids[1] == 1055
    # 他に通報がなければ空
    assert env.player.get("/api/player/reports/2000", headers=STAFF).json()["prior"] == []


def test_rule_24(env):
    """通報の応答では通報者・被通報者を username で返し、被通報者の内部 id(reported_id)は返さない"""
    new_player(env, 8884321, "reported_big_id")
    new_player(env, 8885432, "reporter_big_id")
    add_report(env, 300, reported=8884321, reporter=8885432)
    keys = {"id", "reason", "detail", "status", "createdAt", "title", "resolution", "resolutionNote", "reviewedAt", "reviewedBy",
            "reporter", "reported"}
    r = env.player.get("/api/player/reports", headers=STAFF)
    item = next(x for x in r.json()["reports"] if x["id"] == 300)
    assert item["reporter"] == "reporter_big_id" and item["reported"] == "reported_big_id"
    assert set(item) == keys
    assert "8884321" not in r.text and "8885432" not in r.text
    r = env.player.get("/api/player/reports/300", headers=STAFF)
    d = r.json()
    assert d["reporter"] == "reporter_big_id" and d["reported"] == "reported_big_id"
    assert set(d) == keys | {"prior"}
    assert "8884321" not in r.text and "8885432" not in r.text


def test_rule_25(env):
    """通報詳細の prior には id・reason・status・resolution・createdAt だけを含め、通報本文や通報者は含めない"""
    add_report(env, 300, reported=3, reporter=4, detail="新しい通報の本文")
    r = env.player.get("/api/player/reports/300", headers=STAFF)
    prior = r.json()["prior"]
    assert sorted(p["id"] for p in prior) == [1, 2]
    for p in prior:
        assert set(p) == {"id", "reason", "status", "resolution", "createdAt"}
    text = __import__("json").dumps(prior, ensure_ascii=False)
    for secret in ("壁をすり抜けて", "暴言", "sample_player_01", "sample_player_02", "走行ログ"):
        assert secret not in text


def test_rule_26(env, audit):
    """通報詳細を返したとき、通報番号と User-Id(改行を空白に置換し 64 文字まで)を監査ログに残す"""
    assert env.player.get("/api/player/reports/4", headers=STAFF).status_code == 200
    assert audit_msgs(audit)[-1] == "report=4 by=9003"
    assert env.player.get("/api/player/reports/2", headers={"User-Role": "CS", "User-Id": "x\ny"}).status_code == 200
    assert audit_msgs(audit)[-1] == "report=2 by=x y"
    assert env.player.get("/api/player/reports/2", headers={"User-Role": "CS", "User-Id": "z" * 90}).status_code == 200
    assert audit_msgs(audit)[-1] == "report=2 by=" + "z" * 64
    n = len(audit_msgs(audit))
    assert env.player.get("/api/player/reports/999999", headers=STAFF).status_code == 404
    assert len(audit_msgs(audit)) == n


def test_rule_27(env, audit):
    """通報一覧の取得は監査ログに残さない"""
    for s in ("open", "actioned", "dismissed", "reviewing"):
        r = env.player.get("/api/player/reports", params={"status": s}, headers=STAFF)
        assert r.status_code == 200
    assert len(env.player.get("/api/player/reports", params={"status": "actioned"}, headers=STAFF).json()["reports"]) == 2
    assert audit_msgs(audit) == []


def test_rule_28(env):
    """通報の判定で User-Id が数字だけでないとき、400 になる"""
    body = {"decision": "dismissed", "resolution": None, "note": NOTE}
    for uid in ("abc", "12a", "9003x", "-1", "9 3", "1.5"):
        r = env.player.post("/api/player/reports/4/decision", json=body, headers={"User-Role": "CS", "User-Id": uid})
        assert r.status_code == 400, uid
    assert env.player.post("/api/player/reports/4/decision", json=body, headers={"User-Role": "CS"}).status_code == 400
    assert report_row(env, 4)[0] == "open"
    assert env.player.post("/api/player/reports/4/decision", json=body, headers=STAFF).status_code == 200


def test_rule_29(env):
    """通報の判定の decision が actioned でも dismissed でもないとき、リクエストは受け付けられない"""
    for d in ("reviewing", "open", "", "ACTIONED", "insufficient", "actioned2"):
        r = env.player.post("/api/player/reports/4/decision", json={"decision": d, "resolution": None, "note": NOTE}, headers=STAFF)
        assert r.status_code == 422, d
    r = env.player.post("/api/player/reports/4/decision", json={"resolution": None, "note": NOTE}, headers=STAFF)
    assert r.status_code == 422
    assert report_row(env, 4)[0] == "open"


def test_rule_30(env):
    """通報の判定の note が 10 文字未満または 2000 文字超のとき、リクエストは受け付けられない"""
    add_report(env, 201)

    def post(rid, note):
        return env.player.post(f"/api/player/reports/{rid}/decision", json={"decision": "dismissed", "resolution": None, "note": note},
                               headers=STAFF)

    assert post(4, "あ" * 9).status_code == 422
    assert post(4, "").status_code == 422
    assert post(4, "あ" * 2001).status_code == 422
    assert report_row(env, 4)[0] == "open"
    assert post(4, "あ" * 10).status_code == 200
    assert post(201, "あ" * 2000).status_code == 200


def test_rule_31(env):
    """decision が actioned なのに resolution がないとき、422 になる"""
    r = env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "resolution": None, "note": NOTE}, headers=STAFF)
    assert r.status_code == 422
    r = env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "note": NOTE}, headers=STAFF)
    assert r.status_code == 422
    assert report_row(env, 4)[0] == "open"


def test_rule_32(env):
    """decision が dismissed なのに resolution があるとき、422 になる"""
    for res in ("warning", "permanent_ban", "none"):
        r = env.player.post("/api/player/reports/4/decision", json={"decision": "dismissed", "resolution": res, "note": NOTE}, headers=STAFF)
        assert r.status_code == 422, res
    assert report_row(env, 4)[0] == "open"


def test_rule_33(env):
    """resolution が warning・7day_suspension・30day_suspension・permanent_ban 以外のとき、422 になる"""
    for res in ("ban", "none", "WARNING", "14day_suspension", ""):
        r = env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "resolution": res, "note": NOTE}, headers=STAFF)
        assert r.status_code == 422, res
    assert report_row(env, 4)[0] == "open"
    for i, res in enumerate(("warning", "7day_suspension", "30day_suspension", "permanent_ban")):
        add_report(env, 210 + i)
        r = env.player.post(f"/api/player/reports/{210 + i}/decision", json={"decision": "actioned", "resolution": res, "note": NOTE}, headers=STAFF)
        assert r.status_code == 200, res


def test_rule_34(env):
    """通報の status が open または reviewing のとき、判定により status は actioned または dismissed になり、resolution・resolution_note(前後の空白を除く)・reviewed_by(User-Id)・reviewed_at(現在時刻)が書かれる"""
    add_report(env, 201, status="reviewing")
    add_report(env, 202, status="open")
    add_report(env, 203, status="reviewing")
    cases = ((4, "actioned", "7day_suspension"), (201, "actioned", "warning"), (202, "dismissed", None), (203, "dismissed", None))
    for rid, decision, res in cases:
        r = env.player.post(f"/api/player/reports/{rid}/decision",
                            json={"decision": decision, "resolution": res, "note": f"  \n判定の根拠 {rid} を書いた。 \n "}, headers=STAFF)
        assert r.status_code == 200, rid
        assert r.json() == {"id": rid, "status": decision, "resolution": res}
        status, resolution, note, by, at, *_ = report_row(env, rid)
        assert (status, resolution, note, by) == (decision, res, f"判定の根拠 {rid} を書いた。", 9003)
        assert at is not None
        assert rows(env, "SELECT abs(extract(epoch FROM now() - reviewed_at)) < 30 FROM player.reports WHERE id = %s", rid)[0][0]


def test_rule_35(env):
    """通報がすでに actioned または dismissed のとき、判定は 409 になり内容は上書きされない"""
    for rid in (1, 2, 3):
        before = report_row(env, rid)
        for decision, res in (("dismissed", None), ("actioned", "permanent_ban")):
            r = env.player.post(f"/api/player/reports/{rid}/decision", json={"decision": decision, "resolution": res, "note": NOTE}, headers=STAFF)
            assert r.status_code == 409, (rid, decision)
        assert report_row(env, rid) == before
    # 判定したばかりの通報をもう一度判定しても同じ
    assert env.player.post("/api/player/reports/4/decision", json={"decision": "dismissed", "resolution": None, "note": NOTE}, headers=STAFF).status_code == 200
    before = report_row(env, 4)
    r = env.player.post("/api/player/reports/4/decision", json={"decision": "actioned", "resolution": "warning", "note": NOTE + "2"}, headers=ADMIN)
    assert r.status_code == 409 and report_row(env, 4) == before


def test_rule_36(env):
    """判定の対象の通報が存在しないとき、404 になる"""
    r = env.player.post("/api/player/reports/999999/decision", json={"decision": "dismissed", "resolution": None, "note": NOTE}, headers=STAFF)
    assert r.status_code == 404


def test_rule_37(env, audit):
    """通報の判定が成功したとき、通報番号・status・resolution・User-Id を監査ログに残す(失敗時は残さない)"""
    def post(rid, decision, res, headers=STAFF, note=NOTE):
        return env.player.post(f"/api/player/reports/{rid}/decision", json={"decision": decision, "resolution": res, "note": note}, headers=headers)

    assert post(1, "dismissed", None).status_code == 409
    assert post(999999, "dismissed", None).status_code == 404
    assert post(4, "actioned", None).status_code == 422
    assert post(4, "dismissed", None, note="短い").status_code == 422
    assert post(4, "dismissed", None, headers={"User-Role": "CS", "User-Id": "abc"}).status_code == 400
    assert post(4, "dismissed", None, headers=PLAYER4).status_code == 403
    assert [m for m in audit_msgs(audit) if m.startswith("decision")] == []
    assert post(4, "actioned", "warning").status_code == 200
    assert [m for m in audit_msgs(audit) if m.startswith("decision")] == ["decision report=4 status=actioned resolution=warning by=9003"]


def test_rule_38(env):
    """通報では通報者と被通報者が同じであってはならない"""
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 1, 'spam', 'open')")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reported_id = reporter_id WHERE id = 4")
    execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', 'open')")


def test_rule_39(env):
    """通報の status は open・reviewing・actioned・dismissed のいずれかでなければならない"""
    for s in ("closed", "OPEN", "pending", ""):
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", s)
    with pytest.raises(psycopg.errors.NotNullViolation):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', NULL)")
    for s in ("open", "reviewing"):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", s)
    for s in ("actioned", "dismissed"):
        execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, now())", s)


def test_rule_40(env):
    """通報の status が actioned または dismissed であることと reviewed_at が入っていることは常に一致する"""
    for s in ("actioned", "dismissed"):
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status) VALUES (1, 2, 'spam', %s)", s)
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "UPDATE player.reports SET status = %s WHERE id = 4", s)
    for s in ("open", "reviewing"):
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "INSERT INTO player.reports (reporter_id, reported_id, reason, status, reviewed_at) VALUES (1, 2, 'spam', %s, now())", s)
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(env, "UPDATE player.reports SET status = %s WHERE id = 1", s)
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reviewed_at = NULL WHERE id = 1")
    with pytest.raises(psycopg.errors.CheckViolation):
        execute(env, "UPDATE player.reports SET reviewed_at = now() WHERE id = 4")
    # API の判定を通した後も一致している
    env.player.post("/api/player/reports/4/decision", json={"decision": "dismissed", "resolution": None, "note": NOTE}, headers=STAFF)
    assert rows(env, "SELECT count(*) FROM player.reports WHERE (status IN ('actioned', 'dismissed')) <> (reviewed_at IS NOT NULL)")[0][0] == 0
