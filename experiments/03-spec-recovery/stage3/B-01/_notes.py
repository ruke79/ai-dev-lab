import json, re, sys
import xml.etree.ElementTree as ET
NOTES = {
 26: "PurchaseError / GatewayUnavailable 系のエラー(PLAYER_NOT_ACTIVE · ITEM_NOT_FOUND · ITEM_NOT_SELLABLE_HERE · ALREADY_OWNED · PURCHASE_IN_PROGRESS · IDEMPOTENCY_KEY_REUSED · TRANSACTION_NOT_FOUND · NOT_REFUNDABLE · GATEWAY_UNAVAILABLE)は本文が {\"code\": …} だけで、規則どおり。しかし購入系 API が返すその他のエラー — ロール不足の 403、Idempotency-Key 不備の 400、入力検証の 422、決済が無いときの 404、返金の社員番号不備の 400 — は FastAPI 既定の {\"detail\": …} を返し、code を持たない。規則の「購入系のエラーは code だけ」は広すぎる(正しくは「業務エラーとゲートウェイ障害は」)。",
 85: "定型照会 · 通報 API の日時は分単位(秒なし)で、定型照会の金額は小数部 0 なら \"8980\"(文字列)、小数部があれば \"1234.50\" で返る — ここまでは規則どおり(分単位は切り捨てであり四捨五入ではない。整数は JSON の数値ではなく整数表記の文字列)。しかし購入 · 照会 · 確定 · 返金 API の応答の amount は amount::text のままの \"2480.00\" で、整数になっていない。規則の「API が返す…金額は整数として返す」は _plain を通る定型照会 · 通報の応答にしか当てはまらない。",
 140: "NotFound · AlreadyDecided · Unavailable(404 · 409 · 503)の応答は本文が {\"status\": コード} だけで、規則どおり(Invalid → 422 も同じハンドラー)。しかし審査アシストが返すその他のエラー — ロール不足の 403、社員番号不備の 400、措置の不一致 · 入力検証の 422 — は {\"detail\": …} を返し(入力検証では入力値やパターンも含む)、status コードだけではない。規則の「エラー応答は status コードだけ」は広すぎる(正しくは「下流に由来するエラーは」)。",
 147: "判定済み(DECIDED)の提案については規則どおり: 複数の警告はそれぞれに重ねて数え、警告なしは「(なし)」に入る。しかし byWarning が数えるのは DECIDED の提案だけで、まだ PENDING の提案や NO_SUGGESTION の記録(NO_PRECEDENT · LLM_UNAVAILABLE などの警告はほぼここに付く)· SUPERSEDED は、警告があっても無くても数えられない。規則の文は対象を「提案」としており DECIDED に限っていないので、食い違う。",
 # 通ったが、確かめ方に断りが要るもの
 14: "同時実行は、同じキーの INSERT を未コミットのまま保持した別接続を「先に届いた側」として再現した。",
 16: "課金の瞬間の状態は、fakes.FakeGateway.charge をそのまま呼ぶ前に別接続で DB を読む(振る舞いは変えない)ことで確かめた。",
 17: "同上(代役の charge を呼ぶ直前に、別接続から pending の行が見えること = コミット済み)。",
 20: "approved · declined 以外の結果は、代役の charges に次の決済番号の結果を先に置いて返させた。",
 44: "同時実行は、決済の行を別接続でロックして 2 件の返金を同時に流して再現した。",
 79: "found=false · 0 行 · 監査ログの rows=0 までを確かめた。「本体の照会を実行しない」こと自体は外から観測できない(モックなしでは)。",
 84: "User-Id の改行は HTTP ヘッダーとして送れないので、「-」と 64 文字への切り詰めだけを確かめた。",
 94: "同上(改行は送れない)。",
 104: "同時実行は、通報の行を別接続でロックして 2 件の判定を同時に流して再現した。",
 109: "プレイヤーサービスの停止は、審査アシストが持つプレイヤーサービスへの HTTP クライアントを閉じて(呼び出しが例外になる)再現した。",
 113: "検索に渡す質問文 · ソースは下流へのリクエストを httpx の event hook で見て確かめた。「他のソース · 本文が空のヒットを捨てる」は、検索側がすでにソースで絞るため、結果の判定事例がすべて判定事例ソースの文書で本文があることまでしか確かめられない。",
 132: "404 · 409 は API で確かめた。「それ以外の 200 でない応答 → 422」は、審査アシストの入口が同じ検証を先に行うため HTTP では起こせない — Reviewer.decide を直接呼んで Invalid になること、Invalid が 422 のハンドラーに登録されていることで確かめた。",
 143: "「判定だけが一致した件数」は「措置を見ずに判定(actioned / dismissed)が一致した件数」(判定 · 措置とも一致したものを含む)と読んだ。",
 127: "ADMIN ロールだけ(CS なし)の要求者は判定事例のソースが見えず常に NO_PRECEDENT になる(規則 127 とは別の振る舞い)。ここでは CS を持つ要求者で確かめた。",
}
res = {}
for case in ET.parse(sys.argv[1]).getroot().iter("testcase"):
    m = re.fullmatch(r"test_rule_(\d+)", case.get("name"))
    if not m:
        continue
    st = "pass"
    if case.find("failure") is not None or case.find("error") is not None:
        st = "fail"
    elif case.find("skipped") is not None:
        st = "skip"
    res[int(m.group(1))] = st
assert sorted(res) == list(range(1, 153)), sorted(set(range(1, 153)) - set(res))
for n, st in res.items():
    assert st == "pass" or n in NOTES, n
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    for n in range(1, 153):
        fh.write(json.dumps({"n": n, "status": res[n], "note": NOTES.get(n, "")}, ensure_ascii=False) + "\n")
from collections import Counter
print(Counter(res.values()))
