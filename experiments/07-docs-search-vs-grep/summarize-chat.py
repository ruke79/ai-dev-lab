"""C の表。使い方: summarize-chat.py RUNS(chat.jsonl · chat-judged.jsonl · chat-gemini.jsonl · chat-read.jsonl)"""
import collections,json,math,sys
from pathlib import Path
D=Path(sys.argv[1]); L=lambda n:{(r["id"],r["arm"]):r for r in map(json.loads,open(D/n,encoding="utf-8"))}
A,J,G,H=L("chat.jsonl"),L("chat-judged.jsonl"),L("chat-gemini.jsonl"),L("chat-read.jsonl"); I=sorted({i for i,_ in A if i[0]=="q"}); N=sorted({i for i,_ in A if i[0]=="n"}); M=("grep","bm25","rag")
F={k:(G[k]["verdict"] if G[k]["verdict"]==J[k]["verdict"] else H[k]["verdict"]) for k in G}
def mc(b,c): n=b+c; return 1.0 if not n else min(1,2*sum(math.comb(n,i) for i in range(min(b,c)+1))/2**n)
for name,V in(("確定",F),("gemma4:26b",{k:v["verdict"] for k,v in J.items()}),("Gemini",{k:v["verdict"] for k,v in G.items()})):
    o={(i,m):V[i,m]=="O" for i in I for m in M}; print(name,{m:sum(o[i,m] for i in I) for m in M},*(f"| rag だけ {(b:=sum(o[i,'rag'] and not o[i,m] for i in I))} · {m} だけ {(c:=sum(o[i,m] and not o[i,'rag'] for i in I))} p={mc(b,c):.4f}" for m in("grep","bm25")))
for m in M:
    x=[i for i in I if F[i,m]=="X"]; print(m,"節が資料に",sum(A[i,m]["has_section"] for i in I),"文書が資料に",sum(A[i,m]["has_doc"] for i in I),"| 誤り",len(x),"うち「見つからない」",sum(A[i,m]["refused"] for i in x),"違う答え",[i for i in x if not A[i,m]["refused"]],"| 節ありの正答",sum(F[i,m]=="O" for i in I if A[i,m]["has_section"]),"節なしの正答",sum(F[i,m]=="O" for i in I if not A[i,m]["has_section"]),"| 答えなし 8 問で断った",sum(A[i,m]["refused"] for i in N))
# q35 は同じ抜けのある答えが 3 方式にあり、判定がそろっていない。そろえた場合の値
for v in "OX":
    o={k:(v if k[0]=="q35" else x)=="O" for k,x in F.items()}; print("q35 をすべて",v,{m:sum(o[i,m] for i in I) for m in M},*(f"{m} p={mc(sum(o[i,'rag'] and not o[i,m] for i in I),sum(o[i,m] and not o[i,'rag'] for i in I)):.4f}" for m in("grep","bm25")))
