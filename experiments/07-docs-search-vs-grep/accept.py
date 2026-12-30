"""上位 3 位に入った「正解以外の文書」に同じ答えがあるかを手元の LLM(gemma4:12b)に判定させる。どの方式が出した文書かは渡さない。
使い方: accept.py CORPUS QUESTIONS RANKS OUT(途中から再開できる)。文書が長いので、質問と期待回答に近い部分 3 か所(各 1,500 字まで)を見せる。"""
import json,math,re,sys,urllib.request,collections,random
from pathlib import Path
C=Path(sys.argv[1]); Q={r["id"]:r for r in map(json.loads,open(sys.argv[2],encoding="utf-8"))}; OUT=Path(sys.argv[4])
def toks(t): return [w[i:i+2] if not w[0].isascii() else w for w in re.findall(r"[a-z0-9_]+|[ぁ-んァ-ヶー一-龥々]+",t.lower()) for i in (range(max(1,len(w)-1)) if not w[0].isascii() else [0])]
def parts(path,q):
    ch,b=[], ""
    for p in re.split(r"\n\s*\n",(C/path).read_text(encoding="utf-8")):
        if b and len(b)+len(p)>1200: ch.append(b); b=""
        b+="\n\n"+p
    ch.append(b); cs=[collections.Counter(toks(x)) for x in ch]; df=collections.Counter(t for c in cs for t in c); qs=set(toks(q))
    sc=[sum(math.log(1+len(ch)/df[t])*c[t]/(c[t]+1.2) for t in qs if t in c) for c in cs]
    return "\n\n---\n\n".join(ch[i][:1500] for i in sorted(sorted(range(len(ch)),key=lambda i:-sc[i])[:3]))
P="""次の文書の抜粋だけを読んで、質問に「期待する答え」と同じ内容で答えられるかを判定してください。

質問: %s
期待する答え: %s

文書の抜粋:
%s

- 期待する答えの要点が抜粋に書かれていれば O
- 話題が近いだけ、要点の一部しかない、違う内容なら X"""
F={"type":"object","properties":{"reason":{"type":"string","maxLength":200},"verdict":{"type":"string","enum":["O","X"]}},"required":["reason","verdict"]}
J=sorted({(r["id"],p) for r in map(json.loads,open(sys.argv[3],encoding="utf-8")) if r["path"] for m in("grep","bm25","rag") for p in r[m][:3] if p!=r["path"]})
done={(r["id"],r["path"]) for r in map(json.loads,open(OUT,encoding="utf-8"))} if OUT.exists() else set(); random.seed(7); random.shuffle(J)
with open(OUT,"a",encoding="utf-8") as f:
    for i,p in J:
        if (i,p) in done: continue
        q=Q[i]; b={"model":"gemma4:12b","stream":False,"think":False,"keep_alive":-1,"format":F,"options":{"num_ctx":8192,"num_gpu":40,"temperature":0,"seed":1},
          "messages":[{"role":"user","content":P%(q["q"],q["expected"],parts(p,q["q"]+" "+q["expected"]))}]}
        r=urllib.request.Request("http://localhost:11434/api/chat",json.dumps(b).encode(),{"Content-Type":"application/json"})
        v=json.loads(json.load(urllib.request.urlopen(r,timeout=300))["message"]["content"])
        f.write(json.dumps({"id":i,"path":p,**v},ensure_ascii=False)+"\n"); f.flush()
print(len(J))
