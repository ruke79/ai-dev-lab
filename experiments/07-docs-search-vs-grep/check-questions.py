"""質問と期待回答を元の節と照らし、落とす候補に印を付ける(決めるのは Claude Code)。使い方: check-questions.py CORPUS DRAFT OUT(途中から再開できる)"""
import json,re,sys,urllib.request
from pathlib import Path
C=Path(sys.argv[1]); OUT=Path(sys.argv[3])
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
P="""ドキュメントの節から作った質問と期待回答を点検してください。

節:
%s

質問: %s
期待回答: %s

次のどれかに当たるなら、その番号を選びます。当たらなければ 0。
1: 質問だけでは何の話か分からない(「この手順」「その設定」など、節を見ないと対象が決まらない)
2: 期待回答が節の内容と違う(数値 · 向き · 時制 · 対象の取り違え、節にない内容)
3: 答えが 1 つに決まらない(節の中に、期待回答と食い違う後日の追記や別の答えがある)"""
F={"type":"object","properties":{"reason":{"type":"string","maxLength":300},"flag":{"type":"integer","enum":[0,1,2,3]}},"required":["reason","flag"]}
done={json.loads(l)["id"] for l in open(OUT,encoding="utf-8")} if OUT.exists() else set()
with open(OUT,"a",encoding="utf-8") as f:
    for r in map(json.loads,open(sys.argv[2],encoding="utf-8")):
        if r["id"] in done: continue
        b={"model":"gemma4:26b","stream":False,"think":False,"keep_alive":"5m","format":F,"options":{"num_ctx":8192,"temperature":0,"seed":1},"messages":[{"role":"user","content":P%(section(r)[:5000],r["q"],r["expected"])}]}
        q=urllib.request.Request("http://localhost:11434/api/chat",json.dumps(b).encode(),{"Content-Type":"application/json"})
        f.write(json.dumps({"id":r["id"],**json.loads(json.load(urllib.request.urlopen(q,timeout=600))["message"]["content"])},ensure_ascii=False)+"\n"); f.flush()
