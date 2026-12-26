"""docstring の @@n@@ を規則の文に置き換える(テストではない)。"""
import json, re, sys, pathlib
here = pathlib.Path(__file__).parent
rules = {json.loads(l)["n"]: json.loads(l)["rule"] for l in open(here.parent / "recovered.jsonl", encoding="utf-8")}
for f in here.glob("test_rules_*.py"):
    s = f.read_text(encoding="utf-8")
    def sub(m):
        r = rules[int(m.group(1))]
        assert '"""' not in r
        return ('r' if '\\' in r else '') + '"""' + r + '"""'
    f.write_text(re.sub(r'"""@@(\d+)@@"""', sub, s), encoding="utf-8")
