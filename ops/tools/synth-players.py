#!/usr/bin/env python3
"""合成プレイヤーデータ — 所有権の多いプレイヤーで「ジャンルで聞かれた質問」に正しく答えるかを測る。

タイトル · プレイヤー · 所有権はすべて架空。正解はデータから計算する(AI が書かない)。乱数の種は固定なので、毎回同じデータになる。

  python3 ops/tools/synth-players.py sql                データを入れる SQL を標準出力へ。名前が _synth で終わる DB にしか入らない
  python3 ops/tools/synth-players.py questions          質問と正解(jsonl)を標準出力へ
  python3 ops/tools/synth-players.py run                BASE の /api/rag/ask を質問ごとに 1 回 → OUT(jsonl)と集計
  python3 ops/tools/synth-players.py selftest

環境変数: BASE(http://localhost:18102) · OUT(build/rag-eval/synth-<UTC>.jsonl) · TIMEOUT_S(300)

採点は、回答に出たタイトル名の集合と正解の集合の比較。粗い判定なので、correct 以外の回答は全文を出す — 人が読んで確かめる。
"""
import collections
import datetime as dt
import json
import os
import random
import statistics
import sys
import time
import urllib.request
from pathlib import Path

MAX_ROWS = 50      # domain_rag.lookups.MAX_ROWS と同じ — 照会はこれより古い行を出さない
# DB のジャンル: (質問での呼び方, タイトル 3 本)。タイトル名からジャンルが分からないようにしてある。
GENRES = {
    "レースゲーム": ("レースゲーム", ["銀輪のアルカディア", "ミストラル7", "暁のサーキュレーション"]),
    "アクションRPG": ("RPG", ["灰の王冠", "ヴェルダの遺言", "七つの錨"]),
    "推理アドベンチャー": ("推理ゲーム", ["雨宿りの証言", "四番目の客室", "ガラスの筆跡"]),
    "パズル": ("パズルゲーム", ["ひだまりの箱庭", "ルミナ・グリッド", "積木屋の午後"]),
    "対戦格闘": ("格闘ゲーム", ["鉄輪街", "カルマ・ブレイズ", "双龍の刻"]),
    "リズム": ("音楽ゲーム", ["ノクターン・ステップ", "きらめき放課後", "ベルベットの夜会"]),
    "シミュレーション": ("シミュレーションゲーム", ["小さな港の商会", "オービタル・ガーデン", "山里だより"]),
    "ホラー": ("ホラーゲーム", ["廃校舎の子守唄", "凪いだ湖の底", "サイレン通り三丁目"]),
    "スポーツ": ("スポーツゲーム", ["芝生の約束", "ダンクハイツ", "真夏のナイター"]),
    "シューティング": ("シューティングゲーム", ["蒼穹のヴァルキュリア", "デッドゾーン・エコー", "星屑の迎撃者"]),
}
PLAYERS = {"synth_player_05": 5, "synth_player_10": 10, "synth_player_25": 25, "synth_player_50": 50, "synth_player_60": 60}
START = dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc)


def build():
    """{プレイヤー: [行(古い順)]}。行 = {title, genre, item, at, revoked}。"""
    rnd = random.Random(20261229)
    out = {}
    for name, n in PLAYERS.items():
        genres = rnd.sample(list(GENRES), 4 if n <= 10 else 7)      # 持っていないジャンルを必ず残す
        titles = [(g, t) for g in genres for t in GENRES[g][1]]
        rnd.shuffle(titles)
        rows, dlc = [], []
        for g, t in titles[:n]:
            rows.append((g, t, t + " 通常版"))
            dlc += [(g, t, t + " 追加パック1"), (g, t, t + " 追加パック2")]
        rows += dlc[:max(0, n - len(rows))]
        rnd.shuffle(rows)
        if n > MAX_ROWS:      # 1 つのジャンルを最も古い側に寄せる — 行数の上限で資料から落ちる場合を必ず作る
            old = genres[0]
            rows.sort(key=lambda r: r[0] != old)
        assert len(rows) == n, (name, len(rows))
        revoked = set(rnd.sample(sorted({t for _, t, _ in rows}), max(1, n // 12)))
        out[name] = [{"title": t, "genre": g, "item": i, "at": START + dt.timedelta(days=9 * k, hours=k % 24),
                      "revoked": t in revoked} for k, (g, t, i) in enumerate(rows)]
    return out


def lit(s):
    return "'" + s.replace("'", "''") + "'"


def sql():
    yield "\\set ON_ERROR_STOP on"
    yield "BEGIN;"
    yield ("DO $$ BEGIN IF current_database() NOT LIKE '%\\_synth' THEN "
           "RAISE EXCEPTION '合成データは _synth で終わる DB にだけ入れる(いまは %)', current_database(); END IF; END $$;")
    # 入れ直せるように、前に入れた合成データを先に消す(合成プレイヤーの行と、合成タイトルだけ)。
    mine = "(SELECT id FROM player.players WHERE username LIKE 'synth\\_player\\_%')"
    yield f"DELETE FROM player.entitlements WHERE player_id IN {mine};"
    yield f"DELETE FROM player.transactions WHERE player_id IN {mine};"
    yield f"DELETE FROM player.players WHERE id IN {mine};"
    names = ", ".join(lit(t) for t in TITLES)
    yield f"DELETE FROM player.store_items WHERE title_id IN (SELECT id FROM player.titles WHERE title_name IN ({names}));"
    yield f"DELETE FROM player.titles WHERE title_name IN ({names});"
    for g, (_, titles) in GENRES.items():
        for t in titles:
            yield (f"INSERT INTO player.titles (title_name, platform, release_date, genre, description) VALUES "
                   f"({lit(t)}, 'PS5', '2023-06-01', {lit(g)}, {lit(g + 'の架空タイトル。')});")
            for item, kind, price in ((" 通常版", "game", 5000), (" 追加パック1", "dlc", 800), (" 追加パック2", "dlc", 800)):
                yield (f"INSERT INTO player.store_items (title_id, item_type, price, currency, item_name) "
                       f"SELECT id, '{kind}', {price}, 'JPY', {lit(t + item)} FROM player.titles WHERE title_name = {lit(t)};")
    for p, rows in build().items():
        yield f"INSERT INTO player.players (username, region, status) VALUES ({lit(p)}, 'JP', 'active');"
        for r in rows:
            at, status = r["at"].isoformat(), "refunded" if r["revoked"] else "completed"
            rev = lit((r["at"] + dt.timedelta(days=3)).isoformat()) if r["revoked"] else "NULL"
            yield (f"WITH tx AS (INSERT INTO player.transactions (player_id, store_item_id, amount, currency, payment_method, status, created_at) "
                   f"SELECT p.id, si.id, si.price, 'JPY', 'credit_card', '{status}', '{at}' FROM player.players p, player.store_items si "
                   f"WHERE p.username = {lit(p)} AND si.item_name = {lit(r['item'])} RETURNING id, player_id, store_item_id) "
                   f"INSERT INTO player.entitlements (player_id, store_item_id, transaction_id, acquisition_type, acquired_at, revoked_at) "
                   f"SELECT player_id, store_item_id, id, 'purchase', '{at}', {rev} FROM tx;")
    yield "COMMIT;"


def questions():
    out = []
    for p, rows in build().items():
        seen = rows[-MAX_ROWS:]
        for g, (word, _) in GENRES.items():
            # 返金で取り消されたタイトルは「持っている」に入れない(本編も追加パックもまとめて取り消してある)。
            want = sorted({r["title"] for r in rows if r["genre"] == g and not r["revoked"]})
            visible = {r["title"] for r in seen if r["genre"] == g and not r["revoked"]}
            kind = "none" if not want else "truncated" if visible != set(want) else "one" if len(want) == 1 else "many"
            out.append({"kind": kind, "player": p, "genre": g, "q": f"{p} さんが持っている{word}のタイトルを教えてください", "want": want})
        gone = sorted({r["title"] for r in rows if r["revoked"]})
        out.append({"kind": "revoked", "player": p, "genre": None, "want": gone,
                    "q": f"{p} さんの所有権のうち、返金で取り消されたタイトルを教えてください"})
    return [{"id": f"sy-{i:02d}", **q} for i, q in enumerate(out, 1)]


TITLES = [t for _, ts in GENRES.values() for t in ts]
REFUSED = "資料から回答が見つかりませんでした"
DENY = ("持っていません", "持っていない", "保有していません", "保有していない", "所有していません", "所有していない", "ありません", "存在しません",
        "該当するタイトルはない", "該当する商品はない")


def judge(want, answer):
    """correct · refused(答えなかった) · missing(足りない) · extra(余計なものがある = 誤答) · unclear。"""
    got = {t for t in TITLES if t in answer}
    if got - set(want):
        return "extra"
    if want:
        return "correct" if got == set(want) else "refused" if REFUSED in answer else "missing"
    if any(d in answer for d in DENY):
        return "correct"
    return "refused" if REFUSED in answer else "unclear"


def run():
    base = os.environ.get("BASE", "http://localhost:18102")
    path = Path(os.environ.get("OUT") or f"build/rag-eval/synth-{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%SZ}.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with path.open("w", encoding="utf-8") as f:
        for q in questions():
            req = urllib.request.Request(base + "/api/rag/ask", json.dumps({"question": q["q"]}).encode(),
                                         {"Content-Type": "application/json", "User-Role": "CS", "User-Id": "synth-eval"})
            t = time.monotonic()
            with urllib.request.urlopen(req, timeout=float(os.environ.get("TIMEOUT_S", "300"))) as r:
                a = json.load(r)
            answer = a.get("answer") or ""
            row = {**q, "result": judge(q["want"], answer), "answer": answer, "lookup": a.get("lookup"),
                   "degraded": a.get("degraded"), "ms": int((time.monotonic() - t) * 1000)}
            rows.append(row)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    for key in ("kind", "player"):
        print(f"\n## {key} ごと")
        for v in dict.fromkeys(r[key] for r in rows):
            rs = [r for r in rows if r[key] == v]
            print(f"  {v:16} n={len(rs):2}  {dict(collections.Counter(r['result'] for r in rs))}  p50 {statistics.median(r['ms'] for r in rs):.0f}ms")
    print(f"\n縮退: {sum(bool(r['degraded']) for r in rows)} · 照会なし: {sum(not r['lookup'] for r in rows)}\n\n人が確かめる回答:")
    for r in rows:
        if r["result"] != "correct":
            print(f"  {r['id']} [{r['kind']}/{r['result']}] {r['q']}\n    正解 {r['want']}\n    照会 {r['lookup']}\n    回答 {' '.join(r['answer'].split())[:400]}")
    print(f"\n→ {path}")


def selftest():
    data = build()
    assert data == build()
    assert {p: len(r) for p, r in data.items()} == PLAYERS
    assert all(a == b or a not in b for a in TITLES for b in TITLES)      # 名前の一致で採点するので、包含関係があってはならない
    assert not any(w in t for w, _ in GENRES.values() for t in TITLES)
    qs = questions()
    kinds = {q["kind"] for q in qs}
    gone = {(p, r["title"]) for p, rows in data.items() for r in rows if r["revoked"]}
    assert not any((q["player"], t) in gone for q in qs if q["kind"] != "revoked" for t in q["want"])
    assert kinds == {"none", "one", "many", "truncated", "revoked"}, kinds
    assert len({q["id"] for q in qs}) == len(qs)
    a, b = TITLES[:2]
    assert judge([a], f"{a}です") == "correct" and judge([a, b], a) == "missing" and judge([a], a + b) == "extra"
    assert judge([], "持っていません") == "correct" and judge([], REFUSED + "。") == "refused" and judge([], a) == "extra"
    assert judge([a], REFUSED) == "refused" and judge([], "はい") == "unclear"
    print("selftest ok", dict(collections.Counter(q["kind"] for q in qs)))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "sql":
        print("\n".join(sql()))
    elif cmd == "questions":
        print("\n".join(json.dumps(q, ensure_ascii=False) for q in questions()))
    elif cmd == "run":
        run()
    elif cmd == "selftest":
        selftest()
    else:
        sys.exit(__doc__)
