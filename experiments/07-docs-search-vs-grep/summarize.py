"""結果の表を作る。使い方: summarize.py RUNS(ranks.jsonl · accept.jsonl · answers.jsonl · judged.jsonl · read.jsonl のあるフォルダー)"""
import json,math,random,statistics as st,sys
from pathlib import Path
D=Path(sys.argv[1]); L=lambda n:[json.loads(l) for l in open(D/n,encoding="utf-8")] if (D/n).exists() else []
R=[r for r in L("ranks.jsonl") if r["path"]]; ok={(r["id"],r["path"]) for r in L("accept.jsonl") if r["verdict"]=="O"}
print("A. 元の文書が上位 1/3/5/10 位 | 別の文書の答えも認めた 1/3 位")
for m in("grep","bm25","rag"):
    k=[r[m].index(r["path"])+1 if r["path"] in r[m] else 99 for r in R]
    print(m,[sum(x<=t for x in k) for t in(1,3,5,10)],"|",[sum(any(p==r["path"] or (r["id"],p) in ok for p in r[m][:t]) for r in R) for t in(1,3)])
def mcnemar(b,c):
    n=b+c; return 1.0 if not n else min(1,2*sum(math.comb(n,i) for i in range(min(b,c)+1))/2**n)
H={(r["id"],m):r["path"] in r[m][:3] for r in R for m in("grep","bm25","rag")}
for m in("grep","bm25"):
    b=sum(H[r["id"],"rag"] and not H[r["id"],m] for r in R); c=sum(H[r["id"],m] and not H[r["id"],"rag"] for r in R); print(f"3 位以内 rag だけ {b} · {m} だけ {c} · p={mcnemar(b,c):.4f}")
A={(r["id"],r["arm"]):r for r in L("answers.jsonl") if r["ok"]}; I=sorted({i for i,_ in A}); rng=random.Random(1)
print("B. grep → tool、質問ごとの差の平均と 95% 区間(ブートストラップ 1 万回)")
for n,f in(("sec",lambda r:r["sec"]),("calls",lambda r:len(r["tools"])),("tokens",lambda r:r["tokens"]),("cost",lambda r:r["cost"])):
    g=[f(A[i,"grep"]) for i in I]; t=[f(A[i,"tool"]) for i in I]; d=[y-x for x,y in zip(g,t)]
    bs=sorted(st.mean(rng.choices(d,k=len(d))) for _ in range(10000))
    print(n,"平均",round(st.mean(g),4),round(st.mean(t),4),"中央値",round(st.median(g),4),round(st.median(t),4),"差",round(st.mean(d),4),[round(bs[250],4),round(bs[9750],4)],"tool が小さい質問",sum(x<0 for x in d),"/",len(d))
    if n=="sec": print("  tool が 10 秒以上遅い質問",[(i,A[i,"grep"]["sec"],A[i,"tool"]["sec"]) for i,x in zip(I,d) if x>=10])
# 56〜75 行目は、測る側が同じ CPU で採点の試し実行を 1 分重ねてしまった区間。その行を含む質問を除いて時間を数え直す
W=L("answers.jsonl"); bad={r["id"] for r in W[55:75]}; J=[i for i in I if i not in bad]; d=[A[i,"tool"]["sec"]-A[i,"grep"]["sec"] for i in J]
bs=sorted(st.mean(rng.choices(d,k=len(d))) for _ in range(10000)); m=lambda a,k:round(st.mean(A[i,a][k] for i in J),2)
print("重なりを除く",len(J),"問 sec",m("grep","sec"),m("tool","sec"),"差",round(st.mean(d),2),[round(bs[250],2),round(bs[9750],2)],"tokens",m("grep","tokens"),m("tool","tokens"))
for n in("read.jsonl","judged.jsonl","gemini.jsonl"):
    V={(r["id"],r["arm"]):r["verdict"] for r in L(n)}; q=[i for i in I if (i,"grep") in V and (i,"tool") in V]
    for s in("q","n"):
        x=[i for i in q if i[0]==s]
        if x: b=sum(V[i,"tool"]=="O"!=V[i,"grep"] for i in x); c=sum(V[i,"grep"]=="O"!=V[i,"tool"] for i in x); print(n,s,len(x),"grep",sum(V[i,"grep"]=="O" for i in x),"tool",sum(V[i,"tool"]=="O" for i in x),"tool だけ",b,"grep だけ",c,f"p={mcnemar(b,c):.3f}")
    print("  X",sorted(k for k,v in V.items() if v=="X"))
