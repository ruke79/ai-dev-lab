#!/usr/bin/env python3
"""入金消込の合成データ生成器 — 正解つき。外部パッケージなし。

名義の崩し方は、正規化ルール(normalize.py / rules.py)を書く前にここで固定した。
ルールの都合でこのファイルを変えない。変えたら VERSION を上げ、結果を取り直す。

  python3 gen.py dev  > dev.json     # 開発用(しきい値の調整に使う)
  python3 gen.py eval > eval.json    # 評価用(調整に使わない)

会社名・人名は語の組み合わせで作った架空のもの。構成比はすべて仮定であり、実際の企業の統計ではない。
"""
from __future__ import annotations

import json
import random
import sys
import unicodedata

VERSION = 1
SPLITS = {"dev": {"seed": 101, "parties": 600}, "eval": {"seed": 202, "parties": 1900},
          # 1 回目の測定で eval を見たので、以後 eval は開発用に回し、2 回目の測定はこれで行う
          "eval2": {"seed": 303, "parties": 1900},
          # 2 回目の測定で eval2 も見たので、3 回目はこれで行う
          "eval3": {"seed": 404, "parties": 1900},
          # 3 回目の測定で eval3 も見たので、4 回目はこれで行う
          "eval4": {"seed": 505, "parties": 1900}}
# 4 回目の測定で eval4 も見た。5 回目は 1 回の結果で合否を決めず、20 個の seed で測る
EVAL5 = [f"eval5-{i:02d}" for i in range(1, 21)]
SPLITS |= {name: {"seed": 1000 + i, "parties": 1900} for i, name in enumerate(EVAL5, 1)}
MONTHS = 3

# --- 仮定した構成比 ---------------------------------------------------------
CAUSES = {  # 請求先ごとの「振込名義の癖」
    "exact": 0.62, "notation": 0.14, "branch": 0.04, "abbrev": 0.04, "truncate": 0.02, "latin": 0.04,
    "reading": 0.03, "tradename_in_master": 0.02, "tradename_unknown": 0.02, "representative": 0.03,
}
P_KNOWN_ALIAS = 0.4     # 癖のある名義が、すでに名義マスタに登録されている割合
P_NAME_CHANGE = 0.05    # その月だけ別の名義で振り込む割合
P_SKIP = 0.05           # その月に入金がない割合(翌月に繰越が生まれる)
P_NONE = 0.035          # 請求先マスタに該当がない入金の割合(対 通常の入金)
P_FIXED_AMOUNT = 0.12   # 毎月同じ定額の請求先(同額の請求が多数できる)
P_TWIN = 0.015          # 既存の請求先と同じ商号を持つ別会社の割合
PAY_KINDS = {"full": 0.84, "fee": 0.08, "current_only": 0.03, "partial": 0.03, "over": 0.02}
# 条件。basic は上の値のまま。hard は金額が手がかりになりにくい場合(定額の請求と、金額の合わない入金を増やす)
SCENARIOS = {
    "basic": {"fixed": P_FIXED_AMOUNT, "pay": PAY_KINDS},
    "hard": {"fixed": 0.40, "pay": {"full": 0.60, "fee": 0.10, "current_only": 0.05, "partial": 0.20, "over": 0.05}},
}
FEES = [110, 145, 165, 220, 330, 440, 550, 660, 770, 880]
FIXED = [33000, 55000, 88000, 110000, 165000, 220000]

# --- 語彙 (表記, 読み, 別の読み) -------------------------------------------
STEMS = [
    ("山田", "ヤマダ", None), ("田中", "タナカ", None), ("佐藤", "サトウ", None), ("高橋", "タカハシ", None),
    ("東", "アズマ", "ヒガシ"), ("角田", "カクタ", "ツノダ"), ("新谷", "シンタニ", "アラヤ"), ("河野", "コウノ", "カワノ"),
    ("上村", "ウエムラ", "カミムラ"), ("菅野", "カンノ", "スガノ"), ("熊谷", "クマガイ", "クマガヤ"), ("長田", "オサダ", "ナガタ"),
    ("中谷", "ナカタニ", "ナカヤ"), ("小山", "コヤマ", "オヤマ"), ("山崎", "ヤマザキ", "ヤマサキ"), ("中島", "ナカジマ", "ナカシマ"),
    ("米田", "ヨネダ", "マイタ"), ("羽生", "ハブ", "ハニュウ"), ("神谷", "カミヤ", "カミタニ"), ("土屋", "ツチヤ", None),
    ("日向", "ヒナタ", "ヒュウガ"), ("三田", "ミタ", "サンダ"), ("水上", "ミズカミ", "ミナカミ"), ("金城", "キンジョウ", "カネシロ"),
    ("大石", "オオイシ", None), ("青木", "アオキ", None), ("石井", "イシイ", None), ("井上", "イノウエ", None),
    ("加藤", "カトウ", None), ("木村", "キムラ", None), ("清水", "シミズ", None), ("鈴木", "スズキ", None),
    ("西村", "ニシムラ", None), ("橋本", "ハシモト", None), ("藤井", "フジイ", None), ("前田", "マエダ", None),
    ("松本", "マツモト", None), ("宮本", "ミヤモト", None), ("森", "モリ", None), ("吉田", "ヨシダ", None),
    ("若葉", "ワカバ", None), ("朝日野", "アサヒノ", None), ("北斗", "ホクト", None), ("双葉", "フタバ", None),
    ("緑葉", "リョクヨウ", "ミドリバ"), ("白川", "シラカワ", None), ("黒田", "クロダ", None), ("桜井", "サクライ", None),
    ("東都", "トウト", None), ("西海", "サイカイ", "ニシウミ"), ("南星", "ナンセイ", None), ("光栄", "コウエイ", None),
    ("大和", "ヤマト", "ダイワ"), ("富士見", "フジミ", None), ("松風", "マツカゼ", None), ("千歳", "チトセ", None),
    ("旭川", "アサヒカワ", None), ("中央", "チュウオウ", None), ("共栄", "キョウエイ", None), ("協和", "キョウワ", None),
    ("三光", "サンコウ", None), ("五輪", "ゴリン", None), ("八千代", "ヤチヨ", None), ("一心", "イッシン", None),
    ("鶴見", "ツルミ", None), ("亀井", "カメイ", None), ("岩田", "イワタ", None), ("竹内", "タケウチ", None),
    ("村上", "ムラカミ", None), ("近藤", "コンドウ", None), ("遠藤", "エンドウ", None), ("坂本", "サカモト", None),
    ("平野", "ヒラノ", None), ("小川", "オガワ", None), ("原田", "ハラダ", None), ("柴田", "シバタ", None),
]
SUFFIXES = [
    ("商事", "ショウジ"), ("商店", "ショウテン"), ("食品", "ショクヒン"), ("物産", "ブッサン"), ("産業", "サンギョウ"),
    ("工業", "コウギョウ"), ("製作所", "セイサクショ"), ("製菓", "セイカ"), ("水産", "スイサン"), ("青果", "セイカ"),
    ("酒店", "サケテン"), ("米穀", "ベイコク"), ("繊維", "センイ"), ("衣料", "イリョウ"), ("電機", "デンキ"),
    ("電気", "デンキ"), ("建設", "ケンセツ"), ("運輸", "ウンユ"), ("薬局", "ヤッキョク"), ("書店", "ショテン"),
    ("家具", "カグ"), ("紙業", "シギョウ"), ("化成", "カセイ"), ("金属", "キンゾク"), ("印刷", "インサツ"),
    ("通商", "ツウショウ"), ("興業", "コウギョウ"), ("実業", "ジツギョウ"), ("本店", "ホンテン"), ("フーズ", "フーズ"),
    ("マート", "マート"), ("サービス", "サービス"),
]
LATIN1 = [
    ("NEXT", "ネクスト"), ("GREEN", "グリーン"), ("BLUE", "ブルー"), ("SMART", "スマート"), ("FRESH", "フレッシュ"),
    ("GLOBAL", "グローバル"), ("UNITED", "ユナイテッド"), ("PRIME", "プライム"), ("ROYAL", "ロイヤル"), ("SUNNY", "サニー"),
    ("HAPPY", "ハッピー"), ("LUCKY", "ラッキー"), ("CROWN", "クラウン"), ("DIAMOND", "ダイヤモンド"), ("SILVER", "シルバー"),
    ("GOLDEN", "ゴールデン"), ("OCEAN", "オーシャン"), ("FOREST", "フォレスト"), ("RIVER", "リバー"), ("MOUNTAIN", "マウンテン"),
    ("EAST", "イースト"), ("WEST", "ウエスト"), ("NORTH", "ノース"), ("SOUTH", "サウス"), ("CENTRAL", "セントラル"),
    ("MODERN", "モダン"), ("CLASSIC", "クラシック"), ("NATURAL", "ナチュラル"), ("ORGANIC", "オーガニック"), ("DREAM", "ドリーム"),
]
LATIN2 = [
    ("STYLE", "スタイル"), ("FOODS", "フーズ"), ("TRADING", "トレーディング"), ("DESIGN", "デザイン"), ("WORKS", "ワークス"),
    ("PLANNING", "プランニング"), ("LINE", "ライン"), ("MARKET", "マーケット"), ("KITCHEN", "キッチン"), ("HOUSE", "ハウス"),
    ("FACTORY", "ファクトリー"), ("LOGISTICS", "ロジスティクス"), ("SYSTEM", "システム"), ("PARTNERS", "パートナーズ"),
    ("SPORTS", "スポーツ"), ("COSMETICS", "コスメティクス"), ("CREATE", "クリエイト"), ("LIFE", "ライフ"),
]
TRADE1 = ["ヒマワリ", "コトリ", "ツキノワ", "ハナマル", "ニコニコ", "マルフク", "タンポポ", "アオゾラ", "ホシノ", "カモメ",
          "キツツキ", "ドングリ", "イロハ", "オリーブ", "ポプラ", "モミジ", "スズラン", "フクロウ", "ナナイロ", "ユウヒ"]
TRADE2 = ["ストア", "マーケット", "ドラッグ", "キッチン", "ベーカリー", "カフェ", "ブックス", "ホーム", "スーパー", "デリ",
          "ショップ", "ヤ", "テイ", "ドウ", "クラブ"]
PLACES = ["トウキョウ", "オオサカ", "ナゴヤ", "フクオカ", "サッポロ", "センダイ", "ヨコハマ", "コウベ", "キョウト", "ヒロシマ"]
SURNAMES = ["ヤマダ", "タナカ", "サトウ", "スズキ", "タカハシ", "イトウ", "ワタナベ", "ナカムラ", "コバヤシ", "カトウ",
            "ヨシダ", "ササキ", "マツモト", "イノウエ", "キムラ", "ハヤシ", "シミズ", "モリ", "イケダ", "ハシモト"]
GIVEN = ["タロウ", "イチロウ", "ケンジ", "ヒロシ", "マコト", "アキラ", "サトシ", "ユウコ", "ケイコ", "ヨウコ", "ナオミ",
         "カズオ", "ミノル", "シゲル", "トモコ", "ショウタ", "リョウ", "ジュン", "マサル", "エミコ"]
CORP = {"株式会社": ("ｶ", "ｶﾌﾞｼｷｶﾞｲｼﾔ"), "有限会社": ("ﾕ", "ﾕｳｹﾞﾝｶﾞｲｼﾔ"), "合同会社": ("ﾄﾞ", "ｺﾞｳﾄﾞｳｶﾞｲｼﾔ")}

SMALL = str.maketrans("ァィゥェォッャュョヮ", "アイウエオツヤユヨワ")
_HALF = {unicodedata.normalize("NFKC", chr(c)): chr(c) for c in range(0xFF66, 0xFF9E)}


def half(s: str, *, keep_small: bool = False, long_mark: str = "-") -> str:
    """全角カナ → 半角カナ。全銀の文字集合に合わせ、既定では小書きを大きくし、長音を '-' にする。"""
    if not keep_small:
        s = s.translate(SMALL)
    out = []
    for ch in s:
        if ch == "ー":
            out.append(long_mark)
            continue
        for d in unicodedata.normalize("NFD", ch):
            out.append({"\u3099": "ﾞ", "\u309a": "ﾟ"}.get(d) or _HALF.get(d, d))
    return "".join(out)


def canonical(kana: str, corp: str, front: bool) -> str:
    mark = CORP[corp][0]
    return f"{mark}){half(kana)}" if front else f"{half(kana)}({mark}"


def pick(rng: random.Random, dist: dict):
    return rng.choices(list(dist), weights=list(dist.values()))[0]


def vocab(split: str):
    """商号を開発用と評価用に分ける。読みが同じもの(工業 / 興業 など)は同じ側に入れる。"""
    pairs = [("ja", s, x) for s in STEMS for x in SUFFIXES] + [("en", s, x) for s in LATIN1 for x in LATIN2]
    readings = sorted({s[1] + x[1] for _, s, x in pairs})
    random.Random(7).shuffle(readings)
    dev = set(readings[:len(readings) // 4])
    return [p for p in pairs if ((p[1][1] + p[2][1]) in dev) == (split == "dev")]


def make_parties(rng, split, n, p_fixed):
    pool = vocab(split)
    alt = [p for p in pool if p[0] == "ja" and p[1][2]]
    en = [p for p in pool if p[0] == "en"]
    used, parties = set(), []

    def draw(src):
        free = [p for p in src if (p[1][0], p[2][0]) not in used] or [p for p in pool if (p[1][0], p[2][0]) not in used]
        p = rng.choice(free) if free else rng.choice(pool)
        used.add((p[1][0], p[2][0]))
        return p

    for i in range(n):
        cause = pick(rng, CAUSES)
        corp, front = rng.choices(list(CORP), weights=[80, 15, 5])[0], rng.random() < 0.65
        kind, stem, suf = draw({"latin": en, "reading": alt}.get(cause, pool))
        # 候補が尽きて条件に合わない商号を引いたときは、癖なしにする
        if (cause == "latin" and kind != "en") or (cause == "reading" and not (kind == "ja" and stem[2])):
            cause = "exact"
        if parties and rng.random() < P_TWIN:
            twin = rng.choice(parties)
            kind, stem, suf = twin["_v"]
            cause = "exact"
        kana = stem[1] + suf[1]
        if kind == "en":
            # 商号の表記は英字のこともカナのこともある
            label = f"{stem[0]} {suf[0]}" if rng.random() < 0.5 else kana
        else:
            label = stem[0] + suf[0]
        p = {"code": f"B{i + 1:05d}", "name": f"{corp}{label}" if front else f"{label}{corp}", "name_kana": kana,
             "corp": corp, "front": front, "store_names": [], "aliases": [],
             "due_day": rng.choice([10, 20, 31, 31]), "_v": (kind, stem, suf), "_cause": cause,
             "_fixed": rng.choice(FIXED) if rng.random() < p_fixed else None,
             "_scale": rng.choice([30_000, 120_000, 500_000, 2_000_000])}
        p["_trade"] = rng.choice(TRADE1) + rng.choice(TRADE2)
        p["_rep"] = (rng.choice(SURNAMES), rng.choice(GIVEN))
        if cause == "tradename_in_master":
            p["store_names"] = [p["_trade"]]
        p["_usual"] = payer_name(rng, p, cause)
        if cause != "exact" and rng.random() < P_KNOWN_ALIAS:
            p["aliases"].append(p["_usual"])
        parties.append(p)
    return parties


def notation(rng, p):
    """意味は同じで書き方だけ違う名義。"""
    kana, (mark, spelled), front = p["name_kana"], CORP[p["corp"]], p["front"]
    how = rng.choice(["nomark", "flip", "spelled", "small", "space", "longmark", "nolong", "dot", "voiceless"])
    base = half(kana)
    if how == "nomark":
        return base
    if how == "flip":
        return canonical(kana, p["corp"], not front)
    if how == "spelled":
        return spelled + base if front else base + spelled
    if how == "small":
        base = half(kana, keep_small=True)
    elif how == "space":
        cut = len(half(p["_v"][1][1]))
        base = base[:cut] + " " + base[cut:]
    elif how == "longmark":
        base = half(kana, long_mark="ｰ")
    elif how == "nolong":
        base = half(kana, long_mark="")
    elif how == "voiceless":  # 濁点・半濁点の落ち
        base = base.replace("ﾞ", "", 1) if "ﾞ" in base else base.replace("ﾟ", "", 1)
    if how == "dot":
        return f"{mark}.{base}" if front else f"{base}.{mark}"
    return f"{mark}){base}" if front else f"{base}({mark}"


def payer_name(rng, p, cause):
    kana, corp, front = p["name_kana"], p["corp"], p["front"]
    _, stem, suf = p["_v"]
    if cause == "exact":
        return canonical(kana, corp, front)
    if cause == "notation":
        return notation(rng, p)
    if cause == "branch":
        place = rng.choice(PLACES)
        return canonical(kana, corp, front) + half(place + rng.choice(["", "シテン", "エイギョウショ"]))
    if cause == "abbrev":  # 後ろの語を落とす、または両方を縮める
        return half(stem[1]) if rng.random() < 0.5 else half(stem[1][:2] + suf[1][:2])
    if cause == "truncate":
        s = canonical(kana, corp, True)
        return s[:max(6, int(len(s) * rng.uniform(0.5, 0.8)))]
    if cause == "latin":
        s = stem[0] + rng.choice(["", " "]) + suf[0]
        return rng.choice([s, f"{CORP[corp][0]}){s}"])
    if cause == "reading":
        return canonical(stem[2] + suf[1], corp, front)
    if cause.startswith("tradename"):
        return half(p["_trade"])
    if cause == "representative":
        return half(p["_rep"][0]) + " " + half(p["_rep"][1])
    raise ValueError(cause)


def none_payment(rng, split_pool, open_amounts):
    """請求先マスタに該当がない入金。3割は、たまたまどこかの請求と同額にする。"""
    cause = rng.choices(["none_company", "none_person", "none_other"], weights=[60, 30, 10])[0]
    if cause == "none_company":
        _, stem, suf = rng.choice(split_pool)
        name = canonical(stem[1] + suf[1], rng.choice(list(CORP)), rng.random() < 0.65)
    elif cause == "none_person":
        name = half(rng.choice(SURNAMES)) + " " + half(rng.choice(GIVEN))
    else:
        name = rng.choice(["ﾖｷﾝﾘｿｸ", "ｾﾞｲﾑｼﾖ", "ｶﾝﾌﾟｷﾝ", "ﾌﾘｺﾐﾃｽｳﾘﾖｳﾍﾝｷﾝ"])
    amount = rng.choice(open_amounts) if rng.random() < 0.3 else rng.randrange(1_000, 900_000)
    return name, amount, cause


def generate(split: str, scenario: str = "basic") -> dict:
    cfg, cond = SPLITS[split], SCENARIOS[scenario]
    rng = random.Random(cfg["seed"])
    parties = make_parties(rng, split, cfg["parties"], cond["fixed"])
    names = {(p["_v"][1][0], p["_v"][2][0]) for p in parties}
    outside = [v for v in vocab(split) if (v[1][0], v[2][0]) not in names]
    # マスタにある商号と同じ名前の「未登録の別会社」も少し混ぜる
    outside += rng.sample([p["_v"] for p in parties], max(1, len(outside) // 10))
    ledger = {p["code"]: [] for p in parties}
    months, no = [], 0
    for m in range(1, MONTHS + 1):
        for p in parties:
            sales = p["_fixed"] or int(p["_scale"] * rng.lognormvariate(0, 0.6)) // 10 * 11
            ledger[p["code"]].append({"invoice_no": f"{p['code']}-{m:02d}", "month": m, "remaining": sales})
        # 照合時点の未消込。carried は請求書の「繰越額」、total は「今回請求額」にあたる
        snapshot = {c: {"items": [dict(x) for x in xs], "total": sum(x["remaining"] for x in xs)}
                    for c, xs in ledger.items()}
        pays = []
        for p in parties:
            if rng.random() < P_SKIP:
                continue
            items = ledger[p["code"]]
            total = sum(x["remaining"] for x in items)
            kind = pick(rng, cond["pay"])
            if kind == "current_only" and len(items) < 2:
                kind = "full"
            if kind == "fee" and total < 10_000:
                kind = "full"
            fee = rng.choice(FEES) if kind == "fee" else 0
            amount = {"full": total, "fee": total - fee, "current_only": items[-1]["remaining"],
                      "partial": max(1, int(total * rng.uniform(0.3, 0.8)) // 1000 * 1000),
                      "over": total + rng.choice([1_000, 5_000, 10_000])}[kind]
            cause, name = p["_cause"], p["_usual"]
            if rng.random() < P_NAME_CHANGE:
                cause = pick(rng, {k: v for k, v in CAUSES.items() if k != "exact"})
                v = p["_v"]
                if (cause == "latin" and v[0] != "en") or (cause == "reading" and not (v[0] == "ja" and v[1][2])):
                    cause = "branch"
                if cause == "tradename_in_master" and not p["store_names"]:
                    cause = "tradename_unknown"
                name = payer_name(rng, p, cause)
            day = min(31, max(1, p["due_day"] + rng.choice([-2, -1, 0, 0, 0, 0, 0, 1, 3])))
            pays.append({"day": day, "payer": name, "amount": amount,
                         "truth": {"code": p["code"], "cause": cause, "kind": kind}})
            # 台帳は正解どおりに消し込む(前月までの処理は正しく終わっている前提)
            if kind in ("full", "fee", "over"):
                items.clear()
            elif kind == "current_only":
                items.pop()
            else:
                left = amount
                for x in list(items):
                    use = min(left, x["remaining"])
                    x["remaining"] -= use
                    left -= use
                    if x["remaining"] == 0:
                        items.remove(x)
        amounts = [s["total"] for s in snapshot.values()]
        for _ in range(round(len(pays) * P_NONE)):
            name, amount, cause = none_payment(rng, outside, amounts)
            pays.append({"day": rng.randint(1, 31), "payer": name, "amount": amount,
                         "truth": {"code": None, "cause": cause, "kind": "none"}})
        rng.shuffle(pays)
        pays.sort(key=lambda x: x["day"])
        for x in pays:
            no += 1
            x["payment_no"] = f"P{no:06d}"
        months.append({"month": m, "open": snapshot, "payments": pays})
    public = [{k: v for k, v in p.items() if not k.startswith("_")} for p in parties]
    return {"version": VERSION, "split": split, "parties": public, "months": months}


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in SPLITS:
        sys.exit("使い方: gen.py dev|eval|eval2|eval3|eval4|eval5-01〜20")
    json.dump(generate(sys.argv[1]), sys.stdout, ensure_ascii=False, sort_keys=True)
