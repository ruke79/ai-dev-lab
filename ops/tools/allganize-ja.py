#!/usr/bin/env python3
"""公開の評価データ Allganize RAG-Evaluation-Dataset-JA(MIT、日本語の業務 PDF と 300 問)で検索を測る。

正解は「どの PDF の何ページか」。PDF は 1 ページ = 1 ドキュメントで取り込むので、ops/tools/rag-eval.py をそのまま使える。

  fetch   DIR              質問と PDF を DIR に取る(約 100MB)。PDF は各発行元のもの — リポジトリには入れない。
                           自動取得を断る発行元(403)は飛ばす。手で DIR/pdf/<分野>/ に置けば golden が拾う
  golden  DIR OUT.jsonl    手元に PDF がある質問だけを rag-eval の形式にする
  report  RUN.jsonl        ページ · ファイル単位の順位を、答えの種類(本文 · 表 · 図)と分野ごとに集計
  selftest
"""
import collections
import csv
import json
import sys
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath

BASE = "https://huggingface.co/datasets/allganize/RAG-Evaluation-Dataset-JA/resolve/main/"
SOURCE = "allganize-ja"
csv.field_size_limit(10 ** 9)


def nfc(x):
    """ファイル名の「が」が 1 文字か 2 文字(濁点が別)かは、質問の表と文書の表で違う。"""
    return unicodedata.normalize("NFC", x)


def table(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def get(url, limit=80_000_000):
    req = urllib.request.Request(urllib.parse.quote(url, safe=":/%?=&#+,;@~"), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(limit)


def fetch(root):
    (root / "meta").mkdir(parents=True, exist_ok=True)
    for name in ("documents.csv", "rag_evaluation_result.csv"):
        if not (root / "meta" / name).exists():
            (root / "meta" / name).write_bytes(get(BASE + name))

    def one(r):
        f = root / "pdf" / r["domain"] / nfc(PurePath(r["file_name"]).name)
        if f.exists():
            return "ok", f.name, ""
        try:
            body = get(r["url"])
            if not body[:1024].lstrip().startswith(b"%PDF"):
                raise ValueError("PDF ではない")
        except Exception as e:  # noqa: BLE001 — 1 つの発行元の失敗で全体を止めない
            return "failed", f.name, f"{e} {r['url']}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(body)
        return "ok", f.name, ""

    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(one, table(root / "meta" / "documents.csv")))
    for state, name, why in res:
        if state != "ok":
            print(f"取れなかった: {name} — {why}")
    print(f"PDF {sum(s == 'ok' for s, _, _ in res)}/{len(res)}")


def rows(questions, have):
    """have = {(分野, ファイル名(NFC)): 取り込んだときの相対パス}。id は元の表での順番(PDF が増えても変わらない)。"""
    count = collections.Counter()
    for r in questions:
        count[r["domain"]] += 1
        path = have.get((r["domain"], nfc(r["target_file_name"])))
        if path:
            yield {"id": f"{r['domain']}-{count[r['domain']]:02}", "kind": r["type"], "q": " ".join(r["question"].split()),
                   "relevant": [f"{SOURCE}:{path}#page={int(r['target_page_no'])}"], "expected": r["target_answer"]}


def golden(root, out):
    have = {(f.parent.name, nfc(f.name)): f.relative_to(root / "pdf").as_posix() for f in (root / "pdf").glob("*/*.pdf")}
    got = list(rows(table(root / "meta" / "rag_evaluation_result.csv"), have))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in got), encoding="utf-8")
    print(f"{len(got)} 問 {dict(collections.Counter(r['kind'] for r in got))} → {out}")


def rank(docs, want):
    return docs.index(want) + 1 if want in docs else None


def summary(rs):
    page = [rank(r["docs"], r["relevant"][0]) for r in rs]
    file = [rank(list(dict.fromkeys(d.split("#page=")[0] for d in r["docs"])), r["relevant"][0].split("#page=")[0]) for r in rs]

    def at(ranks, k):
        return sum(x is not None and x <= k for x in ranks) / len(ranks)
    return {"n": len(rs), "page@1": at(page, 1), "page@3": at(page, 3), "page@5": at(page, 5), "page@10": at(page, 10),
            "mrr": sum(1 / x for x in page if x) / len(page), "file@1": at(file, 1), "file@5": at(file, 5)}


def report(path):
    rs = [r for r in map(json.loads, open(path, encoding="utf-8")) if "_meta" not in r]
    bad = [r["id"] for r in rs if r.get("error")]
    rs = [r for r in rs if not r.get("error")]
    if not any(d.startswith(SOURCE + ":") for r in rs for d in r["docs"]):
        sys.exit(f"⛔ 結果に {SOURCE} の文書が 1 つもない — 別のインデックスを測っている(BASE を確かめる)")
    text = [r for r in rs if r["kind"] != "image"]
    groups = [("本文+表", text), ("全体", rs)]
    groups += [(k, [r for r in rs if r["kind"] == k]) for k in ("paragraph", "table", "image")]
    groups += [(d, [r for r in text if r["id"].rsplit("-", 1)[0] == d]) for d in dict.fromkeys(r["id"].rsplit("-", 1)[0] for r in text)]
    head = None
    for name, g in groups:
        if not g:
            continue
        s = summary(g)
        if head is None:
            head = list(s)
            print("| | " + " | ".join(head) + " |\n|" + "---|" * (len(head) + 1))
        print(f"| {name} | " + " | ".join(str(v) if isinstance(v, int) else f"{v:.3f}" for v in s.values()) + " |")
    ms = sorted(r["search_ms"] for r in rs)
    print(f"\n検索 p50 {ms[len(ms) // 2]}ms · p95 {ms[int(len(ms) * .95)]}ms · 縮退 {sum(bool(r['degraded']) for r in rs)} · 失敗 {bad}(分野ごとは本文+表だけ)")


def selftest():
    q = [{"domain": "it", "target_file_name": unicodedata.normalize("NFD", "がい.pdf"), "target_page_no": "3", "type": "table", "question": "a\nb", "target_answer": "x"},
         {"domain": "it", "target_file_name": "none.pdf", "target_page_no": "1", "type": "table", "question": "q", "target_answer": "x"},
         {"domain": "it", "target_file_name": "c.pdf", "target_page_no": "1", "type": "image", "question": "q", "target_answer": "x"}]
    got = list(rows(q, {("it", "がい.pdf"): "it/がい.pdf", ("it", "c.pdf"): "it/c.pdf"}))
    assert [r["id"] for r in got] == ["it-01", "it-03"] and got[0]["relevant"] == ["allganize-ja:it/がい.pdf#page=3"] and got[0]["q"] == "a b"
    s = summary([{"relevant": ["s:a.pdf#page=2"], "docs": ["s:a.pdf#page=9", "s:b.pdf#page=2", "s:a.pdf#page=2"]},
                 {"relevant": ["s:a.pdf#page=2"], "docs": ["s:b.pdf#page=2"]}])
    assert (s["page@1"], s["page@3"], s["file@1"], round(s["mrr"], 3)) == (0, .5, .5, .167), s
    print("selftest ok")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["fetch"] and len(a) == 2:
        fetch(Path(a[1]))
    elif a[:1] == ["golden"] and len(a) == 3:
        golden(Path(a[1]), Path(a[2]))
    elif a[:1] == ["report"] and len(a) == 2:
        report(a[1])
    elif a == ["selftest"]:
        selftest()
    else:
        sys.exit(__doc__)
