"""無作為に選んだ節から、手元の LLM に質問と期待回答を書かせる。使い方: make-questions.py CORPUS OUT N SEED"""
import json,random,re,sys,urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
C,OUT,N,SEED=Path(sys.argv[1]),sys.argv[2],int(sys.argv[3]),int(sys.argv[4])
S=[]
for f in sorted(C.rglob("*.md")):
    fence=False; cur=None; path=[]
    for l in f.read_text(encoding="utf-8").split("\n")+["# END"]:
        if re.match(r"\s*(```|~~~)",l): fence=not fence
        m=None if fence else re.match(r"(#{1,6})\s+(.+)",l)
        if m:
            if cur and 400<=len("\n".join(cur[2]))<=5000: S.append((cur[0],cur[1],"\n".join(cur[2])))
            while path and path[-1][0]>=len(m[1]): path.pop()
            path.append((len(m[1]),m[2].strip())); cur=(f.relative_to(C).as_posix()," > ".join(h for _,h in path),[])
        elif cur: cur[2].append(l)
random.seed(SEED); random.shuffle(S); pick=[]; seen=set()
for s in S:
    if s[0] not in seen: seen.add(s[0]); pick.append(s)      # 1 文書から 1 節だけ
    if len(pick)==N: break
print("節",len(S),"文書",len({s[0] for s in S}),"選んだ節",len(pick))
P="""次は、ある EC サイトの設計 · 運用ドキュメントの 1 節です。この節を読めば答えられる質問を 1 つ作ってください。

条件:
- 質問する人は、このドキュメントをまだ見ていないエンジニア。実際に困って尋ねるような、自然な日本語の 1 文にする
- 質問だけで何の話か分かるようにする(「この節」「上の表」「この文書」は使わない)
- 節の見出しや文をそのまま写さない。別の言い方にする。節番号 · 日付 · コミット番号は質問に入れない
- 答えは節の中にはっきり書かれている事実で、1 〜 2 文で言えるものにする

ファイル: %s
見出し: %s
本文:
%s"""
F={"type":"object","properties":{"question":{"type":"string"},"answer":{"type":"string"}},"required":["question","answer"]}
def one(x):
    i,(f,h,b)=x
    r=urllib.request.Request("http://localhost:11434/api/chat",json.dumps({"model":"gemma4:12b","stream":False,"think":False,"keep_alive":-1,"format":F,
      "options":{"num_ctx":8192,"num_gpu":40,"temperature":0,"seed":1},"messages":[{"role":"user","content":P%(f,h,b)}]}).encode(),{"Content-Type":"application/json"})
    a=json.loads(json.load(urllib.request.urlopen(r,timeout=170))["message"]["content"])
    return {"id":f"q{i:02d}","path":f,"heading":h,"q":a["question"].strip(),"expected":a["answer"].strip()}
with open(OUT,"w",encoding="utf-8") as o:
    for r in map(one,enumerate(pick,1)): o.write(json.dumps(r,ensure_ascii=False)+"\n"); o.flush()
