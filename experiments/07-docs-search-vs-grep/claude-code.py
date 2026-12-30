"""B. 同じ質問を Claude Code に 2 通りで解かせる(grep だけ / 検索の道具も)。使い方: claude-code.py REPO QUESTIONS OUT [並列数]
REPO: ecommerce-msa-portfolio のクローン。検索の道具は DOCS_DB_URL · DATA(docs-search.py index の置き場所)· PY(domain-rag の仮想環境の Python)を使う。
途中で止めても、もう一度実行すると続きから。"""
import json,os,subprocess,sys,tempfile,time
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
REPO,Q,OUT=Path(sys.argv[1]),sys.argv[2],Path(sys.argv[3]); PAR=int(sys.argv[4]) if len(sys.argv)>4 else 4
LAB=Path(__file__).resolve().parents[2]; TMP=Path(tempfile.mkdtemp())
MCP={"grep":{"mcpServers":{}},"tool":{"mcpServers":{"docs":{"command":os.environ["PY"],"args":[str(LAB/"ops/tools/docs-search.py"),"mcp"],
     "env":{k:os.environ[k] for k in("DOCS_DB_URL","DATA") if k in os.environ}}}}}
for a,c in MCP.items(): (TMP/f"{a}.json").write_text(json.dumps(c))
PROMPT="このリポジトリのドキュメント(docs/、ops/)から答えを探し、日本語で 5 文以内で答えてください。最後の行に、根拠として開いたファイルと節を「根拠: パス § 節」と書いてください。ドキュメントに答えがなければ「ドキュメントにない」と答えてください。\n\n質問: "
BASE="Read,Grep,Glob"
def one(r,arm):
    c=["claude","-p",PROMPT+r["q"],"--model","sonnet","--tools",BASE,"--allowedTools",BASE+(",mcp__docs__search_docs" if arm=="tool" else ""),"--strict-mcp-config",
       "--mcp-config",str(TMP/f"{arm}.json"),"--setting-sources","project","--no-session-persistence","--max-budget-usd","0.6","--output-format","stream-json","--verbose"]
    t=time.monotonic(); p=subprocess.run(c,cwd=REPO,capture_output=True,text=True,timeout=300,stdin=subprocess.DEVNULL); sec=round(time.monotonic()-t,1)
    ev=[json.loads(l) for l in p.stdout.splitlines() if l.startswith("{")]; end=next((e for e in ev if e["type"]=="result"),{}); u=end.get("usage") or {}
    init=next((e for e in ev if e.get("subtype")=="init"),{})
    use=[[b["name"],b["input"]] for e in ev if e["type"]=="assistant" for b in e["message"]["content"] if b["type"]=="tool_use"]
    ok=end.get("subtype")=="success" and not end.get("is_error") and (arm=="grep" or any(m["status"]=="connected" for m in init.get("mcp_servers",[])))
    return {"id":r["id"],"arm":arm,"ok":ok,"sec":sec,"cost":end.get("total_cost_usd"),"tokens":sum(u.get(k,0) for k in("input_tokens","cache_creation_input_tokens","cache_read_input_tokens","output_tokens")),
            "model":init.get("model"),"answer":(end.get("result") or "").strip(),"tools":use,"error":"" if ok else (p.stderr or str(end))[-300:]}
done={(x["id"],x["arm"]) for x in map(json.loads,open(OUT,encoding="utf-8")) if x["ok"]} if OUT.exists() else set()
R=[r for r in map(json.loads,open(Q,encoding="utf-8")) if not r["drop"]]
# 順番による偏りを減らすため、先に走らせる側を質問ごとに入れ替える
jobs=[(r,a) for i,r in enumerate(R) for a in (("grep","tool") if i%2 else ("tool","grep")) if (r["id"],a) not in done]
with ThreadPoolExecutor(PAR) as ex,open(OUT,"a",encoding="utf-8") as f:
    for z in as_completed([ex.submit(one,*j) for j in jobs]):
        x=z.result(); f.write(json.dumps(x,ensure_ascii=False)+"\n"); f.flush(); print(x["id"],x["arm"],x["ok"],x["sec"],len(x["tools"]),x["error"][:120],flush=True)
