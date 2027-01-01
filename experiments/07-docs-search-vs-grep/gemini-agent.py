"""F. B と同じ比較を、Claude Code の代わりに Gemini(Antigravity CLI `agy`)で行う。使い方: gemini-agent.py REPO QUESTIONS OUT MODEL [並列数 [問数の上限]]
REPO: ecommerce-msa-portfolio のクローン。環境変数は claude-code.py と同じ(DOCS_DB_URL · DATA · PY)。途中で止めても、もう一度実行すると続きから。
方式ごとに REPO を写し、その中にエージェントの定義と MCP の設定を置く。利用者の設定は変えない。
シェル · 書き込み · Web は拒否し、どちらの方式にも読むだけの grep · glob(files-mcp.py)を渡す。Antigravity CLI の grep はシェル経由なので。"""
import json,os,re,subprocess,sys,tempfile,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
REPO,Q,OUT,MODEL=Path(sys.argv[1]).resolve(),sys.argv[2],Path(sys.argv[3]),sys.argv[4]; PAR=int(sys.argv[5]) if len(sys.argv)>5 else 4; LIM=int(sys.argv[6]) if len(sys.argv)>6 else 9999
HERE=Path(__file__).resolve().parent; LAB=HERE.parents[1]; TMP=Path(tempfile.mkdtemp())
PROMPT=re.search(r'^PROMPT="(.*)"$',(HERE/"claude-code.py").read_text(encoding="utf-8"),re.M)[1].replace("\\n","\n")   # B と同じ文
DOCS={"command":os.environ["PY"],"args":[str(LAB/"ops/tools/docs-search.py"),"mcp"],"env":{k:os.environ[k] for k in("DOCS_DB_URL","DATA") if k in os.environ}}
for a in("grep","tool"):
    w=TMP/a; subprocess.run(["git","clone","-q",str(REPO),str(w)],check=True); (w/".agents/agents").mkdir(parents=True)
    (w/".agents/mcp_config.json").write_text(json.dumps({"mcpServers":{"files":{"command":sys.executable,"args":[str(HERE/"files-mcp.py"),str(w)]},**({"docs":DOCS} if a=="tool" else {})}}))
    (w/".agents/agents/docs-qa.md").write_text(f"""---
name: docs-qa
description: リポジトリのドキュメントを読んで質問に答える
tools:
  - read_file
mainAgent: true
subagent: false
excludeDefaultComponents: false
---
リポジトリのドキュメントを読んで質問に答えるアシスタントです。リポジトリの場所は {w} です。
""",encoding="utf-8")
SET=json.dumps({"trustedWorkspaces":[str(TMP/a) for a in("grep","tool")],"permissions":{"allow":["mcp(files/*)","mcp(docs/search_docs)"],"deny":["command(*)","write_file(*)","read_url(*)","execute_url(*)"]}})
def clean(s): return s.replace(f"file://{TMP}/","").replace(f"{TMP}/","").replace(str(Path.home()),"~")   # 測った PC の場所を記録に残さない
def one(r,arm):
    c=["agy","-p",PROMPT+r["q"],"--agent","docs-qa","--model",MODEL,"--settings",SET,"--output-format","stream-json"]
    t=time.monotonic(); err=""
    try: p=subprocess.run(c,cwd=TMP/arm,capture_output=True,text=True,timeout=300,stdin=subprocess.DEVNULL); out,err=p.stdout,p.stderr
    except subprocess.TimeoutExpired: out,err="","300 秒を超えた"
    sec=round(time.monotonic()-t,1); ev=[json.loads(l) for l in out.splitlines() if l.startswith("{")]; end=next((e["result"] for e in ev if e["event"]=="result"),{}); u=end.get("usage") or {}
    use=[]
    for s in(e["step_update"] for e in ev if e["event"]=="step_update"):
        if s.get("step_type")=="tool" and s["state"]!="ACTIVE":
            p=s["tool_info"].get("parameters") or {}; mcp=s["tool_name"]=="call_mcp_tool"
            use.append([p.get("ToolName") if mcp else s["tool_name"],(p.get("Arguments") if mcp else p),s["state"]])
    a=(end.get("response") or "").strip(); ok=end.get("status")=="SUCCESS" and bool(a)
    x={"id":r["id"],"arm":arm,"ok":ok,"sec":sec,"tokens":sum(u.get(k,0) for k in("input_tokens","cache_read_tokens","output_tokens")),"usage":u,"model":MODEL,"answer":a,"tools":use,"error":"" if ok else (err or str(end))[-300:]}
    return json.loads(clean(json.dumps(x,ensure_ascii=False)))
done={(x["id"],x["arm"]) for x in map(json.loads,open(OUT,encoding="utf-8")) if x["ok"]} if OUT.exists() else set()
R=[r for r in map(json.loads,open(Q,encoding="utf-8")) if not r["drop"]][:LIM]
# 順番による偏りを減らすため、先に走らせる側を質問ごとに入れ替える
jobs=[(r,a) for i,r in enumerate(R) for a in (("grep","tool") if i%2 else ("tool","grep")) if (r["id"],a) not in done]
bad=0
with ThreadPoolExecutor(PAR) as ex,open(OUT,"a",encoding="utf-8") as f:
    Z=[ex.submit(one,*j) for j in jobs]
    for z in as_completed(Z):
        if z.cancelled(): continue
        x=z.result(); f.write(json.dumps(x,ensure_ascii=False)+"\n"); f.flush(); print(x["id"],x["arm"],x["ok"],x["sec"],len(x["tools"]),x["error"][:160],flush=True)
        bad=0 if x["ok"] else bad+1
        if bad==4: print("続けて 4 回失敗 — 利用枠が切れた可能性があるので止める"); [y.cancel() for y in Z]
