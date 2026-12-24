"""Markdown → チャンク。見出し(#)のパスがチャンクの heading になり、引用に表示される。"""
from __future__ import annotations

import re
from dataclasses import dataclass

# 変更したら上げる — ハッシュに含まれ、すべて再インデックスされる。
VERSION = 1
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    heading: str | None
    content: str


def signature(max_chars: int) -> str:
    return f"md{VERSION}:{max_chars}"


def title(text: str) -> str | None:
    fenced = False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            m = HEADING.match(line)
            if m and len(m.group(1)) == 1:
                return m.group(2).strip()
    return None


def chunk(text: str, max_chars: int = 1200) -> list[Chunk]:
    """節(見出し)単位で分割し、長い節は段落 → 行 → 文字の順にさらに分割する。コードフェンス内の # は見出しではない。"""
    sections: list[tuple[list[str], list[str]]] = []   # (見出しのパス, 本文の行)
    stack: list[tuple[int, str]] = []
    body: list[str] = []
    fenced = False

    def flush():
        if any(line.strip() for line in body):
            sections.append(([h for _, h in stack], body.copy()))
        body.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        if FENCE.match(line):
            fenced = not fenced
            body.append(line)
            continue
        m = None if fenced else HEADING.match(line)
        if m:
            flush()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2).strip()))
        else:
            body.append(line)
    flush()

    out: list[Chunk] = []
    for path, lines in sections:
        heading = " > ".join(path) or None
        prefix = f"[{heading}]\n" if heading else ""
        room = max(200, max_chars - len(prefix))
        for piece in _split("\n".join(lines).strip("\n"), room):
            out.append(Chunk(len(out), heading, prefix + piece))
    return out


def _split(text: str, room: int) -> list[str]:
    if len(text) <= room:
        return [text]
    pieces: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        units = [para] if len(para) <= room else _hard(para, room)
        for u in units:
            if cur and len(cur) + 2 + len(u) > room:
                pieces.append(cur)
                cur = u
            else:
                cur = f"{cur}\n\n{u}" if cur else u
    if cur:
        pieces.append(cur)
    return pieces


def _hard(para: str, room: int) -> list[str]:
    out: list[str] = []
    cur = ""
    for line in para.split("\n"):
        while len(line) > room:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:room])
            line = line[room:]
        if cur and len(cur) + 1 + len(line) > room:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out
