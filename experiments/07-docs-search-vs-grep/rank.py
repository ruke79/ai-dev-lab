"""A. 1 回の検索の順位を比べる。使い方(domain-rag の仮想環境で): rank.py CORPUS QUESTIONS OUT
grep · BM25 · RAG の順に、質問ごとの文書の並びを書く。RAG は DOCS_DB_URL のインデックスを読む。"""
import collections,json,math,os,re,sys,time
from pathlib import Path
LAB=Path(__file__).resolve().parents[2]; sys.path.insert(0,str(LAB/"domain-rag"))
os.environ["DR_DB_URL"]=os.environ.get("DOCS_DB_URL","postgresql://postgres:postgres@localhost:5432/rag_docs")
from domain_rag import db,terms
from domain_rag.config import Settings
from domain_rag.search import Retriever,Scope
from domain_rag.upstream import CircuitBreaker,ModelServing
C,Q,OUT=Path(sys.argv[1]),sys.argv[2],sys.argv[3]
T={f.relative_to(C).as_posix():f.read_text(encoding="utf-8") for f in sorted(C.rglob("*.md"))}; LOW={k:v.lower() for k,v in T.items()}
def grep(q):
    w=[x.lower() for x in terms.extract(q)]
    s=[(sum(x in t for x in w),sum(t.count(x) for x in w),k) for k,t in LOW.items()]
    return [k for a,b,k in sorted(s,key=lambda x:(-x[0],-x[1],x[2])) if a]
def toks(t):
    o=[]
    for m in re.finditer(r"[a-z0-9_]+|[ぁ-んァ-ヶー一-龥々]+",t.lower()):
        w=m[0]; o+=[w] if w[0].isascii() else [w[i:i+2] for i in range(max(1,len(w)-1))]
    return o
CH=[]
for k,t in T.items():
    b=""
    for p in re.split(r"\n\s*\n",t):
        if b and len(b)+len(p)>1200: CH.append((k,collections.Counter(toks(b)))); b=""
        b+="\n"+p
    CH.append((k,collections.Counter(toks(b))))
DF=collections.Counter(x for _,c in CH for x in c); LN=[sum(c.values()) for _,c in CH]; AV=sum(LN)/len(LN); N=len(CH)
def bm25(q):
    best={}; qs=set(toks(q))
    for (k,c),l in zip(CH,LN):
        s=sum(math.log(1+(N-DF[x]+.5)/(DF[x]+.5))*c[x]*2.2/(c[x]+1.2*(.25+.75*l/AV)) for x in qs if x in c)
        if s>best.get(k,0): best[k]=s
    return sorted(best,key=lambda k:-best[k])
s=Settings(); pool=db.pool(s.db_url,read_only=True)
R=Retriever(s,pool,ModelServing(s.model_serving_url),CircuitBreaker("embedding"),CircuitBreaker("rerank")); R.retrieve("準備",30,Scope())
def rag(q):
    r=R.retrieve(q,30,Scope()); assert not r.degraded,r.degraded
    return r
with open(OUT,"w",encoding="utf-8") as f:
    for r in map(json.loads,open(Q,encoding="utf-8")):
        if r["drop"]: continue
        t=time.monotonic(); h=rag(r["q"]); ms=round((time.monotonic()-t)*1000)
        f.write(json.dumps({"id":r["id"],"path":r["path"],"heading":r["heading"],"grep":grep(r["q"])[:10],"bm25":bm25(r["q"])[:10],
          "rag":list(dict.fromkeys(x.path for x in h.hits))[:10],"rag_ms":ms,"top_score":round(h.hits[0].score,4),
          "rag_chunks":[[x.path,x.heading] for x in h.hits[:6]]},ensure_ascii=False)+"\n")
pool.close()
