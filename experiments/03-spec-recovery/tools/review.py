#!/usr/bin/env python3
"""下読みの判定を人が確認するための道具(段階 2)。

    queue    下読み(<符号>.pregrade.jsonl)から採点ファイル(<符号>.grades.jsonl、by=model)を作り、人が確認する一覧
             grading/review-queue.jsonl を書く: 下読みが wrong · partial · vague としたもの全件 + match · extra の無作為 10%(実行ごと)。
    apply    grading/decisions.jsonl(人の判断)を採点ファイルに反映する。1 行 = {"code", "n", "verdict", "key", "why", "ledger_error"?}。
             反映した判定は by=human になる(行に "by": "assistant" があれば assistant)。下読みと同じ判定でも、確認したものはここに書く。
             by の意味: model = 下読みだけ · assistant = 作業を手伝った AI がソースと照合した(被験モデルと同じ系統 — 人の確認ではない) ·
             human = 設計者が確認した。
    status   確認の進み具合。

乱数の種は固定(SEED)。一覧は何度作り直しても同じになる。
"""
from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
G = HERE / "grading"
SEED, RATE = 20261226, 0.10


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def dump(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def codes() -> list[str]:
    return sorted(json.loads((G / "mapping.json").read_text(encoding="utf-8")))


def queue() -> None:
    out = []
    for code in codes():
        pre = load(G / f"{code}.pregrade.jsonl")
        rules = {r["n"]: r for r in load(G / f"{code}.jsonl")}
        gfile = G / f"{code}.grades.jsonl"
        if not gfile.exists():
            dump(gfile, [{**g, "by": "model"} for g in pre])
        flagged = [g for g in pre if g["verdict"] in ("wrong", "partial", "vague")]
        rest = [g for g in pre if g["verdict"] in ("match", "extra")]
        rng = random.Random(f"{SEED}:{code}")
        sample = rng.sample(rest, math.ceil(len(rest) * RATE))
        for why, items in (("flagged", flagged), ("sample", sorted(sample, key=lambda g: g["n"]))):
            for g in items:
                r = rules[g["n"]]
                out.append({"code": code, "n": g["n"], "reason": why, "rule": r["rule"], "where": r.get("where", []),
                            "pregrade": {"verdict": g["verdict"], "key": g.get("key") or [], "why": g.get("why", "")}})
    dump(G / "review-queue.jsonl", out)
    print(f"{len(out)} 件(flagged {sum(x['reason'] == 'flagged' for x in out)} · sample {sum(x['reason'] == 'sample' for x in out)}) → {G / 'review-queue.jsonl'}")


def apply() -> None:
    decisions = load(G / "decisions.jsonl")
    by_code: dict[str, dict[int, dict]] = {}
    replaced = 0
    for d in decisions:      # 記録は足していくだけ — 同じ項目に後から来た判断が前のものを置き換える(例: assistant の確認のあとで人が確認)
        replaced += d["n"] in by_code.setdefault(d["code"], {})
        by_code[d["code"]][d["n"]] = d
    for code, ds in by_code.items():
        gfile = G / f"{code}.grades.jsonl"
        grades = load(gfile)
        known = {g["n"] for g in grades}
        if set(ds) - known:
            sys.exit(f"⛔ {code}: 復元にない n — {sorted(set(ds) - known)}")
        for i, g in enumerate(grades):
            d = ds.get(g["n"])
            if d:
                new = {"n": g["n"], "verdict": d["verdict"], "by": d.get("by", "human")}
                if d.get("key"):
                    new["key"] = d["key"]
                if d.get("why"):
                    new["why"] = d["why"]
                if d.get("ledger_error"):
                    new["ledger_error"] = True
                grades[i] = new
        dump(gfile, grades)
    print(f"{len(decisions)} 件の判断を反映した(うち {replaced} 件は前の判断を置き換えた)")


def status() -> None:
    q = load(G / "review-queue.jsonl")
    who: dict[tuple, str] = {}
    for d in (load(G / "decisions.jsonl") if (G / "decisions.jsonl").exists() else []):
        who[(d["code"], d["n"])] = d.get("by", "human")
    for reason in ("flagged", "sample"):
        items = [x for x in q if x["reason"] == reason]
        human = sum(who.get((x["code"], x["n"])) == "human" for x in items)
        assistant = sum(who.get((x["code"], x["n"])) == "assistant" for x in items)
        print(f"{reason}: {len(items)} 件 — 人が確認 {human} · assistant が照合 {assistant} · 未確認 {len(items) - human - assistant}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"queue": queue, "apply": apply, "status": status}.get(cmd, lambda: sys.exit(__doc__))()
