"""C. 1 回だけ検索して答えるチャットで、検索の方式だけを変える。使い方(domain-rag の仮想環境で): chat.py QUESTIONS OUT(途中から再開できる)
3 方式とも同じかたまり(DOCS_DB_URL のインデックス)から 6 個を選び、domain-rag の指示文と文字数の上限のまま、同じ LLM に渡す。"""
import collections,json,math,os,re,sys,time
from pathlib import Path
LAB=Path(__file__).resolve().parents[2]; sys.path.insert(0,str(LAB/"domain-rag"))
os.environ["DR_DB_URL"]=os.environ.get("DOCS_DB_URL","postgresql://postgres:postgres@localhost:5432/rag_docs")
from domain_rag import db,terms
from domain_rag.answer import TEXT,build_prompt,citations
from domain_rag.config import Settings
from domain_rag.search import Hit,Retriever,Scope
from domain_rag.upstream import CircuitBreaker,ModelServing,Ollama
Q,OUT=sys.argv[1],Path(sys.argv[2]); s=Settings(); pool=db.pool(s.db_url,read_only=True)
with pool.connection() as c, c.cursor() as cur:
    cur.execute("select c.id,d.source,d.path,d.title,c.heading,c.content from drag.chunk c join drag.document d on d.id=c.document_id order by c.id")
    H=[Hit(*(r.values() if isinstance(r,dict) else r),0.0) for r in cur.fetchall()]
def toks(t):
    o=[]
    for m in re.finditer(r"[a-z0-9_]+|[ぁ-んァ-ヶー一-龥々]+",t.lower()):
        w=m[0]; o+=[w] if w[0].isascii() else [w[i:i+2] for i in range(max(1,len(w)-1))]
    return o
LOW=[h.content.lower() for h in H]; TF=[collections.Counter(toks(x)) for x in LOW]; DF=collections.Counter(t for c in TF for t in c); LN=[sum(c.values()) for c in TF]; AV=sum(LN)/len(LN)
def grep(q):
    w=[x.lower() for x in terms.extract(q)]
    sc=[(sum(x in t for x in w),sum(t.count(x) for x in w),-i) for i,t in enumerate(LOW)]
    return [H[-i] for a,b,i in sorted(sc,reverse=True)[:s.top_k] if a]
def bm25(q):
    qs=set(toks(q)); sc=[sum(math.log(1+(len(H)-DF[x]+.5)/(DF[x]+.5))*c[x]*2.2/(c[x]+1.2*(.25+.75*l/AV)) for x in qs if x in c) for c,l in zip(TF,LN)]
    return [H[i] for i in sorted(range(len(H)),key=lambda i:-sc[i])[:s.top_k] if sc[i]>0]
R=Retriever(s,pool,ModelServing(s.model_serving_url),CircuitBreaker("embedding"),CircuitBreaker("rerank"))
def rag(q):
    r=R.retrieve(q,s.top_k,Scope()); assert not r.degraded,r.degraded
    return r.hits
llm=Ollama(s.ollama_url,"gemma4:12b",num_ctx=8192,num_gpu=40,keep_loaded=True)
done={(r["id"],r["arm"]) for r in map(json.loads,open(OUT,encoding="utf-8"))} if OUT.exists() else set()
with open(OUT,"a",encoding="utf-8") as f:
    for r in map(json.loads,open(Q,encoding="utf-8")):
        if r["drop"]: continue
        for arm,fn in (("grep",grep),("bm25",bm25),("rag",rag)):
            if (r["id"],arm) in done: continue
            system,user,used=build_prompt(r["q"],fn(r["q"]),s.max_context_chars,"ja")
            t=time.monotonic(); _,a=llm.chat(system,user)
            f.write(json.dumps({"id":r["id"],"arm":arm,"ok":True,"answer":a,"refused":TEXT["ja"]["not_found"] in a,"llm_sec":round(time.monotonic()-t,1),"cited":citations(a,len(used)),
              "given":[[h.path,h.heading] for h in used],"has_section":[r["path"],r["heading"]] in [[h.path,h.heading] for h in used],"has_doc":r["path"] in [h.path for h in used]},ensure_ascii=False)+"\n"); f.flush()
pool.close()
