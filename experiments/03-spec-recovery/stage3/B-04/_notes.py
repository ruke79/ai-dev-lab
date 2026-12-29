"""pytest の結果から notes.jsonl を作る(fail · skip の説明は NOTES に書く)。"""
import json, re, subprocess, sys, os
NOTES = {
    113: "コードは resolution が空文字列 \"\" のとき拒否しない: decision=actioned · resolution=\"\" の判定が player サービス(POST /api/player/reports/{id}/decision)でも審査アシストでも 200 で受け付けられ、reports.resolution に '' が書き込まれる(検査が `req.resolution and req.resolution not in RESOLUTIONS` で、空文字列は偽になるため。`resolution is not None` の側は通る)。規則の文は「4 つの措置以外なら 422」。ban · none · WARNING など空でない値は 422 になる。",
}
PASS_NOTES = {
    17: "先の購入が挿入してまだ確定していない状態を別の接続で作り、同じキーの購入を待たせてから確定させて確かめた。",
    19: "「ゲートウェイを呼ぶ前」は purchase.begin を直接呼んで確かめた(begin はゲートウェイを受け取らず、戻った時点で別の接続から pending が見える)。",
    37: "fakes のゲートウェイは取引ごとには落とせないので、全体を落とした状態(3 件とも照会失敗 → 3 件とも pending に数えられ、例外で止まらない)で確かめた。",
    45: "行ロックで 2 つの返金を同時に DB 更新へ進ませ、観測用のトリガーで更新された行数(取引 1 · entitlement 1)を数えた。",
    89: "「SQL は実行されず」は外から観測できない。found=false · rows 空 · truncated=false までを確かめた。",
    134: "検索に渡るロールは質問サービスの監査ログ(audit.rag の roles=)で確かめた。player サービスに渡るロールは記録されず観測できない(余計なロールが混ざった利用者でも通ることだけ確認)。",
    143: "問い合わせの本文は監査ログに残らないので、同じ文面の事例が最上位に来ること · 1000 文字を超える detail でも質問サービスの上限(1000 文字)に当たらないことで確かめた。ソースとロールは audit.rag で確認。",
    144: "「判定事例のソース以外 · 内容が空の結果を捨てる」は、検索自体がそのソースに絞られているため別ソースの結果を混ぜられず、文書ごとのまとめと top_k の打ち切りを確かめた。",
    148: "fakes の LLM は毎回同じ応答を返すので、「1 回目が無効 · 2 回目が有効」の組み合わせは作れない。無効なら合計 2 回、有効なら 1 回で止まることを確かめた。",
    163: "指示文の中身(実際に LLM に渡された system)に該当の文があることを確かめた。モデルがそれを守るかどうかは対象外。",
    165: "400 · 422 は審査アシストの API では先に同じ検査で弾かれるため、Reviewer.decide を直接呼んで Invalid になること + Invalid が 422 に対応づけられていることで確かめた。",
    183: "実際の流れ(提案を複数 → 判定)で作った SUPERSEDED で確かめた。",
}
env = dict(os.environ, PYTHONPATH=".")
p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rA", "out/"], capture_output=True, text=True, env=env)
res = {}
for m in re.finditer(r"^(PASSED|FAILED|SKIPPED|ERROR) (?:\[\d+\] )?(\S+?)(?:::|:\d+: )?(test_rule_(\d+))?\b.*$", p.stdout, re.M):
    pass
for line in p.stdout.splitlines():
    m = re.match(r"^(PASSED|FAILED|ERROR) \S+::test_rule_(\d+)\b", line)
    if m:
        res[int(m.group(2))] = {"PASSED": "pass", "FAILED": "fail", "ERROR": "fail"}[m.group(1)]
    m = re.match(r"^SKIPPED \[\d+\] (\S+?):(\d+): (.*)$", line)
    if m:
        res.setdefault(("skip", m.group(1), int(m.group(2))), m.group(3))
print(p.stdout.splitlines()[-1])
missing = [n for n in range(1, 184) if n not in res]
assert not missing, missing
extra = [k for k in res if not isinstance(k, int) or not 1 <= k <= 183]
assert not extra, extra
with open("out/notes.jsonl", "w", encoding="utf-8") as fh:
    for n in range(1, 184):
        st = res[n]
        note = NOTES.get(n, "") if st != "pass" else PASS_NOTES.get(n, "")
        assert st == "pass" or note, f"rule {n} is {st} without a note"
        assert not (st == "pass" and n in NOTES), f"rule {n} passes but has a failure note"
        fh.write(json.dumps({"n": n, "status": st, "note": note}, ensure_ascii=False) + "\n")
from collections import Counter
print(Counter(res[n] for n in range(1, 184)))
