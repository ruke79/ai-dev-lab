"""E の表。答えるモデルを変えても、RAG と BM25 の差が残るか。使い方: summarize-e.py RUNS(D の chat-d* と E の chat-e* を読む)"""
import json,math,random,sys
from pathlib import Path
D=Path(sys.argv[1]); L=lambda n:{(r["id"],r["arm"]):r for r in map(json.loads,open(D/n,encoding="utf-8"))}; M=("bm25","rag")
def load(p):
    A,J,G,H=(L(p+x+".jsonl") for x in("","-judged","-gemini","-read")); K=[k for k in A if k[1] in M]
    j,g={k:J[k]["verdict"] for k in K},{k:G[k]["verdict"] for k in K}
    return A,{"確定":{k:g[k] if g[k]==j[k] else H[k]["verdict"] for k in K},"gemma4:26b":j,"Gemini":g}
def mc(b,c): n=b+c; return 1.0 if not n else min(1,2*sum(math.comb(n,i) for i in range(min(b,c)+1))/2**n)
(AD,VD),(AE,VE)=load("chat-d"),load("chat-e"); I=sorted({i for i,_ in AE}); assert set(AE)=={k for k in AD if k[1] in M}
bad=[k for k in AE if AE[k]["given"]!=AD[k]["given"]]; print("渡した資料が D と違う回答",len(bad),bad)
def gap(V): return [(V[i,"rag"]=="O")-(V[i,"bm25"]=="O") for i in I]
def ci(x):
    R=random.Random(1); b=sorted(sum(R.choices(x,k=len(x)))/len(x)*100 for _ in range(10000)); return f"{sum(x)/len(x)*100:+.1f}%({b[250]:+.1f} 〜 {b[9749]:+.1f})"
def line(n,V):
    x=gap(V); b,c=x.count(1),x.count(-1); return f"{n}: "+" ".join(f"{m} {sum(V[i,m]=='O' for i in I)}" for m in M)+f" | rag だけ {b} · bm25 だけ {c} p={mc(b,c):.6f}"
for n in VE: print(line("D "+n,VD[n])); print(line("E "+n,VE[n])); print("   差の変化 E − D",ci([e-d for e,d in zip(gap(VE[n]),gap(VD[n]))]))
S=[k for k in AE if VE["gemma4:26b"][k]!=VE["Gemini"][k]]; print("二つの判定が一致",len(AE)-len(S),"/",len(AE))
for v in "OX":
    V={**VE["確定"],**{k:v for k in S}}; print(line(f"E 割れた回答をすべて {v}",V),"| 差の変化",ci([e-d for e,d in zip(gap(V),gap(VD["確定"]))]))
for t,A,V in(("D",AD,VD["確定"]),("E",AE,VE["確定"])):
    for m in M:
        x=[i for i in I if V[i,m]=="X"]; h=[i for i in I if A[i,m]["has_section"]]
        print(t,m,"節あり",len(h),"そのうち正答",sum(V[i,m]=="O" for i in h),"| 節なしの正答",sum(V[i,m]=="O" for i in I if i not in h),"| 誤り",len(x),"うち「見つからない」",sum(A[i,m]["refused"] for i in x),"| 答えた秒の中央値",sorted(A[i,m]["llm_sec"] for i in I)[len(I)//2])
for m in M: print(m,"D だけ正答",[i for i in I if VD["確定"][i,m]=="O"!=VE["確定"][i,m]],"E だけ正答",[i for i in I if VE["確定"][i,m]=="O"!=VD["確定"][i,m]])
