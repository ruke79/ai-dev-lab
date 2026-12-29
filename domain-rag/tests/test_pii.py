"""個人情報のマスク(pii.py) — データベース不要。"""
import re

import pytest

from domain_rag.config import Source, load_sources
from domain_rag.pii import Masker


@pytest.mark.parametrize("raw, kind, tag", [
    ("連絡は taro.yamada+ps@example.co.jp まで", "email", "[メールアドレス]"),
    ("ｔａｒｏ＠ｅｘａｍｐｌｅ．ｃｏｍ に送って", "email", "[メールアドレス]"),
    ("電話は090-1234-5678です", "phone", "[電話番号]"),
    ("電話は09012345678です", "phone", "[電話番号]"),
    ("電話は０９０ー１２３４ー５６７８です", "phone", "[電話番号]"),
    ("090-1234-5678 3回かかってきた", "phone", "[電話番号]"),
    ("03(1234)5678 に電話", "phone", "[電話番号]"),
    ("TEL-03-1234-5678 に電話", "phone", "[電話番号]"),
    ("+81 90-1234-5678 に電話", "phone", "[電話番号]"),
    ("電話は090.1234.5678です", "phone", "[電話番号]"),
    ("電話は０９０．１２３４．５６７８。", "phone", "[電話番号]"),
    ("03.1234.5678 に電話", "phone", "[電話番号]"),
    ("call 0120.123.456.", "phone", "[電話番号]"),
    ("+81.90.1234.5678 に電話", "phone", "[電話番号]"),
    ("+81.3.1234.5678 に電話", "phone", "[電話番号]"),
    ("住所は〒100-0001です", "postal", "[郵便番号]"),
    ("カードは4111 1111 1111 1111です", "card", "[カード番号]"),
    ("カードは378282246310005です", "card", "[カード番号]"),
    ("カードは2223 0031 2200 3222です", "card", "[カード番号]"),
    ("番号は1234-5678-9018です", "my_number", "[マイナンバー]"),
])
def test_contacts_and_numbers_are_masked(raw, kind, tag):
    text, found = Masker().mask(raw)
    assert tag in text and found == {kind: 1}
    assert not re.search(r"[0-9０-９]{4}|example|ｅｘａｍｐｌｅ", text)


@pytest.mark.parametrize("raw", [
    "2026-05-03 10:00 に 7日間の利用停止", "価格は 9,480 円、id=1234567890", "コミット 2c49cae、ISO 20022、R17 4.2.1",
    "1995 2000 2005 2010 2015 2020", "2013 2014 2015 2016 2017 2018 2019 2020 2021 2022",      # 表の年の並び
    "カードではない 4111 1111 1111 1112", "ただの番号 1234-5678-9012", "@Transactional を付ける", "10.0.0.1:8080", "0.0123456789",
    "v0.12.3456 と 01.02.2026", "192.168.0.100 と 010.020.0300.0400", "1.090.1234.5678", "090.1234.5678.9",
])
def test_ordinary_text_is_left_alone(raw):
    assert Masker().mask(raw) == (raw, {})


def test_player_names_match_whole_words_and_ignore_case_and_width():
    m = Masker(["rin", "星空ドラゴン", "sample_player_01", "x", "", None])
    text, found = m.mask("RINさんとｒｉｎ、@sample_player_01 と sample_player_012、string、星空ドラゴンが対戦")
    assert text == "[プレイヤー名]さんと[プレイヤー名]、@[プレイヤー名] と sample_player_012、string、[プレイヤー名]が対戦"
    assert found == {"player": 4} and m.too_short == 1


def test_names_are_masked_only_in_the_free_text_sections():
    m = Masker(["判定", "taro", "Cheating"], keep=["ｃｈｅａｔｉｎｇ"], sections=["## 通報内容", "## 判定の根拠"])
    doc = "# 通報事例 #1 — cheating\n\n- 判定: 措置あり\n- 連絡: a@example.com\n\n## 通報内容\n\ntaro の cheating\n## 判定の根拠 taro\n\n## 判定の根拠\n\ntaro と判定"
    text, found = m.mask(doc)
    assert text == ("# 通報事例 #1 — cheating\n\n- 判定: 措置あり\n- 連絡: [メールアドレス]\n\n## 通報内容\n\n[プレイヤー名] の cheating\n"
                    "## [プレイヤー名]の根拠 [プレイヤー名]\n\n## 判定の根拠\n\n[プレイヤー名] と[プレイヤー名]")
    assert found == {"email": 1, "player": 5} and m.kept == 1
    assert m.mask("見出しがない文章の taro")[0] == "見出しがない文章の [プレイヤー名]"          # 隠し漏らさない側に倒す


def test_overlapping_finds_leave_no_fragment():
    text, found = Masker(["taro", "example.com/abc"]).mask("taro@example.com/abc へ")          # 重なりは 1 つのタグになる
    assert text == "[メールアドレス] へ" and found == {"email": 1}


def test_source_settings_fail_loudly(tmp_path):
    f = tmp_path / "s.toml"
    head = '[[source]]\nname = "a"\nquery = "SELECT 1"\n'
    f.write_text(head, encoding="utf-8")
    assert load_sources(str(f))[0].mask is True                                              # 書かなければ隠す
    f.write_text(head + 'mask_name_query = "SELECT 1"\n', encoding="utf-8")                  # 書き間違い
    with pytest.raises(ValueError, match="mask_name_query"):
        load_sources(str(f))
    with pytest.raises(ValueError):
        Source("a", query="SELECT 1", mask=False, mask_names_query="SELECT 1")
    for bad in ('mask_names_except = ["a"]\n', 'mask_names_query = "SELECT 1"\nmask_names_sections = "## a"\n',
                'mask_names_query = "SELECT 1"\nmask_names_except = [""]\n'):
        f.write_text(head + bad, encoding="utf-8")
        with pytest.raises(ValueError, match="mask_names_"):
            load_sources(str(f))
