import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

import evaluate  # noqa: E402
import gen  # noqa: E402
from normalize import normalize  # noqa: E402
from rules import FEE_TABLE, Matcher, Policy, Weights, amount_match, learn_lexicon, propose, similarity, to_kana  # noqa: E402


def party(code, name, kana, corp="株式会社", front=True, **kw):
    return {"code": code, "name": name, "name_kana": kana, "corp": corp, "front": front, "store_names": [],
            "aliases": [], "due_day": 20, **kw}


def opened(*amounts):
    return {"items": [{"invoice_no": str(i), "remaining": a} for i, a in enumerate(amounts)], "total": sum(amounts)}


def pay(payer, amount, day=20):
    return {"payment_no": "P1", "payer": payer, "amount": amount, "day": day}


YAMADA = party("A", "株式会社山田商事", "ヤマダショウジ")


@pytest.mark.parametrize("raw", ["ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞ", "ﾔﾏﾀﾞｼﾖｳｼﾞ(ｶ", "ﾔﾏﾀﾞ ｼｮｳｼﾞ", "ｶﾌﾞｼｷｶﾞｲｼﾔﾔﾏﾀﾞｼﾖｳｼﾞ", "ｶ.ﾔﾏﾀﾞｼﾖｳｼﾞ", "ヤマダショウジ（カ）"])
def test_normalize_absorbs_notation(raw):
    assert normalize(raw) == normalize("ヤマダショウジ")


def test_normalize_unifies_long_marks_and_keeps_leading_ka():
    assert normalize("ﾌ-ｽﾞ") == normalize("ﾌｰｽﾞ") == normalize("フーズ")
    assert normalize("ｶﾒｲｼﾖｳﾃﾝ") == "カメイシヨウテン"  # 商号の「カ」を法人略語として落とさない


def test_amount_match_does_not_double_count_carried_over():
    o = opened(100_000, 50_000)  # 繰越 10 万 + 当月 5 万 → 今回請求額 15 万
    assert amount_match(150_000, o) == "total"
    assert amount_match(149_560, o) == "fee"
    assert amount_match(50_000, o) == "combo"
    assert amount_match(250_000, o) is None  # 前月請求 10 万 + 今回請求 15 万 の二重計上


def test_b0_needs_exact_name_and_b1_accepts_notation():
    o = {"A": opened(50_000)}
    assert Matcher([YAMADA], "B0").match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞ", 50_000), o).outcome == "auto"
    assert Matcher([YAMADA], "B0").match(pay("ﾔﾏﾀﾞ ｼｮｳｼﾞ(ｶ", 50_000), o).outcome == "suspense"
    assert Matcher([YAMADA], "B1").match(pay("ﾔﾏﾀﾞ ｼｮｳｼﾞ(ｶ", 50_000), o).outcome == "auto"
    assert Matcher([YAMADA], "B1").match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞ", 12_345), o).outcome == "confirm"


def test_same_name_companies_are_never_auto_matched():
    o = {"A": opened(50_000), "B": opened(70_000)}
    m = Matcher([YAMADA, party("B", "株式会社山田商事", "ヤマダショウジ")], "B2")
    r = m.match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞ", 70_000), o)
    assert r.outcome == "suspense" and r.ranked[0][1] == "B"


def test_exact_form_wins_before_normalized_form():
    o = {"A": opened(50_000), "B": opened(50_000)}
    m = Matcher([YAMADA, party("B", "有限会社山田商事", "ヤマダショウジ", corp="有限会社")], "B1")
    assert m.match(pay("ﾕ)ﾔﾏﾀﾞｼﾖｳｼﾞ", 50_000), o).code == "B"
    assert m.match(pay("ﾔﾏﾀﾞｼﾖｳｼﾞ", 50_000), o).outcome == "suspense"


@pytest.mark.parametrize("after,expected", [(None, ["suspense"] * 3), (1, ["suspense", "auto", "auto"]), (2, ["suspense", "suspense", "auto"])])
def test_alias_becomes_active_after_confirmations(after, expected):
    m, o, got = Matcher([YAMADA], "B1", alias_after=after), {"A": opened(50_000)}, []
    for _ in range(3):
        r = m.match(pay("ｶﾓﾒﾔ", 50_000), o)
        got.append(r.outcome)
        if r.outcome == "suspense":
            m.learn("ｶﾓﾒﾔ", "A")
    assert got == expected


def test_similarity_handles_branch_and_truncation():
    assert similarity("ヤマタシヨウシ", "ヤマタシヨウシトウキヨウ") > 0.75
    assert similarity("ヤマタシヨウシ", "ヤマタシヨウシ") == 1.0
    assert similarity("ヤマタシヨウシ", "カメイフス") < 0.4


def test_propose_abstains_when_weak_or_close():
    w = Weights(tau=0.9, margin=0.05)
    assert propose([], w) is None
    assert propose([(0.8, "A", 1.0)], w) is None
    assert propose([(1.0, "A", 1.0), (0.97, "B", 1.0)], w) is None
    assert propose([(1.0, "A", 1.0), (0.9, "B", 1.0)], w) == "A"
    assert propose([(1.0, "A", 0.2)], Weights(tau=0.9, min_sim=0.4)) is None


def test_upper95_matches_rule_of_three():
    assert evaluate.upper95(0, 3000) == pytest.approx(3 / 3000, rel=0.01)
    assert evaluate.upper95(1, 100) == pytest.approx(0.0466, abs=0.001)
    assert math.isnan(evaluate.upper95(0, 0))


def test_generator_is_deterministic_and_splits_do_not_share_names():
    dev, ev = gen.generate("dev"), gen.generate("eval")
    assert dev == gen.generate("dev")
    assert not {p["name_kana"] for p in dev["parties"]} & {p["name_kana"] for p in ev["parties"]}
    assert not any(k.startswith("_") for p in dev["parties"] for k in p)  # 正解の手がかりを渡さない


def test_matcher_never_reads_truth():
    data = gen.generate("dev")
    for m in data["months"]:
        for p in m["payments"]:
            p.pop("truth")
    m = Matcher(data["parties"], "B2")
    for p in data["months"][0]["payments"][:50]:
        m.match(p, data["months"][0]["open"])


def test_fee_table_rejects_near_misses():
    o = opened(100_000)
    assert amount_match(99_560, o) == "fee" and amount_match(99_560, o, FEE_TABLE) == "fee"
    assert amount_match(99_877, o) == "fee"            # v1: 123 円の差でも手数料とみなす
    assert amount_match(99_877, o, FEE_TABLE) is None   # v2: 手数料表にない差額


@pytest.mark.parametrize("guard,expected", [("none", "auto"), ("unique", "confirm"), ("strict", "confirm")])
def test_guard_holds_unrelated_alias_when_amount_is_ambiguous(guard, expected):
    a = party("A", "株式会社山田商事", "ヤマダショウジ", aliases=["ｶﾓﾒﾔ"])
    b = party("B", "株式会社亀井食品", "カメイショクヒン")
    m = Matcher([a, b], "B1", policy=Policy(FEE_TABLE, guard))
    assert m.match(pay("ｶﾓﾒﾔ", 55_000), {"A": opened(55_000), "B": opened(55_000)}).outcome == expected
    # 商号そのものの名義は、同額の請求先がほかにあっても自動消込のまま
    assert m.match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞ", 55_000), {"A": opened(55_000), "B": opened(55_000)}).outcome == "auto"


def test_unique_guard_allows_auto_when_amount_points_to_one_party():
    a = party("A", "株式会社山田商事", "ヤマダショウジ", aliases=["ｶﾓﾒﾔ"])
    m = Matcher([a, party("B", "株式会社亀井食品", "カメイショクヒン")], "B1", policy=Policy(FEE_TABLE, "unique"))
    assert m.match(pay("ｶﾓﾒﾔ", 55_000), {"A": opened(55_000), "B": opened(70_000)}).outcome == "auto"


def test_prefix_rule_proposes_branch_names_only_when_unique():
    b = party("B", "株式会社山田商事東京", "ヤマダショウジトウキョウ")
    o = {"A": opened(50_000), "B": opened(70_000)}
    w = Weights(tau=9)   # 点数による提案は出ない設定にして、支店名の規則だけを見る
    one = Matcher([YAMADA], "B2", w, policy=Policy(FEE_TABLE, "unique", "extend"))
    assert one.match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞｵｵｻｶｼﾃﾝ", 12_345), o).proposal == "A"          # 金額が合わなくても提案
    assert Matcher([YAMADA], "B2", w, policy=Policy(FEE_TABLE, "unique")).match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞｵｵｻｶｼﾃﾝ", 12_345), o).proposal is None
    two = Matcher([YAMADA, b], "B2", w, policy=Policy(FEE_TABLE, "unique", "extend"))
    assert two.match(pay("ｶ)ﾔﾏﾀﾞｼﾖｳｼﾞﾄｳｷﾖｳｴｲｷﾞﾖｳｼﾖ", 12_345), o).proposal is None    # 当てはまる請求先が 2 社
    assert one.match(pay("ﾔﾏﾀﾞ", 12_345), o).proposal is None                          # 商号より短い名義には使わない


def _en(code, name, kana):
    return party(code, name, kana)


def test_lexicon_is_learned_from_master_names():
    ps = [_en("A", "株式会社NEXT STYLE", "ネクストスタイル"), _en("B", "NEXT FOODS株式会社", "ネクストフーズ"),
          _en("C", "株式会社BLUE STYLE", "ブルースタイル"), _en("D", "株式会社BLUE FOODS", "ブルーフーズ"),
          _en("E", "株式会社LONELY WORDS", "ロンリーワーズ")]
    lex = learn_lexicon(ps)
    # 長音は正規化で落ちる。1 回しか出てこない語(LONELY WORDS)は切る位置が決まらないので入らない
    assert lex == {"NEXT": "ネクスト", "BLUE": "ブル", "STYLE": "スタイル", "FOODS": "フズ"}
    assert to_kana("BLUESTYLE", lex) == "ブルスタイル"
    assert to_kana("BLUEWORDS", lex) is None and to_kana("ヤマダ", lex) is None


def test_latin_payer_is_proposed_through_lexicon():
    ps = [_en("A", "株式会社NEXT STYLE", "ネクストスタイル"), _en("B", "株式会社NEXT HOUSE", "ネクストハウス"),
          _en("C", "株式会社ROYAL STYLE", "ロイヤルスタイル"), _en("E", "株式会社ROYAL FOODS", "ロイヤルフーズ"),
          _en("F", "株式会社GREEN FOODS", "グリーンフーズ"), _en("D", "株式会社ネクストフーズ", "ネクストフーズ")]
    o = {c: opened(10_000 * i) for i, c in enumerate("ABCDEF", 1)}
    w = Weights(tau=9)
    on = Matcher(ps, "B2", w, policy=Policy(FEE_TABLE, "unique", "extend", latin=True, rule_first=True))
    assert on.match(pay("NEXT FOODS", 999), o).proposal == "D"        # マスタにはカナの商号しかない
    assert on.match(pay("ｶ)NEXTFOODS", 999), o).proposal == "D"
    assert on.match(pay("NEXT STONE", 999), o).proposal is None        # 辞書にない語
    off = Matcher(ps, "B2", w, policy=Policy(FEE_TABLE, "unique", "extend"))
    assert off.match(pay("NEXT FOODS", 999), o).proposal is None


def test_committed_results_are_reproducible():
    """results/run.json がいまのコードから出たものであること。"""
    saved = json.loads((ROOT / "results/run.json").read_text())
    assert saved == json.loads(json.dumps(evaluate.measure_all()))


def test_committed_second_results_are_reproducible():
    saved = json.loads((ROOT / "results/run2.json").read_text())
    assert saved == json.loads(json.dumps(evaluate.measure2()))


def test_committed_third_results_are_reproducible():
    saved = json.loads((ROOT / "results/run3.json").read_text())
    assert saved == json.loads(json.dumps(evaluate.measure3()))


def test_committed_fourth_results_are_reproducible():
    saved = json.loads((ROOT / "results/run4.json").read_text())
    assert saved == json.loads(json.dumps(evaluate.measure4()))


@pytest.mark.parametrize("homonym,other,expected", [("none", 55_000, "auto"), ("unique", 55_000, "confirm"),
                                                    ("unique", 70_000, "auto"), ("always", 70_000, "confirm")])
def test_company_with_same_reading_is_held_when_it_also_fits(homonym, other, expected):
    a = party("A", "株式会社中央工業", "チュウオウコウギョウ")
    b = party("B", "中央興業株式会社", "チュウオウコウギョウ", front=False)
    m = Matcher([a, b], "B1", policy=Policy(FEE_TABLE, homonym=homonym))
    assert m.match(pay("ｶ)ﾁﾕｳｵｳｺｳｷﾞﾖｳ", 55_000), {"A": opened(55_000), "B": opened(other)}).outcome == expected


def test_pooled_upper_bound_is_wider_when_errors_cluster_in_one_seed():
    spread, clustered = [(1, 1000)] * 20, [(20, 1000)] + [(0, 1000)] * 19
    assert evaluate.pooled_upper95(clustered) > evaluate.pooled_upper95(spread) >= evaluate.upper95(20, 20_000)


@pytest.mark.parametrize("scenario", list(gen.SCENARIOS))
def test_committed_fifth_results_are_reproducible(scenario):
    """20 seed の全部は数分かかるので、最初の seed だけを確かめる。"""
    saved = next(r for r in json.loads((ROOT / "results/run5.json").read_text()) if r["scenario"] == scenario)
    assert saved["runs"]["1回で有効"][0] == json.loads(json.dumps(evaluate._one5((scenario, "1回で有効", gen.EVAL5[0]))))


def test_committed_fifth_tables_match_results():
    assert (ROOT / "results/tables5.md").read_text() == evaluate.tables5(json.loads((ROOT / "results/run5.json").read_text()))
