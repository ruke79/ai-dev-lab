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
from rules import Matcher, Weights, amount_match, propose, similarity  # noqa: E402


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
    assert propose([(0.8, "A")], w) is None
    assert propose([(1.0, "A"), (0.97, "B")], w) is None
    assert propose([(1.0, "A"), (0.9, "B")], w) == "A"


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


def test_committed_results_are_reproducible():
    """results/run.json がいまのコードから出たものであること。"""
    saved = json.loads((ROOT / "results/run.json").read_text())
    assert saved == json.loads(json.dumps(evaluate.measure_all()))
