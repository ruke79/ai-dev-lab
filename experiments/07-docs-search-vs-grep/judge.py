"""回答の正誤を手元の LLM(gemma4:26b)に判定させる。どちらの答えかは渡さず、順番も混ぜる。使い方: judge.py CORPUS QUESTIONS ANSWERS OUT(途中から再開できる)
答えのない質問は LLM に渡さない — 「ドキュメントにない」と答えていれば O。"""
import json,random,re,sys,urllib.request
from pathlib import Path
C=Path(sys.argv[1]); Q={r["id"]:r for r in map(json.loads,open(sys.argv[2],encoding="utf-8"))}; OUT=Path(sys.argv[4])
A={(r["id"],r["arm"]):r for r in map(json.loads,open(sys.argv[3],encoding="utf-8")) if r["ok"]}
def section(r):
    st,cur,fen=[],None,False
    for l in (C/r["path"]).read_text(encoding="utf-8").split("\n"):
        if re.match(r"\s*(```|~~~)",l): fen=not fen
        m=None if fen else re.match(r"(#{1,6})\s+(.+)",l)
        if m:
            if cur is not None: break
            while st and st[-1][0]>=len(m[1]): st.pop()
            st.append((len(m[1]),m[2].strip()))
            if " > ".join(h for _,h in st)==r["heading"]: cur=[]
        elif cur is not None: cur.append(l)
    return "\n".join(cur)
P="""質問への回答が正しいかを判定してください。

質問: %s
期待する答え: %s
元の資料(正しい情報):
%s

判定する回答:
%s

- 期待する答えの要点が回答に含まれ、元の資料と食い違わなければ O
- 要点が抜けている、数値や結論が違う、「ない」と答えている場合は X
- 期待する答えより詳しいこと、元の資料にない補足があること、言い回しの違いは減点しない"""
F={"type":"object","properties":{"reason":{"type":"string"},"verdict":{"type":"string","enum":["O","X"]}},"required":["reason","verdict"]}
def ask(q,a):
    b={"model":"gemma4:26b","stream":False,"think":False,"keep_alive":"5m","format":F,"options":{"num_ctx":8192,"temperature":0,"seed":1},
       "messages":[{"role":"user","content":P%(q["q"],q["expected"],section(q)[:3000],a)}]}
    r=urllib.request.Request("http://localhost:11434/api/chat",json.dumps(b).encode(),{"Content-Type":"application/json"})
    return json.loads(json.load(urllib.request.urlopen(r,timeout=600))["message"]["content"])
done={(r["id"],r["arm"]) for r in map(json.loads,open(OUT,encoding="utf-8"))} if OUT.exists() else set()
K=[k for k in sorted(A) if k not in done]; random.seed(7); random.shuffle(K)
with open(OUT,"a",encoding="utf-8") as f:
    for k in K:
        q=Q[k[0]]; a=A[k]["answer"]
        v=ask(q,re.sub(r"\n+根拠[::].*","",a,flags=re.S)) if q["path"] else {"verdict":"O" if re.search("ドキュメントにない|見つかりませんでした",a) else "X","reason":"「ない」と答えたか"}
        f.write(json.dumps({"id":k[0],"arm":k[1],**v},ensure_ascii=False)+"\n"); f.flush()
