"""F で両方の方式に渡す、読むだけの grep · glob(MCP、stdio)。Antigravity CLI の grep はシェル経由なので、シェルを許可しないで済むように用意した。
使い方: files-mcp.py REPO(git のクローン)。git に入っているファイルだけを見る。"""
import fnmatch,json,subprocess,sys
REPO=sys.argv[1]; S={"type":"string"}; N={"type":"integer"}; CAP=20000
TOOLS=[{"name":"grep","description":"ファイルの中身を正規表現(ERE)で探す。結果は「パス:行番号:行」","inputSchema":{"type":"object","required":["pattern"],"properties":{
  "pattern":S,"path":{**S,"description":"フォルダーかファイル(リポジトリからの相対パス)。省くと全体"},"ignore_case":{"type":"boolean"},"files_only":{"type":"boolean","description":"当たったファイル名だけを返す"},
  "context":{**N,"description":"前後に付ける行数"},"limit":{**N,"description":"返す行数の上限(既定 200)"}}}},
 {"name":"glob","description":"ファイル名をパターンで探す。例: docs/63-*.md","inputSchema":{"type":"object","required":["pattern"],"properties":{"pattern":S}}}]
def git(*a):
    p=subprocess.run(["git","-C",REPO,*a],capture_output=True,text=True,errors="replace",timeout=30)
    if p.returncode>1: raise ValueError(p.stderr.strip()[:300])
    return p.stdout.splitlines()
def rel(p): p=p.removeprefix(REPO).strip("/"); return ":(literal)"+(p or ".")
def call(n,a):
    if n=="grep":
        o=["-l"] if a.get("files_only") else ["-n",f"-C{int(a['context'])}"] if a.get("context") else ["-n"]
        L=git("grep","-I","-E",*(["-i"] if a.get("ignore_case") else []),*o,"-e",a["pattern"],"--",rel(a.get("path") or "")); k=int(a.get("limit") or 200)
    elif n=="glob": L=[f for f in git("ls-files","-z")[0].split("\0") if f and fnmatch.fnmatch(f,a["pattern"].removeprefix(REPO).lstrip("/"))]; k=200
    else: raise ValueError(f"知らない道具: {n}")
    t="\n".join(x[:500] for x in L[:k])[:CAP]
    return (t or "見つかりませんでした")+(f"\n(全 {len(L)} 行。長いので途中まで — 条件を絞ってください)" if len(L)>k or len(t)==CAP else "")
for l in sys.stdin:
    m=json.loads(l); i=m.get("id"); M=m.get("method")
    if i is None: continue
    if M=="initialize": r={"result":{"protocolVersion":m["params"].get("protocolVersion","2025-06-18"),"capabilities":{"tools":{}},"serverInfo":{"name":"files","version":"1"}}}
    elif M=="tools/list": r={"result":{"tools":TOOLS}}
    elif M=="ping": r={"result":{}}
    elif M=="tools/call":
        try: r={"result":{"content":[{"type":"text","text":call(m["params"]["name"],m["params"].get("arguments") or {})}]}}
        except Exception as e: r={"result":{"content":[{"type":"text","text":f"エラー: {e}"}],"isError":True}}
    else: r={"error":{"code":-32601,"message":"method not found"}}
    print(json.dumps({"jsonrpc":"2.0","id":i,**r},ensure_ascii=False),flush=True)
