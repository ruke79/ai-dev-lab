"""無作為に選んだ節から、手元の LLM に質問と期待回答を書かせる。使い方: make-questions.py CORPUS OUT N SEED
D の質問は Gemini(Antigravity CLI)に書かせる: 後ろに EXCLUDE(使った節を除く questions.jsonl)MODEL FIRST(最初の番号)を足す。"""
import json,random,re,subprocess,sys,tempfile,urllib.request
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
USED={(r["path"],r["heading"]) for r in map(json.loads,open(sys.argv[5],encoding="utf-8")) if r["path"]} if len(sys.argv)>5 else set()
S=[x for x in S if (x[0],x[1]) not in USED]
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
def gemini(xs):
    """節を 6 個ずつ渡して、件ごとに 1 問ずつ書かせる。道具は許可せず、空のフォルダーで動かす。"""
    t=P.split("ファイル:")[0].replace("1 節です。この節を読めば答えられる質問を 1 つ","節がいくつか並んだものです。節ごとに、その節だけを読めば答えられる質問を 1 つずつ")
    t+="ファイルを開いたりコマンドを実行したりせず、この文だけで作ります。\n出力は JSON の配列だけ: [{\"n\":番号,\"question\":\"…\",\"answer\":\"…\"}]\n"
    t+="".join(f"\n===== {n} =====\nファイル: {f}\n見出し: {h}\n本文:\n{b}\n" for n,(_,(f,h,b)) in enumerate(xs,1))
    for _ in range(3):
        p=subprocess.run(["agy","-p",t,"--model",sys.argv[6]],cwd=tempfile.mkdtemp(),capture_output=True,text=True,timeout=280,stdin=subprocess.DEVNULL)
        try:
            v={a["n"]:a for a in json.loads(re.search(r"\[\s*\{.*\}\s*\]",p.stdout,re.S)[0])}; assert sorted(v)==list(range(1,len(xs)+1))
            return [{"id":f"q{i}","path":f,"heading":h,"q":v[n]["question"].strip(),"expected":v[n]["answer"].strip()} for n,(i,(f,h,b)) in enumerate(xs,1)]
        except Exception as e: err=(repr(e),(p.stderr or p.stdout)[-200:])
    raise RuntimeError(err)
with open(OUT,"w",encoding="utf-8") as o:
    if len(sys.argv)>6:
        L=list(enumerate(pick,int(sys.argv[7])))
        with ThreadPoolExecutor(4) as ex:
            for b in ex.map(gemini,[L[i:i+6] for i in range(0,len(L),6)]): o.writelines(json.dumps(r,ensure_ascii=False)+"\n" for r in b); o.flush()
    else:
        for r in map(one,enumerate(pick,1)): o.write(json.dumps(r,ensure_ascii=False)+"\n"); o.flush()
