#!/usr/bin/env python3
"""リポジトリのドキュメント検索 — 質問に合う文書 · 節 · 行の範囲 · 更新日を返す。答えは作らない: 呼んだ側がその節を開いて読む。

  index                 REPO の REF から Markdown を取り出し、変わったものだけインデックスし直す(INCLUDE に合い、SKIP に合わないもの)
  search "質問" [N]     端末で検索(既定 8 件)
  mcp                   Claude Code 用の MCP サーバー(stdio)— ツールは search_docs の 1 つ
  selftest              節の特定と MCP の応答を固定の例で確かめる(DB · モデルなし)

検索は domain-rag をそのまま使う。domain-rag の仮想環境の Python で実行し、model-serving(8000)と PostgreSQL が動いていること。
環境変数: REPO(必須、index のとき) · REF(HEAD) · INCLUDE(^docs/.*\\.md$) · SKIP(^docs/README\\.md$) ·
          DOCS_DB_URL(localhost の rag_docs) · DATA(~/.local/share/docs-search) · DR_MODEL_SERVING_URL
"""
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

E = os.environ
LAB = Path(__file__).resolve().parents[2]
REPO = Path(E.get("REPO", "."))
REF = E.get("REF", "HEAD")
DATA = Path(E.get("DATA", Path.home() / ".local/share/docs-search"))
DB = E.get("DOCS_DB_URL", "postgresql://postgres:postgres@localhost:5432/rag_docs")
INCLUDE = re.compile(E.get("INCLUDE", r"^docs/.*\.md$"))
SKIP = re.compile(E.get("SKIP", r"^docs/README\.md$"))
SOURCE = "docs"
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


def sections(text):
    """[(見出しのパス, 最初の行, 最後の行)] — domain-rag の chunker と同じ規則で見出しのパスを作る(行番号は 1 から)。"""
    lines, out, stack, fenced = text.replace("\r\n", "\n").split("\n"), [], [], False
    for n, line in enumerate(lines, 1):
        if FENCE.match(line):
            fenced = not fenced
        m = None if fenced else HEADING.match(line)
        if m:
            while stack and stack[-1][0] >= len(m[1]):
                stack.pop()
            stack.append((len(m[1]), m[2].strip()))
            out.append([" > ".join(h for _, h in stack), n, len(lines)])
            if len(out) > 1:
                out[-2][2] = n - 1
    return [tuple(x) for x in out]


def locate(text, heading, content):
    """チャンクのある行の範囲。同じ見出しが複数あるか節が長いときは、チャンクの最初の行で絞る。"""
    lines = text.replace("\r\n", "\n").split("\n")
    body = content.split("\n", 1)[1] if heading and content.startswith("[") and "\n" in content else content
    body = [x for x in body.split("\n") if x.strip()]
    spans = [(a, b) for h, a, b in sections(text) if h == heading] or [(1, len(lines))]
    for a, b in spans:
        for n in range(a, b + 1):
            if body and lines[n - 1].strip() and lines[n - 1].startswith(body[0]):
                return n if n > a + 1 else a, min(b, n + content.count("\n"))
    return spans[0]


def lab():
    sys.path.insert(0, str(LAB / "domain-rag"))
    E["DR_DB_URL"] = DB
    from domain_rag import config, db, ingest, search, upstream
    return config, db, ingest, search, upstream


def git(*a, **k):
    return subprocess.run(["git", "-C", str(REPO), *a], check=True, capture_output=True, **k).stdout


def index():
    config, db, ingest, _, upstream = lab()
    commit = git("rev-parse", "--verify", REF + "^{commit}").decode().strip()
    DATA.mkdir(parents=True, exist_ok=True)
    names = git("ls-tree", "-r", "--name-only", "-z", commit).decode().split("\0")
    keep = [f for f in names if f.endswith(".md") and INCLUDE.search(f) and not SKIP.search(f)]
    if not keep:
        sys.exit("⛔ 対象の文書がない(REPO · REF · INCLUDE を確認)")
    dates, day = {}, None
    for line in git("-c", "core.quotepath=off", "log", "--format=@%cs", "--name-only", commit, "--", "*.md").decode().splitlines():
        if line.startswith("@"):
            day = line[1:]
        elif line:
            dates.setdefault(line, day)
    with tempfile.TemporaryDirectory(dir=DATA) as t:           # 新しい写しをすべて作ってから入れ替える
        tarfile.open(fileobj=io.BytesIO(git("archive", commit, "--", *keep))).extractall(t, filter="data")
        toml = f'[[source]]\nname = "{SOURCE}"\nroot = {json.dumps(t)}\ninclude = ["*.md"]\n'
        (Path(t) / "sources.toml").write_text(toml, encoding="utf-8")
        s = config.Settings()
        pool = db.pool(s.db_url)
        try:
            db.migrate(pool, "drag", "rag", embedding_dim=s.embed_dim)
            reports = ingest.Ingestor(s, pool, upstream.ModelServing(s.model_serving_url, timeout_s=120),
                                      config.load_sources(str(Path(t) / "sources.toml"))).run()
        finally:
            pool.close()
        meta = {"commit": commit, "date": git("log", "-1", "--format=%cs", commit).decode().strip(),
                "files": {f: {"date": dates.get(f), "text": (Path(t) / f).read_text(encoding="utf-8-sig")} for f in keep}}
        tmp = DATA / "docs.json.tmp"
        tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        tmp.replace(DATA / "docs.json")
    for r in reports:
        print(f"文書 {r['documents']} · インデックス {r['indexed']} · 変更なし {r['skipped']} · 削除 {r['deleted']} · 失敗 {r['failed']}")
    print(f"基準 {commit[:9]} ({meta['date']})")
    if any(r["failed"] for r in reports):
        sys.exit(1)


class Search:
    def __init__(self):
        config, db, _, search, upstream = lab()
        s = config.Settings()
        self.scope = search.Scope
        self.r = search.Retriever(s, db.pool(s.db_url, read_only=True, size=2), upstream.ModelServing(s.model_serving_url),
                                  upstream.CircuitBreaker("embedding"), upstream.CircuitBreaker("rerank"))

    def __call__(self, question, n=8):
        meta = json.loads((DATA / "docs.json").read_text(encoding="utf-8"))     # インデックスし直したらすぐに反映する
        found = self.r.retrieve(question, 30, self.scope())
        out, seen = [], set()
        for h in found.hits:
            path = h.path
            if (path, h.heading) in seen or path not in meta["files"]:
                continue
            seen.add((path, h.heading))
            f = meta["files"][path]
            a, b = locate(f["text"], h.heading, h.content)
            body = h.content.split("\n", 1)[1] if h.heading and "\n" in h.content else h.content
            out.append({"path": path, "lines": [a, b], "heading": h.heading, "date": f["date"],
                        "excerpt": " ".join(body.split())[:300]})
            if len(out) == n:
                break
        return {"commit": meta["commit"][:9], "date": meta["date"], "degraded": found.degraded, "hits": out}


def render(r):
    out = []
    if r["degraded"]:
        out.append(f"⚠️ 検索の一部が動いていない({', '.join(r['degraded'])}) — 結果が悪い可能性があるので grep でも探すこと。")
    for i, h in enumerate(r["hits"], 1):
        out.append(f"{i}. {h['path']}:{h['lines'][0]}-{h['lines'][1]} (更新 {h['date']})\n   § {h['heading'] or '(見出しなし)'}\n   {h['excerpt']}")
    out.append(f"インデックスの基準: コミット {r['commit']} ({r['date']})。行番号はそのコミットのもの — ずれていれば見出しで探すこと。抜粋だけで答えず、その節を開いて確かめること。")
    return "\n".join(out)


TOOL = {
    "name": "search_docs",
    "description": "このリポジトリの設計 · 運用ドキュメント(Markdown)を意味で検索する。文書のパス · 行の範囲 · 見出し · 更新日を関連度の順に返す。"
                   "「なぜそう決めたか · どう直したか · 手順 · 基準値」をドキュメントから探すときは、grep より先に使う。"
                   "結果は場所の案内 — その節を Read で開いて確かめてから答える。答えのない質問にも結果は出る。コードの検索には使わない。",
    "inputSchema": {"type": "object", "properties": {
        "question": {"type": "string", "description": "探したい内容を日本語の文で"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8}}, "required": ["question"]},
    "annotations": {"readOnlyHint": True},
}


def reply(msg, call):
    """MCP のリクエスト 1 件 → 応答(通知なら None)。"""
    mid, method, p = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    ok = lambda r: {"jsonrpc": "2.0", "id": mid, "result": r}
    if method == "initialize":
        return ok({"protocolVersion": p.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                   "serverInfo": {"name": "docs-search", "version": "1"}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [TOOL]})
    if method == "tools/call" and p.get("name") == TOOL["name"]:
        a = p.get("arguments") or {}
        try:
            q = str(a.get("question") or "").strip()
            if not q:
                raise ValueError("question が空")
            text, bad = render(call(q[:1000], max(1, min(20, int(a.get("limit") or 8))))), False
        except Exception as e:  # noqa: BLE001 — ツールが失敗してもサーバーは続ける。接続文字列が漏れないよう、種類だけを返す
            print(repr(e), file=sys.stderr)
            text, bad = f"ドキュメント検索を使えない({type(e).__name__}) — grep で探すこと。", True
        return ok({"content": [{"type": "text", "text": text}], "isError": bad})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown: {method}"}}


def mcp():
    engine = []

    def call(q, n):
        if not engine:
            engine.append(Search())
        return engine[0](q, n)
    for line in sys.stdin:
        if line.strip():
            r = reply(json.loads(line), call)
            if r is not None:
                print(json.dumps(r, ensure_ascii=False), flush=True)


def selftest():
    doc = "# 甲\n冒頭\n## 乙\n本文 1\n\n本文 2\n```\n# コメント\n```\n## 丙\n終わり\n## 乙\n二つ目"
    assert sections(doc) == [("甲", 1, 2), ("甲 > 乙", 3, 9), ("甲 > 丙", 10, 11), ("甲 > 乙", 12, 13)], sections(doc)
    assert locate(doc, "甲 > 乙", "[甲 > 乙]\n本文 1") == (3, 5)
    assert locate(doc, "甲 > 乙", "[甲 > 乙]\n本文 2\n```") == (6, 8)
    assert locate(doc, "甲 > 乙", "[甲 > 乙]\n二つ目") == (12, 13)      # 同じ見出しの 2 つ目の節
    assert locate(doc, "ない見出し", "[ない見出し]\nない文") == (1, 13)
    res = {"commit": "abc", "date": "2026-01-01", "degraded": ["rerank"], "hits": [
        {"path": "docs/1.md", "lines": [3, 9], "heading": "甲 > 乙", "date": "2026-01-01", "excerpt": "本文"}]}
    c = lambda name, args, f: reply({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, f)
    good = c("search_docs", {"question": "q", "limit": 99}, lambda q, n: res if n == 20 else None)["result"]
    assert not good["isError"] and "docs/1.md:3-9" in good["content"][0]["text"] and "⚠️" in good["content"][0]["text"]

    def down(q, n):
        raise RuntimeError("password=秘密")
    err = sys.stderr
    sys.stderr = io.StringIO()
    try:
        bad, empty = c("search_docs", {"question": "q"}, down)["result"], c("search_docs", {}, down)["result"]
    finally:
        sys.stderr = err
    assert bad["isError"] and "秘密" not in bad["content"][0]["text"] and empty["isError"]
    assert reply({"method": "notifications/initialized"}, down) is None
    assert reply({"id": 2, "method": "tools/list"}, down)["result"]["tools"][0]["name"] == "search_docs"
    assert "error" in reply({"id": 3, "method": "no/such"}, down) and "error" in c("other", {}, down)
    print("selftest ok")


def main(a):
    if a[:1] == ["search"] and len(a) in (2, 3):
        print(render(Search()(a[1], int(a[2]) if len(a) == 3 else 8)))
    elif len(a) == 1 and a[0] in ("index", "mcp", "selftest"):
        {"index": index, "mcp": mcp, "selftest": selftest}[a[0]]()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
