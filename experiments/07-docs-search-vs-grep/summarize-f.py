"""F の表。探し直せる Gemini に検索の道具を足すと何が変わるか。使い方: summarize-f.py RUNS(agent-gemini*.jsonl を読む)"""
import collections,json,math,random,statistics as st,sys
from pathlib import Path
D=Path(sys.argv[1]); R=[json.loads(l) for l in open(D/"agent-gemini.jsonl",encoding="utf-8")]; L=lambda n:{(r["id"],r["arm"]):r for r in map(json.loads,open(D/n,encoding="utf-8"))}
A={(r["id"],r["arm"]):r for r in R if r["ok"]}; I=sorted({i for i,_ in A}); assert set(A)=={(i,a) for i in I for a in("grep","tool")}; rng=random.Random(1)
print("回答",len(A),"質問",len(I),"失敗してやり直した実行",sum(not r["ok"] for r in R))
def mc(b,c): n=b+c; return 1.0 if not n else min(1,2*sum(math.comb(n,i) for i in range(min(b,c)+1))/2**n)
schema=lambda t:t[0]=="read_file" and "/mcp/" in json.dumps(t[1])   # 道具の説明書を読むだけの呼び出し。CLI の都合なので数えない
calls=lambda r:[t for t in r["tools"] if not schema(t)]
print("grep → tool、質問ごとの差の平均と 95% 区間(ブートストラップ 1 万回)")
for n,f in(("sec",lambda r:r["sec"]),("calls",lambda r:len(calls(r))),("calls(説明書の読み取りも数える)",lambda r:len(r["tools"])),("tokens",lambda r:r["tokens"]),("tokens(キャッシュの読み出しを除く)",lambda r:r["tokens"]-r["usage"].get("cache_read_tokens",0))):
    g=[f(A[i,"grep"]) for i in I]; t=[f(A[i,"tool"]) for i in I]; d=[y-x for x,y in zip(g,t)]; b=sorted(st.mean(rng.choices(d,k=len(d))) for _ in range(10000))
    print(n,"平均",round(st.mean(g),1),round(st.mean(t),1),f"{(st.mean(t)/st.mean(g)-1)*100:+.0f}%","中央値",round(st.median(g),1),round(st.median(t),1),"差",round(st.mean(d),1),[round(b[250],1),round(b[9749],1)],"tool が小さい質問",sum(x<0 for x in d),"/",len(d))
for a in("grep","tool"):
    print(a,"使った道具",dict(collections.Counter(t[0] for i in I for t in calls(A[i,a]))),"DONE でない呼び出し",sum(t[2]!="DONE" for i in I for t in A[i,a]["tools"]),"search_docs を使った質問",sum(any(t[0]=="search_docs" for t in A[i,a]["tools"]) for i in I))
J,G=L("agent-gemini-judged.jsonl"),L("agent-gemini-gemini.jsonl"); H=L("agent-gemini-read.jsonl") if (D/"agent-gemini-read.jsonl").exists() else {}
j={k:J[k]["verdict"] for k in A}; g={k:G[k]["verdict"] if k in G else j[k] for k in A}   # 答えのない質問(n*)は「ない」と答えたかだけを見る
S=[k for k in A if j[k]!=g[k]]; V={"gemma4:26b":j,"Gemini":g}; print("二つの判定が一致",sum(k in G for k in A)-len(S),"/",sum(k in G for k in A))
if all(k in H for k in S): V={"確定":{k:H[k]["verdict"] if k in S else j[k] for k in A},**V}
for v in "OX": V[f"割れた回答をすべて {v}"]={k:v if k in S else j[k] for k in A}
for n,v in V.items():
    for s in("q","n"):
        x=[i for i in I if i[0]==s]; b=sum(v[i,"tool"]=="O"!=v[i,"grep"] for i in x); c=sum(v[i,"grep"]=="O"!=v[i,"tool"] for i in x)
        print(n,s,len(x),"grep",sum(v[i,"grep"]=="O" for i in x),"tool",sum(v[i,"tool"]=="O" for i in x),"tool だけ",b,"grep だけ",c,f"p={mc(b,c):.3f}")
    print("  X",sorted(k for k in A if v[k]=="X"))
