"""judge.py と同じ基準で、別の会社のモデル(Gemini、Antigravity CLI `agy`)にも判定させる。どちらの方式の答えかは渡さず、混ぜて 6 件ずつ送る。
使い方: judge-gemini.py CORPUS QUESTIONS ANSWERS OUT MODEL [送る回数の上限](途中から再開できる)。道具は許可せず、空のフォルダーで動かす。"""
import json,random,re,subprocess,sys,tempfile
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
C=Path(sys.argv[1]); Q={r["id"]:r for r in map(json.loads,open(sys.argv[2],encoding="utf-8"))}; OUT=Path(sys.argv[4]); MODEL=sys.argv[5]; LIM=int(sys.argv[6]) if len(sys.argv)>6 else 999
A={(r["id"],r["arm"]):r for r in map(json.loads,open(sys.argv[3],encoding="utf-8")) if r["ok"] and Q[r["id"]]["path"]}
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
HEAD="""質問への回答が正しいかを、件ごとに独立に判定してください。ファイルを開いたりコマンドを実行したりせず、この文だけで判定します。

- 期待する答えの要点が回答に含まれ、元の資料と食い違わなければ O
- 要点が抜けている、数値や結論が違う、「ない」と答えている場合は X
- 期待する答えより詳しいこと、元の資料にない補足があること、言い回しの違いは減点しない

出力は JSON の配列だけ: [{"n":番号,"verdict":"O" または "X","reason":"40 字以内"}]
"""
def ask(b):
    t=HEAD+"".join(f"\n===== {n} =====\n質問: {Q[k[0]]['q']}\n期待する答え: {Q[k[0]]['expected']}\n元の資料:\n{section(Q[k[0]])[:3000]}\n\n判定する回答:\n{re.sub(r'\n+根拠[::].*','',A[k]['answer'],flags=re.S)}\n" for n,k in enumerate(b,1))
    p=subprocess.run(["agy","-p",t,"--model",MODEL],cwd=tempfile.mkdtemp(),capture_output=True,text=True,timeout=280,stdin=subprocess.DEVNULL)
    m=re.search(r"\[\s*\{.*\}\s*\]",p.stdout,re.S)
    if not m: raise RuntimeError((p.stderr or p.stdout)[-300:])
    v={x["n"]:x for x in json.loads(m[0])}; assert sorted(v)==list(range(1,len(b)+1)) and all(x["verdict"] in "OX" for x in v.values())
    return [{"id":k[0],"arm":k[1],"verdict":v[n]["verdict"],"reason":v[n]["reason"]} for n,k in enumerate(b,1)]
done={(r["id"],r["arm"]) for r in map(json.loads,open(OUT,encoding="utf-8"))} if OUT.exists() else set()
K=[k for k in sorted(A) if k not in done]; random.seed(11); random.shuffle(K); B=[K[i:i+6] for i in range(0,len(K),6)][:LIM]
with ThreadPoolExecutor(3) as ex,open(OUT,"a",encoding="utf-8") as f:
    for z in as_completed([ex.submit(ask,b) for b in B]):
        try:
            for r in z.result(): f.write(json.dumps(r,ensure_ascii=False)+"\n")
            f.flush()
        except Exception as e: print("失敗",repr(e)[:300])
